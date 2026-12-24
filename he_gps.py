"""位置の計算と、位置つき受信記録。
記録は Field Lab の「電波マップ」「電波予測」の CSV 読み込みにそのまま入る形 (相手ごと・日ごとに1ファイル)。"""
import csv
import json
import math
import os
import time

FRESH = 90                         # 記録に使ってよい自分の位置の古さ (秒)。T-Echo は60秒ごとに知らせてくる
LIVE = 150                         # これより長く知らせが無ければ「途切れた」
COLS = ["ts", "node", "name", "port", "kind", "hops", "direct", "rs_seq", "lat", "lon", "loc", "prec", "rssi", "snr", "sf",
        "margin", "dist", "pos_age"]
WAYS = ["北", "北東", "東", "南東", "南", "南西", "西", "北西"]


def distance(a, b):
    """2点の距離 (m)。a, b = (緯度, 経度)"""
    la, lb = math.radians(a[0]), math.radians(b[0])
    s = math.sin((lb - la) / 2) ** 2 + math.cos(la) * math.cos(lb) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(s)))


def bearing(a, b):
    """a から見た b の方角 (度、北=0、時計回り)"""
    la, lb, d = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    return math.degrees(math.atan2(math.sin(d) * math.cos(lb), math.cos(la) * math.sin(lb) - math.sin(la) * math.cos(lb) * math.cos(d))) % 360


def way(deg):
    return WAYS[int((deg + 22.5) // 45) % 8]


def meters(m):
    return f"{m:.0f}m" if m < 1000 else f"{m / 1000:.2f}km" if m < 10000 else f"{m / 1000:.0f}km"


def coarse(bits):
    """位置をわざと粗くしている時の、ずれの目安 (m)。粗くしていなければ 0"""
    return 2 ** (32 - bits) / 1e7 * 111320 / 2 if bits and 0 < bits < 32 else 0


class Track:
    """on の間だけ書く。場所の記録なので、CardputerZero の中にだけ置く"""

    def __init__(self, folder=None):
        self.folder, self.on, self.count, self.err, self.bases = folder, False, 0, "", {}
        self.by = ""                                          # 受けた機器。T-Echo 以外の時だけファイル名に付ける

    def _open(self, tag, cols):
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        path = os.path.join(self.folder, f"echo_{time.strftime('%Y-%m-%d')}_{tag}.csv")
        new = not os.path.exists(path)
        f = open(path, "a", encoding="utf-8", newline="")
        if new:
            os.chmod(path, 0o600)
            csv.writer(f, lineterminator="\n").writerow(cols)
        return path, f

    def _write(self, tag, cols, row, base=None):
        if not (self.on and self.folder):
            return
        try:
            path, f = self._open(tag, cols)
            with f:
                if base and self.bases.get(path) != base:        # 読む側は最後の base を使う
                    self.bases[path] = base
                    f.write(f"# base,{base[0]:.7f},{base[1]:.7f}\n")
                csv.writer(f, lineterminator="\n").writerow(row)
            self.count, self.err = self.count + 1, ""
        except OSError as e:
            self.err = e.strerror or str(e)

    def rx(self, now, num, name, port, hops, me, age, rssi, snr, sf, spot):
        """電波を受けた。me = 自分の (緯度, 経度)、spot = 相手の場所 (分からなければ None)"""
        margin = f"{snr - (-7.5 - 2.5 * (sf - 7)):.2f}" if sf and snr is not None else ""
        dist = f"{distance(me, spot):.1f}" if spot else ""
        self._write(f"{num:08x}{self.by}", COLS, [int(now * 1000), f"!{num:08x}", name, port, "", "" if hops is None else hops,
                                         1 if hops == 0 else 0, "", f"{me[0]:.7f}", f"{me[1]:.7f}", "位置", 32, rssi,
                                         "" if snr is None else f"{snr:.2f}", sf or "", margin, dist, int(age)], spot)

    def trace(self, now, num, name, tr):
        """経路を調べた結果。行きと帰りの強さを、その時いた場所と一緒に"""
        me, sf, sb = tr.get("me"), tr["sf"], tr["sb"]
        show = (lambda x: "/".join("?" if v is None else f"{v:.2f}" for v in x))
        self._write("trace", ["ts", "time", "node", "name", "ok", "hops_to", "snr_to", "hops_back", "snr_back", "ms", "lat", "lon", "dist", "label"],
                    [int(now * 1000), time.strftime("%H:%M:%S", time.localtime(now)), f"!{num:08x}", name, 1 if tr["state"] == "ok" else 0,
                     len(tr["fwd"]), show(sf), len(tr["back"]), show(sb), tr.get("ms") or "",
                     f"{me[0]:.7f}" if me else "", f"{me[1]:.7f}" if me else "", f"{tr['dist']:.1f}" if tr.get("dist") is not None else "",
                     tr.get("tag", "")])

    def marks(self, limit=300):
        """前に記録した経路の結果から、地図の印 [(時刻, 相手, 場所, 一番弱い SNR か None, 届いたか)] を古い順に"""
        out = []
        try:
            names = sorted(f for f in os.listdir(self.folder or "") if f.endswith("_trace.csv"))
        except OSError:
            return out
        for f in reversed(names):
            rows = []
            try:
                for r in csv.DictReader(open(os.path.join(self.folder, f), encoding="utf-8")):
                    try:
                        if r["lat"] and r["lon"]:
                            snr = [float(x) for k in ("snr_to", "snr_back") for x in r[k].split("/") if x and x != "?"]
                            rows.append((int(r["ts"]) / 1000, int(r["node"][1:], 16), (float(r["lat"]), float(r["lon"])),
                                         min(snr, default=None), r["ok"] == "1"))
                    except (KeyError, ValueError, TypeError, AttributeError):
                        continue
            except (OSError, UnicodeError, csv.Error):
                continue
            out = list({(x[0], x[1]): x for x in rows}.values()) + out      # 同じ1回の行は後の方を使う (遅れて届いた返事)
            if len(out) >= limit:
                break
        return out[-limit:]

    def tx(self, now, text, me, age):
        """テスト送信をした場所。相手側の画面の RSSI と番号で突き合わせる"""
        self._write("tx", ["ts", "time", "text", "lat", "lon", "pos_age"],
                    [int(now * 1000), time.strftime("%H:%M:%S", time.localtime(now)), text, f"{me[0]:.7f}", f"{me[1]:.7f}", int(age)])


class Trail:
    """歩いた跡。画面に出すだけで、保存はしない。1点 = [時刻, 緯度経度, その間に聞こえた一番強い RSSI (無ければ None)]"""
    STEP = 12                                          # これより動いていなければ同じ場所とみなす (m)。GPS の揺れを跡にしない

    def __init__(self):
        self.pts = []

    def add(self, now, pos):
        if self.pts and distance(self.pts[-1][1], pos) < self.STEP:
            self.pts[-1][0] = now
            return
        self.pts = (self.pts + [[now, pos, None]])[-600:]

    def heard(self, rssi):
        if self.pts and rssi:
            self.pts[-1][2] = max(self.pts[-1][2] or -999, rssi)


class Spots:
    """手で決めた相手の場所。相手が位置を送っていなくても距離が出る"""

    def __init__(self, path=None):
        self.path, self.d = path, {}
        try:
            for k, v in json.load(open(path, encoding="utf-8")).items():
                self.d[int(k, 16)] = (float(v[0]), float(v[1]))
        except (OSError, TypeError, ValueError, AttributeError, IndexError, KeyError):
            pass

    def set(self, num, pos):
        if pos:
            self.d[num] = pos
        else:
            self.d.pop(num, None)
        if self.path:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                json.dump({f"{k:08x}": v for k, v in self.d.items()}, f)
            os.chmod(self.path + ".tmp", 0o600)
            os.replace(self.path + ".tmp", self.path)
