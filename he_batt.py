"""電池の推移。機器ごとに1分1点で残し、減り方から残り時間を見積もる"""
import collections
import os

STEP, KEEP = 50, 48 * 3600         # 点の間隔 (秒) と、残す長さ
FRESH = 600                        # 最後の値がこれより古ければ見積もらない


class History:
    def __init__(self, folder=None):
        self.folder, self.num, self.pts = folder, None, collections.deque(maxlen=KEEP // STEP)   # (時刻, %, V)。%=101 は給電中

    def _path(self):
        return os.path.join(self.folder, f"{self.num:08x}.csv")

    def use(self, num, now):
        """つないだ機器に切り替える"""
        if num == self.num or num is None:
            return
        self.num = num
        self.pts.clear()
        if not self.folder:
            return
        n = 0
        try:
            for ln in open(self._path(), encoding="utf-8"):
                n += 1
                try:
                    t, lv, v = ln.split(",")
                    p = (float(t), int(lv), float(v))
                except ValueError:
                    continue
                if now - KEEP < p[0] <= now + 60:
                    self.pts.append(p)
            if n > len(self.pts) + 500:                     # 古い分がたまったら書き直す
                with open(self._path() + ".tmp", "w", encoding="utf-8") as f:
                    f.writelines("%d,%d,%.3f\n" % p for p in self.pts)
                os.replace(self._path() + ".tmp", self._path())
        except OSError:
            pass

    def add(self, now, level, volt):
        if level is None or not volt or (self.pts and 0 <= now - self.pts[-1][0] < STEP):
            return
        self.pts.append((now, level, volt))
        if self.folder and self.num is not None:
            try:
                os.makedirs(self.folder, exist_ok=True)
                with open(self._path(), "a", encoding="utf-8") as f:
                    f.write("%d,%d,%.3f\n" % (now, level, volt))
            except OSError:
                pass

    def rate(self, now):
        """(1時間あたりの増減 %, 使った長さ 秒)。まだ分からなければ None"""
        if not self.pts or now - self.pts[-1][0] > FRESH or self.pts[-1][1] > 100:
            return None
        seg, prev = [], None
        for p in reversed(self.pts):                        # 新しい方から、給電中か6時間前まで
            if p[1] > 100 or now - p[0] > 6 * 3600:
                break
            if prev and prev[0] - p[0] > FRESH and prev[1] > p[1] + 1:      # 見ていない間に充電された
                break
            seg.append(p)
            prev = p
        length = seg[0][0] - seg[-1][0]
        if length < 1800:
            return None
        mt, ml = sum(p[0] for p in seg) / len(seg), sum(p[1] for p in seg) / len(seg)
        var = sum((p[0] - mt) ** 2 for p in seg)
        return sum((p[0] - mt) * (p[1] - ml) for p in seg) / var * 3600, length

    def left(self, now):
        """0% までの見積もり (時間)。減りが小さすぎて読めない時は None"""
        r = self.rate(now)
        if not r or -r[0] * r[1] / 3600 < 2:                # 2% 以上減ってから
            return None
        return self.pts[-1][1] / -r[0]
