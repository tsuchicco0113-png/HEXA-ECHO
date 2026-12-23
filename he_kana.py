"""ローマ字 → かな。漢字変換はしない (漢字は HEXA CLIP でスマホから)"""
_BASE = """a あ i い u う e え o お ka か ki き ku く ke け ko こ sa さ si し shi し su す se せ so そ
ta た ti ち chi ち tu つ tsu つ te て to と na な ni に nu ぬ ne ね no の ha は hi ひ hu ふ fu ふ he へ ho ほ
ma ま mi み mu む me め mo も ya や yu ゆ yo よ ra ら ri り ru る re れ ro ろ wa わ wo を
ga が gi ぎ gu ぐ ge げ go ご za ざ zi じ ji じ zu ず ze ぜ zo ぞ da だ di ぢ du づ de で do ど
ba ば bi び bu ぶ be べ bo ぼ pa ぱ pi ぴ pu ぷ pe ぺ po ぽ vu ゔ
fa ふぁ fi ふぃ fe ふぇ fo ふぉ ja じゃ ju じゅ jo じょ je じぇ she しぇ che ちぇ thi てぃ dhi でぃ
sha しゃ shu しゅ sho しょ cha ちゃ chu ちゅ cho ちょ wi うぃ we うぇ
xa ぁ xi ぃ xu ぅ xe ぇ xo ぉ la ぁ li ぃ lu ぅ le ぇ lo ぉ xya ゃ xyu ゅ xyo ょ lya ゃ lyu ゅ lyo ょ xtu っ ltu っ xn ん"""
_p = _BASE.split()
TABLE = dict(zip(_p[::2], _p[1::2]))
for _c, _k in zip(["k", "s", "t", "c", "n", "h", "m", "r", "g", "z", "j", "d", "b", "p"],
                  "きしちちにひみりぎじじぢびぴ"):
    for _v, _y in (("ya", "ゃ"), ("yu", "ゅ"), ("yo", "ょ")):
        TABLE[_c + _v] = _k + _y
_PREFIX = {k[:i] for k in TABLE for i in range(1, len(k))}
SIGNS = {"-": "ー", ",": "、", ".": "。", "[": "「", "]": "」", "/": "・", "~": "〜", "?": "？", "!": "！"}


def kata(s):
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


class Input:
    MODES = ("あ", "ア", "A")

    def __init__(self, text=""):
        self.text, self.pend, self.mode = text, "", 0

    def _put(self, s):
        self.text += kata(s) if self.mode == 1 else s

    def next_mode(self):
        self.flush()
        self.mode = (self.mode + 1) % 3

    def key(self, ch):
        if self.mode == 2:
            self.text += ch
            return
        c = ch.lower()
        if not ("a" <= c <= "z" or (c == "'" and self.pend == "n")):
            self.flush()
            self._put(SIGNS.get(ch, ch))
            return
        if c == "'":
            self.pend = ""
            self._put("ん")
            return
        self.pend += c
        while self.pend:
            p = self.pend
            if p in TABLE:
                self._put(TABLE[p])
                self.pend = ""
            elif p == "nn":
                self._put("ん")
                self.pend = ""
            elif p in _PREFIX:
                return
            elif p[0] == "n" and len(p) > 1:
                self._put("ん")
                self.pend = p[1:]
            elif p[:2] == "tc" or (len(p) > 1 and p[0] == p[1] and p[0] not in "aiueon"):
                self._put("っ")
                self.pend = p[1:]
            else:                                    # かなにならない綴りは英字のまま出す
                self.text += p[0]
                self.pend = p[1:]

    def flush(self):
        if self.pend == "n":
            self._put("ん")
        else:
            self.text += self.pend
        self.pend = ""

    def back(self):
        if self.pend:
            self.pend = self.pend[:-1]
        else:
            self.text = self.text[:-1]

    def set(self, text):
        self.text, self.pend = text, ""

    def value(self):
        self.flush()
        return self.text.strip()
