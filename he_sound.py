"""お知らせの音。CPZ は PipeWire がスピーカーを使っているので pw-play を先に試す。鳴らせなくても本体の動きは止めない"""
import array
import math
import os
import shlex
import shutil
import subprocess
import tempfile
import wave

RATE = 22050
LEVELS = [("オフ", 0), ("小", 0.06), ("中", 0.2), ("大", 0.6)]
TUNES = {                                            # (高さHz, 長さms)。0 は休み
    "msg": ((880, 90), (1319, 160)),                 # 文が届いた: ピポッ
    "dead": ((440, 200), (0, 90), (330, 200), (0, 90), (262, 380)),   # 応答なし・切断: 下がる3つ
    "back": ((523, 90), (659, 90), (784, 160)),      # 戻った: 上がる3つ
    "low": ((330, 140), (0, 80), (330, 140)),        # 電池が少ない: 低い2つ
}


def samples(tune, vol):
    out = array.array("h")
    for f, ms in tune:
        n = RATE * ms // 1000
        for i in range(n):
            env = min(1.0, i / 110, (n - i) / 600)   # 出だしと終わりのプツ音を消す
            out.append(int(32000 * vol * env * math.sin(2 * math.pi * f * i / RATE)) if f else 0)
    return out


def player():
    if os.environ.get("HEXAECHO_SOUND_CMD"):
        return shlex.split(os.environ["HEXAECHO_SOUND_CMD"])
    for c in (["pw-play"], ["paplay"], ["aplay", "-q"]):
        if shutil.which(c[0]):
            return c
    return None


class Sound:
    def __init__(self, level=2, cmd=None):
        self.level = level if level in range(len(LEVELS)) else 2
        self.cmd, self.proc, self.dir, self.played = cmd or player(), None, None, []

    @property
    def word(self):
        return LEVELS[self.level][0]

    def _file(self, name):
        self.dir = self.dir or tempfile.TemporaryDirectory(prefix="hexaecho_")
        path = os.path.join(self.dir.name, f"{name}{self.level}.wav")
        if not os.path.exists(path):
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(samples(TUNES[name], LEVELS[self.level][1]).tobytes())
        return path

    def play(self, name):
        """鳴らし始めたら True。待たずに戻る"""
        if not self.level:
            return False
        self.played = (self.played + [name])[-20:]
        if not self.cmd:
            return False
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")      # ランチャーから開くと無いことがある
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(1)
            self.proc = subprocess.Popen(self.cmd + [self._file(name)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, env=env)
            return True
        except (OSError, subprocess.SubprocessError):
            return False

    def failed(self):
        """最後に鳴らした物が失敗していたか"""
        return self.proc is not None and self.proc.poll() not in (None, 0, -9)
