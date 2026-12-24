#!/usr/bin/env python3
"""HEXA ECHO — LILYGO T-Echo を CardputerZero から見張り、読み書きする
電子ペーパーは絵が止まるので、T-Echo が動いているかどうかが見た目で分からない。
10秒ごとに声をかけて返事を確かめ、生きている・電池・受信・送信をこちらの画面に出す。"""
import argparse
import json
import math
import os
import signal
import statistics
import sys
import threading
import time
import traceback
import urllib.request

from PIL import Image, ImageDraw

import he_gps as G
import he_kana
import he_sound
import he_link as L
import he_radar as RD
from cpzui import (BG, FG, LCD_H, LCD_W, SUB, FrameBuffer, Keys, find_font, find_keyboard, glow_hex, hexpts,
                   honeycomb_bg, nav, signal_launcher)

VERSION = "0.10.0"
TOP_H, BOT_H = 18, 16
Y0, Y1 = TOP_H + 2, LCD_H - BOT_H - 2
ACC = (206, 240, 70)                 # HEXA ECHO の強調色 (CLIP=緑 POWER=青 MATRIX=琥珀 MIDI=ピンク PROBE=紫)
ACC_DIM = (46, 56, 18)
ACC_BG = (30, 36, 16)
WARN, BAD, OK = (255, 150, 60), (255, 70, 90), (90, 220, 130)
CYAN, YEL, NA, FAINT = (90, 220, 240), (255, 214, 90), (70, 76, 90), (90, 98, 115)
NOISE = (190, 130, 255)
STATE_COL = {"ok": ACC, "wait": YEL, "dead": BAD, "off": NA, "load": CYAN}
DATA = os.path.expanduser("~/.local/share/hexaecho")
CFG = os.path.expanduser("~/.config/hexaecho")
CLIP_URL = "http://127.0.0.1:8080/api/latest"
SWEEP_MOVE, SWEEP_SEC, SWEEP_MAX, SWEEP_FIX = 20, 60, 60, 5      # 自動: 動く距離 m、最短の間隔、回数の上限、比較の回数
GONE_SEC = 20                        # 切断がこれだけ続いたら音で知らせる
TEST_N, TEST_GAP = 3, 20             # テスト送信: 何通を何秒おきに
PHRASES = ["ただいま", "もうすぐ帰るね", "ごはんだよ", "おやすみ", "テストです", "了解"]

MODS = [("status", "STATUS", "稼働状態をくわしく"), ("inbox", "INBOX", "届いた文を読む"), ("send", "SEND", "文を打って送る"),
        ("nodes", "NODES", "聞こえた相手の一覧"), ("check", "CHECK", "送信の条件と設定"), ("link", "LINK", "つなぐ機器をえらぶ"),
        ("gps", "GPS", "測位・距離・記録")]


def ago(sec):
    if sec is None:
        return "—"
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec}秒前"
    if sec < 3600:
        return f"{sec // 60}分前"
    return f"{sec // 3600}時間前" if sec < 86400 else f"{sec // 86400}日前"


def span(sec):
    if sec is None:
        return "—"
    m = int(sec) // 60
    if m < 60:
        return f"{m}分"
    return f"{m // 60}時間{m % 60}分" if m < 1440 else f"{m // 1440}日{m // 60 % 24}時間"


def when(t):
    lt = time.localtime(t)
    same = time.strftime("%Y%m%d", lt) == time.strftime("%Y%m%d")
    return time.strftime("%H:%M" if same else "%m/%d", lt)


def load_json(path, default):
    try:
        v = json.load(open(path, encoding="utf-8"))
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


def save_json(path, v):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(v, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def clip_latest():
    with urllib.request.urlopen(CLIP_URL, timeout=2) as r:
        return " ".join(r.read(4096).decode("utf-8", "replace").split())


# ================================================================ 画面 (ホーム以外)
def snr_color(dev, snr):
    """受信の限界までの余裕で色を決める"""
    left = dev.snr_left(snr)
    return NA if left is None else BAD if left < 3 else YEL if left < 8 else ACC


class View:
    typing = False
    help = "ESC:戻る"

    def __init__(self, app):
        self.app, self.dev, self.mgr = app, app.dev, app.mgr

    def leave(self):
        pass

    def status(self):
        return ""

    def key(self, kind, val):
        return "back" if val == "ESC" else None

    def draw(self, img, d):
        pass


class StatusView(View):
    help = "O:送信 T:テスト B:電池 N:電波 P:電源 R:読直し ENT:大"

    def status(self):
        if self.app.test:
            return f"テスト{self.app.test['tag']} {self.app.test['n']}/{TEST_N}"
        return self.dev.link_name or self.dev.link_msg

    def key(self, kind, val):
        if val in ("o", "O"):
            self.app.toggle_tx()
        elif val in ("r", "R"):
            self.mgr.kick.set()
            self.app.say("つなぎ直して読み直します")
        elif val in ("t", "T"):
            self.app.toggle_test()
        elif val in ("p", "P"):
            self.app.power_off()
        elif val in ("b", "B"):
            self.app.view = BattView(self.app)
        elif val in ("n", "N"):
            self.app.view = NoiseView(self.app)
        elif val == "ENTER":
            self.app.toggle_big()
        return super().key(kind, val)

    def draw(self, img, d):
        a, v = self.app, self.dev
        st, word, age = v.state()
        col = STATE_COL[st]
        if a.big:
            return self.draw_big(d, st, word, age)
        d.rounded_rectangle((4, Y0, 156, Y0 + 40), 6, fill=(16, 19, 27), outline=col)
        a.pulse(d, 20, Y0 + 20, st)
        d.text((36, Y0 + 3), word, fill=col, font=a.f16b)
        d.text((36, Y0 + 23), "設定を読んでいます" if st == "load" and v.link == "接続" else f"応答 {ago(age)}" if age is not None else v.link_msg[:12], fill=SUB, font=a.f10)
        d.rounded_rectangle((162, Y0, LCD_W - 5, Y0 + 40), 6, fill=(16, 19, 27), outline=(34, 40, 52))
        a.battery(d, 170, Y0 + 5, wide=True)
        lo, s, nz = v.lora, v.stats, v.noise()
        pct = (lambda x: "—" if x is None else f"{x:.1f}%")
        rows = [("稼働", span(v.uptime) + (f" 再起動{v.reboots}" if v.reboots else "")), ("版", v.fw or "—"),
                ("送信", "—" if not lo else ("オン" if lo.tx_enabled else "オフ")),
                ("電波受信", ago(time.time() - v.last_rf) if v.last_rf else "まだ"),
                ("雑音", f"{nz[0]}dBm {nz[2]}" if nz else "—"), ("ch/送信", f"{pct(v.ch_util)} / {pct(v.air_util)}"),
                ("受信数", f"{s['rx']} 不良{s['bad']}" if s else "—"), ("送信数", str(s["tx"]) if s else "—")]
        for i, (k, t) in enumerate(rows):
            x, y = 6 + (i % 2) * 158, Y0 + 44 + (i // 2) * 13
            d.text((x, y), k, fill=FAINT, font=a.f10)
            c = WARN if k == "送信" and v.leaking() else {"ok": OK, "warn": WARN, "bad": BAD}[nz[1]] if k == "雑音" and nz and st in ("ok", "wait") else FG if st in ("ok", "wait") else SUB
            a.fit(d, (x + 52, y), t, 102, a.f10, c)
        y = Y0 + 98
        d.line((4, y, LCD_W - 5, y), fill=(34, 40, 52))
        cols = {"ok": OK, "warn": WARN, "bad": BAD, "rx": CYAN}
        for i, (t, kind, txt) in enumerate(list(v.events)[-2:][::-1]):
            d.text((6, y + 2 + i * 13), time.strftime("%H:%M:%S", time.localtime(t)), fill=FAINT, font=a.f10)
            a.fit(d, (58, y + 2 + i * 13), txt, LCD_W - 64, a.f10, cols.get(kind, SUB))


    def draw_big(self, d, st, word, age):
        """歩きながら・明るい屋外用。大事な数字だけ"""
        a, v, live = self.app, self.dev, st in ("ok", "wait")
        a.pulse(d, 16, Y0 + 24, st)
        d.text((32, Y0 - 4), word, fill=STATE_COL[st], font=a.f38b)
        lv, est = v.level, v.charge_est()
        t = "—" if not lv else f"{lv}%" if lv <= 100 else "給電" if est is None else f"約{est}%"
        f = a.f38b if a.f38b.getlength(t) < 118 else a.f26b
        d.text((LCD_W - 6 - f.getlength(t), Y0 - 4 if f is a.f38b else Y0 + 5), t, font=f,
               fill=NA if not live or not lv else CYAN if lv > 100 else BAD if lv <= 20 else WARN if lv <= 35 else FG)
        d.line((4, Y0 + 47, LCD_W - 5, Y0 + 47), fill=(34, 40, 52))
        nz = v.noise()
        cells = [("雑音", f"{nz[0]}" if nz else "—", {"ok": OK, "warn": WARN, "bad": BAD}[nz[1]] if nz else NA),
                 ("最後の受信", ago(time.time() - v.last_rf) if v.last_rf else "まだ", CYAN if v.last_rf else NA),
                 ("送信", "—" if not v.lora else "オン" if v.lora.tx_enabled else "オフ", NA if not v.lora else WARN if v.leaking() else ACC if v.lora.tx_enabled else SUB),
                 ("未読", str(v.unread), ACC if v.unread else SUB)]
        for i, (k, t, c) in enumerate(cells):
            x, y = 8 + (i % 2) * 156, Y0 + 51 + (i // 2) * 41
            d.text((x, y + 9), k, fill=SUB, font=a.f10)
            a.fit(d, (x + 26 if len(k) == 2 else x + 54, y), t, 122 if len(k) == 2 else 96, a.f26b, c if live else NA)


class NoiseView(View):
    title = "電波"
    help = "TAB:雑音/混み具合  ←→:表示の長さ  ESC:戻る"
    SPANS = (0.5, 1, 3, 12, 24)

    def __init__(self, app):
        super().__init__(app)
        self.i, self.busy = 1, False

    def status(self):
        return self.dev.who

    def key(self, kind, val):
        if val in ("LEFT", "RIGHT"):
            self.i = max(0, min(len(self.SPANS) - 1, self.i + (1 if val == "RIGHT" else -1)))
        elif val == "TAB":
            self.busy = not self.busy
        elif val == "ESC":
            self.app.view = StatusView(self.app)
        return None

    def draw_busy(self, d):
        """チャンネルの混み具合 (直近1分に電波があった割合) と、自分が1時間に出した割合"""
        a, v, now = self.app, self.dev, time.time()
        sec = self.SPANS[self.i] * 3600
        pts = [p for p in v.utils if now - p[0] < sec]
        cu, au = v.ch_util, v.air_util
        c = NA if cu is None else BAD if cu >= 40 else YEL if cu >= 25 else ACC
        d.text((8, Y0 - 3), "—" if cu is None else f"{cu:.1f}%", fill=c, font=a.f22b)
        d.text((96, Y0 - 1), "空いています" if c is ACC else "" if cu is None else "混んでいます" if c is YEL else "かなり混んでいます", fill=c, font=a.f10)
        d.text((96, Y0 + 12), "" if au is None else f"自分の送信 {au:.2f}% (目安 {L.HOUR_SEC / 36:.0f}%)", fill=CYAN, font=a.f10)
        if pts:
            t = f"最大 {max(p[1] for p in pts):.0f}%"
            d.text((LCD_W - 8 - a.f10.getlength(t), Y0 - 1), t, fill=SUB, font=a.f10)
        x0, x1, y0, y1 = 36, LCD_W - 8, Y0 + 30, Y1 - 15
        hi = next(h for h in (30, 50, 100) if h == 100 or h > max((p[1] for p in pts), default=0))
        fx = (lambda t: x1 - (now - t) / sec * (x1 - x0))
        fy = (lambda q: y1 - min(q, hi) / hi * (y1 - y0))
        d.rectangle((x0, y0, x1, y1), fill=(12, 14, 20), outline=(34, 40, 52))
        for q in (0, 25, 50, 100):
            if q <= hi:
                d.line((x0, fy(q), x1, fy(q)), fill=(96, 84, 30) if q == 25 else (34, 40, 52))
                t = f"{q}%"
                d.text((x0 - 4 - a.f10.getlength(t), min(fy(q) - 7, y1 - 11)), t, fill=YEL if q == 25 else FAINT, font=a.f10)
        self.hours(d, x0, x1, y0, y1, sec)
        for p, q in zip(pts, pts[1:]):
            if q[0] - p[0] < 300:
                d.line((fx(p[0]), fy(p[2]), fx(q[0]), fy(q[2])), fill=CYAN)
                m = max(p[1], q[1])
                d.line((fx(p[0]), fy(p[1]), fx(q[0]), fy(q[1])), fill=BAD if m >= 40 else YEL if m >= 25 else ACC, width=2)
        if len(pts) < 2:
            d.text((x0 + 60, (y0 + y1) / 2 - 8), "開いている間、1分ごとに記録", fill=SUB, font=a.f10)

    def hours(self, d, x0, x1, y0, y1, sec):
        """下の時刻の目盛り"""
        a = self.app
        for k in range(4):
            h = sec * (3 - k) / 3
            x, t = x0 + (x1 - x0) * k / 3, "いま" if k == 3 else f"{h / 60:.0f}分前" if h < 7200 else f"{h / 3600:.0f}時間前"
            w = a.f10.getlength(t)
            d.text((min(max(x - w / 2, x0), LCD_W - 4 - w), y1 + 1), t, fill=FAINT, font=a.f10)

    def draw(self, img, d):
        if self.busy:
            return self.draw_busy(d)
        a, v, now = self.app, self.dev, time.time()
        sec = self.SPANS[self.i] * 3600
        pts = [p for p in v.noises if now - p[0] < sec]
        nz = v.noise()
        col = (lambda q: BAD if q >= L.LBT_DBM else WARN if q >= L.LBT_DBM - 10 else OK)
        d.text((8, Y0 - 3), f"{nz[0]}dBm" if nz else "—", fill=col(nz[0]) if nz else NA, font=a.f22b)
        if pts:
            busy = sum(q >= L.LBT_DBM for _, q in pts) / len(pts) * 100
            hi = max(pts, key=lambda p: p[1])
            d.text((120, Y0 - 1), f"いちばん強い時 {hi[1]}dBm  {time.strftime('%H:%M', time.localtime(hi[0]))}", fill=SUB, font=a.f10)
            d.text((120, Y0 + 12), f"送信待ちになる強さ: {busy:.0f}% の時間", fill=BAD if busy >= 10 else SUB, font=a.f10)
        x0, x1, y0, y1 = 36, LCD_W - 8, Y0 + 30, Y1 - 15
        lo, hi = -120, max(-70, max((q for _, q in pts), default=-120) + 5)
        fx = (lambda t: x1 - (now - t) / sec * (x1 - x0))
        fy = (lambda q: y1 - (max(lo, q) - lo) / (hi - lo) * (y1 - y0))
        d.rectangle((x0, y0, x1, y1), fill=(12, 14, 20), outline=(34, 40, 52))
        for q in range(-120, int(hi) + 1, 20):
            c = (110, 40, 52) if q == L.LBT_DBM else (34, 40, 52)
            d.line((x0, fy(q), x1, fy(q)), fill=c)
            t = str(q)
            d.text((x0 - 4 - a.f10.getlength(t), min(fy(q) - 7, y1 - 11)), t, fill=BAD if q == L.LBT_DBM else FAINT, font=a.f10)
        self.hours(d, x0, x1, y0, y1, sec)
        for p, q in zip(pts, pts[1:]):
            if q[0] - p[0] < 180:
                d.line((fx(p[0]), fy(p[1]), fx(q[0]), fy(q[1])), fill=col(max(p[1], q[1])), width=2)
        if len(pts) < 2:
            d.text((x0 + 60, (y0 + y1) / 2 - 8), "開いている間、30秒ごとに記録", fill=SUB, font=a.f10)


class BattView(View):
    title = "電池"
    help = "←→:表示の長さ  ESC:戻る"
    SPANS = (3, 6, 12, 24, 48)

    def __init__(self, app):
        super().__init__(app)
        self.i = 1

    def status(self):
        return self.dev.who

    def key(self, kind, val):
        if val in ("LEFT", "RIGHT"):
            self.i = max(0, min(len(self.SPANS) - 1, self.i + (1 if val == "RIGHT" else -1)))
        elif val == "ESC":
            self.app.view = StatusView(self.app)
        return None

    def draw(self, img, d):
        a, v, now = self.app, self.dev, time.time()
        hrs = self.SPANS[self.i]
        # 給電中の点は電圧からの見積もりで描く
        pts = [(t, L.volt_pct(vv, v.hw) if lv > 100 else lv, lv > 100) for t, lv, vv in v.batt.pts if now - t < hrs * 3600]
        pts = [p for p in pts if p[1] is not None]
        a.battery(d, 6, Y0 - 1, wide=True, trend=False)
        left, rate = v.batt.left(now), v.batt.rate(now)
        big, sub = "計測中", "30分ほどで減り方が分かります"
        if v.state()[0] not in ("ok", "wait"):
            big, sub = "—", "つながっていません"
        elif v.level is not None and v.level > 100:
            big, sub = "給電中", "抜くと残り時間を見積もります"
        elif left is not None:
            big, sub = f"あと約{left:.0f}時間" if left < 48 else f"あと約{left / 24:.0f}日", f"1時間に {-rate[0]:.1f}% 減 (直近{span(rate[1])})"
        elif rate and rate[0] * rate[1] / 3600 >= 2:
            big, sub = "増えています", f"1時間に {rate[0]:.1f}% 増"
        elif rate:
            big, sub = "ほぼ横ばい", f"直近{span(rate[1])}で 2% 未満の変化"
        d.text((150, Y0 - 1), big, fill=ACC, font=a.f16b)
        a.fit(d, (150, Y0 + 20), sub, LCD_W - 156, a.f10, SUB)
        x0, x1, y0, y1 = 30, LCD_W - 8, Y0 + 40, Y1 - 15
        lo, hi = (min(p[1] for p in pts), max(p[1] for p in pts)) if pts else (0, 100)
        lo, hi = max(0, lo // 10 * 10), min(100, -(-hi // 10) * 10)
        while hi - lo < 20:                                    # 1% の揺れを大きく見せない
            lo, hi = (lo - 10, hi) if lo >= 10 else (lo, hi + 10)
        fx = (lambda t: x1 - (now - t) / (hrs * 3600) * (x1 - x0))
        fy = (lambda q: y1 - (q - lo) / (hi - lo) * (y1 - y0))
        d.rectangle((x0, y0, x1, y1), fill=(12, 14, 20), outline=(34, 40, 52))
        for q in (lo, (lo + hi) // 2, hi):
            d.line((x0, fy(q), x1, fy(q)), fill=(34, 40, 52))
            t = f"{q}%"
            d.text((x0 - 4 - a.f10.getlength(t), min(fy(q) - 7, y1 - 11)), t, fill=FAINT, font=a.f10)
        for k in range(4):
            h = hrs * (3 - k) / 3
            x, t = x0 + (x1 - x0) * k / 3, "いま" if k == 3 else f"{h:.0f}時間前"
            d.line((x, y0, x, y1), fill=(34, 40, 52))
            w = a.f10.getlength(t)
            d.text((min(max(x - w / 2, x0), LCD_W - 4 - w), y1 + 1), t, fill=FAINT, font=a.f10)
        for p, q in zip(pts, pts[1:]):
            if q[0] - p[0] < 600:                              # アプリを閉じていた間は線を引かない
                d.line((fx(p[0]), fy(p[1]), fx(q[0]), fy(q[1])), fill=CYAN if q[2] else ACC, width=2)
        for p in pts[-1:]:
            d.ellipse((fx(p[0]) - 2, fy(p[1]) - 2, fx(p[0]) + 2, fy(p[1]) + 2), fill=FG)
        if len(pts) < 2:
            d.text((x0 + 60, (y0 + y1) / 2 - 8), "開いている間、1分ごとに記録", fill=SUB, font=a.f10)
        elif any(p[2] for p in pts):
            d.text((x0 + 4, y0 + 1), "水色: 給電中 (目安)", fill=CYAN, font=a.f10)


class InboxView(View):
    help = "↑↓:選ぶ  ENTER:全文/返す  TAB:相手ごと  ESC:戻る"

    def __init__(self, app):
        super().__init__(app)
        self.sel, self.full, self.scroll = 0, False, 0
        self.people, self.who, self.at = False, None, None       # 相手の一覧を出すか / しぼり込んだ相手 / 選んでいる文
        self.fresh = []                                          # 前に開いた後に届いた文
        self.take_unread()

    def take_unread(self):
        got = [m for m in self.dev.messages if m["dir"] == "in"]
        self.fresh += got[len(got) - self.dev.unread:] if self.dev.unread else []
        self.dev.unread = 0

    def is_new(self, m):
        return any(m is x for x in self.fresh)

    def items(self):
        ms = list(self.dev.messages)[::-1]
        if self.who is None:
            return ms
        chans = {m["ch"] for m in ms if m["dir"] == "in" and m.get("from") == self.who and not m.get("dm")}
        # 自分の文は全員あてなので、その相手と同じチャンネルの物を並べる
        return [m for m in ms if (m.get("from") == self.who if m["dir"] == "in" else m["ch"] in chans)]

    def groups(self):
        """[(相手, 名前, 最後の文, 件数, 新しい件数)] 新しい順"""
        g = {}
        for m in self.dev.messages:
            if m["dir"] == "in":
                g.setdefault(m.get("from"), []).append(m)
        return sorted(((k, x[-1]["name"], x[-1], len(x), sum(map(self.is_new, x))) for k, x in g.items()), key=lambda x: -x[2]["t"])

    def status(self):
        if self.people:
            return f"{len(self.groups())}人"
        return f"{len(self.items())}件" + ("" if self.who is None else " " + self.dev.name(self.who)[:10])

    def key(self, kind, val):
        if val == "TAB" and not self.full:
            self.people, self.who, self.sel, self.at = not self.people, None, 0, None
            return None
        if self.people:
            g = self.groups()
            if val in ("UP", "DOWN") and g:
                self.sel = max(0, min(len(g) - 1, self.sel + (1 if val == "DOWN" else -1)))
            elif val == "ENTER" and g:
                self.who, self.people, self.sel, self.at = g[min(self.sel, len(g) - 1)][0], False, 0, None
            return super().key(kind, val)
        if val == "ESC" and self.who is not None and not self.full:
            self.people, self.who, self.sel, self.at = True, None, 0, None
            return None
        it = self.items()
        self.follow(it)
        if self.full:
            if val == "ESC":
                self.full = False
            elif val == "ENTER":
                self.app.open("send", ch=it[self.sel]["ch"])
            elif val in ("UP", "DOWN"):
                self.scroll = max(0, self.scroll + (1 if val == "DOWN" else -1))
            return None
        if val in ("UP", "DOWN") and it:
            self.sel = max(0, min(len(it) - 1, self.sel + (1 if val == "DOWN" else -1)))
        elif val == "ENTER" and it:
            self.full, self.scroll = True, 0
        self.at = it[self.sel] if it and (self.sel or self.full) else None
        return super().key(kind, val)

    def follow(self, it):
        """新しい文が届いても、選んでいた文がずれないように"""
        if self.at is not None:
            self.sel = next((i for i, m in enumerate(it) if m is self.at), self.sel)
        self.sel = max(0, min(self.sel, len(it) - 1))

    def draw_people(self, d):
        a, g = self.app, self.groups()
        if not g:
            d.text((14, Y0 + 40), "まだ何も届いていません", fill=SUB, font=a.f12)
        self.sel = max(0, min(self.sel, len(g) - 1))
        top = max(0, min(self.sel - 2, len(g) - 4))
        for i, (_, name, m, n, new) in enumerate(g[top:top + 4]):
            y = Y0 + i * 32
            if top + i == self.sel:
                d.rectangle((2, y, LCD_W - 3, y + 30), fill=ACC_DIM)
            if new:
                d.rectangle((2, y, 4, y + 30), fill=ACC)
            a.fit(d, (10, y), name, 170, a.f12, ACC if new else CYAN)
            t = when(m["t"])
            d.text((LCD_W - 8 - a.f10.getlength(t), y + 2), t, fill=FAINT, font=a.f10)
            t = f"新着{new}" if new else f"{n}件"
            d.text((LCD_W - 50 - a.f10.getlength(t), y + 2), t, fill=ACC if new else SUB, font=a.f10b if new else a.f10)
            a.fit(d, (10, y + 15), m["text"], LCD_W - 20, a.f10, FG if new else SUB)

    MARK = {"sending": ("…", YEL), "queued": ("送信", FG), "relayed": ("中継済", OK), "alone": ("中継なし", WARN), "ng": ("失敗", BAD)}

    def draw(self, img, d):
        a, v = self.app, self.dev
        self.take_unread()
        if self.people:
            return self.draw_people(d)
        it = self.items()
        self.follow(it)
        if not it:
            d.text((14, Y0 + 40), "まだ何も届いていません", fill=SUB, font=a.f12)
            return
        self.sel = min(self.sel, len(it) - 1)
        if self.full:
            m = it[self.sel]
            head = (m["name"] if m["dir"] == "in" else "自分") + ("  DM" if m.get("dm") else f"  {v.channel_name(m['ch'])}")
            a.fit(d, (6, Y0), head, 220, a.f12, CYAN if m["dir"] == "in" else ACC)
            d.text((LCD_W - 66, Y0 + 1), time.strftime("%m/%d %H:%M", time.localtime(m["t"])), fill=SUB, font=a.f10)
            if m["dir"] == "in":
                sub = "  ".join(x for x in (f"{m['rssi']}dBm" if m.get("rssi") else "", f"SNR{m['snr']:.1f}" if m.get("snr") is not None
                                            else "", "" if m.get("hops") is None else ("直接" if m["hops"] == 0 else f"{m['hops']}回中継")) if x)
            else:
                sub = self.MARK[m["state"]][0] + (f"  {m['why']}" if m["why"] else "")
            d.text((6, Y0 + 16), sub, fill=SUB, font=a.f10)
            lines = a.wrap(m["text"], a.f14, LCD_W - 16)
            self.scroll = min(self.scroll, max(0, len(lines) - 5))
            for i, ln in enumerate(lines[self.scroll:self.scroll + 5]):
                d.text((8, Y0 + 32 + i * 19), ln, fill=FG, font=a.f14)
            return
        top = max(0, min(self.sel - 3, len(it) - 8))
        for i, m in enumerate(it[top:top + 8]):
            y = Y0 + i * 16
            if top + i == self.sel:
                d.rectangle((2, y, LCD_W - 3, y + 15), fill=ACC_DIM)
            new = self.is_new(m)
            if new:
                d.rectangle((2, y, 4, y + 15), fill=ACC)
            d.text((6, y + 1), when(m["t"]), fill=ACC if new else FAINT, font=a.f10)
            mine = m["dir"] == "out"
            a.fit(d, (40, y + 1), "自分" if mine else m["name"], 62, a.f10, ACC if mine else CYAN)
            right = LCD_W - 6
            if mine:
                t, c = self.MARK[m["state"]]
                right -= a.f10.getlength(t)
                d.text((right, y + 1), t, fill=c, font=a.f10)
            a.fit(d, (106, y + 1), m["text"], right - 112, a.f10b if new else a.f10, FG)


class SendView(View):
    typing = True
    help = "ENTER:送る TAB:あアA ↑↓:定型/CLIP ←→:宛先 ESC:戻る"

    def __init__(self, app, ch=None):
        super().__init__(app)
        self.inp = app.draft
        chans = self.dev.active_channels()
        want = app.last_ch if ch is None else ch
        self.ch = want if want in chans else chans[0]
        self.pick = -1
        self.confirm = False

    def status(self):
        return "確認" if self.confirm else "入力 " + self.inp.MODES[self.inp.mode]

    def phrases(self):
        return ["CLIP"] + self.app.phrases

    def key(self, kind, val):
        a = self.app
        if self.confirm:
            self.confirm = False
            if val == "ENTER":
                why = self.mgr.send_text(self.inp.value(), self.ch)
                if why:
                    a.say(why, 4)
                else:
                    a.last_ch = self.ch
                    self.inp.set("")
                    a.say(f"{self.dev.who} に渡しました" + ("  1時間の目安を超えています" if self.dev.over() else ""))
                    a.open("inbox")
            return None
        if kind == "CHAR":
            self.inp.key(val)
            self.pick = -1
        elif val == "BS":
            self.inp.back()
        elif val == "TAB":
            self.inp.next_mode()
        elif val in ("LEFT", "RIGHT"):
            c = self.dev.active_channels()
            i = c.index(self.ch) if self.ch in c else 0
            self.ch = c[(i + (1 if val == "RIGHT" else -1)) % len(c)]
        elif val in ("UP", "DOWN"):
            p = self.phrases()
            if self.pick < 0 and self.inp.value():
                a.say("先に文を消してください (書きかけを守るため)")
                return None
            self.pick = (self.pick + (1 if val == "DOWN" else -1)) % len(p) if self.pick >= 0 else (0 if val == "DOWN" else len(p) - 1)
            if self.pick == 0:
                try:
                    self.inp.set(a.clip())
                    a.say("HEXA CLIP の最新を入れました")
                except (OSError, ValueError):
                    self.inp.set("")
                    a.say("HEXA CLIP につながりません")
            else:
                self.inp.set(p[self.pick])
        elif val == "ENTER":
            if not self.inp.value():
                a.say("文章が空です")
            else:
                why = self.dev.tx_block()
                n = len(self.inp.text.encode())
                if why:
                    a.say(why, 4)
                elif n > L.MAX_TEXT:
                    a.say(f"長すぎます ({n}/{L.MAX_TEXT}バイト)")
                else:
                    self.confirm = True
        elif val == "ESC":
            self.inp.flush()
            return "back"
        return None

    def draw(self, img, d):
        a, v = self.app, self.dev
        n = len((self.inp.text + self.inp.pend).encode())
        d.text((6, Y0), "宛先", fill=FAINT, font=a.f10)
        nm = v.channel_name(self.ch)
        a.fit(d, (42, Y0 - 1), nm, 108, a.f12, ACC)
        x, y = 48 + min(108, a.f12.getlength(nm)), Y0 + 7
        d.polygon((37, y - 4, 37, y + 4, 32, y), fill=ACC)
        d.polygon((x, y - 4, x, y + 4, x + 5, y), fill=ACC)
        ms = v.airtime(n)
        over = n > L.MAX_TEXT
        t = f"{n}/{L.MAX_TEXT}B" + (f"  約{ms / 1000:.1f}秒" if ms else "")
        slow = ms / 1000 > L.SHORT_SEC
        d.text((LCD_W - 6 - a.f10.getlength(t), Y0), t, fill=BAD if over else YEL if slow else SUB, font=a.f10)
        top = v.airtime(L.MAX_TEXT)
        if top:                                                # 送信時間のものさし。右端 = 200バイトの時、縦線 = 0.4秒
            x0, x1, y = 5, LCD_W - 6, Y0 + 15
            mark = x0 + (x1 - x0) * min(1, L.SHORT_SEC * 1000 / top)
            end = x0 + (x1 - x0) * min(1, ms / top)
            d.rectangle((x0, y, x1, y + 2), fill=(34, 40, 52))
            d.rectangle((x0, y, min(end, mark), y + 2), fill=ACC)
            if end > mark:
                d.rectangle((mark, y, end, y + 2), fill=BAD if over else YEL)
            d.rectangle((mark, y - 2, mark + 1, y + 4), fill=FG)
        box = (4, Y0 + 20, LCD_W - 5, Y0 + 98)
        d.rounded_rectangle(box, 6, fill=(16, 19, 27), outline=ACC if self.confirm else (50, 58, 74))
        done = len(self.inp.text)
        lines = a.wrap(self.inp.text + self.inp.pend, a.f14, LCD_W - 26) or [""]
        shown = lines[-4:]
        for i, ln in enumerate(shown):
            d.text((11, box[1] + 2 + i * 19), ln, fill=FG, font=a.f14)
        x = 11 + a.f14.getlength(shown[-1])
        y = box[1] + 2 + (len(shown) - 1) * 19
        if self.inp.pend and shown[-1].endswith(self.inp.pend):
            d.line((x - a.f14.getlength(self.inp.pend), y + 18, x, y + 18), fill=ACC)
        if not self.confirm and int(time.time() * 2) % 2:
            d.line((x + 1, y + 2, x + 1, y + 17), fill=ACC)
        if not done and not self.inp.pend:
            d.text((18, box[1] + 3), "ローマ字で入力  漢字は ↓ で HEXA CLIP から", fill=NA, font=a.f10)
        d.rectangle((0, Y0 + 100, LCD_W, Y0 + 116), fill=(12, 14, 20))
        why = v.tx_block()
        if self.confirm:
            d.text((8, Y0 + 100), "電波を出します。ENTER:送る  他のキー:やめる", fill=ACC, font=a.f12)
        elif why:
            a.fit(d, (8, Y0 + 101), "送れません  " + why, LCD_W - 16, a.f10, WARN)
        elif v.over(ms):
            a.fit(d, (8, Y0 + 101), f"1時間の目安 {L.HOUR_SEC}秒を超えます。急ぎでなければ後で", LCD_W - 16, a.f10, WARN)
        elif (v.noise() or (0, "ok"))[1] == "bad":
            a.fit(d, (8, Y0 + 101), f"雑音 {v.noise()[0]}dBm。空くまで待たされるかもしれません", LCD_W - 16, a.f10, WARN)
        else:
            d.text((8, Y0 + 101), "送信できます  条件OK" + (f"   ({L.SHORT_SEC}秒の目安を超えます)" if slow else ""), fill=YEL if slow else OK, font=a.f10)


class NodesView(View):
    help = "↑↓:選ぶ ENTER:経路を調べる S:並び替え ESC:戻る"
    SORTS = ("新しい順", "強い順", "近い順")

    def __init__(self, app):
        super().__init__(app)
        self.pick = None                                         # 選んでいる相手。並びが変わってもずれないように番号で持つ

    def index(self, it):
        return next((i for i, x in enumerate(it) if x[0] == self.pick), 0)

    def far(self, num):
        """相手までの距離 (m)。どちらかの場所が分からなければ None"""
        v, sp = self.dev, self.dev.spot(num)
        return G.distance(v.gps["pos"], sp[0]) if v.gps and sp else None

    @staticmethod
    def rssi(n):
        """直接聞こえた時の強さ。中継ぶんは中継した機器の強さなので使わない"""
        return n.get("rssi") if n.get("hops") in (0, None) else None

    def items(self):
        v, mode = self.dev, self.app.sort
        it = sorted(((k, n) for k, n in v.nodes.items() if k != v.my), key=lambda x: -(x[1].get("heard") or 0))
        if mode == 1:
            it.sort(key=lambda x: -(self.rssi(x[1]) or -999))
        elif mode == 2:
            it.sort(key=lambda x: (lambda m: 1e12 if m is None else m)(self.far(x[0])))
        return it

    def status(self):
        return f"{len(self.items())}台 {self.SORTS[self.app.sort]}"

    def key(self, kind, val):
        it = self.items()
        if val in ("UP", "DOWN") and it:
            self.pick = it[max(0, min(len(it) - 1, self.index(it) + (1 if val == "DOWN" else -1)))][0]
        elif val == "ENTER" and it:
            self.pick = it[self.index(it)][0]
            self.app.view = TraceView(self.app, self.pick, self)
        elif val in ("s", "S"):
            self.app.sort, self.pick = (self.app.sort + 1) % 3, None
        return super().key(kind, val)

    def draw(self, img, d):
        a, v = self.app, self.dev
        it = self.items()
        if not it:
            d.text((14, Y0 + 40), "まだ誰も聞こえていません", fill=SUB, font=a.f12)
        now = time.time()
        cur = self.index(it)
        top = max(0, min(cur - 5, len(it) - 8))
        for i, (num, n) in enumerate(it[top:top + 8]):
            y = Y0 + i * 16
            if top + i == cur:
                d.rectangle((2, y, LCD_W - 3, y + 15), fill=ACC_DIM)
            h = n.get("heard") or 0
            fresh = h and now - h < 7200
            d.ellipse((6, y + 5, 11, y + 10), fill=ACC if h and now - h < 900 else YEL if fresh else NA)
            a.fit(d, (17, y + 1), v.name(num), 110, a.f10, FG if fresh else SUB)
            d.text((132, y + 1), ago(now - h) if h else "—", fill=SUB, font=a.f10)
            hp = n.get("hops")
            d.text((186, y + 1), "" if hp is None else ("直接" if hp == 0 else f"中継{hp}"), fill=CYAN if hp == 0 else SUB, font=a.f10)
            m = self.far(num)
            if a.sort == 2:
                t, c = (G.meters(m), ACC) if m is not None else ("場所不明", NA)
            elif self.rssi(n):
                t, c = f"{n['rssi']}dBm", ACC if n["rssi"] > -100 else YEL
            else:
                t, c = (f"SNR{n['snr']:.0f}", SUB) if n.get("snr") is not None else ("", SUB)
            d.text((222, y + 1), t, fill=c if fresh or a.sort == 2 else SUB, font=a.f10)
            lv = n.get("level")
            if lv:
                t = "給電" if lv > 100 else f"{lv}%"
                d.text((LCD_W - 8 - a.f10.getlength(t), y + 1), t, fill=WARN if lv <= 20 else SUB, font=a.f10)


class TraceView(View):
    """相手まで電波がどう通ったか。行きと帰りの SNR を並べる"""
    title = "経路"
    help = "ENTER:調べる A:歩いて自動 C:アンテナ比較 ↑↓:前 ESC:戻る"

    def __init__(self, app, num, back):
        super().__init__(app)
        self.num, self.back, self.sel, self.agreed = num, back, 0, False

    def items(self):
        return [t for t in self.dev.traces if t["to"] == self.num][::-1]

    def status(self):
        if self.app.sweep:
            return self.app.sweep_word()
        ok = [t for t in self.items() if t["state"] != "wait"]
        return f"成功 {sum(t['state'] == 'ok' for t in ok)}/{len(ok)}" if ok else ""

    def key(self, kind, val):
        a, it = self.app, self.items()
        if val == "ESC":
            a.view = self.back
        elif val in ("UP", "DOWN") and it:
            self.sel = max(0, min(len(it) - 1, self.sel + (1 if val == "DOWN" else -1)))
        elif val in ("a", "A"):
            a.toggle_sweep(self.num)
        elif val in ("c", "C"):
            a.view = CompareView(a, self.num, self)
        elif val == "ENTER":
            why = self.dev.tx_block()
            if why:
                a.say(why, 4)
            elif self.agreed or a.ask("経路を調べますか?", f"{self.dev.name(self.num)[:16]} あてに電波を出します", "届かない時は、機器が最大3回まで送ります"):
                self.agreed = True                               # この画面にいる間は、次から聞かない
                why = self.mgr.trace(self.num)
                if why:
                    a.say(why, 3)
                else:
                    self.sel = 0
        return None

    def color(self, snr):
        return snr_color(self.dev, snr)

    def lane(self, d, y, label, ids, snrs):
        """機器を横に並べ、間に SNR を書く。snrs は ids の間の数だけ (足りない分は不明)"""
        a, v = self.app, self.dev
        d.text((6, y + 7), label, fill=SUB, font=a.f10)
        x0, x1 = 52, LCD_W - 26
        xs = [x0 + (x1 - x0) * i / (len(ids) - 1) for i in range(len(ids))]
        for i, (p, q) in enumerate(zip(xs, xs[1:])):
            snr = snrs[i] if i < len(snrs) else None
            c = self.color(snr)
            d.line((p + 21, y + 14, q - 26, y + 14), fill=c, width=2)
            d.polygon((q - 21, y + 14, q - 28, y + 10, q - 28, y + 18), fill=c)
            t = "?" if snr is None else f"{snr:.1f}" + ("dB" if len(ids) < 4 else "")
            f = a.f10b
            d.text(((p + q - 6 - f.getlength(t)) / 2, y - 1), t, fill=c, font=f)
        for x, num in zip(xs, ids):
            t = "?" if num == 0xFFFFFFFF else (v.nodes.get(num, {}).get("short") or f"{num & 0xFFFF:04x}")[:4]
            t = "自分" if num == v.my else t
            d.rounded_rectangle((x - 18, y + 5, x + 18, y + 23), 5, fill=(16, 19, 27), outline=ACC if num == v.my else CYAN)
            a.fit(d, (x - min(34, a.f10.getlength(t)) / 2, y + 7), t, 34, a.f10, FG)

    def draw(self, img, d):
        a, v, it, now = self.app, self.dev, self.items(), time.time()
        v.trace_tick(now)
        self.sel = max(0, min(self.sel, len(it) - 1))
        a.fit(d, (6, Y0 - 1), v.name(self.num), 190, a.f14, FG)
        if not it:
            d.text((14, Y0 + 34), "ENTER で、相手までの通り道と", fill=SUB, font=a.f12)
            d.text((14, Y0 + 52), "行き・帰りの電波の強さを調べます", fill=SUB, font=a.f12)
            return
        tr = it[self.sel]
        t = (G.meters(tr["dist"]) + "  " if tr["dist"] is not None else "") + time.strftime("%H:%M:%S", time.localtime(tr["t"]))
        d.text((LCD_W - 6 - a.f10.getlength(t), Y0 + 2), t, fill=SUB, font=a.f10)
        if tr["state"] == "ok":
            self.lane(d, Y0 + 20, "行き", [v.my] + tr["fwd"] + [self.num], tr["sf"])
            self.lane(d, Y0 + 51, "帰り", [self.num] + tr["back"] + [v.my], tr["sb"])
            worst = [min((x for x in map(v.snr_left, s) if x is not None), default=None) for s in (tr["sf"], tr["sb"])]
            t = "余裕  " + "  ".join(f"{k} {w:.0f}dB" for k, w in zip(("行き", "帰り"), worst) if w is not None) + f"   {tr['ms'] / 1000:.1f}秒"
            low = min((w for w in worst if w is not None), default=99)
            a.fit(d, (6, Y0 + 81), t + ("   ぎりぎり" if low < 3 else ""), LCD_W - 12, a.f10, BAD if low < 3 else YEL if low < 8 else SUB)
        elif tr["state"] == "wait":
            d.text((14, Y0 + 36), "返事を待っています" + "." * (int(now * 2) % 4), fill=WARN, font=a.f16b)
            d.text((14, Y0 + 60), f"{now - tr['t']:.0f}秒 / {L.TRACE_WAIT}秒", fill=SUB, font=a.f10)
        else:
            d.text((14, Y0 + 36), "応答なし", fill=BAD, font=a.f16b)
            a.fit(d, (14, Y0 + 60), tr["why"], LCD_W - 28, a.f10, SUB)
        d.line((4, Y0 + 96, LCD_W - 5, Y0 + 96), fill=(34, 40, 52))
        top = max(0, min(self.sel - 1, len(it) - 2))
        for i, x in enumerate(it[top:top + 2]):
            y = Y0 + 98 + i * 15
            if top + i == self.sel:
                d.rectangle((2, y, LCD_W - 3, y + 14), fill=ACC_DIM)
            d.text((6, y), time.strftime("%H:%M", time.localtime(x["t"])), fill=FAINT, font=a.f10)
            if x["state"] == "ok":
                for k, (lab, s) in enumerate((("行き", x["sf"]), ("帰り", x["sb"]))):
                    w = min((q for q in s if q is not None), default=None)
                    d.text((48 + k * 78, y), lab, fill=SUB, font=a.f10)
                    d.text((74 + k * 78, y), "?" if w is None else f"{w:.1f}dB", fill=self.color(w), font=a.f10)
                hop = max(len(x["fwd"]), len(x["back"]))
                d.text((206, y), f"中継{hop}" if hop else "直接", fill=SUB if hop else CYAN, font=a.f10)
            else:
                d.text((48, y), "待っています" if x["state"] == "wait" else "応答なし", fill=WARN if x["state"] == "wait" else BAD, font=a.f10)
            if x["dist"] is not None:
                t = G.meters(x["dist"])
                d.text((LCD_W - 8 - a.f10.getlength(t), y), t, fill=SUB, font=a.f10)


class CompareView(View):
    """アンテナや置き方を変えて、同じ場所から同じ相手へ続けて調べ、行きと帰りの平均を並べる"""
    title = "比較"
    help = "↑↓:えらぶ ENTER:5回はかる D:消す ESC:戻る"
    TAGS = "ABCD"

    def __init__(self, app, num, back):
        super().__init__(app)
        self.num, self.back, self.sel = num, back, 0

    def status(self):
        return self.app.sweep_word() if self.app.sweep else self.dev.name(self.num)[:14]

    def stats(self, tag):
        """{n, ok, to:(平均, ばらつき), back:(…)}。測っていなければ None"""
        ts = [t for t in self.dev.traces if t["to"] == self.num and t["tag"] == tag and t["state"] != "wait"]
        if not ts:
            return None
        out = {"n": len(ts), "ok": sum(t["state"] == "ok" for t in ts)}
        for k, key in (("to", "sf"), ("back", "sb")):
            # 中継を通った回は、相手との間の強さではないので数えない
            q = [t[key][0] for t in ts if t["state"] == "ok" and len(t[key]) == 1 and t[key][0] is not None]
            out[k] = (statistics.mean(q), statistics.stdev(q) if len(q) > 1 else 0.0, len(q)) if q else None
        return out

    def verdict(self):
        """(文, 色)。はじめに測った物を基準に、差がばらつきより大きいかを見る"""
        got = [(t, self.stats(t)) for t in self.TAGS]
        got = [(t, x) for t, x in got if x and x["to"] and x["back"] and min(x["to"][2], x["back"][2]) >= 3]
        if len(got) < 2:
            return "2つ以上を3回ずつ測ると、差を出します", SUB
        (bt, b), rest = got[0], got[1:]
        t, x = max(rest, key=lambda g: abs(g[1]["to"][0] - b["to"][0] + g[1]["back"][0] - b["back"][0]))
        df, db = x["to"][0] - b["to"][0], x["back"][0] - b["back"][0]
        mean, wob = (df + db) / 2, max(x["to"][1], x["back"][1], b["to"][1], b["back"][1], 1.0)
        if abs(mean) < wob:
            return f"{t} と {bt} の差は、ばらつきの範囲です ({mean:+.1f}dB)", SUB
        return f"{t} は {bt} より 行き{df:+.1f} 帰り{db:+.1f}dB", ACC if mean > 0 else YEL

    def key(self, kind, val):
        a = self.app
        if val == "ESC":
            a.view = self.back
        elif val in ("UP", "DOWN"):
            self.sel = (self.sel + (1 if val == "DOWN" else -1)) % len(self.TAGS)
        elif val == "ENTER":
            a.toggle_sweep(self.num, self.TAGS[self.sel])
        elif val in ("d", "D") and self.stats(self.TAGS[self.sel]):
            if a.ask(f"{self.TAGS[self.sel]} の結果を消しますか?", "この画面の集計から外します"):
                for t in self.dev.traces:
                    if t["to"] == self.num and t["tag"] == self.TAGS[self.sel]:
                        t["tag"] = ""
        return None

    def draw(self, img, d):
        a = self.app
        self.dev.trace_tick()
        for x, t in ((40, "届いた"), (100, "行き (dB)"), (206, "帰り (dB)")):
            d.text((x, Y0 - 1), t, fill=FAINT, font=a.f10)
        for i, tag in enumerate(self.TAGS):
            y, x = Y0 + 15 + i * 22, self.stats(tag)
            if i == self.sel:
                d.rectangle((2, y, LCD_W - 3, y + 20), fill=ACC_DIM)
            d.text((12, y - 1), tag, fill=FG if x else NA, font=a.f16b)
            if not x:
                d.text((40, y + 3), "ENTER で5回はかる" if i == self.sel else "—", fill=SUB if i == self.sel else NA, font=a.f10)
                continue
            d.text((40, y + 2), f"{x['ok']}/{x['n']}", fill=ACC if x["ok"] == x["n"] else YEL if x["ok"] else BAD, font=a.f12)
            for k, x0 in (("to", 100), ("back", 206)):
                if x[k]:
                    m, sd, _ = x[k]
                    t = f"{m:.1f}"
                    d.text((x0, y), t, fill=snr_color(self.dev, m), font=a.f14)
                    d.text((x0 + a.f14.getlength(t) + 5, y + 3), f"±{sd:.1f}", fill=SUB, font=a.f10)
                else:
                    d.text((x0, y + 3), "—", fill=NA, font=a.f10)
        t, c = self.verdict()
        d.line((4, Y0 + 106, LCD_W - 5, Y0 + 106), fill=(34, 40, 52))
        a.fit(d, (8, Y0 + 110), t, LCD_W - 16, a.f12, c)


def budget_look(dev):
    """(使った秒, 色, 割合)。分からなければ None"""
    b = dev.budget()
    if b is None:
        return None
    k = b / L.HOUR_SEC
    return b, BAD if k >= 1 else YEL if k >= 0.8 else ACC, k


class CheckView(View):
    help = "O:送信オン/オフ  A:条件に合わせる  ESC:戻る"

    def status(self):
        r = self.dev.rules()
        b = budget_look(self.dev)
        if r is not None and L.all_ok(r) and b and b[2] >= 0.8:
            return f"1時間の目安の{b[2] * 100:.0f}%"
        return "読込待ち" if r is None else ("すべて合格" if L.all_ok(r) else f"{sum(not x[1] for x in r)}件 合わない")

    def key(self, kind, val):
        if val in ("o", "O"):
            self.app.toggle_tx()
        elif val in ("a", "A"):
            if L.all_ok(self.dev.rules()):
                self.app.say("もう条件に合っています")
            elif self.app.ask(f"{self.dev.who} の設定を書き換えますか?", f"LiteFast・スロット13 にします。出力は条件外なら {L.SAFE_DBM}dBm",
                              "LongFast の相手とは話せなくなります"):
                self.app.say(self.mgr.fix_lora() or "書き込みました。機器が再起動します", 4)
        return super().key(kind, val)

    def draw(self, img, d):
        a, v = self.app, self.dev
        rules = v.rules()
        if rules is None:
            d.text((14, Y0 + 40), "機器の設定を読むと出ます", fill=SUB, font=a.f12)
            return
        for i, (k, ok, now, need) in enumerate(rules):
            y = Y0 + 2 + i * 18
            c = OK if ok else BAD
            if not ok:
                d.rectangle((2, y - 1, LCD_W - 3, y + 16), fill=(52, 16, 24))
            RD.dot(img, 14, y + 8, c, 6, glow=False)                       # 信号の灯り。色だけに頼らないよう印も重ねる
            k_ = (10, 24, 14)
            if ok:
                d.line((11, y + 8, 13, y + 10, 17, y + 6), fill=k_, width=2)
            else:
                d.line((12, y + 6, 16, y + 10), fill=FG, width=2)
                d.line((16, y + 6, 12, y + 10), fill=FG, width=2)
            d.text((28, y), k, fill=FG, font=a.f12)
            a.fit(d, (78, y), now, 130, a.f12, FG if ok else BAD)
            d.text((214, y + 1), need, fill=FAINT, font=a.f10)
        y = Y0 + 96
        on = v.lora.tx_enabled
        d.rounded_rectangle((4, y, LCD_W - 5, y + 22), 5, fill=(16, 19, 27), outline=(34, 40, 52))
        d.text((12, y + 3), "送信", fill=FG, font=a.f12)
        bad = v.leaking()
        d.text((44, y + 3), "オン" if on else "オフ", fill=BAD if bad else (ACC if on else SUB), font=a.f12)
        a.fit(d, (78, y + 4), f"条件外なのに {v.who} が自分で電波を出します" if bad else
              ("文を送れます" if on else f"受信だけ。{v.who} は電波を出しません"), 230, a.f10, WARN if bad else SUB)
        b, y = budget_look(v), Y0 + 121                        # 1時間に出した合計。自動の送信や中継も入る
        d.text((8, y - 1), "1時間", fill=SUB, font=a.f10)
        x0, x1 = 44, 196
        d.rounded_rectangle((x0, y + 3, x1, y + 11), 4, fill=(34, 40, 52))
        if b:
            w = (x1 - x0) * min(1, b[2])
            if w >= 1:
                d.rounded_rectangle((x0, y + 3, x0 + max(w, 8), y + 11), 4, fill=b[1])
            t = f"{b[0]:.0f}/{L.HOUR_SEC}秒 {b[2] * 100:.0f}%" + (" 起動後" if v.uptime is not None and v.uptime < 3600 else "")
            a.fit(d, (x1 + 6, y - 1), t, LCD_W - x1 - 8, a.f10, b[1] if b[2] >= 0.8 else FG)
        else:
            d.text((x1 + 6, y - 1), "まだ分かりません", fill=NA, font=a.f10)


class LinkView(View):
    help = "↑↓:選ぶ ENTER:つなぐ B:BLEを探す ESC:戻る"

    def __init__(self, app):
        super().__init__(app)
        self.sel, self.busy = 0, False
        self.ble = [(x, n, None) for x, n in app.known]          # 前につないだ物は探さなくても選べる
        self.usb = self.mgr.ports()
        threading.Thread(target=self.add_paired, daemon=True).start()

    def items(self):
        return ([("auto", None, "自動 (USB)", "挿してある機器につなぐ")] +
                [("usb", p, os.path.basename(p), n) for p, n in self.usb] +
                [("ble", x, n, f"{x}  {r}dBm" if r else "登録済み (BLE)") for x, n, r in self.ble])

    def status(self):
        return "BLE を探しています" if self.busy else (self.dev.link_name or self.dev.link)

    def add_paired(self):
        """ペアリング済みは、つかまれていて探しても見つからないことがあるので、いつも並べる"""
        names = dict(self.app.paired())
        self.ble = [(x, names.get(x, n) if n == x else n, r) for x, n, r in self.ble]
        self.ble = self.ble + [(x, n, None) for x, n in names.items() if x not in [b[0] for b in self.ble]]

    def scan(self):
        try:
            found = self.app.scan()
            self.ble = found + [(x, n, None) for x, n in self.app.known if x not in [f[0] for f in found]]
            self.app.say(f"BLE で {len(found)}台 見つかりました" if found else "BLE で見つかりません (スマホが接続中?)", 4)
        except ImportError:
            self.app.say("bleak がありません (sh install.sh)", 4)
        except Exception as e:
            self.app.say(f"BLE を使えません: {e}", 4)
        self.add_paired()
        self.busy = False

    def key(self, kind, val):
        it = self.items()
        if val in ("UP", "DOWN"):
            self.sel = (self.sel + (1 if val == "DOWN" else -1)) % len(it)
        elif val in ("b", "B") and not self.busy:
            self.busy = True
            threading.Thread(target=self.scan, daemon=True).start()
        elif val == "ENTER":
            k, addr, name, _ = it[min(self.sel, len(it) - 1)]
            self.mgr.retarget(k, addr)
            self.app.save_link(k, addr, name)
            self.app.say(f"{name} につなぎます")
        return super().key(kind, val)

    def draw(self, img, d):
        a = self.app
        for i, (k, addr, name, desc) in enumerate(self.items()[:6]):
            y = Y0 + i * 18
            if i == self.sel:
                d.rectangle((2, y, LCD_W - 3, y + 17), fill=ACC_DIM)
            cur = self.mgr.target == (k, addr)
            c = STATE_COL[self.dev.state()[0]] if cur else NA
            d.polygon(hexpts(12, y + 8, 5), fill=c if cur else None, outline=c)
            a.fit(d, (24, y + 1), name, 110, a.f12, FG)
            a.fit(d, (140, y + 2), desc, LCD_W - 146, a.f10, SUB)
        a.fit(d, (6, Y1 - 15), "USB 給電中の電池は電圧からの目安。抜いて BLE なら正確", LCD_W - 12, a.f10, FAINT)


class GpsView(View):
    HELP = "↑↓相手 ←→広さ B:登録 V:座標 L:記録 T:試験 TAB:表 ENT:大"
    HELP2 = "↑↓:相手 B:登録 V:座標 L:記録 R:経路 A:自動 TAB:図 ENT:大"
    CX, CY, R = 71, 86, 62

    def __init__(self, app):
        super().__init__(app)
        self.help, self.table, self.zoom = self.HELP, False, None       # zoom: None=自動
        self.pick, self.show = None, False                   # 座標は押した時だけ出す (写真に家の場所が写らないように)

    def items(self):
        v = self.dev
        it = [(k, n) for k, n in v.nodes.items() if k != v.my]
        return sorted(it, key=lambda x: (v.spot(x[0]) is None, -(x[1].get("heard") or 0)))

    def status(self):
        k = self.dev.track
        if self.app.test:
            return f"テスト{self.app.test['tag']} {self.app.test['n']}/{TEST_N}"
        if self.app.sweep:
            return ("● " if k.on else "") + self.app.sweep_word()
        return (f"記録できません: {k.err}" if k.err else f"● 記録中 {k.count}件") if k.on else "記録オフ"

    def index(self, it):
        return next((i for i, x in enumerate(it) if x[0] == self.pick), 0)

    def key(self, kind, val):
        a, v, it = self.app, self.dev, self.items()
        if val in ("UP", "DOWN") and it:
            self.pick = it[max(0, min(len(it) - 1, self.index(it) + (1 if val == "DOWN" else -1)))][0]
        elif val == "ENTER":
            a.toggle_big()
        elif val in ("a", "A") and it:
            self.pick = it[self.index(it)][0]
            a.toggle_sweep(self.pick)
        elif val in ("r", "R") and it:
            self.pick = it[self.index(it)][0]
            a.view = TraceView(a, self.pick, self)
        elif val == "TAB":
            a.big = False
            self.table = not self.table
            self.help = self.HELP2 if self.table else self.HELP
        elif val in ("LEFT", "RIGHT") and not self.table:        # 自動 → せまい … 広い → 自動
            n = len(RD.RINGS) + 1
            i = ((0 if self.zoom is None else self.zoom + 1) + (1 if val == "RIGHT" else -1)) % n
            self.zoom = i - 1 if i else None
            a.say("広さ: " + (f"{RD.name(RD.RINGS[self.zoom][2])} まで" if i else "自動"), 1.5)
        elif val in ("v", "V"):
            self.show = not self.show
        elif val in ("t", "T"):
            a.toggle_test()
        elif val in ("l", "L"):
            a.toggle_track()
        elif val in ("b", "B") and it:
            num = it[self.index(it)][0]
            self.pick, me = num, v.here()
            if num in v.spots.d:
                if a.ask(f"{v.name(num)[:14]} の登録を消しますか?", "登録した場所を忘れます"):
                    a.set_spot(num, None)
            elif not me:
                a.say("測位できてから、相手のいる場所で押してください", 4)
            elif a.ask(f"{v.name(num)[:14]} はここですか?", "いまいる所を、この相手の場所として覚えます", "電波には出しません"):
                me = v.here()
                a.set_spot(num, me[0]) if me else a.say("測位が途切れました")
        return super().key(kind, val)

    def moving(self):
        """進んでいる向き (度)。止まっている時の向きは当てにならないので None"""
        g = self.dev.gps
        return g["course"] if self.dev.here() and (g.get("kmh") or 0) >= 2 and g.get("course") is not None else None

    def fast(self):
        """電波を受けた直後だけ、波紋のためにこまかく描く"""
        now = time.time()
        return not self.table and any(now - n.get("rf", 0) < 1.6 for n in self.dev.nodes.values())

    def look(self, n, now):
        """(色, 弱いか)。色あい = 電波の強さ、明るさ = 最後に聞いてからの時間"""
        age, sf = now - (n.get("heard") or 0), self.dev.lora.sf if self.dev.lora else 9
        near = n.get("hops") in (0, None) and n.get("rssi")
        weak = bool(near) and (n["rssi"] <= -115 or (n.get("snr") is not None and n["snr"] < -7.5 - 2.5 * (sf - 7) + 5))
        col = SUB if not near else YEL if weak or n["rssi"] <= -100 else ACC
        return RD.fade(col, 1.0 if age < 900 else 0.65 if age < 7200 else 0.38), weak and age < 900

    def draw_radar(self, img, d):
        a, v, now = self.app, self.dev, time.time()
        st, word = v.gps_state(now)
        g, it, live = v.gps, self.items(), st == "ok"
        cx, cy, R = self.CX, self.CY, self.R
        me = g["pos"] if g else None
        far = [G.distance(me, v.spot(k)[0]) for k, n in it if v.spot(k) and (v.spot(k)[2] or now - (n.get("heard") or 0) < 7200)] if me else []
        mine = [m for m in v.marks if it and m[1] == it[self.index(it)][0]] if me else []      # 選んでいる相手を調べた場所
        far += [G.distance(me, m[2]) for m in mine if now - m[0] < 86400]
        rings = RD.RINGS[RD.pick(max(far, default=0)) if self.zoom is None else self.zoom]
        img.paste(RD.background(R, live, BG), (cx - R - 3, cy - R - 3))
        for t, x, y in (("N", cx, cy - R + 4), ("S", cx, cy + R - 17), ("W", cx - R + 9, cy - 7), ("E", cx + R - 9, cy - 7)):
            d.text((x - a.f10b.getlength(t) / 2, y), t, fill=(ACC if t == "N" else (120, 140, 70)) if live else NA, font=a.f10b)
        for m, k in zip(rings, RD.AT):                          # 輪の距離は右下に
            t = RD.name(m)
            q = R * k * 0.7071
            d.text((min(cx + q + 3, 141 - a.f10.getlength(t)) if k == 1 else cx + q + 1, cy + q + (3 if k == 1 else -6)), t,
                   fill=(110, 130, 62) if live else NA, font=a.f10)
        boxes = []
        if me:
            # 歩いた跡: 明るい点 = その間に電波が聞こえた、赤い点 = 何も聞こえなかった
            pts = v.trail.pts
            for i, (t0, p, rs) in enumerate(pts):
                q = pts[i + 1] if i + 1 < len(pts) else None
                n = 5 if q and q[0] - t0 < 400 else 1
                for j in range(n):
                    (x, y), ok, _, _ = RD.spot_xy(me, (p[0] + (q[1][0] - p[0]) * j / n, p[1] + (q[1][1] - p[1]) * j / n) if n > 1 else p, rings, cx, cy, R)
                    if ok:
                        d.rectangle((x, y, x + 1, y + 1) if j == 0 else (x, y, x, y), fill=RD.fade(ACC if rs else BAD, 0.8 if j == 0 else 0.55))
            # 経路を調べた場所: ひし形 = 届いた (色は余裕)、赤い × = 応答なし
            for _, _, p, snr, ok in mine:
                (x, y), inside, _, _ = RD.spot_xy(me, p, rings, cx, cy, R)
                if inside:
                    if ok:
                        d.polygon((x, y - 5, x + 5, y, x, y + 5, x - 5, y), fill=snr_color(v, snr), outline=(8, 10, 14))
                    else:
                        for w, c in ((4, (8, 10, 14)), (2, BAD)):
                            d.line((x - 3, y - 3, x + 3, y + 3), fill=c, width=w)
                            d.line((x - 3, y + 3, x + 3, y - 3), fill=c, width=w)
            cur = self.index(it)
            for i, (num, n) in sorted(enumerate(it), key=lambda x: x[0] == cur):
                sp = v.spot(num)
                if not sp:
                    continue
                (x, y), ok, m, deg = RD.spot_xy(me, sp[0], rings, cx, cy, R)
                col, weak = self.look(n, now)
                rf = now - n.get("rf", 0)
                if 0 <= rf < 1.5:                               # いま電波を受けた
                    w = 4 + rf * 14
                    d.ellipse((x - w, y - w, x + w, y + w), outline=RD.fade(CYAN, 1 - rf / 1.5))
                if i == cur:
                    d.line((cx, cy, x, y), fill=RD.fade(col, 0.45))
                    d.ellipse((x - 7, y - 7, x + 7, y + 7), outline=FG)
                if not weak or int(now * 2) % 2:                # 弱い相手は点滅
                    if ok:
                        RD.dot(img, x, y, col, hollow=bool(sp[1]))
                    else:
                        RD.arrow(img, x, y, deg, col, 6)        # 範囲の外
                t = (v.nodes[num].get("short") or v.name(num))[:4]
                w = a.f10b.getlength(t)
                tx, ty = (x + 9 if x + 9 + w < cx + R else x - 9 - w), y - 8
                if i == cur or not any(tx < b[2] and tx + w > b[0] and ty < b[3] and ty + 12 > b[1] for b in boxes):
                    d.text((tx, ty), t, fill=col, font=a.f10b)
                    boxes.append((tx, ty, tx + w, ty + 12))
        way = self.moving()
        if way is not None:
            RD.arrow(img, cx, cy, way, FG)
        else:
            RD.dot(img, cx, cy, ACC if live else NA, 4, glow=live)
        # 右: 測位と数字
        x0, w = 143, LCD_W - 148
        d.text((x0, Y0 - 1), word, fill=STATE_COL[st], font=a.f16b)
        if g and g["live"]:
            t = "最後 " + ago(now - g["at"]) if g["lost"] else ago(now - g["at"])
            d.text((LCD_W - 6 - a.f10.getlength(t), Y0 + 5), t, fill=SUB, font=a.f10)
        if not g:
            t = {"wait": "空の見える所で数分"}.get(st, "機器の設定で変えられます" if v.gps_mode == 0 and v.ready else "位置はまだありません")
            a.fit(d, (x0, Y0 + 20), t, w, a.f10, SUB)
        else:
            c = FG if live else SUB
            t = "  ".join(x for x in (f"衛星{g['sats']}" if live and g["sats"] else "", f"PDOP{g['pdop']:.1f}" if live and g["pdop"] else "",
                                      f"高さ{g['alt']}m" if g["alt"] is not None else "") if x)
            a.fit(d, (x0, Y0 + 19), t, w, a.f10, c)
            t = "前回の位置" if not live else f"{g['kmh'] or 0}km/h  {G.way(way)} {way:.0f}°" if way is not None else "止まっている" if v.here() else ""
            if self.show:
                t = f"{g['pos'][0]:.5f}, {g['pos'][1]:.5f}"
            a.fit(d, (x0, Y0 + 32), t, w, a.f10, CYAN if self.show else c)
        y = Y0 + 48
        d.line((x0, y, LCD_W - 6, y), fill=(34, 40, 52))
        if not it:
            d.text((x0, y + 8), "まだ誰も聞こえていません", fill=SUB, font=a.f10)
            return
        cur = self.index(it)
        num, n = it[cur]                                        # 選んだ相手をくわしく
        sp, (col, weak) = v.spot(num), self.look(n, now)
        a.fit(d, (x0, y + 2), v.name(num), w - 48, a.f12, FG)
        t = ago(now - n["heard"]) if n.get("heard") else "—"
        d.text((LCD_W - 6 - a.f10.getlength(t), y + 4), t, fill=FAINT, font=a.f10)
        if sp and me:
            m, deg = G.distance(me, sp[0]), G.bearing(me, sp[0])
            t = G.meters(m)
            d.text((x0, y + 16), t, fill=col if live else SUB, font=a.f16b)
            x = x0 + a.f16b.getlength(t) + 8
            t = (f"{G.way(deg)} {deg:.0f}°" if m > 5 else "すぐそこ") + (f" ±{G.meters(sp[1])}" if sp[1] else "")
            a.fit(d, (x, y + 22), t, LCD_W - 6 - x, a.f10, SUB)
        else:
            d.text((x0, y + 21), "場所不明 (B で登録)" if me else "場所不明", fill=NA, font=a.f10)
        near = n.get("hops") in (0, None) and n.get("rssi")
        t = f"{n['rssi']}dBm" + (f"  余裕{v.snr_left(n['snr']):.0f}dB" if v.snr_left(n.get("snr")) is not None else "") if near else (
            f"{n['hops']}回中継" if n.get("hops") else "まだ直接は聞いていません")
        a.fit(d, (x0, y + 37), t, w, a.f10, col if near else FAINT)
        others = [x for i, x in enumerate(it) if i != cur][:2]   # ほかの相手は1行ずつ
        for i, (num, n) in enumerate(others):
            yy, sp = y + 53 + i * 14, v.spot(num)
            RD.dot(img, x0 + 4, yy + 7, self.look(n, now)[0], 2, glow=False)
            a.fit(d, (x0 + 12, yy), v.name(num), 80, a.f10, SUB)
            t = G.meters(G.distance(me, sp[0])) if sp and me else "場所不明"
            d.text((LCD_W - 6 - a.f10.getlength(t), yy), t, fill=SUB if sp and me else NA, font=a.f10)

    def draw_big(self, img, d):
        """選んだ相手だけを大きく"""
        a, v, now = self.app, self.dev, time.time()
        st, word = v.gps_state(now)
        g, it, live = v.gps, self.items(), st == "ok"
        d.text((8, Y0 - 2), word, fill=STATE_COL[st], font=a.f16b)
        if g and g["live"]:
            t = (f"衛星{g['sats']}  " if live and g["sats"] else "") + ago(now - g["at"])
            d.text((LCD_W - 8 - a.f12.getlength(t), Y0 + 1), t, fill=SUB, font=a.f12)
        if not it:
            d.text((14, Y0 + 60), "まだ誰も聞こえていません", fill=SUB, font=a.f14)
            return
        num, n = it[self.index(it)]
        sp, (col, weak) = v.spot(num), self.look(n, now)
        a.fit(d, (8, Y0 + 21), v.name(num), 220, a.f16b, FG)
        t = ago(now - n["heard"]) if n.get("heard") else "—"
        d.text((LCD_W - 8 - a.f12.getlength(t), Y0 + 24), t, fill=SUB, font=a.f12)
        if sp and g:
            m, deg = G.distance(g["pos"], sp[0]), G.bearing(g["pos"], sp[0])
            a.fit(d, (8, Y0 + 40), ("約" if sp[1] else "") + G.meters(m), 196, a.f38b, (col if live else NA))
            if m > 5:
                x, y, r = 252, Y0 + 74, math.radians(deg)
                d.ellipse((x - 27, y - 27, x + 27, y + 27), outline=(52, 60, 74), width=2)
                d.polygon([(x + 23 * k * math.sin(r + w), y - 23 * k * math.cos(r + w)) for w, k in ((0, 1), (2.5, 0.9), (math.pi, 0.35), (-2.5, 0.9))], fill=col if live else NA)
                d.text((x - a.f10b.getlength("N") / 2, y - 27 - 5), "N", fill=SUB, font=a.f10b)
                t = G.way(deg)
                d.text((x - a.f16b.getlength(t) / 2, Y0 + 104), t, fill=FG if live else SUB, font=a.f16b)
        else:
            d.text((8, Y0 + 50), "場所不明", fill=NA, font=a.f26b)
        near = n.get("hops") in (0, None) and n.get("rssi")
        t = f"{n['rssi']}dBm" + (" 弱い" if weak else "") if near else f"{n['hops']}回中継" if n.get("hops") else "直接はまだ"
        a.fit(d, (8, Y0 + 90), t, 200, a.f26b, col if near else NA)

    def draw(self, img, d):
        if self.app.big:
            return self.draw_big(img, d)
        if not self.table:
            return self.draw_radar(img, d)
        a, v, now = self.app, self.dev, time.time()
        st, word = v.gps_state(now)
        g, c = v.gps, STATE_COL[st]
        d.rounded_rectangle((4, Y0, 156, Y0 + 38), 6, fill=(16, 19, 27), outline=c)
        d.text((12, Y0 + 1), word, fill=c, font=a.f16b)
        if g and g["live"] and g["lost"]:
            t = "最後に測位 " + ago(now - g["at"])
        elif g and g["live"]:
            t = "  ".join(x for x in (f"衛星{g['sats']}" if g["sats"] else "", f"PDOP{g['pdop']:.1f}" if g["pdop"] else "", ago(now - g["at"])) if x)
        else:
            t = {"wait": "空の見える所で数分", "ok": ""}.get(st, "機器の設定で変えられます" if v.gps_mode == 0 and v.ready else "")
        a.fit(d, (12, Y0 + 21), t, 140, a.f10, SUB)
        d.rounded_rectangle((162, Y0, LCD_W - 5, Y0 + 38), 6, fill=(16, 19, 27), outline=(34, 40, 52))
        live = st == "ok"
        if not g:
            d.text((170, Y0 + 12), "位置はまだありません", fill=NA, font=a.f10)
        else:
            d.text((170, Y0 + 3), ("高さ " + (f"{g['alt']}m" if g["alt"] is not None else "—")) + ("" if live else "  (前回の位置)"),
                   fill=FG if live else SUB, font=a.f10)
            t = f"{g['pos'][0]:.5f}, {g['pos'][1]:.5f}" if self.show else "座標は V で出す"
            a.fit(d, (170, Y0 + 20), t, 140, a.f10, (FG if live else SUB) if self.show else FAINT)
        it = self.items()
        if not it:
            d.text((14, Y0 + 60), "まだ誰も聞こえていません", fill=SUB, font=a.f12)
        cur = self.index(it)
        top = max(0, min(cur - 3, len(it) - 5))
        for i, (num, n) in enumerate(it[top:top + 5]):
            y = Y0 + 43 + i * 16
            if top + i == cur:
                d.rectangle((2, y, LCD_W - 3, y + 15), fill=ACC_DIM)
            sp = v.spot(num)
            a.fit(d, (6, y + 1), v.name(num), 88, a.f10, FG)
            if sp and g:
                m, deg = G.distance(g["pos"], sp[0]), G.bearing(g["pos"], sp[0])
                col = SUB if not live else ACC if sp[2] or not sp[1] else WARN
                d.text((98, y + 1), G.meters(m), fill=col, font=a.f10b)
                if m > 5:
                    x, yy, r = 154, y + 8, math.radians(deg)
                    d.polygon([(x + 6 * math.sin(r + w) * k, yy - 6 * math.cos(r + w) * k) for w, k in ((0, 1), (2.5, 0.9), (math.pi, 0.3), (-2.5, 0.9))], fill=col)
                    d.text((164, y + 1), G.way(deg), fill=SUB, font=a.f10)
                t = "登録" if sp[2] else f"±{G.meters(sp[1])}" if sp[1] else ""
                a.fit(d, (190, y + 1), t, 44, a.f10, FAINT)
            else:
                d.text((98, y + 1), "場所不明 (B で登録)" if g else "場所不明", fill=NA, font=a.f10)
            if n.get("rssi") and n.get("hops") in (0, None):
                t = f"{n['rssi']}dBm"
                d.text((LCD_W - 40 - a.f10.getlength(t), y + 1), t, fill=CYAN, font=a.f10)
            h = n.get("heard") or 0
            t = ago(now - h).replace("前", "") if h else "—"
            d.text((LCD_W - 6 - a.f10.getlength(t), y + 1), t, fill=FAINT, font=a.f10)


VIEWS = {"status": StatusView, "inbox": InboxView, "send": SendView, "nodes": NodesView, "check": CheckView, "link": LinkView, "gps": GpsView}


# ================================================================ 本体
class App:
    POS = [(24, 46), (66, 46), (108, 46), (150, 46), (45, 85), (87, 85), (129, 85)]
    R = 24

    def __init__(self, fb, keys, dev, mgr, sim=False):
        self.fb, self.keys, self.dev, self.mgr, self.sim = fb, keys, dev, mgr, sim
        self.f10, self.f12, self.f14 = (find_font(s)[0] for s in (10, 12, 14))
        self.f11b, self.f10b, self.f16b, self.f22b = (find_font(s, bold=True)[0] for s in (11, 10, 16, 22))
        self.f26b, self.f38b = (find_font(s, bold=True)[0] for s in (26, 38))
        self.big = bool(load_json(CFG + "/ui.json", {}).get("big")) if not sim else False      # 大きい文字
        self.sort = 0                                            # NODES の並び順
        self.honey = honeycomb_bg()
        self.hexes = {}
        self.sel, self.view, self.toast = 0, None, ("", 0)
        self.draft, self.last_ch = he_kana.Input(), 0
        self.test, self.test_no = None, 0
        self.sweep = None                                        # 経路の自動調べ {"num","tag","n","max","next","at","bad"}
        ln = {} if sim else load_json(CFG + "/link.json", {})
        self.known = [(x[0], x[1]) for x in ln.get("known", []) if isinstance(x, list) and len(x) == 2]
        if ln.get("kind") == "ble" and ln.get("addr") and ln["addr"] not in [x[0] for x in self.known]:
            self.known.append((ln["addr"], ln["addr"]))
        self.sound = he_sound.Sound(load_json(CFG + "/sound.json", {}).get("level", 2)) if not sim else he_sound.Sound(2, ["true"])
        self.arrived, self.was_ok, self.gone_at, self.alarmed, self.lowed = dev.arrived, False, 0.0, False, False
        self.clip, self.scan, self.paired = clip_latest, L.ble_scan, L.ble_paired
        self.phrases = [p for p in load_json(CFG + "/phrases.json", PHRASES) if isinstance(p, str) and p] or PHRASES

    # ---- 部品
    def say(self, msg, sec=2.5):
        self.toast = (msg, time.time() + sec)

    def toggle_big(self):
        self.big = not self.big
        if not self.sim:
            save_json(CFG + "/ui.json", {"big": self.big})

    def fit(self, d, xy, text, w, font, col):
        text = str(text).replace("\n", " ")
        if font.getlength(text) > w:
            while text and font.getlength(text + "…") > w:
                text = text[:-1]
            text += "…"
        d.text(xy, text, fill=col, font=font)

    def wrap(self, text, font, w):
        out = []
        for para in text.split("\n"):
            cur = ""
            for ch in para:
                if cur and font.getlength(cur + ch) > w:
                    out.append(cur)
                    cur = ""
                cur += ch
            out.append(cur)
        return out

    def pulse(self, d, x, y, st):
        """鼓動: 動作中だけ脈打つ。応答なしは止まった輪"""
        c = STATE_COL[st]
        if st == "ok":
            k = (math.sin(time.time() * math.pi) + 1) / 2
            r = 5 + 4 * k
            d.ellipse((x - r, y - r, x + r, y + r), outline=tuple(int(v * (1 - k * 0.7)) for v in c))
            d.ellipse((x - 4, y - 4, x + 4, y + 4), fill=c)
        else:
            d.ellipse((x - 6, y - 6, x + 6, y + 6), outline=c, width=2)
            if st == "dead":
                d.line((x - 4, y - 4, x + 4, y + 4), fill=c, width=2)

    def battery(self, d, x, y, wide=False, trend=True):
        v = self.dev
        lv, live = v.level, v.state()[0] in ("ok", "wait")
        usb = lv is not None and lv > 100
        if not lv:
            t, c = "—", NA
        elif usb:
            est = v.charge_est()
            t, c = "給電中" if est is None else f"約{est}%", CYAN
        else:
            t, c = f"{lv}%", BAD if lv <= 20 else WARN if lv <= 35 else FG
        if not live:
            c = NA                                            # 応答がない時の値は古いので色を落とす
        d.rounded_rectangle((x, y + 4, x + 30, y + 19), 3, outline=c)
        d.rectangle((x + 31, y + 9, x + 32, y + 14), fill=c)
        if lv:
            d.rectangle((x + 3, y + 7, x + 3 + int(24 * (est if usb and est is not None else min(lv, 100)) / 100), y + 16), fill=c)
        d.text((x + 38, y - 3 if not usb else y + 2), t, fill=c, font=self.f16b if usb else self.f22b)
        sub = f"{v.volt:.2f}V" if v.volt else ""
        if usb:
            sub += "  給電中" if est is not None else "  残量は充電後に"
        elif live and trend:
            sub += self.trend()
        d.text((x, y + 23), sub, fill=SUB if live else NA, font=self.f10)

    def trend(self):
        h = self.dev.batt.left(time.time())
        return "" if h is None else f"  残り約{h:.0f}時間" if h < 48 else f"  残り約{h / 24:.0f}日"

    # ---- ホーム
    def hex_base(self):
        if self.sel not in self.hexes:
            img = self.honey.copy()
            for i, (cx, cy) in enumerate(self.POS):
                on = i == self.sel
                d = ImageDraw.Draw(img)
                d.polygon(hexpts(cx, cy, self.R), fill=ACC_BG if on else (18, 21, 29))
                if not on:
                    d.polygon(hexpts(cx, cy, self.R), outline=(44, 50, 64), width=2)
            glow_hex(img, *self.POS[self.sel], self.R, ACC)
            self.hexes[self.sel] = img
        return self.hexes[self.sel].copy()

    def labels(self):
        v, now = self.dev, time.time()
        st, word, _ = v.state()
        r = v.rules()
        b = budget_look(v)
        heard = sum(1 for k, n in v.nodes.items() if k != v.my and time.time() - (n.get("heard") or 0) < 7200)
        return [(word, STATE_COL[st]), (f"未読{v.unread}", ACC) if v.unread else (f"{len(v.messages)}件", SUB),
                ("OK", ACC) if v.tx_block() is None else ("不可", NA), (f"{heard}台", ACC if heard else NA),
                ("—", NA) if r is None else ((f"{b[2] * 100:.0f}%使用", b[1]) if L.all_ok(r) and b and b[2] >= 0.8 else ("合格", ACC) if L.all_ok(r) else (f"{sum(not x[1] for x in r)}件違う", WARN)),
                (v.link_name.split(" ")[0] if v.link == "接続" else "なし", ACC if v.link == "接続" else NA),
                ("自動", ACC) if self.sweep else ("● 記録", BAD) if v.track.on else (v.gps_state(now)[1].replace("GPS ", ""), STATE_COL[v.gps_state(now)[0]])]

    def draw_home(self):
        v, now = self.dev, time.time()
        img = self.hex_base()
        d = ImageDraw.Draw(img)
        for i, ((_, name, _), (lab, col), (cx, cy)) in enumerate(zip(MODS, self.labels(), self.POS)):
            on = i == self.sel
            d.text((cx - self.f10b.getlength(name) / 2, cy - 14), name, fill=FG if on else SUB, font=self.f10b)
            d.text((cx - self.f10.getlength(lab) / 2, cy + 1), lab, fill=col, font=self.f10)
        d.text((6, 116), f"{self.sel + 1} {MODS[self.sel][1]}", fill=FG, font=self.f11b)
        if v.leaking():
            self.fit(d, (6, 132), "条件外で送信オン → 5 CHECK", 164, self.f10, WARN)
        else:
            self.fit(d, (6, 132), MODS[self.sel][2], 164, self.f10, FAINT)
        # 右: T-Echo の生存・電池・5分間の鼓動
        x0, x1 = 176, LCD_W - 4
        st, word, age = v.state()
        c = STATE_COL[st]
        d.rounded_rectangle((x0, TOP_H + 3, x1, LCD_H - BOT_H - 3), 6, fill=(16, 19, 27), outline=c if st == "dead" else (34, 40, 52))
        self.pulse(d, x0 + 14, TOP_H + 18, st)
        d.text((x0 + 28, TOP_H + 5), word, fill=c, font=self.f16b)
        self.fit(d, (x0 + 8, TOP_H + 27), "設定を読んでいます" if st == "load" and v.link == "接続" else f"応答 {ago(age)}" if age is not None else v.link_msg, x1 - x0 - 14, self.f10, SUB)
        self.battery(d, x0 + 8, TOP_H + 41)
        gx0, gx1, gy0, gy1 = x0 + 7, x1 - 7, TOP_H + 80, TOP_H + 112
        d.rectangle((gx0, gy0, gx1, gy1), outline=(34, 40, 52), fill=(12, 14, 20))
        d.text((gx0 + 3, gy0), "5分", fill=NA, font=self.f10)
        base = gy1 - 5
        d.line((gx0 + 1, base, gx1 - 1, base), fill=(44, 50, 64))
        for t, kind in list(v.beats):
            if now - t < 300:
                x = gx1 - 2 - (now - t) / 300 * (gx1 - gx0 - 4)
                h, col = {"dev": (7, ACC), "rx": (17, CYAN), "tx": (24, YEL)}[kind]
                d.line((x, base, x, base - h), fill=col)
        pts = [(gx1 - 2 - (now - t) / 300 * (gx1 - gx0 - 4), gy1 - 2 - (min(max(q, -120), -70) + 120) / 50 * (gy1 - gy0 - 4)) for t, q in v.noises if now - t < 300]
        if len(pts) > 1:                                         # 雑音: 上に行くほど強い
            d.line(pts, fill=NOISE)
        for i, (t, col) in enumerate((("応答", ACC), ("受信", CYAN), ("送信", YEL), ("雑音", NOISE))):
            x = gx0 + i * 32
            d.rectangle((x, gy1 + 6, x + 3, gy1 + 11), fill=col)
            d.text((x + 6, gy1 + 1), t, fill=SUB, font=self.f10)
        return img

    def move(self, a):
        r, c = divmod(self.sel, 4)                             # 上に4つ、下に3つ
        n = 3 if r else 4
        if a in ("LEFT", "RIGHT"):
            self.sel = r * 4 + (c + (1 if a == "RIGHT" else -1)) % n
        elif a in ("UP", "DOWN"):
            self.sel = c if r else 4 + min(c, 2)
        elif a == "TAB":
            self.sel = (self.sel + 1) % 7

    # ---- 全体
    def frame(self):
        with self.dev.lock:
            if self.view is None:
                img = self.draw_home()
            else:
                img = Image.new("RGB", (LCD_W, LCD_H), BG)
                self.view.draw(img, ImageDraw.Draw(img))
            return self.chrome(img)

    def chrome(self, img):
        d = ImageDraw.Draw(img)
        v = self.view
        d.rectangle((0, 0, LCD_W, TOP_H - 1), fill=(0, 0, 0))
        key = next((m for m in MODS if v is not None and VIEWS[m[0]] is type(v)), None)
        title = f"ECHO › {key[1]}" if key else f"ECHO › {v.title}" if v is not None else "HEXA ECHO"
        d.text((5, 1), title, fill=ACC, font=self.f11b)
        right = LCD_W - 5
        if v is not None:                                     # どの画面でも、生きているかと電池は右上に出す
            st, word, _ = self.dev.state()
            lv = self.dev.level
            if lv and st in ("ok", "wait"):
                est = self.dev.charge_est()
                t = f"{lv}%" if lv <= 100 else "給電" if est is None else f"給電 約{est}%"
                right -= self.f10.getlength(t)
                d.text((right, 3), t, fill=BAD if lv <= 20 else SUB, font=self.f10)
                right -= 5
            c = STATE_COL[st]
            d.ellipse((right - 7, 6, right, 13), fill=c if st == "ok" else None, outline=c)
            right -= 13
        t = v.status() if v is not None else (self.dev.link_name or "v" + VERSION)
        x = 5 + self.f11b.getlength(title) + 8
        self.fit(d, (max(x, right - self.f10.getlength(t)), 3), t, right - x, self.f10, SUB)
        d.rectangle((0, LCD_H - BOT_H, LCD_W, LCD_H), fill=(0, 0, 0))
        self.fit(d, (4, LCD_H - BOT_H + 2), v.help if v is not None else f"FXZC:選ぶ 1-7:直接 M:音 {self.sound.word} ESC:終了", LCD_W - 8, self.f10,
                 (210, 210, 210))
        msg, until = self.toast
        if msg and time.time() < until:
            w = min(int(self.f10.getlength(msg)) + 16, LCD_W - 8)
            y = LCD_H - BOT_H - 20
            d.rounded_rectangle(((LCD_W - w) // 2, y, (LCD_W + w) // 2, y + 17), 7, fill=(38, 46, 14), outline=ACC)
            self.fit(d, ((LCD_W - w) // 2 + 8, y + 2), msg, w - 14, self.f10, (255, 255, 255))
        return img

    def ask(self, title, *lines):
        img = Image.blend(self.frame(), Image.new("RGB", (LCD_W, LCD_H)), 0.65)
        d = ImageDraw.Draw(img)
        x0, y0, x1, y1 = 30, 36, LCD_W - 30, LCD_H - 30
        d.rounded_rectangle((x0, y0, x1, y1), 8, fill=(26, 30, 38), outline=ACC, width=2)
        rows = [(title, self.f14, FG)] + [(t, self.f10, SUB) for t in lines] + [("ENTER: はい    ESC: やめる", self.f12, ACC)]
        step = (y1 - y0 - 14) / len(rows)
        for i, (t, f, c) in enumerate(rows):
            d.text(((LCD_W - f.getlength(t)) / 2, y0 + 8 + i * step), t, fill=c, font=f)
        self.fb.show(img)
        self.keys.flush(0.2)
        while True:
            for kind, val in self.keys.poll(0.5):
                return val == "ENTER"

    def toggle_tx(self):
        v = self.dev
        if not v.ready or not v.lora:
            return self.say(f"{v.who} の設定を読めていません")
        on = not v.lora.tx_enabled
        if on and not L.all_ok(v.rules()):
            return self.say("条件に合うまでオンにできません", 4)
        if self.ask(f"{v.who} の送信を{'オン' if on else 'オフ'}にしますか?",
                    "位置や電池の知らせも電波に出ます" if on else "受信はそのまま続きます",
                    *(["認証に合うアンテナ (付属品など) を付けていますか"] if on and v.hw != 7 else [])):
            self.say(self.mgr.set_tx(on) or "書き込みました。機器が再起動することがあります", 4)
        return None

    # ---- テスト送信: 番号つきの文を間をあけて送る。相手の画面で RSSI を見比べるため
    def toggle_test(self):
        if self.test:
            self.test = None
            return self.say("テスト送信を止めました")
        if self.sweep:
            return self.say("経路の自動を止めてからにしてください")
        why = self.dev.tx_block()
        if why:
            return self.say(why, 4)
        tag = chr(65 + self.test_no % 26)
        if self.ask(f"テスト送信を{TEST_N}通しますか?", f"テスト{tag}1〜{tag}{TEST_N} を{TEST_GAP}秒おきに電波に出します",
                    f"宛先: {self.dev.channel_name(self.last_ch)}   止める時は STATUS で T"):
            self.test_no += 1
            self.test = {"tag": tag, "n": 0, "next": 0.0}
        return None

    def sweep_word(self):
        q = self.sweep
        if q["tag"]:
            return f"{q['tag']} {q['n']}/{q['max']}"
        return f"自動 {q['n']}回" + ("" if self.dev.here() else " 測位待ち")

    def toggle_sweep(self, num, tag=""):
        """経路を続けて調べる。tag なし = 歩いて、動くたびに。tag あり = その場で5回"""
        if self.sweep:
            self.sweep = None
            return self.say("自動を止めました")
        if self.test:
            return self.say("テスト送信が終わってからにしてください")
        why = self.dev.tx_block()
        if why:
            return self.say(why, 4)
        name = self.dev.name(num)[:12]
        if tag:
            ok = self.ask(f"{tag}: {name} へ{SWEEP_FIX}回はかりますか?", f"約{SWEEP_FIX * (L.TRACE_GAP + 1) / 60:.0f}分。終わるまで動かさないでください",
                          "相手も電波を出します。どちらも認証に合うアンテナで")
        else:
            ok = self.ask(f"歩きながら {name} を調べますか?", f"{SWEEP_MOVE}m 動くごとに電波を出します (最短{SWEEP_SEC}秒、{SWEEP_MAX}回まで)",
                          "相手も電波を出します。もう一度 A で止まります")
        if ok:
            self.sweep = {"num": num, "tag": tag, "n": 0, "max": SWEEP_FIX if tag else SWEEP_MAX, "next": 0.0, "at": None, "bad": 0.0}
            if not tag and not self.dev.track.on:
                self.say("GPS の画面で L を押すと、アプリを閉じても残ります", 4)
        return None

    def sweep_tick(self, now):
        q, v = self.sweep, self.dev
        v.trace_tick(now)
        if not q or now < q["next"] or v.trace_busy(now):
            return
        if q["n"] >= q["max"]:                                   # 最後の返事まで待ってから終わる
            self.sweep = None
            return self.say(f"{q['tag'] or '自動'}: {q['n']}回 終わりました", 5)
        if v.over(part=0.8):
            self.sweep = None
            return self.say("自動を止めました: 1時間の目安の8割に届きました", 6)
        why = v.tx_block()
        if why:                                                  # 一時的な切断は待つ
            q["bad"] = q["bad"] or now
            if now - q["bad"] > 180:
                self.sweep = None
                self.say(f"自動を止めました: {why}", 6)
            return
        q["bad"] = 0.0
        if not q["tag"]:
            me = v.here(now)
            if not me or (q["at"] and G.distance(q["at"], me[0]) < SWEEP_MOVE):
                return
            q["at"] = me[0]
        why = self.mgr.trace(q["num"], q["tag"])
        if why:
            self.sweep = None
            return self.say(f"自動を止めました: {why}", 6)
        q["n"], q["next"] = q["n"] + 1, now + (0 if q["tag"] else SWEEP_SEC)

    def tick(self):
        q, now = self.test, time.time()
        self.sweep_tick(now)
        if not q or now < q["next"] or now - self.dev.last_send < L.SEND_GAP:
            return
        # 返事を求めない = 自動の送り直しがなく、1つの番号が1回だけ電波に出る
        why = self.mgr.send_text(f"テスト{q['tag']}{q['n'] + 1}", self.last_ch, want_ack=False, auto=True)
        if why:
            self.test = None
            self.say(f"テスト送信を止めました: {why}", 5)
            return
        me = self.dev.here(now)
        if me:
            self.dev.track.tx(now, f"テスト{q['tag']}{q['n'] + 1}", *me)
        q["n"], q["next"] = q["n"] + 1, now + TEST_GAP
        if q["n"] >= TEST_N:
            self.test = None
            self.say(f"テスト{q['tag']} を{TEST_N}通 渡しました。相手の RSSI を見てください", 5)
        else:
            self.say(f"テスト{q['tag']}{q['n']} を渡しました ({q['n']}/{TEST_N})")

    # ---- 位置
    def toggle_track(self):
        k = self.dev.track
        if k.on:
            k.on = False
            self.say(f"記録を止めました ({k.count}件)")
        elif self.ask("位置と RSSI を記録しますか?", "聞こえた電波を、いた場所と一緒に残します", "CardputerZero の中だけ。電波には出しません"):
            k.on, k.count, k.err = True, 0, ""
            self.say("記録を始めました。測位している間だけ残ります", 4)
        if not self.sim:
            save_json(CFG + "/gps.json", {"track": k.on})

    def set_spot(self, num, pos):
        try:
            self.dev.spots.set(num, pos)
            self.say(f"{self.dev.name(num)} の場所を{'登録しました' if pos else '消しました'}")
        except OSError as e:
            self.say(f"保存できません: {e.strerror}", 4)

    def power_off(self):
        if self.dev.hw not in (None, 7):
            return self.say(self.mgr.power_off(), 5)
        if self.dev.state()[0] != "ok":
            return self.say("T-Echo とつながっていません")
        if self.ask("T-Echo の電源を切りますか?", "受信も止まります", "入れる時は T-Echo の横のボタンを1回押します"):
            self.test = self.sweep = None
            self.say(self.mgr.power_off() or "電源を切っています…", 6)
        return None

    def save_link(self, kind, addr, name=""):
        if kind == "ble":
            self.known = ([(addr, name or addr)] + [x for x in self.known if x[0] != addr])[:4]
        self.test = self.sweep = None
        self.was_ok = self.alarmed = False                       # 自分でつなぎ替えた時は、切断の音を鳴らさない
        if not self.sim:
            save_json(CFG + "/link.json", {"kind": kind, "addr": addr, "known": self.known})

    # ---- 音
    def change_sound(self):
        k = self.sound
        k.level = (k.level + 1) % len(he_sound.LEVELS)
        k.play("msg")
        self.say(f"お知らせの音: {k.word}" + ("" if k.cmd or not k.level else " (鳴らす道具がありません)"))
        if not self.sim:
            save_json(CFG + "/sound.json", {"level": k.level})

    def ring(self, now=None):
        """画面を見ていなくても分かるように: 文が届いた / 応答なし・切断 / 戻った / 電池が少ない"""
        now, v = now or time.time(), self.dev
        st = v.state(now)[0]
        if v.powered_off:                                        # 自分で切った
            self.was_ok = self.alarmed = False
            self.gone_at = 0.0
        elif st == "ok":
            if self.alarmed:
                self.sound.play("back")
            self.was_ok, self.alarmed, self.gone_at = True, False, 0.0
        elif self.was_ok and not self.alarmed:
            if st != "dead":
                self.gone_at = self.gone_at or now               # 一瞬の切断はつなぎ直すので、少し待つ
            if st == "dead" or (st in ("off", "load") and now - self.gone_at > GONE_SEC):
                self.alarmed = True
                self.sound.play("dead")
                if st != "dead":
                    self.say(f"{v.who} との接続が切れています", 6)
        if v.arrived != self.arrived:
            self.arrived = v.arrived
            self.sound.play("msg")
        low = v.alarm == "low"
        if low and not self.lowed:
            self.sound.play("low")
        self.lowed = low

    def open(self, name, **kw):
        self.sel = next(i for i, m in enumerate(MODS) if m[0] == name)
        self.view = VIEWS[name](self, **kw)

    def on_key(self, kind, val):
        if self.view is not None:
            if self.view.key(kind, val) == "back":
                self.view.leave()
                self.view = None
            return None
        if val == "ESC":
            return "quit" if self.ask("HEXA ECHO を終了しますか?", "機器はそのまま動き続けます") else None
        if val == "ENTER":
            self.open(MODS[self.sel][0])
        elif kind == "ACT":
            self.move(val)
        elif val in ("m", "M"):
            self.change_sound()
        elif val in "1234567":
            self.open(MODS[int(val) - 1][0])
        return None

    def run(self):
        self.keys.flush(0.4)
        last, rev, prev, off = 0.0, -1, None, False
        while True:
            now = time.time()
            st = self.dev.state()[0]
            if prev == "ok" and st == "dead":
                self.say(f"{self.dev.who} から応答がありません", 6)
                self.dev.log("bad", "応答がなくなりました")
            elif prev == "dead" and st == "ok":
                self.say(f"{self.dev.who} が戻りました")
            if self.dev.powered_off and not off:
                self.say("T-Echo の電源が切れました", 6)
            off = self.dev.powered_off
            if st in ("ok", "dead"):
                prev = st
            self.tick()
            self.ring(now)
            fast = 0.25 if st == "ok" and (self.view is None or isinstance(self.view, (StatusView, GpsView))) else 0.5
            if isinstance(self.view, GpsView) and self.view.fast():
                fast = 0.08
            if (self.dev.rev != rev and now - last > 0.12) or now - last > fast:
                rev, last = self.dev.rev, now
                self.fb.show(self.frame())
            ev = self.keys.poll(0.05)
            if not (self.view is not None and self.view.typing):
                ev = nav(ev)
            for kind, val in ev:
                last = 0.0
                if self.on_key(kind, val) == "quit":
                    return


def others(proc="/proc"):
    """裏に残っている、ほかの HEXA ECHO の番号"""
    out = []
    for p in os.listdir(proc):
        if p.isdigit() and int(p) != os.getpid():
            try:
                arg = open(f"{proc}/{p}/cmdline", "rb").read().decode("utf-8", "replace").split("\0")
            except OSError:
                continue
            if "python" in os.path.basename(arg[0]) and any(os.path.basename(x) == "hexaecho.py" for x in arg[1:3]) and "--probe" not in arg:
                out.append(int(p))
    return out


def take_over(wait=6):
    """2つ動くと1台の機器を取り合い、互いに切り合う。先にいる方を終わらせてから始める。だめなら False"""
    old = others()
    if not old:
        return True
    print(f"{time.strftime('%F %T')} 前の HEXA ECHO を終わらせます: {old}", flush=True)
    for sig, sec in ((signal.SIGTERM, wait), (signal.SIGKILL, 2)):
        for p in old:
            try:
                os.kill(p, signal.SIGCONT)
                os.kill(p, sig)
            except ProcessLookupError:
                pass
            except PermissionError:
                print(f"終わらせられません。sudo kill {p} を試してください", flush=True)
                return False
        end = time.time() + sec
        while time.time() < end:
            if not set(others()) & set(old):
                time.sleep(1)                                  # 前の方の後始末 (ランチャーの再開) が済んでから
                return True
            time.sleep(0.1)
    return False


def main():
    ap = argparse.ArgumentParser(description="HEXA ECHO")
    ap.add_argument("--probe", action="store_true", help="準備の確認だけ")
    ap.add_argument("--check-font", action="store_true")
    ap.add_argument("--port", help="USB のポートを直接指定 (例 /dev/ttyACM0)")
    ap.add_argument("--ble", help="Bluetooth のアドレスを直接指定")
    ap.add_argument("--debug-keys", action="store_true")
    a = ap.parse_args()
    if a.check_font:
        return 0 if find_font(12)[1] else 1
    if a.probe:
        print("USB:", ", ".join(f"{p} ({n})" for p, n in L.usb_ports()) or "見つかりません")
        try:
            import bleak  # noqa: F401
            print("BLE: bleak あり")
        except ImportError:
            print("BLE: bleak なし (USB だけ使えます)")
        try:
            clip_latest()
            print("HEXA CLIP: つながります")
        except (OSError, ValueError):
            print("HEXA CLIP: つながりません (無くても使えます)")
        print("フォント:", find_font(12)[1])
        return 0
    if not take_over():
        return 1
    ln = load_json(CFG + "/link.json", {})
    target = (("usb", a.port) if a.port else ("ble", a.ble) if a.ble else
              (ln["kind"], ln.get("addr")) if ln.get("kind") in ("auto", "usb", "ble") else ("auto", None))
    dev = L.Device(DATA + "/messages.json")
    dev.track, dev.spots = G.Track(DATA + "/track"), G.Spots(CFG + "/spots.json")
    dev.batt.folder = DATA + "/batt"
    dev.marks.extend(dev.track.marks())
    dev.track.on = bool(load_json(CFG + "/gps.json", {}).get("track"))
    mgr = L.Manager(dev, target)
    keys = Keys(find_keyboard(), debug=a.debug_keys)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    fb = None
    try:
        signal_launcher(signal.SIGSTOP)
        fb = FrameBuffer()
        mgr.start()
        App(fb, keys, dev, mgr).run()
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        mgr.stop()
        mgr.join(3)
        keys.close()
        if fb:
            fb.clear()
        signal_launcher(signal.SIGCONT)


if __name__ == "__main__":
    sys.exit(main())
