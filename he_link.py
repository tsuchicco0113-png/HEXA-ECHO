"""T-Echo とのやりとり (USB シリアル / Bluetooth) と、機器の状態の記録"""
import collections
import errno
import fcntl
import glob
import json
import os
import queue
import random
import re
import select
import struct
import subprocess
import termios
import threading
import time

import he_batt
import he_gps as G
import he_proto as P

HEARTBEAT_SEC = 10                 # この間隔で声をかける。生きていれば queueStatus が返る
ALIVE_SEC, WAIT_SEC = 25, 60       # 最後の応答からの秒数: 動作中 / 応答待ち / それ以上は応答なし
TRACE_GAP, TRACE_WAIT = 31, 60      # 経路を調べる間隔 (機器側が30秒に1回に制限) と、返事を待つ長さ
SEND_GAP = 5                       # 続けて送る時の最短の間隔
MAX_TEXT = 200                     # 1通の上限 (バイト)。Field Lab と同じ
MSG_KEEP = 300
STATS_SEC = 30                     # 雑音と送受信数を聞く間隔 (放っておくと T-Echo は15分おきにしか知らせない)
RESUME_SEC = 1800                  # 同じ機器にこの時間内につなぎ直したら、覚えているノード一覧を使い続ける
NODES_SEC = 1800                   # Bluetooth でノード一覧を読み直す間隔
ASK_SEC = 15                       # 設定を読んでいる途中で、これだけ何も届かなければ聞き直す
WRITE_SEC = 20                     # Bluetooth の書き込み1回の待ち時間
OFF_SEC = 40                       # 電源を切る指示から、これだけ待っても返事が続けば失敗とみなす
SHORT_SEC = 0.4                    # 1回の送信の目安。空き確認が 5ms 未満の方式の上限 (5ms 以上なら 4秒)。T-Echo がどちらかは未確認
HOUR_SEC = 360                     # 1時間に電波を出してよい合計の目安 (秒)。SHORT_SEC と同じ方式の上限。機器のファームは JP では制限しない
LBT_DBM = -80                      # 送る直前にこれ以上の電波や雑音があると、T-Echo は空くまで待つ (ファームの定数)

# 送信を許す条件 (機種ごと)。数字の出どころは README の「送信の条件」
RULES = {
    7: {"name": "T-Echo", "bw": 125, "freq": 923.0, "slot": 13, "dbm": 4},        # 211-241002  3mW = 4.8dBm
    95: {"name": "P1", "bw": 125, "freq": 923.0, "slot": 13, "dbm": 10},          # 201-250230  10mW = 10dBm
    111: {"name": "C6L", "bw": 125, "freq": 923.0, "slot": 13, "dbm": 6},         # 211-250603  5.0mW = 6.99dBm。7dBm は 5.01mW でわずかに超える
}
SAFE_DBM = 4                       # 出力が条件外の時に書き込む値。どの機種の上限も超えない
SLOT_FW = (2, 8, 4)                # スロット13 = 923.0MHz と確かめた版 (これより古いと周波数の割り振りが違う)


def fw_tuple(s):
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", s or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


# ================================================================ 送信してよいかの判定
def check(hw, fw, lora):
    """[(項目, 合っているか, いまの値, 必要な値)]。設定が読めていなければ None"""
    if lora is None or hw is None:
        return None
    r = RULES.get(hw)
    out = [("機種", r is not None, r["name"] if r else P.HW.get(hw, f"機種{hw}"), "/".join(x["name"] for x in RULES.values()))]
    r = r or RULES[7]
    out.append(("地域", lora.region == P.REGION_JP, "JP" if lora.region == P.REGION_JP else f"番号{lora.region}", "JP"))
    out.append(("帯域幅", lora.bw == r["bw"], f"{lora.bw:g}kHz {lora.name}", f"{r['bw']}kHz"))
    if lora.override_freq:
        f = lora.override_freq
        ok, now = abs(f - r["freq"]) < 0.0005, f"{f:.3f}MHz"
    elif lora.slot == r["slot"]:
        ok = fw_tuple(fw) >= SLOT_FW
        now = "スロット13" + ("" if ok else " (古い版)")
    else:
        ok, now = False, f"スロット{lora.slot}" if lora.slot else "自動 (不明)"
    if abs(lora.offset or 0) > 0.0001:
        ok, now = False, now + " ずらし有"
    out.append(("周波数", ok, now, f"{r['freq']:.1f}MHz"))
    p = lora.tx_power
    out.append(("出力", 0 < p <= r["dbm"], f"{p}dBm" if p else "最大 (未指定)", f"{r['dbm']}dBm以下"))
    return out


def all_ok(rules):
    return bool(rules) and all(r[1] for r in rules)


# ================================================================ 機器の状態
# ファームの標準の放電カーブ (Power.h の OCV_ARRAY)。100%, 90%, … 0% の電圧
OCV_STD = (4.19, 4.05, 3.99, 3.89, 3.80, 3.72, 3.63, 3.53, 3.42, 3.30, 3.10)


OCV_BY_HW = {95: (4.20, 3.986, 3.922, 3.812, 3.734, 3.645, 3.527, 3.42, 3.281, 3.15, 2.986)}       # P1 (seeed_solar_node)


def volt_pct(v, hw=None):
    OCV = OCV_BY_HW.get(hw, OCV_STD)
    if not v or v < OCV[-1] - 0.5:                            # 電池なし・測れていない
        return None
    if v >= OCV[0]:
        return 100
    for i in range(1, len(OCV)):
        if v >= OCV[i]:
            return int(10 * (10 - i + (v - OCV[i]) / (OCV[i - 1] - OCV[i])) + 0.01)
    return 0


class Device:
    def __init__(self, store=None):
        self.lock = threading.RLock()
        self.store = store
        self.rev = 0
        self.link = "切断"               # 切断 / 接続中 / 接続
        self.link_name = ""
        self.link_msg = "T-Echo を探しています"
        self.events = collections.deque(maxlen=60)       # (時刻, 種類, 文)
        self.beats = collections.deque(maxlen=900)       # (時刻, 'dev'|'rx'|'tx')
        self.batt = he_batt.History()
        self.who = "T-Echo"                              # つないでいる (最後につないだ) 機器の呼び名
        self.noises = collections.deque(maxlen=2880)      # (時刻, 雑音 dBm)。30秒おきで24時間。画面用で保存しない
        self.arrived = 0                                 # 届いた文の数 (音を鳴らす合図)
        self.messages = collections.deque(maxlen=MSG_KEEP)
        self.unread = 0
        self.last_seen = 0.0
        self.last_rf = 0.0
        self.reboots = 0
        self.last_send = self.last_trace = 0.0
        self.sent = collections.deque(maxlen=200)        # このアプリが頼んだ送信 (時刻, ミリ秒)
        self.utils = collections.deque(maxlen=1440)      # (時刻, チャンネルの混み具合 %, 自分の送信 %)。1分おきで24時間
        self.marks = collections.deque(maxlen=300)       # 経路を調べた場所の印。形は he_gps.Track.marks と同じ
        self.traces = collections.deque(maxlen=200)      # 経路を調べた結果。画面用で保存しない
        self.alarm = ""
        self.off_req = 0.0                                # 電源を切る指示を出した時刻
        self.powered_off = False
        self.track, self.spots, self.trail = G.Track(), G.Spots(), G.Trail()
        self.reset()
        self.load()

    def resume(self):
        """同じ機器へのつなぎ直し。設定は読み直すまで信じない (送信の判定に使うため)。ノード・位置・稼働時間は残す"""
        self.hw = self.fw = self.lora = None
        self.ready = False

    def reset(self):
        self.my = None
        self.nodes_at = 0.0                               # ノード一覧を最後まで読み終えた時刻
        self.hw = self.fw = self.lora = None
        self.signed = False
        self.ready = False
        self.nodes = {}
        self.channels = {}
        self.level = self.volt = self.uptime = self.ch_util = self.air_util = None
        self.stats = {}
        self.metrics_at = 0.0
        self.gps = None                                   # 自分の位置 {"pos","alt","sats","pdop","at","live"}
        self.gps_mode, self.gps_fixed, self.gps_sats = None, False, True   # gps_sats: 位置に衛星数が付く設定か

    # ---- 保存
    def load(self):
        try:
            for m in json.load(open(self.store, encoding="utf-8")):
                self.messages.append(m)
        except (OSError, TypeError, ValueError):
            pass

    def save(self):
        if not self.store:
            return
        try:
            os.makedirs(os.path.dirname(self.store), exist_ok=True)
            tmp = self.store + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(list(self.messages), f, ensure_ascii=False)
            os.replace(tmp, self.store)
        except OSError as e:
            self.log("warn", f"保存できません: {e.strerror}")

    # ---- 参照
    def log(self, kind, txt):
        self.events.append((time.time(), kind, txt))
        self.rev += 1

    def state(self, now=None):
        """('ok'|'wait'|'dead'|'off'|'load', 表示, 最後の応答からの秒)"""
        now = now or time.time()
        if self.link != "接続":
            return "off", "電源オフ" if self.powered_off else "未接続", None
        age = now - self.last_seen if self.last_seen else None
        if not self.ready:
            return ("dead", "応答なし", age) if age is not None and age > WAIT_SEC else ("load", "読込中", age)
        if age is None or age > WAIT_SEC:
            return "dead", "応答なし", age
        if age > ALIVE_SEC:
            return "wait", "応答待ち", age
        return "ok", "動作中", age

    def rules(self):
        return check(self.hw, self.fw, self.lora) if self.ready else None

    def budget(self, now=None):
        """直近1時間に電波を出した合計 (秒)。機器が測った値 (自動の送信や中継も込み) に、その後アプリが頼んだ分を足す。
        分からなければ None"""
        now = now or time.time()
        if self.air_util is None or not self.metrics_at:
            return None
        return self.air_util / 100 * 3600 + sum(ms for t, ms in self.sent if t > self.metrics_at and now - t < 3600) / 1000

    def over(self, ms=0.0, part=1.0):
        """あと ms を出すと、1時間の目安の part 倍を超えるか"""
        b = self.budget()
        return b is not None and b + ms / 1000 > HOUR_SEC * part

    def tx_block(self):
        """送れない理由。送ってよければ None"""
        st = self.state()
        if st[0] != "ok":
            return f"{self.who} が{st[1]}"
        rules = self.rules()
        if rules is None:
            return "設定を読めていません"
        bad = [r[0] for r in rules if not r[1]]
        if bad:
            return "条件外: " + "・".join(bad)
        if not self.lora.tx_enabled:
            return f"{self.who} の送信がオフ"
        return None

    def noise(self):
        """(dBm, 'ok'|'warn'|'bad', 言葉)。測れていなければ None"""
        n = self.stats.get("noise")
        if not n:
            return None
        return (n, "bad", "強い 送信待ち") if n >= LBT_DBM else (n, "warn", "やや多い") if n >= LBT_DBM - 10 else (n, "ok", "静か")

    def leaking(self):
        """条件に合わないのに送信がオン = T-Echo が自分で電波を出してしまう"""
        r = self.rules()
        return bool(r) and not all_ok(r) and self.lora.tx_enabled

    def name(self, num):
        n = self.nodes.get(num, {})
        return n.get("name") or n.get("short") or f"!{num:08x}"

    def channel_name(self, i):
        c = self.channels.get(i)
        if not c:
            return f"ch{i}"
        return c["name"] or (self.lora.name if self.lora and i == 0 else f"ch{i}")

    def active_channels(self):
        return [i for i, c in sorted(self.channels.items()) if c["role"]] or [0]

    def airtime(self, nbytes):
        lo = self.lora
        return P.airtime_ms(P.on_air_bytes(nbytes, self.signed), lo.bw, lo.sf, lo.cr) if lo else 0.0

    # ---- 受信
    def handle(self, buf):
        with self.lock:
            now = time.time()
            self.last_seen = now
            if not self.beats or now - self.beats[-1][0] > 0.8 or self.beats[-1][1] != "dev":
                self.beats.append((now, "dev"))
            try:
                fr = P.parse(buf)
            except ValueError:
                return
            self.rev += 1
            for num, fn in ((3, self._my), (4, self._node), (5, self._config), (13, self._meta), (10, self._channel),
                            (2, self._packet), (11, self._queue)):
                if num in fr and isinstance(fr[num], bytes):
                    try:
                        fn(P.parse(fr[num]), now)
                    except (ValueError, TypeError, AttributeError, KeyError, struct.error):
                        pass                          # 1件壊れていても続ける (番号は合うが型が違う物も含む)
            if fr.get(7) == P.ONLY_NODES:
                self.nodes_at = now
            elif 7 in fr:
                if not self.ready:
                    self.log("ok", f"設定を読みました ({self.fw or '版不明'})")
                self.ready = True
                self.link_msg = ""
            if fr.get(8):
                self.reboots += 1
                self.log("warn", f"{self.who} が再起動しました")

    def _my(self, d, now):
        self.my = d.get(1)
        if self.my != self.batt.num:                          # 別の機器につなぎ替えた: 前の機器の記録を混ぜない
            if self.batt.num is not None:
                self.reboots, self.last_rf, self.alarm = 0, 0.0, ""
                self.beats.clear()
                self.noises.clear()
                self.utils.clear()
                self.sent.clear()
                self.trail = G.Trail()
            self.batt.use(self.my, now)

    def _meta(self, d, now):
        self.fw = P.text(d.get(1)) or None
        self.signed = bool(d.get(14))
        self.hw = d.get(9, self.hw)
        if self.hw:
            self.who = RULES[self.hw]["name"] if self.hw in RULES else P.HW.get(self.hw, f"機種{self.hw}")
            self.track.by = "" if self.hw == 7 else f"_by{self.my or 0:08x}"

    def _config(self, d, now):
        if 6 in d:
            self.lora = P.Lora(d[6])
        if 2 in d:
            c = P.parse(d[2])
            self.gps_mode, self.gps_fixed, self.gps_sats = c.get(13, 0), bool(c.get(3)), bool(c.get(7, 0) & 32)

    def _channel(self, d, now):
        s = P.parse(d.get(2, b""))
        self.channels[d.get(1, 0)] = {"name": P.text(s.get(3)), "role": d.get(3, 0)}

    def _user(self, num, d):
        n = self.nodes.setdefault(num, {})
        n["name"], n["short"], n["hw"] = P.text(d.get(2)), P.text(d.get(3)), d.get(5)
        if num == self.my and d.get(5) and not self.hw:
            self.hw = d[5]

    def _node(self, d, now):
        num = d.get(1)
        if num is None:
            return
        n = self.nodes.setdefault(num, {})
        if 2 in d:
            self._user(num, P.parse(d[2]))
        n["heard"] = max(d.get(5, 0), n.get("heard", 0))
        n["ch"] = d.get(7, 0)
        if 3 in d:
            self._position(num, P.parse(d[3]), now, live=False)
        if 4 in d:
            n["snr"] = P.f32(d[4])
        if 9 in d:
            n["hops"] = d[9]
        if 6 in d:
            self._metrics(num, P.parse(d[6]), now if num == self.my else n["heard"], live=False)

    def _position(self, num, p, now, live=True):
        lat, lon = P.i32(p.get(1, 0)), P.i32(p.get(2, 0))
        if not lat and not lon or abs(lat) > 900000000 or abs(lon) > 1800000000:
            return
        pos = (lat / 1e7, lon / 1e7)
        if num == self.my:
            # 測位を失うと、T-Echo は前回の位置を 衛星0 のまま送り続ける。それを「測位OK」と数えない
            if live and self.gps_sats and not p.get(19) and not self.gps_fixed:
                live = False
                if self.gps and self.gps["live"] and not self.gps["lost"]:
                    self.gps["lost"] = True
                    self.log("warn", "GPS が衛星を見失いました")
            if live or not (self.gps and self.gps["live"]):      # 保存されていた位置で、いまの測位を上書きしない
                if live and not (self.gps and self.gps["live"] and not self.gps["lost"]):
                    self.log("ok", "GPS が測位しました")
                self.gps = {"pos": pos, "alt": P.i32(p.get(3)), "sats": p.get(19, 0), "pdop": p.get(11, 0) / 100,
                            "at": now if live else (p.get(4) or None), "live": live, "lost": False,
                            "kmh": p.get(15), "course": p[16] / 1e5 % 360 if 16 in p else None}
                if live:
                    self.trail.add(now, pos)
        else:
            self.nodes.setdefault(num, {})["pos"] = {"pos": pos, "alt": P.i32(p.get(3)), "err": G.coarse(p.get(23, 0)), "at": p.get(4) or None}

    def gps_state(self, now=None):
        """(種類, 言葉)。種類は state() と同じ色分け"""
        now = now or time.time()
        if self.state(now)[0] not in ("ok", "wait") or not self.ready:
            return "off", "—"
        if self.gps_fixed:
            return "ok", "固定位置"
        if self.gps_mode == 2:
            return "off", "GPS なし"
        if self.gps_mode == 0:
            return "off", "GPS オフ"
        if self.gps and self.gps["live"] and self.gps["lost"]:
            return "wait", "見失った"
        if self.gps and self.gps["live"]:
            return ("ok", "測位OK") if now - self.gps["at"] <= G.LIVE else ("dead", "途切れた")
        return "wait", "測位待ち"

    def here(self, now=None):
        """いま信用できる自分の位置 (緯度経度, 古さ秒)。無ければ None"""
        now = now or time.time()
        if self.gps and self.gps["live"] and not self.gps["lost"] and now - self.gps["at"] <= G.FRESH:
            return self.gps["pos"], now - self.gps["at"]
        return None

    def spot(self, num):
        """相手の場所 ((緯度, 経度), ずれの目安m, 手で決めたか)。無ければ None"""
        if num in self.spots.d:
            return self.spots.d[num], 0, True
        p = self.nodes.get(num, {}).get("pos")
        return (p["pos"], p["err"], False) if p else None

    def _trace_end(self, tr, state, now):
        tr["state"], tr["ms"] = state, int((now - tr["t"]) * 1000)
        for m in [m for m in self.marks if m[0] == tr["t"] and m[1] == tr["to"]]:      # 「応答なし」の後に遅れて返事が来た: 置きかえる
            self.marks.remove(m)
        self.track.trace(tr["t"], tr["to"], self.name(tr["to"]), tr)
        if tr["me"]:
            self.marks.append((tr["t"], tr["to"], tr["me"], min((x for x in tr["sf"] + tr["sb"] if x is not None), default=None), state == "ok"))

    def trace_tick(self, now=None):
        """返事が来ないまま時間切れになった物を閉じる"""
        now = now or time.time()
        with self.lock:
            for tr in self.traces:
                if tr["state"] == "wait" and now - tr["t"] > TRACE_WAIT:
                    tr["why"] = "返事がありません"
                    self._trace_end(tr, "ng", now)

    def trace_busy(self, now):
        """次の経路調べをまだ出せない (返事待ち、または間隔が足りない)"""
        return any(x["state"] == "wait" for x in self.traces) or now - self.last_trace < TRACE_GAP or now - self.last_send < SEND_GAP

    def snr_left(self, snr):
        """受信できる限界までの余裕 (dB)"""
        return None if snr is None or not self.lora or not self.lora.sf else snr + 7.5 + 2.5 * (self.lora.sf - 7)

    def charge_est(self):
        """USB 給電中はファームが%の代わりに 101 を返すので、電圧から見積もる。充電中は電圧が上がり、多めに出る"""
        return volt_pct(self.volt, self.hw) if self.level is not None and self.level > 100 else None

    def _metrics(self, num, m, at, live=True):
        n = self.nodes.setdefault(num, {})
        n["level"], n["volt"] = m.get(1), P.f32(m.get(2))
        if num != self.my:
            return
        up = m.get(5)
        if live and up is not None and self.uptime is not None and up + 5 < self.uptime:
            self.reboots += 1
            self.log("warn", f"{self.who} が再起動していました")
        self.level, self.volt = m.get(1), P.f32(m.get(2))
        self.uptime = up if up is not None else self.uptime
        self.ch_util, self.air_util = P.f32(m.get(3)), P.f32(m.get(4))
        self.metrics_at = at
        if live and self.ch_util is not None and self.air_util is not None:
            self.utils.append((at, self.ch_util, self.air_util))
        if live and self.volt:
            self.batt.add(at, self.level, self.volt)
        low = self.level is not None and 0 < self.level <= 20
        if low and self.alarm != "low":
            self.log("bad", f"電池が残り{self.level}%")
        self.alarm = "low" if low else ""

    def _queue(self, d, now):
        pid = d.get(4)
        m = self._sent(pid) if pid else None
        if m and m["state"] == "sending":
            if d.get(1):
                m["state"], m["why"] = "ng", f"{self.who} が受け付けず (コード{P.i32(d[1])})"
                self.log("bad", m["why"])
            else:
                m["state"] = "queued"
                self.beats.append((now, "tx"))
            self.save()

    def _sent(self, pid):
        for m in reversed(self.messages):
            if m["dir"] == "out" and m["id"] == pid:
                return m
        return None

    def _packet(self, d, now):
        src = d.get(1, 0)
        rssi, snr = P.i32(d.get(12)), P.f32(d.get(8))
        mine = src in (0, self.my)
        if not mine:
            n = self.nodes.setdefault(src, {})
            n["heard"] = int(now)
            if not d.get(14):                                   # MQTT 経由は電波で聞いたことにしない
                self.last_rf = now
                self.beats.append((now, "rx"))
                n["rssi"], n["snr"], n["rf"] = rssi, snr, now
                if self.here(now):
                    self.trail.heard(rssi)
                if d.get(15):
                    n["hops"] = max(d[15] - d.get(9, 0), 0)
                me = self.here(now)
                if self.track.on and me and rssi:
                    sp = self.spot(src)
                    inner = P.parse(d[4]).get(1, 0) if 4 in d else -1
                    self.track.rx(now, src, self.name(src), inner, max(d[15] - d.get(9, 0), 0) if d.get(15) else None, me[0], me[1],
                                  rssi, snr, self.lora.sf if self.lora else 0, sp[0] if sp and sp[1] < 50 else None)
        if 4 not in d:
            return
        data = P.parse(d[4])
        port, body = data.get(1, 0), data.get(2, b"")
        if port == P.PORT_TEXT and not mine:
            if d.get(6) and any(m["dir"] == "in" and m.get("from") == src and m["id"] == d[6] for m in self.messages):
                return                                         # 機器をつなぎ替えると、同じ文をもう一度渡される
            hops = self.nodes[src].get("hops")
            self.messages.append({"dir": "in", "t": now, "id": d.get(6), "from": src, "name": self.name(src),
                                  "ch": d.get(3, 0), "dm": d.get(2) == self.my, "text": P.text(body),
                                  "rssi": rssi, "snr": snr, "hops": hops})
            self.unread += 1
            self.arrived += 1
            self.log("rx", f"{self.name(src)}: {P.text(body)}")
            self.save()
        elif port == P.PORT_POSITION:
            self._position(self.my if mine else src, P.parse(body), now)
        elif port == P.PORT_NODEINFO:
            self._user(src, P.parse(body))
        elif port == P.PORT_TELEMETRY:
            t = P.parse(body)
            if 2 in t:
                self._metrics(self.my if mine else src, P.parse(t[2]), now)
            if 6 in t and mine:
                s = P.parse(t[6])
                self.stats = {"tx": s.get(4, 0), "rx": s.get(5, 0), "bad": s.get(6, 0), "online": s.get(7, 0),
                              "dropped": s.get(14, 0), "noise": P.i32(s.get(15, 0))}
                if self.stats["noise"]:
                    self.noises.append((now, self.stats["noise"]))
        elif port == P.PORT_TRACE and 6 in data:
            tr = next((x for x in self.traces if x["id"] == data[6] and x["to"] == src), None)
            if tr and tr["state"] != "ok":
                tr["fwd"], tr["sf"], tr["back"], tr["sb"] = P.route(body)
                self._trace_end(tr, "ok", now)
        elif port == P.PORT_ROUTING and 6 in data and any(x["id"] == data[6] for x in self.traces):
            tr, err = next(x for x in self.traces if x["id"] == data[6]), P.parse(body).get(3, 0)
            if err and tr["state"] == "wait":
                tr["why"] = "相手に届きませんでした" if err == 5 else P.ROUTING_ERR.get(err, f"エラー{err}")
                self._trace_end(tr, "ng", now)
        elif port == P.PORT_ROUTING and 6 in data:
            m = self._sent(data[6])
            if m and m["state"] in ("sending", "queued"):
                err = P.parse(body).get(3, 0)
                m["state"] = "ng" if err and err != 5 else ("alone" if err == 5 else "relayed")
                m["why"] = P.ROUTING_ERR.get(err, f"エラー{err}") if err else ""
                self.log("ok" if m["state"] == "relayed" else "warn",
                         "送信が中継されました" if m["state"] == "relayed" else f"送信: {m['why']}")
                self.save()


# ================================================================ 通信路
def usb_ports():
    """[(パス, 名前)] T-Echo らしい物を先に"""
    out = []
    for dev in sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*")):
        base = f"/sys/class/tty/{os.path.basename(dev)}/device/.."
        try:
            name = open(base + "/product").read().strip()
        except OSError:
            name = "USB シリアル"
        out.append((dev, name))
    return sorted(out, key=lambda p: (not re.search(r"t-?echo|eink|lilygo|meshtastic|seeed|solar", p[1], re.I), "ACM" not in p[0], p[0]))


class SerialLink:
    kind = "USB"

    def __init__(self, path):
        self.path = path
        # 速度は 115200 固定。1200 にすると T-Echo が書き込みモードに入るので絶対に使わない
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            a = termios.tcgetattr(self.fd)
            a[0], a[1], a[3] = 0, 0, 0
            a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            a[4] = a[5] = termios.B115200
            a[6][termios.VMIN], a[6][termios.VTIME] = 0, 0
            termios.tcsetattr(self.fd, termios.TCSANOW, a)
            try:
                fcntl.ioctl(self.fd, termios.TIOCEXCL)
                fcntl.ioctl(self.fd, 0x5416, struct.pack("I", 0x002))      # TIOCMBIS DTR: 立てないと返事が来ない
            except OSError:
                pass
            self.write(None)
        except Exception:
            os.close(self.fd)
            raise
        self.df = P.Deframer()

    def write(self, payload):
        data = P.frame(payload) if payload is not None else b"\xc3" * 32    # 眠っていても枠がそろうように
        end = time.time() + 2
        while data:
            _, w, _ = select.select([], [self.fd], [], max(0, end - time.time()))
            if not w:
                raise OSError(errno.ETIMEDOUT, "書き込みが進みません")
            data = data[os.write(self.fd, data):]

    def read(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return []
        data = os.read(self.fd, 4096)
        if not data:
            raise OSError(errno.ENODEV, "USB が外れました")
        return self.df.feed(data)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


BLE_SERVICE = "6ba1b218-15a8-461f-9fa8-5dcae273eafd"
BLE_TO, BLE_FROM = "f75c76d2-129e-4dad-a1dd-7866124401e7", "2c55e69e-4993-11ed-b878-0242ac120002"
BLE_NUM = "ed9da18c-a800-4f66-a670-aa7547e34453"


def ble_known(addr):
    """BlueZ がもう知っている機器を指す BLEDevice。普通の名前指定だと bleak はまず電波を探すが、
    OS がつかんだままの機器は電波を出さず見つからない。これを渡すと探さずに直接つなぎ、つかまれていればそのまま使う"""
    from bleak.backends.device import BLEDevice
    hci = sorted(os.path.basename(p) for p in glob.glob("/sys/class/bluetooth/hci*") if ":" not in p)
    details = {"path": f"/org/bluez/{hci[0] if hci else 'hci0'}/dev_{addr.upper().replace(':', '_')}", "props": {}}
    try:
        return BLEDevice(addr, None, details)
    except TypeError:                                          # 古い bleak は RSSI も要る
        return BLEDevice(addr, None, details, 0)


def ble_paired():
    """[(アドレス, 名前)] ペアリング済みの Meshtastic らしい機器 (名前が ○○_1a2b の形)"""
    try:
        r = subprocess.run(["bluetoothctl", "devices", "Paired"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return []
    return re.findall(r"^Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) (.+_[0-9a-f]{4})\s*$", r.stdout, re.M)


class BleLink:
    """bleak で接続。asyncio は専用スレッドに閉じ込め、外からは SerialLink と同じ形で使う"""
    kind = "BLE"

    def __init__(self, addr):
        import asyncio
        self.aio, self.q, self.err = asyncio, queue.Queue(), None
        self.loop = asyncio.new_event_loop()
        self.th = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.th.start()
        self.client, self.tasks = None, set()
        try:
            self._run(self._open(addr), 60)
        except BaseException:
            self.close()
            raise

    def _lost(self):
        self.err = "Bluetooth が切れました"

    def _run(self, coro, timeout):
        return self.aio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _open(self, addr):
        from bleak import BleakClient
        self.gate = self.aio.Lock()
        why = None
        for how in (ble_known, str):                           # 知っている機器に直接 → だめなら電波を探してから
            try:
                self.client = BleakClient(how(addr), timeout=20, disconnected_callback=lambda _c: self._lost())
                await self.client.connect()
                break
            except ImportError:
                raise
            except Exception as e:
                why = why or e
                if how is str:
                    raise OSError(errno.EHOSTUNREACH, f"つながりません。電波が弱いか、スマホが接続中です ({type(why).__name__})") from e
        self.err = None                                        # 1回目の失敗で付いた「切れました」を消す
        await self.client.start_notify(BLE_NUM, lambda *_: self._later())

    def _later(self):
        t = self.loop.create_task(self._drain())
        self.tasks.add(t)                                      # 持っておかないと、途中で片付けられることがある
        t.add_done_callback(self.tasks.discard)

    async def _drain(self):
        try:
            async with self.gate:
                while True:
                    b = bytes(await self.client.read_gatt_char(BLE_FROM))
                    if not b:
                        return
                    self.q.put(b)
        except Exception as e:
            self.err = str(e) or type(e).__name__

    async def _write(self, payload):
        await self.client.write_gatt_char(BLE_TO, payload, response=True)
        self._later()                   # 読むのは別に進める。ノードが多いと1分ほどかかる

    def write(self, payload):
        self._run(self._write(payload), WRITE_SEC)

    def read(self, timeout):
        out = []
        try:
            out.append(self.q.get(timeout=timeout))
            while True:
                out.append(self.q.get_nowait())
        except queue.Empty:
            pass
        if self.err and not out:
            raise OSError(errno.ENODEV, self.err)
        return out

    def close(self):
        try:
            if self.client:
                self._run(self.client.disconnect(), 5)
        except Exception:
            pass

        async def finish():
            for t in list(self.tasks):
                t.cancel()
            await self.aio.gather(*self.tasks, return_exceptions=True)
        try:
            self._run(finish(), 3)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)


def ble_scan(sec=6):
    """[(アドレス, 名前, RSSI)] Meshtastic の機器だけ"""
    import asyncio
    from bleak import BleakScanner

    async def go():
        found = await BleakScanner.discover(timeout=sec, return_adv=True, service_uuids=[BLE_SERVICE])
        return [(d.address, a.local_name or d.name or "(名前なし)", a.rssi) for d, a in found.values()]
    return sorted(asyncio.run(go()), key=lambda x: -(x[2] or -999))


# ================================================================ つなぎ続ける係
class Manager(threading.Thread):
    """target: ('auto', None) / ('usb', path) / ('ble', addr)。切れたら自動でつなぎ直す"""

    def __init__(self, dev, target=("auto", None), ports=usb_ports):
        super().__init__(daemon=True)
        self.dev, self.target, self.ports = dev, target, ports
        self.out = queue.Queue()
        self.stop_ev = threading.Event()
        self.kick = threading.Event()
        self.lnk = None
        self.why = ""                                    # 前回切れた理由
        self.last = (None, 0.0)                          # 最後につながっていた機器と、その時刻

    def retarget(self, kind, addr):
        self.target, self.why = (kind, addr), ""
        self.kick.set()

    def _open(self):
        kind, addr = self.target
        if kind == "ble":
            self.dev.link_msg = "BLE でつないでいます" + (f" (前回: {self.why})" if self.why else "")
            return BleLink(addr), addr
        ports = self.ports()
        if kind == "usb":
            ports = [p for p in ports if p[0] == addr]
        if not ports:
            raise OSError(errno.ENODEV, "T-Echo が見つかりません")
        return SerialLink(ports[0][0]), ports[0][1]

    def run(self):
        while not self.stop_ev.is_set():
            self.kick.clear()
            why = ""
            try:
                self.dev.link = "接続中"
                self.dev.rev += 1
                self.lnk, name = self._open()
                self._session(name)
            except ImportError:
                why = "bleak がありません (sh install.sh)"
            except OSError as e:
                why = {errno.EACCES: "権限がありません (再起動で反映)", errno.EBUSY: "他のアプリが使用中",
                       errno.EIO: "USB が外れました"}.get(e.errno) or e.strerror or str(e)
            except Exception as e:                              # bleak の例外など。落とさず出して再試行
                why = str(e) or type(e).__name__
            was, self.why = self.dev.link == "接続", why
            if why and not self.stop_ev.is_set():
                print(f"{time.strftime('%F %T')} {self.target[0]} {'切断' if was else '接続できず'}: {why}", flush=True)
            gone = was and self.dev.off_req and time.time() - self.dev.off_req < OFF_SEC
            if self.lnk:
                self.lnk.close()
                self.lnk = None
            with self.dev.lock:
                self.dev.powered_off = self.dev.powered_off or bool(gone)
                self.dev.off_req = 0.0
                self.dev.link, self.dev.link_msg = "切断", "電源を切りました" if self.dev.powered_off else why or "つなぎ直します"
                self.dev.ready = False                          # 前の機器の設定で判定しない
                if was:
                    self.dev.log("ok" if gone else "bad", self.dev.link_msg if gone else f"切断: {self.dev.link_msg}")
                    for m in self.dev.messages:
                        if m["dir"] == "out" and m["state"] == "sending":
                            m["state"], m["why"] = "ng", "切断された"
                self.dev.rev += 1
            self.kick.wait(2)

    def _session(self, name):
        d = self.dev
        ble = self.lnk.kind == "BLE"
        with d.lock:
            if ble and d.my and self.last[0] == name and time.time() - self.last[1] < RESUME_SEC:
                d.resume()
            else:
                d.reset()
            d.link, d.link_name, d.link_msg = "接続", f"{self.lnk.kind} {name}", ""
            d.last_seen, d.off_req, d.powered_off = 0.0, 0.0, False
            d.log("ok", f"接続: {d.link_name}")
        while not self.out.empty():                             # 前の接続で残った送信は流さない
            self.out.get_nowait()
        opened = next_beat = asked = time.time()
        next_beat += HEARTBEAT_SEC
        beat = 0
        next_stats = opened + STATS_SEC
        # Bluetooth は遅く、途切れやすい。先に設定だけ読んで使えるようにし、ノード一覧は後から読む
        want = (lambda: P.want_config(P.ONLY_CONFIG if ble else random.randint(1, 0x7FFFFFFF)))
        if ble:
            self.lnk.write(P.heartbeat(random.randint(0, 999)))        # 直前と同じ書き込みは捨てられるので、間に別の物をはさむ
        self.lnk.write(want())
        next_nodes = 0.0
        while not self.stop_ev.is_set() and not self.kick.is_set():
            for b in self.lnk.read(0.1):
                d.handle(b)
            now = time.time()
            self.last = (name, now)
            if ble and d.ready and now >= next_nodes and now - d.nodes_at > NODES_SEC:
                next_nodes = now + 120
                self.lnk.write(P.want_config(P.ONLY_NODES))
            while not self.out.empty():
                at, payload = self.out.get_nowait()
                if at > now:
                    self.out.put((at, payload))
                    break
                self.lnk.write(payload)
            if now >= next_beat and (d.ready or self.lnk.kind == "USB"):      # BLE は設定を読み終えるまで割り込まない
                next_beat = now + HEARTBEAT_SEC
                beat += 1
                self.lnk.write(P.heartbeat(beat))
            if d.ready and d.my and now >= next_stats:
                next_stats = now + STATS_SEC
                self.lnk.write(P.ask_stats(d.my, random.randint(1, 0xFFFFFFFE)))
            if d.off_req and now - d.off_req > OFF_SEC:
                d.off_req = 0.0
                d.log("bad", "電源が切れていません")
            if not d.ready and now - max(asked, d.last_seen) > ASK_SEC:      # 届いている途中では聞き直さない (最初からになる)
                asked = now
                if ble:
                    self.lnk.write(P.heartbeat(random.randint(0, 999)))
                self.lnk.write(want())
            if self.target[0] == "auto" and not d.last_seen and now - opened > 20:
                raise OSError(errno.ENODEV, "返事がありません (Meshtastic ではない?)")

    def stop(self):
        self.stop_ev.set()
        self.kick.set()

    # ---- 操作
    def send_text(self, txt, ch=0, want_ack=True, auto=False):
        """送る。送れない時は理由を返す (成功は None)"""
        d = self.dev
        raw = txt.encode()
        if not raw:
            return "文章が空です"
        if len(raw) > MAX_TEXT:
            return f"長すぎます ({len(raw)}/{MAX_TEXT}バイト)"
        with d.lock:
            why = d.tx_block()
            if why:
                return why
            ms = d.airtime(len(raw))
            if ms >= 4000:
                return "1回4秒を超えます"
            if auto and d.over(ms):                           # 手で書いた文は、知らせるだけで止めない
                return f"1時間の送信が目安の{HOUR_SEC}秒に届きます"
            now = time.time()
            if now - d.last_send < SEND_GAP:
                return "少し間をあけてください"
            d.last_send = now
            d.sent.append((now, ms))
            pid = random.randint(1, 0xFFFFFFFE)
            d.messages.append({"dir": "out", "t": now, "id": pid, "ch": ch, "text": txt, "state": "sending", "why": ""})
            d.rev += 1
            d.save()
            self.out.put((0, P.packet(P.BROADCAST, P.PORT_TEXT, raw, pid, ch, want_ack=want_ack, hop_limit=d.lora.hop_limit)))
        return None

    def trace(self, num, tag=""):
        """相手までの経路と、行き帰りの強さを調べる。電波を出す。できない時は理由を返す"""
        d = self.dev
        with d.lock:
            why = d.tx_block()
            if why:
                return why
            now = time.time()
            if any(x["state"] == "wait" for x in d.traces):
                return "前の返事を待っています"
            if now - d.last_trace < TRACE_GAP:
                return f"あと{TRACE_GAP - (now - d.last_trace):.0f}秒あけてください (機器の制限)"
            if now - d.last_send < SEND_GAP:
                return "少し間をあけてください"
            ms = P.airtime_ms(P.on_air_bytes(0, False), d.lora.bw, d.lora.sf, d.lora.cr)
            if d.over(ms):
                return f"1時間の送信が目安の{HOUR_SEC}秒に届きます"
            d.sent.append((now, ms))
            d.last_send = d.last_trace = now
            pid, me, sp = random.randint(1, 0xFFFFFFFE), d.here(now), d.spot(num)
            d.traces.append({"t": now, "id": pid, "to": num, "state": "wait", "tag": tag, "why": "", "fwd": [], "sf": [], "back": [], "sb": [],
                             "me": me[0] if me else None, "dist": G.distance(me[0], sp[0]) if me and sp else None})
            self.out.put((0, P.packet(num, P.PORT_TRACE, b"", pid, d.nodes.get(num, {}).get("ch", 0), want_response=True,
                                      hop_limit=d.lora.hop_limit)))
        return None

    def power_off(self):
        d = self.dev
        with d.lock:
            if d.hw != 7:
                return f"{d.who} はここからは切れません (離れた所で入れ直せないため)"
            if d.state()[0] != "ok" or not d.my:
                return f"{d.who} とつながっていません"
            d.off_req = time.time()
            self.out.put((0, P.admin_shutdown(d.my, 2, random.randint(1, 0xFFFFFFFE))))
            d.log("warn", "電源を切る指示を出しました")
        return None

    def _set_lora(self, what, **kw):
        d = self.dev
        with d.lock:
            if d.state()[0] != "ok" or not d.lora or not d.my:
                return f"{d.who} の設定を読めていません"
            self.out.put((0, P.admin_set_lora(d.my, d.lora.changed(**kw), random.randint(1, 0xFFFFFFFE))))
            self.out.put((time.time() + 4, P.want_config(P.ONLY_CONFIG if self.lnk and self.lnk.kind == "BLE" else random.randint(1, 0x7FFFFFFF))))   # 再起動しない時も読み直す
            d.log("warn", what)
        return None

    def set_tx(self, on):
        if on:
            rules = self.dev.rules()
            if not all_ok(rules):
                return "条件に合うまでオンにできません"
        return self._set_lora("送信" + ("オン" if on else "オフ") + "を書き込みました", tx_enabled=on)

    def fix_lora(self):
        d = self.dev
        r = RULES.get(d.hw)
        if not r:
            return "この機種の条件が登録されていません"
        if fw_tuple(d.fw) < SLOT_FW:
            return "ファームが古いです。更新してから"
        p = d.lora.tx_power if d.lora else 0
        return self._set_lora("条件に合う設定を書き込みました", use_preset=True, preset=P.LITE_FAST, region=P.REGION_JP,
                              tx_power=p if 0 < p <= r["dbm"] else SAFE_DBM, slot=r["slot"], offset=0.0, override_freq=0.0)
