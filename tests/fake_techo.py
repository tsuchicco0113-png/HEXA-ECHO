"""模擬 T-Echo: 擬似端末 (pty) の向こうで Meshtastic の USB の会話をまねる"""
import os
import pty
import random
import sys
import threading
import time
import tty

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import he_proto as P  # noqa: E402

ME, P1, C6L = 0x63811CEA, 0xA751AD92, 0x11223344


def lora(preset=10, slot=13, dbm=4, tx=True, extra=b""):
    return (P.enc(1, 1) + (P.enc(2, preset) if preset else b"") + P.enc(7, 5) + P.enc(8, 3) + (P.enc(9, 1) if tx else b"") +
            (P.enc(10, dbm) if dbm else b"") + (P.enc(11, slot) if slot else b"") + P.enc(13, 1) + extra)


class FakeTEcho(threading.Thread):
    def __init__(self, lora_raw=None, fw="2.8.4.46058c2", level=78, relay=True, hw=7, me=ME):
        super().__init__(daemon=True)
        self.m, s = pty.openpty()
        tty.setraw(s)
        self.path = os.ttyname(s)
        self.s = s
        self.lora, self.fw, self.level, self.relay = lora_raw or lora(), fw, level, relay
        self.hw, self.me = hw, me
        self.mute, self.got, self.up, self.beats = False, [], 93600, 0
        self.df = P.Deframer()
        self.alive, self.noise, self.asked = True, -104, 0
        self.poscfg = P.enc(7, 811) + P.enc(13, 1)
        self.saved = {}                                      # NodeInfo に入る、保存済みの位置

    def tx(self, num, body):
        if not self.mute:
            os.write(self.m, b"DEBUG | log line\r\n" + P.frame(P.enc(1, 9) + P.enc(num, body)))

    def pkt(self, src, port, body, ch=0, rssi=-71, snr=8.25, req=0, hop=(3, 3), to=P.BROADCAST, pid=0):
        data = P.enc(1, port) + P.enc(2, body) + (P.enc(6, req, "x") if req else b"")
        self.tx(2, P.enc(1, src, "x") + P.enc(2, to, "x") + P.enc(3, ch) + P.enc(4, data) + P.enc(6, pid or random.randint(1, 0xFFFFFFFE), "x") +
                P.enc(8, snr, "f") + P.enc(9, hop[1]) + P.enc(12, rssi) + P.enc(15, hop[0]))

    def metrics(self):
        return (P.enc(1, self.level) + P.enc(2, 3.54 if self.level > 100 else 3.96, "f") + P.enc(3, 2.4, "f") + P.enc(4, 0.3, "f") +
                P.enc(5, self.up))

    @staticmethod
    def posb(lat, lon, alt=None, sats=0, bits=32, kmh=None, course=0):
        x = lambda v: round(v * 1e7) & 0xFFFFFFFF
        return (P.enc(1, x(lat), "x") + P.enc(2, x(lon), "x") + (P.enc(3, alt) if alt is not None else b"") + P.enc(4, int(time.time()), "x") +
                (P.enc(11, 180) + (P.enc(15, kmh) + P.enc(16, int(course * 1e5)) if kmh is not None else b"") + P.enc(19, sats) if sats else b"") + P.enc(23, bits))

    def position(self, *a, src=ME, **k):
        self.pkt(src, P.PORT_POSITION, self.posb(*a, **k))

    def telemetry(self):
        self.pkt(self.me, P.PORT_TELEMETRY, P.enc(2, self.metrics()))

    def stats(self):
        self.pkt(self.me, P.PORT_TELEMETRY, P.enc(6, P.enc(4, 41 + sum(g[0] == 1 for g in self.got)) + P.enc(5, 318) + P.enc(6, 2) + P.enc(7, 3) + P.enc(15, self.noise)))

    def config(self, nonce):
        now = int(time.time())
        self.tx(3, P.enc(1, self.me))
        self.tx(13, P.enc(1, self.fw) + P.enc(9, self.hw) + P.enc(14, 1))
        for num, nm, sh, hw, ago_, hops, lv in ((ME, "Gomaco T-Echo", "GMCE", 7, 0, 0, self.level), (P1, "HEXA P1 屋根", "HP1", 95, 240, 0, 101),
                                                (C6L, "HEXA C6L 基地局", "C6L", 111, 5400, 1, 101)):
            b = P.enc(1, num) + P.enc(2, P.enc(2, nm) + P.enc(3, sh) + P.enc(5, hw)) + P.enc(4, 7.5, "f") + P.enc(5, now - ago_, "x")
            self.tx(4, b + P.enc(6, self.metrics() if num == self.me else P.enc(1, lv)) + P.enc(9, hops) + (P.enc(3, self.saved[num]) if num in self.saved else b""))
        self.tx(10, P.enc(1, 0) + P.enc(2, P.enc(2, b"\x01")) + P.enc(3, 1))
        self.tx(10, P.enc(1, 1) + P.enc(2, P.enc(2, b"k" * 16) + P.enc(3, "HEXA-RADIO")) + P.enc(3, 2))
        self.tx(5, P.enc(6, self.lora))
        self.tx(5, P.enc(2, self.poscfg))
        self.tx(7, b"") if False else (None if self.mute else os.write(self.m, P.frame(P.enc(7, nonce))))
        self.telemetry()
        self.stats()

    def run(self):
        while self.alive:
            try:
                data = os.read(self.m, 4096)
            except OSError:
                return
            for b in self.df.feed(data):
                if not self.alive:
                    return
                d = P.parse(b)
                if 3 in d:
                    self.config(d[3])
                elif 7 in d:
                    self.beats += 1
                    self.up += 10
                    self.tx(11, P.enc(2, 16) + P.enc(3, 16))
                elif 1 in d:
                    self.packet(P.parse(d[1]))

    def packet(self, p):
        data = P.parse(p[4])
        if data[1] == P.PORT_TELEMETRY:
            assert data.get(3) == 1 and p[2] == self.me and 6 in P.parse(data[2])
            self.asked += 1
            return self.stats()
        self.got.append((data[1], data[2], p.get(3, 0), p))
        if data[1] == P.PORT_ADMIN:
            adm = P.parse(data[2])
            if 98 in adm:
                return self.unplug()
            cfg = P.parse(adm[34])
            self.lora = cfg[6]
            return
        self.tx(11, P.enc(2, 15) + P.enc(3, 16) + P.enc(4, p[6]))
        if data[1] == P.PORT_TRACE:
            assert data.get(3) == 1 and p[2] not in (P.BROADCAST, self.me)
            if self.route is not None:
                self.pkt(p[2], P.PORT_TRACE, self.route, req=p[6], to=self.me)
            return
        if data[1] == P.PORT_TEXT:
            time.sleep(0.2)
            self.pkt(P1 if self.relay else ME, P.PORT_ROUTING, P.enc(3, 0 if self.relay else 5), req=p[6], to=ME)

    route = None

    def unplug(self):
        self.alive = False
        os.close(self.s)
        os.close(self.m)
