"""bleak を模擬品に差し替えて BleLink と Manager を通す (本物の Bluetooth は使わない)"""
import asyncio
import collections
import os
import sys
import time
import types

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")]
import he_link as L  # noqa: E402
import he_proto as P  # noqa: E402

LORA = P.enc(1, 1) + P.enc(2, 10) + P.enc(7, 5) + P.enc(9, 1) + P.enc(10, 4) + P.enc(11, 13)
SENT, LAST, FAIL, ASKED = [], [], [], []
SLOW, MANY = [0], [0]


class BleakClient:
    def __init__(self, addr, timeout=0, disconnected_callback=None):
        self.how = addr
        self.box, self.cb, self.lost = collections.deque(), None, disconnected_callback
        LAST.append(self)

    async def connect(self):
        if FAIL and FAIL[0](self.how):
            raise RuntimeError("was not found")

    async def disconnect(self):
        pass

    async def start_notify(self, _u, cb):
        self.cb = cb

    async def read_gatt_char(self, _u):
        if SLOW[0]:
            await asyncio.sleep(SLOW[0])
        return bytearray(self.box.popleft() if self.box else b"")

    last = None

    async def write_gatt_char(self, _u, b, response=False):
        await self.handle(b)
        self.last = b

    async def handle(self, b):
        d = P.parse(b)
        if 3 in d:
            m = P.enc(1, 72) + P.enc(2, 3.9, "f") + P.enc(5, 500)
            for num, body in () if d[3] == P.ONLY_NODES else ((3, P.enc(1, 9)), (13, P.enc(1, "2.8.4.x") + P.enc(9, 7)), (5, P.enc(6, LORA)),
                              (4, P.enc(1, 9) + P.enc(2, P.enc(2, "echo")) + P.enc(6, m))):
                self.box.append(P.enc(num, body))
            for i in range(0 if d[3] == P.ONLY_CONFIG else MANY[0]):
                self.box.append(P.enc(4, P.enc(1, 100 + i) + P.enc(2, P.enc(2, f"n{i}"))))
            self.box.append(P.enc(7, d[3]))
            ASKED.append(d[3])
        elif 7 in d and b != self.last:                     # 本物も、直前と同じ中身は捨てる
            self.box.append(P.enc(11, P.enc(2, 16)))
        else:
            SENT.append(d[1])


sys.modules["bleak"] = types.SimpleNamespace(BleakClient=BleakClient)
sys.modules["bleak.backends"] = types.ModuleType("bleak.backends")
sys.modules["bleak.backends.device"] = types.SimpleNamespace(BLEDevice=lambda a, n, d, r: types.SimpleNamespace(address=a, details=d))
L.HEARTBEAT_SEC = 0.3
dev = L.Device()
mgr = L.Manager(dev, ("ble", "AA"))
mgr.start()


def until(fn, sec=5):
    end = time.time() + sec
    while time.time() < end and not fn():
        time.sleep(0.02)
    return fn()


r = [("BLE: 設定を読む", until(lambda: dev.ready and dev.level == 72))]
r.append(("BLE: 鼓動", until(lambda: len(dev.beats) >= 1) and dev.state()[0] == "ok"))
c = LAST[-1]
pk = P.enc(1, 5, "x") + P.enc(4, P.enc(1, 1) + P.enc(2, "BLEから")) + P.enc(12, -80)
c.box.append(P.enc(2, pk))
mgr.lnk.loop.call_soon_threadsafe(c.cb, None, b"\1\0\0\0")
r.append(("BLE: 知らせで受信", until(lambda: dev.unread == 1)))
r.append(("BLE: 送信", mgr.send_text("やあ") is None and until(lambda: len(SENT) == 1)))
c.lost(c)
r.append(("BLE: 切れたらつなぎ直す", until(lambda: len(LAST) == 2 and dev.ready, 6)))
r.append(("BLE: 登録済みは探さず直接つなぐ", not isinstance(LAST[-1].how, str) and LAST[-1].how.details["path"].endswith("/dev_AA")))
seen = dev.last_seen
r.append(("BLE: 鼓動の返事が続く", until(lambda: dev.last_seen > seen + 0.8)))
dev.nodes_at = 0.0                                      # 一覧をまだ読んでいない機器として
SLOW[0], MANY[0], L.WRITE_SEC, L.ASK_SEC = 0.02, 120, 0.5, 0.5         # 読み終えるまでに、待ち時間の何倍もかかる機器
n, k = len(LAST), len(ASKED)
LAST[-1].lost(LAST[-1])
r.append(("BLE: ノードが多くて遅くても1回で読み切る", until(lambda: len(LAST) > n, 5) is not None and until(lambda: dev.ready, 2) and until(lambda: len(dev.nodes) > 119 and dev.nodes_at, 12)
          and len(LAST) == n + 1 and ASKED[k:] == [P.ONLY_CONFIG, P.ONLY_NODES]))
n, k = len(LAST), len(ASKED)
LAST[-1].lost(LAST[-1])
r.append(("BLE: 切れている間は設定を信じない", until(lambda: not dev.ready, 3) and dev.tx_block() is not None and len(dev.nodes) > 119))
r.append(("BLE: つなぎ直しでは設定だけ読む", until(lambda: len(LAST) == n + 1 and dev.ready, 6) and not time.sleep(0.5) and ASKED[k:] == [P.ONLY_CONFIG] and len(dev.nodes) > 119))
n = len(LAST)
mgr.retarget("ble", "BB")
r.append(("BLE: 別の機器なら前のノードを残さない", until(lambda: len(LAST) == n + 1 and dev.ready, 6) and until(lambda: len(ASKED) == k + 3, 3)))
MANY[0] = 0
n = len(LAST)
mgr.retarget("ble", "AA")
r.append(("BLE: 戻しても混ざらない", until(lambda: len(LAST) == n + 1 and dev.ready, 6) and len(dev.nodes) < 5))
SLOW[0], MANY[0], L.WRITE_SEC, L.ASK_SEC = 0, 0, 20, 15
FAIL.append(lambda how: not isinstance(how, str))
n = len(LAST)
LAST[-1].lost(LAST[-1])
r.append(("BLE: 直接がだめなら探してつなぐ", until(lambda: len(LAST) == n + 2 and dev.ready and dev.link == "接続", 8) and LAST[-1].how == "AA"))
FAIL[0] = lambda how: True
LAST[-1].lost(LAST[-1])
r.append(("BLE: どちらもだめなら理由を出す", until(lambda: "つながりません" in dev.link_msg and "つながりません" in mgr.why, 12)))
mgr.stop()
for n, ok in r:
    print("ok " if ok else "NG ", n)
sys.exit(not all(ok for _, ok in r))
