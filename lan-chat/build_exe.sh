#!/usr/bin/env bash
# LAN Chat Server：Linux / macOS 打包成单文件可执行程序
set -e
cd "$(dirname "$0")"
echo "== LAN Chat Server 打包 =="
python3 -c 'import PyInstaller' 2>/dev/null || python3 -m pip install --quiet pyinstaller==6.11.1
python3 -m PyInstaller --noconfirm --clean --onefile --console \
  --name LanChatServer \
  --add-data "index.html:." --add-data "style.css:." --add-data "app.js:." \
  --distpath dist --workpath build --specpath . LanChatServer.py
echo "完成：dist/LanChatServer"
echo "运行： ./dist/LanChatServer --port 8787 --workers 4"
