@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ============================================================
echo   LAN Chat Server - 打包成 LanChatServer.exe
echo   需要 Python 3.8+ （打包过程联网装一次 PyInstaller）
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [X] 没找到 python，先装 Python 3.8+ 并勾选 Add to PATH
  pause & exit /b 1
)

python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
  echo [1/2] 安装 PyInstaller ...
  python -m pip install --quiet pyinstaller==6.11.1
  if errorlevel 1 ( echo [X] PyInstaller 安装失败 & pause & exit /b 1 )
) else (
  echo [1/2] PyInstaller 已就绪
)

echo [2/2] 打包（onefile / console / 内嵌页面）...
python -m PyInstaller --noconfirm --clean --onefile --console ^
  --name LanChatServer ^
  --add-data "index.html;." --add-data "style.css;." --add-data "app.js;." ^
  --distpath dist --workpath build --specpath . LanChatServer.py
if errorlevel 1 ( echo [X] 打包失败 & pause & exit /b 1 )

echo.
echo ============================================================
echo   完成：dist\LanChatServer.exe
echo.
echo   双击运行即可（会弹出终端管理界面，显示在线设备）
echo   其他设备访问 https://本机IP:8787/ （自签证书，首次点「高级 - 继续」）
echo   老设备仍可用 http://本机IP:8787/，同端口自动识别
echo   常用参数： LanChatServer.exe --port 9000 --workers 4 --token abc
echo   state.json / chat.db / certs\ 会自动生成在 exe 同目录
echo   聊天记录存 SQLite，重启不丢；大厅消息在私聊/群里也可见
echo ============================================================
echo.
pause
