# HEXA ECHO v0.1.1

CardputerZero から LILYGO **T-Echo** (Meshtastic) を見張り、文を読み書きするアプリ。強調色はライム。

電子ペーパーは絵が止まるので、T-Echo は動いているのか止まっているのか見た目で分からない。
そこで **10秒ごとに声をかけ、返事が来るかどうか**で生きているかを確かめて、こちらの画面で脈打たせる。

![screens](docs/screens.png)

## はじめる
```sh
git clone https://github.com/tsuchicco0113-png/HEXA-ECHO.git ~/hexaecho
cd ~/hexaecho && sh install.sh      # sudo は付けない
sudo reboot                         # 初回だけ (アイコンと権限の反映)
```
CPZ の USB を Host 側にして T-Echo を挿し、ランチャーの「HEXA ECHO」を開く。準備の確認だけなら `hexaecho --probe`。

## 画面
| キー | 名前 | 中身 |
|---|---|---|
| 1 | STATUS | 稼働時間・版・電池・受信数・できごと。O で送信オン/オフ |
| 2 | INBOX | 届いた文と自分の文。ENTER で全文、もう一度 ENTER で返事 |
| 3 | SEND | 文を打って送る |
| 4 | NODES | 聞こえた相手。最後に聞いた時刻・直接/中継・電池 |
| 5 | CHECK | 送信の条件。A で条件に合う設定を書き込む、O で送信オン/オフ |
| 6 | LINK | USB / Bluetooth の選択 |

どの画面でも右上に ● (生きているか) と電池が出る。

### 状態の見分け方
| 表示 | 意味 |
|---|---|
| **動作中** (ライム、脈打つ) | 25秒以内に返事あり |
| **応答待ち** (黄) | 25〜60秒 返事なし |
| **応答なし** (赤) | 60秒以上 返事なし。固まったか、電池切れ |
| **未接続** (灰) | USB が抜けた / Bluetooth が切れた。自動でつなぎ直す |

右下のグラフは直近5分。低い線=応答、中=電波を受信、高い線=送信。応答なしの時、電池の数字は古い値なので灰色にする。

### 電池
T-Echo は給電中、残量の代わりに「給電中」とだけ知らせてくる。その間は電圧から見積もって `約31%` のように出す (T-Echo のファームと同じ換算表)。充電中は電圧が上がるので、実際より多めに出る。正確な % は USB を抜いて Bluetooth でつなぐと見られる。

## 文を打つ
- ローマ字でかなになる。TAB で あ → ア → A
- 漢字は **HEXA CLIP** にスマホから送り、SEND で fn+X (↓) を1回押すと入る。続けて押すと定型文
- 定型文は `~/.config/hexaecho/phrases.json` に `["ただいま", "了解"]` の形で置くと差し替わる
- 右上は バイト数/200 と、1回の送信時間の目安。日本語は1字3バイト
- 送った後: `送信` = T-Echo が受け付けた / `中継済` = 誰かが中継した / `中継なし` = 中継を確認できず

## 送信の条件
**全部合わないと、このアプリからは送らない。** 送る前に毎回確かめ、ENTER を2回押すまで電波は出ない。

| 項目 | 条件 (T-Echo) |
|---|---|
| 地域 | JP |
| 帯域幅 | 125kHz (LiteFast など) |
| 周波数 | 923.0MHz (スロット13。2.8.4 以降だけ。または 923.0 を直接指定) |
| 出力 | 4dBm 以下 (3mW = 4.8dBm) |

- 数字の出どころは、工事設計認証 211-241002 の解説記事と Meshtastic JP の Discord (2026-12-23)。
  **総務省の検索と本体の表示で確かめること。** 条件は `he_link.py` の `RULES`
- 合っていれば適法と保証するものではない。キャリアセンスの認証条件と、ファーム書き換えの扱いは未確定
- T-Echo は文を送らなくても、位置や電池を自分で電波に出す。条件外で送信オンなら、ホームに警告が出る → CHECK で O (オフ)
- A は 2.8.4 未満では動かない (スロットの割り振りが違うため)

## Bluetooth
初回だけペアリングする。T-Echo の画面に出る6桁を打つ。スマホのアプリは切断しておく (同時につなげない)。
```sh
bluetoothctl
  scan on            # T-Echo の名前とアドレスを探す
  pair XX:XX:XX:XX:XX:XX
  trust XX:XX:XX:XX:XX:XX
  quit
```
その後 LINK で B → 選んで ENTER。次からは自動。

## 確かめたこと / まだのこと
- PC で、模擬の T-Echo を使って USB の会話・抜き差し・無応答・送信の拒否を通しで確認 (`python3 tests/test_all.py`)
- 実機: CardputerZero + T-Echo (2.8.4.5430d60、USB) で、設定の読み取りと CHECK の A での書き込みを確認 (2026-12-23)。文の送受信と、給電中の残量の見積もりはまだ
- Bluetooth は模擬品でのみ確認 (`python3 tests/test_ble.py`)

## 困った時
- 画面が戻らない: `sudo pkill -CONT -f APPLaunch`
- ログ: `~/.local/share/hexaecho/app.log`、文の保存先: 同じ場所の `messages.json`
- T-Echo が見つからない: USB が Host か、ケーブルがデータ対応かを確認。`ls /dev/ttyACM*`
- キーが効かない: `hexaecho --debug-keys`

## 構成
`hexaecho.py` 画面 / `he_link.py` 通信と状態と条件 / `he_proto.py` Meshtastic の読み書き / `he_kana.py` ローマ字 / `cpzui.py` HEXA シリーズ共通の部品
