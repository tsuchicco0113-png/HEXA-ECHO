#!/bin/sh
# HEXA ECHO installer for CardputerZero
# 使い方: cd ~/hexaecho && sh install.sh        (sudo は付けずに実行)
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
U=$(id -un)
if [ "$U" = "root" ]; then
  echo "sudo を付けずに実行してください (sh install.sh)"; exit 1
fi
APPL=/usr/share/APPLaunch
NEED_REBOOT=0

echo "== packages"
sudo apt-get install -y python3-pil python3-numpy bluez >/dev/null
if ! /usr/bin/python3 -c "import bleak" 2>/dev/null; then
  sudo apt-get install -y python3-bleak >/dev/null 2>&1 || echo "   python3-bleak が無いので Bluetooth は使えません (USB は使えます)"
fi

echo "== files"
chmod +x "$DIR/hexaecho.py" "$DIR/hexaecho"
sudo ln -sf "$DIR/hexaecho" /usr/local/bin/hexaecho

echo "== 日本語フォント"
if ! /usr/bin/python3 "$DIR/hexaecho.py" --check-font; then
  echo "   字がそろったフォントが無いので fonts-noto-cjk を入れます"
  sudo apt-get install -y fonts-noto-cjk >/dev/null
fi

echo "== permissions (画面/キー/USB/BT)"
for g in video input dialout bluetooth; do
  if getent group "$g" >/dev/null && ! id -nG "$U" | tr ' ' '\n' | grep -qx "$g"; then
    sudo usermod -aG "$g" "$U"
    NEED_REBOOT=1
  fi
done

if [ -d "$APPL/applications" ]; then
  echo "== launcher (APPLaunch)"
  [ -f "$APPL/applications/hexaecho.desktop" ] || NEED_REBOOT=1
  REF="$APPL/share/images/camera1.png"
  [ -f "$REF" ] || REF=64
  /usr/bin/python3 "$DIR/make_icon.py" /tmp/hexaecho.png "$REF"
  sudo install -m 644 /tmp/hexaecho.png "$APPL/share/images/hexaecho.png"
  sudo tee "$APPL/applications/hexaecho.desktop" >/dev/null <<DESK
[Desktop Entry]
Type=Application
Name=HEXA ECHO
Comment=T-Echo monitor and messenger
Exec=/usr/local/bin/hexaecho
Icon=share/images/hexaecho.png
Terminal=false
Categories=Utility;
StartupNotify=false
DESK
fi

echo "== done"
/usr/local/bin/hexaecho --probe || true
if [ "$NEED_REBOOT" = 1 ]; then
  echo ""
  echo "*** アイコン追加と権限の反映のため、再起動してください: sudo reboot"
fi
