@echo off
rem Builds "Render Queue.exe" in the dist folder. Needs Python 3.10+ from python.org.
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller zstandard pywebview
python -m PyInstaller --noconfirm --onefile --windowed --clean --name "Render Queue" --icon icon.ico ^
  --add-data "rq_worker.py;." --add-data "webui;webui" --collect-all webview --hidden-import zstandard app.py
echo.
echo Done. Your app is in the dist folder.
pause
