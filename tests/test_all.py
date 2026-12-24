"""python3 tests/test_all.py [画面を書き出すフォルダ]"""
import os
import random
import signal
import sys
import tempfile
import time

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")]
import fake_techo as F  # noqa: E402
import he_kana  # noqa: E402
import he_link as L  # noqa: E402
import he_proto as P  # noqa: E402
import hexaecho as H  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else None
n_ok = n_ng = 0
signal.alarm(400)                                   # 止まったら終わらせる


def t(name, cond, info=""):
    global n_ok, n_ng
    n_ok, n_ng = n_ok + bool(cond), n_ng + (not cond)
    print("ok " if cond else "NG ", name, "" if cond else info)


def until(fn, sec=5):
    end = time.time() + sec
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


# ---- かな
for src, want in (("tadaima", "ただいま"), ("gakkou", "がっこう"), ("konnichiha", "こんいちは"), ("konnnichiha", "こんにちは"), ("shashin", "しゃしん"),
                  ("ra-men,", "らーめん、"), ("kyouhasamuine.", "きょうはさむいね。"), ("hon'ya", "ほんや"), ("jikan", "じかん"), ("matcha", "まっちゃ"),
                  ("denpou", "でんぽう"), ("xtu", "っ"), ("12ji", "12じ")):
    i = he_kana.Input()
    for c in src:
        i.key(c)
    got = i.value()
    if src == "konnichiha":
        print("   参考:", src, "→", got)
        continue
    t(f"かな {src}", got == want, got)

# ---- 枠と乱れた入力
df = P.Deframer()
got = []
stream = b"boot\r\n\x94" + P.frame(b"abc") + b"\x94\x94\xc3\xff\xff" + P.frame(b"xyz") + b"tail"
for b in stream:
    got += df.feed(bytes([b]))
t("枠: 1バイトずつ・偽の先頭", got == [b"abc", b"xyz"], got)
dv = L.Device()
rnd = random.Random(1)
for _ in range(3000):
    dv.handle(bytes(rnd.randrange(256) for _ in range(rnd.randrange(60))))
base = P.enc(2, P.enc(1, 5, "x") + P.enc(4, P.enc(1, 67) + P.enc(2, P.enc(2, P.enc(1, 50) + P.enc(2, 3.9, "f")))))
err = None
try:
    for _ in range(6000):
        b = bytearray(base)
        for _ in range(rnd.randrange(1, 4)):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        dv.handle(bytes(b))
except Exception as e:
    err = repr(e)
t("壊れたデータで落ちない", err is None, err)

# ---- 送信時間 (Semtech の式。SF9/125k 51バイト プリアンブル8 = 328.7ms が公開の計算機と一致)
t("送信時間", abs(P.airtime_ms(51, 125, 9, 5, 8) - 328.7) < 1.0, P.airtime_ms(51, 125, 9, 5, 8))

# ---- 判定
fine = P.Lora(F.lora())
t("判定: 合う", L.all_ok(L.check(7, "2.8.4.x", fine)))
for name, hw, fw, lo in (("LongFast", 7, "2.8.4", F.lora(preset=0)), ("13dBm", 7, "2.8.4", F.lora(dbm=13)), ("出力未指定", 7, "2.8.4", F.lora(dbm=0)),
                         ("スロット自動", 7, "2.8.4", F.lora(slot=0)), ("古い版", 7, "2.8.2", F.lora()), ("別の機種", 112, "2.8.4", F.lora()),
                         ("周波数ずらし", 7, "2.8.4", F.lora(extra=P.enc(6, 0.1, "f"))), ("周波数直接指定が違う", 7, "2.8.4", F.lora(extra=P.enc(14, 922.0, "f")))):
    t(f"判定: {name} は不可", not L.all_ok(L.check(hw, fw, P.Lora(lo))))
t("判定: 古い版でも923.0を直接指定なら可", L.all_ok(L.check(7, "2.8.2", P.Lora(F.lora(slot=0, extra=P.enc(14, 923.0, "f"))))))
raw = F.lora(preset=0, slot=0, dbm=13, extra=P.enc(105, 1) + P.enc(250, b"mirai"))
lo = P.Lora(P.Lora(raw).changed(preset=10, slot=13, tx_power=4, tx_enabled=False))
t("設定の書き戻し: 指定だけ変わる", (lo.preset, lo.slot, lo.tx_power, lo.tx_enabled, lo.region, lo.hop_limit) == (10, 13, 4, False, 5, 3))
t("設定の書き戻し: 知らない項目が残る", P.parse(lo.raw).get(250) == b"mirai" and P.parse(lo.raw).get(105) == 1 and P.parse(lo.raw).get(13) == 1)

# ---- 通し (本物の SerialLink を擬似端末につなぐ)
L.HEARTBEAT_SEC = 0.5
L.STATS_SEC = 0.5
L.SEND_GAP = 0
tmp = tempfile.mkdtemp()
cur = [F.FakeTEcho()]
cur[0].start()
dev = L.Device(tmp + "/m.json")
mgr = L.Manager(dev, ports=lambda: [(cur[0].path, "T-Echo")] if cur[0] and cur[0].alive else [])
mgr.start()
t("接続して設定を読む", until(lambda: dev.ready and dev.level == 78 and dev.stats))
t("名前・版・機種", dev.name(F.P1) == "HEXA P1 屋根" and dev.fw.startswith("2.8.4") and dev.hw == 7)
t("チャンネル名", dev.channel_name(0) == "LiteFast" and dev.channel_name(1) == "HEXA-RADIO", dev.channels)
t("鼓動に返事", until(lambda: cur[0].beats >= 2) and dev.state()[0] == "ok")
cur[0].pkt(F.P1, 1, "おかえり。きょうは寒いね".encode(), ch=1)
t("受信と未読", until(lambda: dev.unread == 1) and dev.messages[-1]["text"].startswith("おかえり") and dev.messages[-1]["hops"] == 0)


class FB:
    img = None

    def show(self, img):
        self.img = img


class Keys:
    q = []

    def poll(self, _t=0):
        r, Keys.q = Keys.q[:1], Keys.q[1:]
        return r

    def flush(self, _s=0):
        pass


app = H.App(FB(), Keys(), dev, mgr, sim=True)
app.phrases = H.PHRASES
app.clip = lambda: "本日の土山は雪。峠道は凍結注意"
app.scan = lambda: [("AA:BB:CC:DD:EE:FF", "GMCE_1cea", -58)]
app.paired = lambda: []
shots = []


def snap(name):
    im = app.frame()
    shots.append((name, im.copy()))


def press(*ks):
    for k in ks:
        for kind, val in ([("ACT", k)] if len(k) > 1 else [("CHAR", k)]):
            app.on_key(kind, val)


def typ(s):
    for c in s:
        app.on_key("CHAR", c)


now = time.time()
for i in range(29):
    dev.beats.appendleft((now - 5 - i * 10, "dev"))
for x in (40, 95, 170, 260):
    dev.beats.append((now - x, "rx"))
dev.beats.append((now - 120, "tx"))
snap("home")
press("1"); snap("status")
t("雑音: 静か", dev.noise() == (-104, "ok", "静か"), dev.noise())
cur[0].noise = -77
t("雑音は聞き直して更新", until(lambda: dev.noise()[0] == -77) and dev.noise()[1] == "bad" and cur[0].asked >= 1)
snap("status_noisy"); press("ESC", "3"); snap("send_noisy"); press("ESC")
cur[0].noise = -88
t("雑音: やや多い", until(lambda: dev.noise()[1] == "warn"))
cur[0].noise = 0
t("雑音: 測れていない時は出さない", until(lambda: dev.noise() is None))
cur[0].noise = -104; until(lambda: dev.noise())
t("雑音を聞いても電波には出ない", not cur[0].got)
press("3"); snap("send_empty")
typ("tadaima.ky"); snap("send_typing")
press("BS", "BS", "RIGHT", "ENTER"); snap("send_confirm")
t("確認を出してからでないと送らない", app.view.confirm and not any(g[0] == 1 for g in cur[0].got))
press("ENTER")
t("送信が届く", until(lambda: any(g[0] == 1 for g in cur[0].got)))
g = [x for x in cur[0].got if x[0] == 1][-1]
t("文・宛先・全員宛", g[1].decode() == "ただいま。" and g[2] == 1 and g[3][2] == P.BROADCAST, g)
t("中継の確認", until(lambda: dev.messages[-1]["state"] == "relayed"))
app.toast = ("", 0)
snap("inbox"); press("DOWN", "ENTER"); snap("inbox_full"); press("ESC", "ESC")
press("4"); snap("nodes"); press("ESC", "5"); snap("check_ok"); press("ESC")
press("3", "DOWN"); t("CLIP から入る", app.draft.text.startswith("本日の土山")); app.toast = ("", 0); snap("send_clip")
app.draft.set("あ" * 67); press("ENTER"); t("長すぎは確認に進まない", not app.view.confirm); app.draft.set(""); press("ESC")
t("長すぎを送信側でも拒む", mgr.send_text("あ" * 67) is not None)

# テスト送信
H.TEST_GAP = 0.4
base = len(cur[0].got)
Keys.q = [("ACT", "ESC")]
press("1", "t"); app.tick()
t("テスト: やめるなら送らない", app.test is None and len(cur[0].got) == base)
Keys.q = [("ACT", "ENTER")]
press("t"); app.tick(); app.toast = ("", 0); snap("status_test")
app.tick()
t("テスト: 間をあける", app.test and app.test["n"] == 1)
t("テスト: 3通で終わる", until(lambda: app.tick() or app.test is None))
until(lambda: len(cur[0].got) == base + 3)
g = cur[0].got[base:]
t("テスト: 番号つきで1回ずつ・返事を求めない", [x[1].decode() for x in g] == ["テストA1", "テストA2", "テストA3"] and not any(x[3].get(10) for x in g), g)
Keys.q = [("ACT", "ENTER")]
press("t"); app.tick(); press("t"); time.sleep(0.5); app.tick()
t("テスト: 2回目は B、途中で止まる", cur[0].got[-1][1].decode() == "テストB1" and len(cur[0].got) == base + 4)
press("ESC")

# 送信オフ
Keys.q = [("ACT", "ENTER")]
press("5", "o")
t("送信オフを書き込む", until(lambda: not P.Lora(cur[0].lora).tx_enabled))
t("オフを読み直して反映", until(lambda: dev.ready and dev.lora and not dev.lora.tx_enabled, 8))
t("オフなら送れない", mgr.send_text("x") == "T-Echo の送信がオフ", mgr.send_text("x"))
app.toast = ("", 0); snap("check_off"); press("ESC", "1", "t")
t("送信オフではテストを始めない", app.test is None and "オフ" in app.toast[0], app.toast)
press("ESC")

# 応答なし
cur[0].mute = True
L.ALIVE_SEC, L.WAIT_SEC = 1.0, 2.0
t("黙ると応答待ち", until(lambda: dev.state()[0] == "wait"))
t("黙り続けると応答なし", until(lambda: dev.state()[0] == "dead"))
t("応答なしの間は送れない", "応答なし" in (mgr.send_text("x") or ""))
snap("home_dead")
cur[0].mute = False
t("戻れば動作中", until(lambda: dev.state()[0] == "ok"))
L.ALIVE_SEC, L.WAIT_SEC = 25, 60

# 抜き差し → 条件外の T-Echo
old, cur[0] = cur[0], None
old.unplug()
t("抜くと未接続", until(lambda: dev.state()[0] == "off"))
app.toast = ("", 0); snap("home_off")
cur[0] = F.FakeTEcho(lora_raw=F.lora(preset=0, slot=0, dbm=0), level=101)
cur[0].start()
t("挿すと自動でつながる", until(lambda: dev.ready, 8))
t("給電中は電圧から残量を見積もる", dev.level == 101 and dev.charge_est() == 31, (dev.volt, dev.charge_est()))
t("見積もりの端", [L.volt_pct(x) for x in (None, 0.0, 2.9, 3.1, 3.72, 4.19, 4.3)] == [None, None, 0, 0, 50, 100, 100])
t("条件外で送信オンを見つける", dev.leaking())
t("条件外は送れない", (mgr.send_text("x") or "").startswith("条件外"), mgr.send_text("x"))
t("条件外では何も電波に出していない", not any(g[0] == 1 for g in cur[0].got))
snap("home_leak"); press("5"); snap("check_ng")
Keys.q = [("ACT", "ESC")]
press("a"); time.sleep(0.3)
t("やめるなら書かない", not cur[0].got)
Keys.q = [("ACT", "ENTER")]
press("a"); app.toast = ("", 0)
t("条件に合わせる", until(lambda: L.all_ok(dev.rules()), 8), dev.rules())
press("ESC", "6", "b"); until(lambda: not app.view.busy); app.toast = ("", 0); snap("link"); press("ESC")

# 古い版では自動で直さない
old, cur[0] = cur[0], None
old.unplug(); until(lambda: dev.state()[0] == "off")
cur[0] = F.FakeTEcho(lora_raw=F.lora(preset=0, slot=0, dbm=0), fw="2.8.2.d5f1619", relay=False)
cur[0].start(); until(lambda: dev.ready, 8)
t("古い版は書き換えない", mgr.fix_lora() is not None and not cur[0].got)
t("条件外で送信オンにできない", mgr.set_tx(True) is not None)
t("送信オフは古い版でもできる", mgr.set_tx(False) is None and until(lambda: cur[0].got))

# 電源を切る
Keys.q = [("ACT", "ESC")]
app.view = None; press("1", "p"); time.sleep(0.3)
t("電源: やめるなら切らない", cur[0].alive and not dev.off_req)
Keys.q = [("ACT", "ENTER")]
press("p")
t("電源を切る", until(lambda: dev.powered_off and dev.state()[1] == "電源オフ") and not cur[0].alive, dev.state())
time.sleep(2.3)
t("つなぎ直しを試しても 電源オフ のまま", dev.state()[1] == "電源オフ" and dev.link_msg == "電源を切りました", (dev.state(), dev.link_msg))
app.toast = ("", 0); snap("status_off"); press("ESC"); snap("home_poweroff"); press("1", "p")
t("切れている時は指示しない", "つながって" in app.toast[0])
cur[0] = F.FakeTEcho(); cur[0].start()
t("入れ直すと戻る", until(lambda: dev.ready and dev.state()[0] == "ok", 8) and not dev.powered_off)
L.OFF_SEC = 0.3
dev.off_req = time.time()
t("切れなければ知らせる", until(lambda: dev.events[-1][2] == "電源が切れていません", 3))
L.OFF_SEC = 40
old, cur[0] = cur[0], None
old.unplug()
t("ただ抜いた時は 未接続", until(lambda: dev.state()[0] == "off") and dev.state()[1] == "未接続")
cur[0] = F.FakeTEcho(); cur[0].start(); until(lambda: dev.ready, 8)
app.view = None
d2 = L.Device(tmp + "/m.json")
t("文は保存される", len(d2.messages) == len(dev.messages) and len(d2.messages) >= 2)

# ---- GPS (座標は実在の場所と関係のない、東京駅のあたり)
import he_gps as G  # noqa: E402
HERE, NORTH = (35.6812, 139.7671), (35.6902, 139.7671)
t("距離と方角", abs(G.distance(HERE, NORTH) - 1000.8) < 2 and G.way(G.bearing(HERE, NORTH)) == "北" and G.way(G.bearing(NORTH, HERE)) == "南"
  and [G.way(x) for x in (359, 22, 23, 90, 225, 337)] == ["北", "北", "北東", "東", "南西", "北西"])
t("粗い位置の目安", G.coarse(32) == 0 and 300 < G.coarse(16) < 400, G.coarse(16))
tr = tmp + "/track"
dev.track, dev.spots = G.Track(tr), G.Spots(tmp + "/spots.json")
app.view, app.toast = None, ("", 0)
press("7")
t("GPS: 測位前", dev.gps_state()[1] == "測位待ち" and dev.here() is None, dev.gps_state()); snap("gps_wait")
press("b"); t("測位前は場所を登録しない", not dev.spots.d and "測位" in app.toast[0])
cur[0].position(*HERE, 180, sats=0); time.sleep(0.2)
t("保存された位置は 測位OK にしない", dev.gps_state()[1] == "測位待ち" and dev.gps and dev.here() is None)
cur[0].position(*HERE, 182, sats=9)
t("GPS: 測位OK", until(lambda: dev.gps_state()[1] == "測位OK") and dev.gps["sats"] == 9 and dev.gps["alt"] == 182 and dev.here())
cur[0].position(*NORTH, 90, src=F.P1, bits=16)
t("相手の粗い位置", until(lambda: dev.spot(F.P1)) and 300 < dev.spot(F.P1)[1] < 400)
app.toast = ("", 0); snap("gps_hidden"); press("v"); snap("gps_shown"); press("v")
cur[0].pkt(F.P1, P.PORT_TEXT, "記録前"); time.sleep(0.2)
t("記録は頼むまで残さない", not os.path.exists(tr))
Keys.q = [("ACT", "ESC")]; press("l"); t("記録: やめるなら始めない", not dev.track.on)
Keys.q = [("ACT", "ENTER")]; press("l"); t("記録を始める", dev.track.on)
app.view.pick = F.P1
Keys.q = [("ACT", "ENTER")]; press("b")
t("いまの場所を相手の場所に", dev.spot(F.P1)[2] and G.distance(dev.spot(F.P1)[0], HERE) < 1 and G.Spots(tmp + "/spots.json").d == dev.spots.d)
cur[0].position(35.6812, 139.7771, 60, sats=7); until(lambda: dev.gps["sats"] == 7)
cur[0].pkt(F.P1, P.PORT_TEXT, "きこえた", rssi=-88, snr=5.5); cur[0].pkt(F.C6L, P.PORT_TEXT, "中継", rssi=-90, hop=(3, 2))
t("記録される", until(lambda: dev.track.count == 2), (dev.track.count, dev.track.err))
app.toast = ("", 0); snap("gps_rec")
fs = sorted(os.listdir(tr)); body = open(tr + "/" + [f for f in fs if f"{F.P1:08x}" in f][0], encoding="utf-8").read()
ln = body.splitlines(); row = dict(zip(ln[0].split(","), ln[-1].split(",")))
t("相手ごとのファイル", len(fs) == 2 and ln[1].startswith("# base,35.6812"), fs)
t("中身", row["node"] == f"!{F.P1:08x}" and row["direct"] == "1" and row["rssi"] == "-88" and row["loc"] == "位置" and row["lon"].startswith("139.7771")
  and 890 < float(row["dist"]) < 920 and "きこえた" not in body, row)
t("自分だけ読める", os.stat(tr + "/" + fs[0]).st_mode & 0o77 == 0 and os.stat(tr).st_mode & 0o77 == 0)
H.TEST_GAP = 0.5
Keys.q = [("ACT", "ENTER")]; press("t")
t("GPS 画面からテスト送信", until(lambda: (app.tick(), app.test is None)[1], 12))
H.TEST_GAP = 20
txf = [f for f in os.listdir(tr) if f.endswith("_tx.csv")]
t("送った場所も残る", txf and len(open(tr + "/" + txf[0], encoding="utf-8").read().splitlines()) == 4)
c0 = dev.track.count
cur[0].position(35.6812, 139.7771, 60, sats=0)
t("見失ったら分かる", until(lambda: dev.gps_state()[1] == "見失った") and dev.here() is None)
cur[0].pkt(F.P1, P.PORT_TEXT, "x"); time.sleep(0.2)
t("測位していない時は残さない", dev.track.count == c0); app.toast = ("", 0); snap("gps_lost")
press("l"); t("記録を止める", not dev.track.on)
Keys.q = [("ACT", "ENTER")]; app.view.pick = F.P1; press("b"); t("登録を消す", not dev.spots.d)
dev.gps_mode = 0; t("GPS オフ", dev.gps_state()[1] == "GPS オフ"); dev.gps_mode = 2; t("GPS なし", dev.gps_state()[1] == "GPS なし"); dev.gps_mode = 1
press("ESC"); app.sel = 0; seen = set()
for _ in range(7):
    press("TAB"); seen.add(app.sel)
press("RIGHT", "RIGHT", "RIGHT", "RIGHT"); a_ = app.sel; press("DOWN"); b_ = app.sel; press("UP")
t("ホームの7つを行き来", len(seen) == 7 and a_ == 0 and b_ == 4 and app.sel == 0, (seen, a_, b_, app.sel))

# ---- 機種ごとの条件
lr = lambda p: P.Lora(F.lora(dbm=p))
lim = {hw: max(p for p in range(1, 21) if L.all_ok(L.check(hw, "2.8.4.x", lr(p)))) for hw in L.RULES}
t("出力の上限は機種ごと", lim == {7: 4, 95: 10, 111: 6}, lim)
t("出力の未指定はどれも不可", not any(L.all_ok(L.check(hw, "2.8.4.x", lr(0))) for hw in L.RULES))

# ---- 電池の推移
import he_batt as B  # noqa: E402
bh, T0 = B.History(tmp + "/batt"), time.time() - 5 * 3600
bh.use(0x55, time.time())
for i in range(120):
    bh.add(T0 + i * 60, 101, 4.1)
for i in range(180):
    bh.add(T0 + 7200 + i * 60, int(90 - i / 15), 3.95)      # 1時間に4%
tn = T0 + 7200 + 179 * 60
t("減り方と残り", abs(bh.rate(tn)[0] + 4) < 0.15 and 18 < bh.left(tn) < 21, (bh.rate(tn), bh.left(tn)))
b2 = B.History(tmp + "/batt"); b2.use(0x55, time.time())
t("推移は保存される", len(b2.pts) == 300 and abs(b2.left(tn) - bh.left(tn)) < 0.1, len(b2.pts))
t("古い値では見積もらない", bh.left(tn + 1200) is None)
b2.use(0x66, time.time()); t("機器ごとに別", len(b2.pts) == 0)
b3 = B.History(); b3.num = 1
for i in range(60):
    b3.add(T0 + i * 60, 50 + i // 10, 3.8)
t("ソーラーで増えている", b3.rate(T0 + 3540)[0] > 4 and b3.left(T0 + 3540) is None)

# ---- 音
import he_sound as SN  # noqa: E402
k = SN.Sound(2, ["false"])
t("音を出しても止まらない", k.play("msg") and until(k.failed) and SN.Sound(0, ["true"]).play("msg") is False and SN.Sound(2, ["/no/such"]).play("low") is False)
import wave  # noqa: E402
w_ = wave.open(k._file("dead")); t("WAV", w_.getframerate() == 22050 and 0.8 < w_.getnframes() / 22050 < 1.1)
app.sound.played, app.view = [], None
app.ring(); app.sound.played.clear()
cur[0].pkt(F.P1, 1, "音".encode(), pid=4242); until(lambda: dev.arrived != app.arrived); app.ring(); app.ring()
t("文が届いたら1回鳴る", app.sound.played == ["msg"], app.sound.played)
n0 = len(dev.messages); cur[0].pkt(F.P1, 1, "音".encode(), pid=4242); time.sleep(0.2); app.ring()
t("同じ文は2度入れない", len(dev.messages) == n0 and app.sound.played == ["msg"])
app.sound.played.clear(); cur[0].mute = True; seen_ = dev.last_seen; dev.last_seen -= 70; app.ring(); app.ring()
t("応答なしは1回だけ鳴る", app.sound.played == ["dead"], app.sound.played)
cur[0].mute = False; until(lambda: dev.state()[0] == "ok"); app.ring()
t("戻ったら鳴る", app.sound.played == ["dead", "back"], app.sound.played)
press("m"); t("音の切り替え", app.sound.word == "大"); press("m"); t("音オフ", app.sound.word == "オフ" and "オフ" in app.toast[0]); press("m", "m")

# ---- P1 につなぎ替える
app.sound.played.clear()
old, cur[0] = cur[0], None
old.unplug(); until(lambda: dev.state()[0] == "off"); app.ring(); a0 = list(app.sound.played)
app.ring(time.time() + 25)
t("切断は少し待ってから鳴る", a0 == [] and app.sound.played == ["dead"], (a0, app.sound.played))
cur[0] = F.FakeTEcho(lora_raw=F.lora(dbm=13), hw=95, me=F.P1, level=64); cur[0].start()
t("P1 と分かる", until(lambda: dev.ready and dev.who == "P1" and dev.level == 64, 8), (dev.who, dev.hw))
t("P1: 13dBm は不可", [r[0] for r in dev.rules() if not r[1]] == ["出力"] and dev.tx_block() == "条件外: 出力", dev.rules())
t("P1: 前の機器の電池を混ぜない", dev.batt.num == F.P1 and all(p[1] == 64 for p in dev.batt.pts))
app.toast = ("", 0); press("5"); snap("p1_check")
Keys.q = [("ACT", "ENTER")]; press("a")
t("P1: 出力だけ安全な値に", until(lambda: L.all_ok(dev.rules()), 8) and dev.lora.tx_power == 4, dev.rules())
got = len(cur[0].got); press("ESC", "1", "p"); time.sleep(0.2)
t("P1 の電源は切らない", cur[0].alive and len(cur[0].got) == got and "切れません" in app.toast[0], app.toast)
app.toast = ("", 0); dev.batt.pts.extend((time.time() - 5 * 3600 + i * 60, 101 if i < 100 else int(82 - (i - 100) / 11), 4.0) for i in range(299))
dev.batt.pts = type(dev.batt.pts)(sorted(dev.batt.pts), maxlen=dev.batt.pts.maxlen)
press("b"); t("電池の画面", type(app.view) is H.BattView); snap("batt"); press("ESC"); t("STATUS に戻る", type(app.view) is H.StatusView); press("ESC")
app.save_link("ble", "AA:BB", "GMCP_b798"); app.save_link("ble", "CC:DD", "GTE_bc17"); app.save_link("ble", "AA:BB", "GMCP_b798")
press("6"); t("前につないだ機器が並ぶ", [x[2] for x in app.view.items() if x[0] == "ble"] == ["GMCP_b798", "GTE_bc17"]); snap("link_known"); press("ESC"); snap("home_p1")

# ---- レーダー
import he_radar as RD  # noqa: E402
R1 = RD.RINGS[1]
t("輪の目盛り", [round(RD.frac(m, R1), 2) for m in (0, 100, 500, 1000)] == [0, 0.32, 0.66, 1.0] and all(RD.frac(m + 1, R1) > RD.frac(m, R1) for m in range(0, 3000, 7)))
t("広さの自動", [RD.pick(m) for m in (0, 80, 400, 3000, 9e6)] == [1, 0, 1, 2, 4])
(x_, y_), ok_, m_, _ = RD.spot_xy(HERE, NORTH, RD.RINGS[2], 100, 100, 60)
t("北は上", abs(x_ - 100) < 0.1 and 40 < y_ < 80 and ok_)
(x_, y_), ok_, _, _ = RD.spot_xy(HERE, (35.6812, 139.9), R1, 100, 100, 60)
t("範囲の外は縁に", not ok_ and abs(x_ - 160) < 0.5 and abs(y_ - 100) < 0.5, (x_, y_))
cur[0].unplug(); cur[0] = F.FakeTEcho(); cur[0].start(); until(lambda: dev.ready and dev.who == "T-Echo", 8)
app.view, app.toast = None, ("", 0); press("7"); snap("radar_wait")
dev.spots.d = {F.P1: (35.6838, 139.7705), F.C6L: (35.6802, 139.7654)}
P0 = (35.6786, 139.7640)
for i in range(9):
    pos_ = (P0[0] + i * 0.00033, P0[1] + i * 0.00039 + (0.0004 if i % 3 == 1 else 0))
    n_ = len(dev.trail.pts); cur[0].position(*pos_, 41, sats=9, kmh=4, course=45); until(lambda: len(dev.trail.pts) > n_)
    if i not in (3, 4):
        r_ = dev.last_rf; cur[0].pkt(F.P1, 1, f"歩き{i}".encode(), rssi=-84 - i, snr=6); until(lambda: dev.last_rf != r_)
t("歩いた跡", len(dev.trail.pts) == 9 and [p[2] is None for p in dev.trail.pts] == [i in (3, 4) for i in range(9)], dev.trail.pts)
cur[0].position(pos_[0] + 0.00003, pos_[1], 41, sats=9, kmh=4, course=45); time.sleep(0.2)
t("揺れは跡にしない", len(dev.trail.pts) == 9)
t("進む向き", app.view.moving() is not None and abs(app.view.moving() - 45) < 0.01 and app.view.fast())
time.sleep(0.4); app.view.pick = F.P1; snap("radar")
cur[0].position(pos_[0], pos_[1], 41, sats=9, kmh=0, course=300); until(lambda: dev.gps["kmh"] == 0)
t("止まっている時は向きを出さない", app.view.moving() is None)
dev.nodes[F.C6L].update(rssi=-118, snr=-9.0, hops=0, heard=time.time())
t("弱い相手", app.view.look(dev.nodes[F.C6L], time.time())[1] and not app.view.look(dev.nodes[F.P1], time.time())[1])
press("DOWN"); press("RIGHT", "RIGHT"); t("広さを変える", app.view.zoom == 1); press("LEFT", "LEFT"); t("自動に戻る", app.view.zoom is None)
press("RIGHT"); app.toast = ("", 0); time.sleep(0.55 - time.time() % 0.5 if int(time.time() * 2) % 2 == 0 else 0); press("v"); snap("radar_near"); press("v", "LEFT")
press("TAB"); app.toast = ("", 0); snap("radar_table"); press("TAB")
t0 = time.time()
for _ in range(30):
    app.frame()
print(f"   参考: レーダー1枚 {(time.time() - t0) / 30 * 1000:.1f}ms")
cur[0].position(*pos_, 41, sats=0); until(lambda: dev.gps["lost"]); app.toast = ("", 0); snap("radar_lost"); press("ESC")
dev.spots.d = {}

app.paired = lambda: [("AA:BB", "GMCP_b798"), ("EE:FF", "NEW_1234")]
press("6"); t("ペアリング済みも並ぶ", until(lambda: [x[2] for x in app.view.items() if x[0] == "ble"] == ["GMCP_b798", "GTE_bc17", "NEW_1234"]), app.view.items()); press("ESC")
os.makedirs(tmp + "/bin"); open(tmp + "/bin/bluetoothctl", "w").write("#!/bin/sh\necho 'Device F7:C7:40:AC:B7:98 GMCP_b798'\necho 'Device 11:22:33:44:55:66 My Keyboard'\n")
os.chmod(tmp + "/bin/bluetoothctl", 0o755); os.environ["PATH"] = tmp + "/bin:" + os.environ["PATH"]
t("Meshtastic らしい物だけ拾う", L.ble_paired() == [("F7:C7:40:AC:B7:98", "GMCP_b798")], L.ble_paired())

# ---- v0.7: 画面
def th(name, cond, info=""):
    t(name, cond, info)


cur[0].unplug(); cur[0] = F.FakeTEcho(); cur[0].start(); until(lambda: dev.ready and dev.who == "T-Echo", 8)
app.view, app.toast, app.paired = None, ("", 0), lambda: []
now = time.time()
dev.noises.clear(); dev.noises.extend((now - 3500 + i * 30, -106 + (i * 7) % 9 + (30 if 60 < i < 72 else 0)) for i in range(116))
press("1", "n"); th("雑音の画面", type(app.view) is H.NoiseView); snap("noise"); press("ESC")
press("ENTER"); th("大きい文字", app.big); snap("status_big"); press("ESC"); snap("home_noise")
dev.messages.clear()
for i, (src, tx) in enumerate(((F.P1, "おはよう"), (F.C6L, "基地局です"), (F.P1, "雪がつもった"))):
    cur[0].pkt(src, 1, tx.encode()); until(lambda: len(dev.messages) == i + 1)
press("2"); snap("inbox_new"); th("新着を覚える", len(app.view.fresh) == 3 and dev.unread == 0)
press("DOWN"); m_ = app.view.at; cur[0].pkt(F.C6L, 1, "割り込み".encode()); until(lambda: len(dev.messages) == 4); app.frame()
th("届いても選んだ文がずれない", app.view.items()[app.view.sel] is m_ and app.view.sel == 2)
press("TAB"); snap("inbox_people"); g_ = app.view.groups()
th("相手ごと", [(x[0], x[3], x[4]) for x in g_] == [(F.C6L, 2, 2), (F.P1, 2, 2)], g_)
press("DOWN", "ENTER"); th("相手でしぼる", app.view.who == F.P1 and [m["text"] for m in app.view.items()] == ["雪がつもった", "おはよう"])
press("ESC"); th("ESC で相手の一覧へ", app.view and app.view.people); press("ESC"); th("もう一度でホーム", app.view is None)
press("2"); th("開き直せば新着の印は消える", not app.view.fresh); press("ESC")
app.draft.set(""); press("3"); app.draft.set("a" * 20); snap("send_short"); app.draft.set("あ" * 40); snap("send_long"); app.draft.set(""); press("ESC")
dev.lora and th("0.4秒の境目", dev.airtime(20) < 400 or dev.signed, dev.airtime(20))
dev.nodes[F.P1].update(rssi=-95, hops=0, heard=now - 3000); dev.nodes[F.C6L].update(rssi=-60, hops=0, heard=now - 4000)
dev.nodes[0x99] = {"name": "中継の人", "rssi": -30, "hops": 2, "heard": now, "snr": 9.0}
dev.spots.d = {F.P1: (35.6838, 139.7705), F.C6L: (35.70, 139.7654)}; cur[0].position(*HERE, 40, sats=8, kmh=0); until(lambda: dev.here())
press("4"); o_ = []
for i in range(3):
    o_.append([k for k, _ in app.view.items()]); snap(f"nodes{i}") if i else None; press("s")
th("並び替え", o_ == [[0x99, F.P1, F.C6L], [F.C6L, F.P1, 0x99], [F.P1, F.C6L, 0x99]] and app.sort == 0, o_); press("ESC")
press("7"); app.view.pick = F.P1; snap("gps_big"); press("ENTER"); th("大きい文字を戻す", not app.big); press("ESC")
dev.lora = P.Lora(F.lora(slot=0, dbm=10)); press("5"); snap("check_lamp"); press("ESC"); dev.lora = P.Lora(F.lora()); dev.spots.d = {}

# ---- 経路を調べる
import struct  # noqa: E402
packed = (lambda num, xs: P.enc(num, b"".join(P.varint(x & 0xFFFFFFFFFFFFFFFF) for x in xs)))
ids = (lambda num, xs: P.enc(num, b"".join(struct.pack("<I", x) for x in xs)))
t("経路の読み取り", P.route(ids(1, [F.C6L, 0xFFFFFFFF]) + packed(2, [12, -30, -128]) + packed(4, [-30])) == ([F.C6L, 0xFFFFFFFF], [3.0, -7.5, None], [], [-7.5]))
t("詰めない並びも読む", P.repeated(P.enc(2, 12) + P.enc(2, 8), 2) == [12, 8])
dev.traces.clear(); dev.last_send = dev.last_trace = 0; dev.nodes[F.P1]["ch"] = 1
dev.spots.d = {F.P1: (35.6838, 139.7705)}; dev.track.folder, dev.track.on, dev.track.count = tmp + "/track2", True, 0
app.sort = 2; press("4"); app.view.pick = F.P1; press("ENTER"); t("NODES から開く", type(app.view) is H.TraceView and app.view.num == F.P1); snap("trace_empty")
got = len(cur[0].got); Keys.q = [("ACT", "ESC")]; press("ENTER"); time.sleep(0.3)
t("やめたら電波を出さない", len(cur[0].got) == got and not dev.traces)
cur[0].route = packed(2, [12]) + packed(4, [-30])
Keys.q = [("ACT", "ENTER")]; press("ENTER"); until(lambda: dev.traces and dev.traces[-1]["state"] == "ok")
g_, tr_ = cur[0].got[-1], dev.traces[-1]
t("1台あてに1回だけ頼む", len(cur[0].got) == got + 1 and g_[0] == 70 and g_[2] == 1 and g_[3][2] == F.P1, g_)
t("行きと帰りの強さ", tr_["sf"] == [3.0] and tr_["sb"] == [-7.5] and dev.snr_left(-7.5) == 5.0 and 410 < tr_["dist"] < 430, tr_)
app.toast = ("", 0); press("ENTER"); t("30秒に1回まで", "秒あけて" in app.toast[0] and len(dev.traces) == 1, app.toast)
app.toast = ("", 0); dev.nodes[F.P1]["short"] = "GMCP"; snap("trace_direct")
dev.last_send = dev.last_trace = 0; dev.traces[-1]["t"] -= 40
cur[0].route = ids(1, [F.C6L]) + packed(2, [26, -40]) + ids(3, [F.C6L]) + packed(4, [-41, 20])
press("ENTER"); until(lambda: len(dev.traces) == 2 and dev.traces[-1]["state"] == "ok")
t("中継あり・2回目は聞かない", dev.traces[-1]["fwd"] == [F.C6L] and dev.traces[-1]["back"] == [F.C6L]); snap("trace_relay")
dev.last_send = dev.last_trace = 0; cur[0].route = None; press("ENTER"); until(lambda: len(cur[0].got) == got + 3); snap("trace_wait")
dev.last_send = dev.last_trace = 0; t("返事を待つ間は次を出さない", "待って" in mgr.trace(F.P1))
cur[0].pkt(F.C6L, P.PORT_TRACE, packed(2, [4]), req=dev.traces[-1]["id"]); time.sleep(0.2)
t("別の相手からの返事は数えない", dev.traces[-1]["state"] == "wait")
dev.trace_tick(time.time() + 61); t("時間切れ", dev.traces[-1]["state"] == "ng"); snap("trace_none"); dev.traces[-1]["state"] = "wait"
cur[0].pkt(ME_ := cur[0].me, P.PORT_ROUTING, P.enc(3, 5), req=dev.traces[-1]["id"]); t("届かなかった知らせ", until(lambda: dev.traces[-1]["why"].startswith("相手に")))
rows = open(tmp + "/track2/" + [f for f in os.listdir(tmp + "/track2") if f.endswith("_trace.csv")][0], encoding="utf-8").read().splitlines()
t("記録に残る", rows[1].split(",")[4:9] == ["1", "0", "3.00", "0", "-7.50"] and rows[2].split(",")[6] == "6.50/-10.00", rows)
press("ESC"); t("元の画面に戻る", type(app.view) is H.NodesView); press("ESC")
dev.lora = P.Lora(F.lora(tx=False)); dev.last_send = dev.last_trace = 0; t("送信オフでは調べない", mgr.trace(F.P1) is not None and len(dev.traces) == 3); dev.lora = P.Lora(F.lora())
press("7", "r"); t("GPS からも開く", type(app.view) is H.TraceView); press("ESC", "ESC"); dev.track.on = False; dev.spots.d = {}; app.sort = 0

# ---- 調べた場所の印
mk = G.Track(tmp + "/track2").marks()
t("記録から印を読み戻す", [(m[1], m[3], m[4]) for m in mk][:3] == [(F.P1, -7.5, True), (F.P1, -10.25, True), (F.P1, None, False)] and abs(mk[0][2][0] - HERE[0]) < 1e-6, mk)
t("調べたら印が付く", [(m[1], m[3], m[4]) for m in dev.marks][:3] == [(m[1], m[3], m[4]) for m in mk][:3], list(dev.marks))
open(tmp + "/track2/echo_2026-01-01_trace.csv", "w").write("ts,node\nこわれた,x\n")
t("壊れた記録は飛ばす", len(G.Track(tmp + "/track2").marks()) == len(mk) and G.Track(None).marks() == [])
dev.marks.clear(); now = time.time()
for i, (la, lo, q, ok) in enumerate(((35.6814, 139.7682, 6.0, True), (35.6822, 139.7690, 1.0, True), (35.6800, 139.7682, -6.5, True), (35.6790, 139.7672, -11.0, True), (35.6782, 139.7655, None, False), (35.6795, 139.7650, None, False))):
    dev.marks.append((now - 900 + i * 60, F.P1, (la, lo), q, ok))
dev.marks.append((now, F.C6L, (35.6812, 139.7600), 9.0, True))
dev.spots.d = {F.P1: (35.6838, 139.7705)}; cur[0].position(*HERE, 40, sats=8, kmh=0); until(lambda: dev.here())
press("7"); app.view.pick, app.toast = F.P1, ("", 0); snap("radar_marks")
press("ESC"); dev.marks.clear(); dev.spots.d = {}

# ---- 1時間の予算
dev.sent.clear(); dev.air_util, dev.metrics_at, dev.uptime = 2.5, time.time(), 90000
t("予算: 機器の値", abs(dev.budget() - 90) < 0.01 and not dev.over() and dev.over(part=0.2))
dev.sent.append((time.time() + 0.01, 5000)); dev.sent.append((time.time() - 100, 9000)); time.sleep(0.02)
t("予算: まだ報告に入っていない分だけ足す", abs(dev.budget() - 95) < 0.01, dev.budget()); dev.sent.clear()
app.toast = ("", 0); press("5"); snap("budget"); press("ESC")
dev.air_util = 8.6; press("5"); snap("budget_warn"); t("8割で知らせる", "86%" in app.view.status(), app.view.status()); press("ESC")
dev.air_util = 9.999; dev.last_send = dev.last_trace = 0; got = len(cur[0].got)
t("使い切ったら自動の物は出さない", "目安" in (mgr.send_text("テスト", 0, auto=True) or "") and "目安" in (mgr.trace(F.P1) or "") and len(cur[0].got) == got)
t("手で書いた文は止めない", mgr.send_text("急ぎ", 0) is None and until(lambda: len(cur[0].got) == got + 1))
press("3"); app.draft.set("a" * 40); snap("budget_send"); app.draft.set(""); press("ESC")
t("値がなければ分からないと言う", (setattr(dev, "air_util", None), dev.budget())[1] is None and not dev.over()); dev.air_util = 0.4
nw = time.time(); dev.utils.clear(); dev.utils.extend((nw - 3500 + i * 60, 6 + (i * 5) % 7 + (24 if 20 < i < 32 else 0), 0.2 + i * 0.02) for i in range(59)); dev.ch_util = 7.2
press("1", "n", "TAB"); app.toast = ("", 0); t("混み具合", app.view.busy); snap("chutil"); press("ESC", "ESC")

# ---- 経路の自動
def step(sec=0.0):
    app.sweep_tick(time.time() + sec); time.sleep(0.05)
H.SWEEP_SEC, gap, L.TRACE_GAP = 0, L.TRACE_GAP, 0
sg, L.SEND_GAP = L.SEND_GAP, 0
dev.traces.clear(); dev.marks.clear(); cur[0].route = packed(2, [12]) + packed(4, [-30])
cur[0].position(*HERE, 40, sats=8, kmh=4); until(lambda: dev.here() and dev.gps["pos"][0] == HERE[0])
press("4"); app.view.pick = F.P1; press("ENTER"); Keys.q = [("ACT", "ESC")]; press("a"); t("自動: やめるなら始めない", app.sweep is None)
Keys.q = [("ACT", "ENTER")]; press("a"); t("自動: 始める", app.sweep and app.sweep["max"] == 60)
step(); until(lambda: dev.traces and dev.traces[-1]["state"] == "ok"); step(); step()
t("自動: 動かなければ出さない", len(dev.traces) == 1 and app.sweep["n"] == 1, len(dev.traces))
cur[0].position(35.6815, 139.7671, 40, sats=8, kmh=4); until(lambda: dev.gps["pos"][0] > 35.6813); step(); until(lambda: len(dev.traces) == 2 and dev.traces[-1]["state"] == "ok")
t("自動: 動いたら出す・印が増える", app.sweep["n"] == 2 and len(dev.marks) == 2, len(dev.marks))
cur[0].position(35.6815, 139.7671, 40, sats=0); until(lambda: dev.here() is None); step(); t("自動: 測位待ち", len(dev.traces) == 2 and "測位待ち" in app.sweep_word())
cur[0].position(35.6818, 139.7671, 40, sats=8); until(lambda: dev.here())
dev.air_util, dev.metrics_at = 8.5, time.time(); step(); t("自動: 8割で止まる", app.sweep is None and "8割" in app.toast[0], app.toast); dev.air_util = 0.4
Keys.q = [("ACT", "ENTER")]; press("a"); press("a"); t("自動: もう一度で止まる", app.sweep is None)

# ---- アンテナ比較
dev.traces.clear(); app.toast = ("", 0); press("c"); t("比較を開く", type(app.view) is H.CompareView); snap("cmp_empty")
for i, base in enumerate((-20, -6, -19)):
    Keys.q = [("ACT", "ENTER")]; press("ENTER")
    for j in range(5):
        cur[0].route = None if (i, j) == (2, 1) else packed(2, [base + 20 + j % 3]) + packed(4, [base + j % 2]); n_ = len(dev.traces)
        g0 = len(cur[0].got); step(); until(lambda: len(dev.traces) == n_ + 1 and len(cur[0].got) == g0 + 1)
        if cur[0].route is None:
            dev.trace_tick(time.time() + 61)
        until(lambda: dev.traces[-1]["state"] != "wait")
    step(); t(f"比較 {'ABC'[i]}: 5回で終わる", app.sweep is None and len(dev.traces) == (i + 1) * 5, len(dev.traces)); press("DOWN")
sa, sb = app.view.stats("A"), app.view.stats("B")
t("比較: 平均", sa["ok"] == 5 and abs(sa["to"][0] - 0.2) < 0.01 and abs(sb["back"][0] - sa["back"][0] - 3.5) < 0.01 and app.view.stats("C")["ok"] == 4, (sa, sb))
t("比較: 差を言う", app.view.verdict()[0].startswith("B は A より 行き+3.5"), app.view.verdict())
app.toast = ("", 0); snap("cmp")
for x in dev.traces:
    x["tag"] = "" if x["tag"] == "B" else x["tag"]
t("比較: 小さい差は差と言わない", "ばらつき" in app.view.verdict()[0], app.view.verdict())
late = [x for x in dev.traces if x["state"] == "ng"][0]; dev.track.on, dev.track.folder = True, tmp + "/track3"
late["state"] = "wait"; dev._trace_end(late, "ng", time.time()); m0 = [m for m in dev.marks if m[0] == late["t"]]
cur[0].pkt(F.P1, P.PORT_TRACE, packed(2, [8]) + packed(4, [4]), req=late["id"]); until(lambda: late["state"] == "ok")
t("遅れて来た返事は置きかえる", [m[4] for m in m0] == [False] and [m[4] for m in dev.marks if m[0] == late["t"]] == [True] and [m[3:] for m in dev.track.marks()] == [(1.0, True)], dev.track.marks()); dev.track.on = False
press("ESC", "ESC", "ESC"); L.TRACE_GAP, L.SEND_GAP, H.SWEEP_SEC = gap, sg, 60; dev.traces.clear(); dev.marks.clear()

# 二重起動
import subprocess  # noqa: E402
os.makedirs(tmp + "/dup")
open(tmp + "/dup/hexaecho.py", "w").write("import signal,sys,time\nsignal.signal(signal.SIGTERM, lambda *_: sys.exit(0) if len(sys.argv) < 2 else None)\nprint(1, flush=True)\ntime.sleep(60)\ntime.sleep(60)\n")
b0 = H.others()
ps = [subprocess.Popen([sys.executable, tmp + "/dup/hexaecho.py"] + x, stdout=subprocess.PIPE) for x in ([], ["stubborn"])]
[p.stdout.readline() for p in ps]
t("裏に残った物を見つける", sorted(set(H.others()) - set(b0)) == sorted(p.pid for p in ps), H.others())
import threading  # noqa: E402
[threading.Thread(target=p.wait, daemon=True).start() for p in ps]
t("終わらせてから始める", b0 == [] and H.take_over(1) and all(p.poll() is not None for p in ps), [p.poll() for p in ps])
t("いなければ何もしない", H.take_over())

# 描くのにかかる時間
t0 = time.time()
for _ in range(40):
    app.frame()
print(f"   参考: ホーム1枚 {(time.time() - t0) / 40 * 1000:.1f}ms")
mgr.stop()
print(f"\n{n_ok} ok / {n_ng} NG")
if OUT:
    from PIL import Image
    os.makedirs(OUT, exist_ok=True)
    cols = 3
    sheet = Image.new("RGB", (cols * 650 - 10, -(-len(shots) // cols) * 350 - 10), (255, 255, 255))
    for i, (_, im) in enumerate(shots):
        sheet.paste(im.resize((640, 340), Image.NEAREST), (i % cols * 650, i // cols * 350))
    sheet.save(os.path.join(OUT, "screens.png"))
sys.exit(bool(n_ng))
