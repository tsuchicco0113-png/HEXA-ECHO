"""Meshtastic の protobuf を読み書きする最小限の部品 (外部ライブラリなし)
番号は meshtastic/protobufs (2.8 系) と同じ。Field Lab の server.js と同じ考え方で、使う所だけ解く。"""
import struct

START = b"\x94\xc3"
MAX_LEN = 512

PORT_TEXT, PORT_POSITION, PORT_NODEINFO, PORT_ROUTING, PORT_ADMIN, PORT_TELEMETRY = 1, 3, 4, 5, 6, 67
BROADCAST = 0xFFFFFFFF
REGION_JP = 5
PRESETS = {  # 番号: (名前, 帯域幅kHz, SF, CR)
    0: ("LongFast", 250, 11, 5), 1: ("LongSlow", 125, 12, 8), 2: ("VeryLongSlow", 62.5, 12, 8),
    3: ("MediumSlow", 250, 10, 5), 4: ("MediumFast", 250, 9, 5), 5: ("ShortSlow", 250, 8, 5),
    6: ("ShortFast", 250, 7, 5), 7: ("LongModerate", 125, 11, 8), 8: ("ShortTurbo", 500, 7, 5),
    9: ("LongTurbo", 500, 11, 8), 10: ("LiteFast", 125, 9, 5), 11: ("LiteSlow", 125, 10, 5),
    12: ("NarrowFast", 62.5, 7, 6), 13: ("NarrowSlow", 62.5, 8, 6), 14: ("TinyFast", 15.6, 7, 5),
    15: ("TinySlow", 15.6, 8, 6), 16: ("MediumTurbo", 500, 9, 5)}
LITE_FAST = 10
HW = {7: "T-Echo", 33: "T-Echo Plus", 109: "T-Echo Lite", 136: "T-Echo Card", 95: "P1", 88: "XIAO nRF52",
      111: "Unit C6L", 112: "Cardputer-Adv", 80: "CoreS3"}
ROUTING_ERR = {1: "経路なし", 2: "拒否された", 3: "時間切れ", 4: "無線が使えない", 5: "中継を確認できず", 6: "チャンネル違い",
               7: "長すぎる", 8: "返事なし", 9: "送信時間の上限", 32: "不正な要求", 33: "許可なし", 38: "送りすぎ"}


# ---------------------------------------------------------------- 低レベル
def varint(n):
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def fields(buf):
    """[(番号, 型, 値)] 値は varint/固定長=int、長さ付き=bytes。壊れていれば ValueError"""
    out, i, n = [], 0, len(buf)

    def rd():
        nonlocal i
        v = s = 0
        while True:
            if i >= n or s > 63:
                raise ValueError("varint")
            b = buf[i]
            i += 1
            v |= (b & 0x7F) << s
            if not b & 0x80:
                return v
            s += 7
    while i < n:
        key = rd()
        num, wt = key >> 3, key & 7
        if wt == 0:
            val = rd()
        elif wt in (1, 5):
            size = 8 if wt == 1 else 4
            if i + size > n:
                raise ValueError("fixed")
            val = int.from_bytes(buf[i:i + size], "little")
            i += size
        elif wt == 2:
            size = rd()
            if i + size > n:
                raise ValueError("length")
            val = bytes(buf[i:i + size])
            i += size
        else:
            raise ValueError(f"wire type {wt}")
        if num == 0:
            raise ValueError("field 0")
        out.append((num, wt, val))
    return out


def parse(buf):
    """番号→最後の値"""
    return {num: val for num, _, val in fields(buf)}


def enc(num, val, kind=None):
    """kind: None=int/bool→varint, bytes/str→長さ付き, 'f'=float32, 'x'=fixed32"""
    if kind == "f":
        return varint(num << 3 | 5) + struct.pack("<f", val)
    if kind == "x":
        return varint(num << 3 | 5) + struct.pack("<I", val & 0xFFFFFFFF)
    if isinstance(val, str):
        val = val.encode()
    if isinstance(val, (bytes, bytearray)):
        return varint(num << 3 | 2) + varint(len(val)) + bytes(val)
    return varint(num << 3) + varint(int(val))


def f32(v):
    return None if v is None else struct.unpack("<f", struct.pack("<I", v & 0xFFFFFFFF))[0]


def i32(v):
    if v is None:
        return None
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v >= 1 << 31 else v


def text(v):
    return (v or b"").decode("utf-8", "replace")


# ---------------------------------------------------------------- USB シリアルの枠
def frame(payload):
    if len(payload) > MAX_LEN:
        raise ValueError("payload too long")
    return START + struct.pack(">H", len(payload)) + payload


class Deframer:
    """94 C3 長さ2 本体。間に混ざる起動ログなどの文字は捨てる"""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(START)
            if i < 0:
                keep = 1 if self.buf[-1:] == START[:1] else 0
                del self.buf[:len(self.buf) - keep]
                return out
            del self.buf[:i]
            if len(self.buf) < 4:
                return out
            n = self.buf[2] << 8 | self.buf[3]
            if n > MAX_LEN:
                del self.buf[:1]                 # 偽の先頭
                continue
            if len(self.buf) < 4 + n:
                return out
            out.append(bytes(self.buf[4:4 + n]))
            del self.buf[:4 + n]


# ---------------------------------------------------------------- ToRadio
ONLY_CONFIG, ONLY_NODES = 69420, 69421                # この番号で頼むと、設定だけ / ノード一覧だけを送ってくる


def want_config(nonce):
    return enc(3, nonce)


def heartbeat(n=0):
    """生存確認。Bluetooth では、直前と同じ中身の書き込みは機器が捨てるので、番号を変える。
    番号 1 は「自己紹介を電波に出す」合図なので使わない"""
    return enc(7, enc(1, 2 + n % 1000))


def packet(to, port, payload, pid, channel=0, want_ack=False, want_response=False, hop_limit=3):
    data = enc(1, port) + enc(2, payload)
    if want_response:
        data += enc(3, 1)
    p = enc(2, to, "x") + (enc(3, channel) if channel else b"") + enc(4, data) + enc(6, pid, "x")
    p += enc(9, hop_limit) + (enc(10, 1) if want_ack else b"")
    return enc(1, p)


PORT_TRACE = 70
UNKNOWN_SNR = -128                                    # 中継した機器が強さを書かなかった


def repeated(buf, num, size=0):
    """繰り返しの項目。詰めて送られても、1つずつ送られても読む。size: 0=varint, 4=fixed32"""
    out = []
    for k, wt, val in fields(buf):
        if k != num:
            continue
        if wt != 2:
            out.append(val)
        elif size:
            out += [int.from_bytes(val[i:i + size], "little") for i in range(0, len(val) - size + 1, size)]
        else:
            v = s = 0
            for b in val:
                v |= (b & 0x7F) << s
                s += 7
                if not b & 0x80:
                    out.append(v)
                    v = s = 0
    return out


def route(body):
    """RouteDiscovery → (行きの中継, 行きの SNR, 帰りの中継, 帰りの SNR)。SNR は dB、分からない所は None"""
    snr = (lambda k: [None if i32(x) == UNKNOWN_SNR else i32(x) / 4 for x in repeated(body, k)])
    return repeated(body, 1, 4), snr(2), repeated(body, 3, 4), snr(4)


def admin_set_lora(my_node, lora_raw, pid):
    return packet(my_node, PORT_ADMIN, enc(34, enc(6, lora_raw)), pid)


def admin_shutdown(my_node, sec, pid):
    return packet(my_node, PORT_ADMIN, enc(98, sec), pid)


def ask_stats(my_node, pid):
    """自分の T-Echo に LocalStats (雑音・送受信数) を聞く。自分宛てなので電波には出ない"""
    return packet(my_node, PORT_TELEMETRY, enc(6, b""), pid, want_response=True)


# ---------------------------------------------------------------- LoRa 設定
LORA_TX_ENABLED, LORA_TX_POWER, LORA_SLOT = 9, 10, 11


class Lora:
    """Config.LoRaConfig。知らない項目もそのまま保って書き戻せるよう、生の並びを持つ"""

    def __init__(self, raw=b""):
        self.raw = raw
        d = parse(raw)
        self.use_preset = bool(d.get(1, 0))
        self.preset = d.get(2, 0)
        self.region = d.get(7, 0)
        self.hop_limit = d.get(8, 0) or 3
        self.tx_enabled = bool(d.get(9, 0))
        self.tx_power = i32(d.get(10, 0))
        self.slot = d.get(11, 0)
        self.offset = f32(d.get(6, 0))
        self.override_freq = f32(d.get(14, 0))
        if self.use_preset and self.preset in PRESETS:
            self.name, self.bw, self.sf, self.cr = PRESETS[self.preset]
        else:
            self.name, self.sf, self.cr = "手動", d.get(4, 0), d.get(5, 0) or 5
            self.bw = {31: 31.25, 62: 62.5}.get(d.get(3, 0), d.get(3, 0))

    def changed(self, **kw):
        """指定した項目だけ変えた生データ。use_preset, preset, region, tx_enabled, tx_power, slot, offset, override_freq"""
        nums = {"use_preset": 1, "preset": 2, "region": 7, "tx_enabled": 9, "tx_power": 10, "slot": 11}
        floats = {"offset": 6, "override_freq": 14}
        drop = {nums.get(k) or floats[k] for k in kw}
        out = b""
        for num, wt, val in fields(self.raw):
            if num in drop:
                continue
            if wt == 0:
                out += enc(num, val)
            elif wt == 5:
                out += enc(num, val, "x")
            elif wt == 1:
                out += varint(num << 3 | 1) + val.to_bytes(8, "little")
            else:
                out += enc(num, val)
        for k, v in kw.items():
            if k in nums and int(v):
                out += enc(nums[k], int(v))
            elif k in floats and v:
                out += enc(floats[k], v, "f")
        return out


def airtime_ms(nbytes, bw, sf, cr, preamble=16):
    """1通の送信時間 (ms)。nbytes は電波に乗る全体 (16バイトの見出し込み)"""
    if not bw or not sf:
        return 0.0
    tsym = (1 << sf) / bw
    de = 1 if tsym > 16 else 0
    num = 8 * nbytes - 4 * sf + 28 + 16
    n = 8 + max(-(-num // (4 * (sf - 2 * de))) * cr, 0)
    return (preamble + 4.25 + n) * tsym


def on_air_bytes(text_len, signed):
    """文章の長さ → 電波に乗る長さ。見出し16 + 種別など6、署名つきのファームなら +66"""
    return 16 + 6 + text_len + (66 if signed else 0)
