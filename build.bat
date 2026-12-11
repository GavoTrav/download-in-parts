@echo off
rem Builds dist\DownloadInParts.exe (portable, single file).
setlocal
cd /d "%~dp0"

if not exist .venv (
    python -m venv .venv || goto :error
)
.venv\Scripts\python -m pip install --quiet -r requirements-build.txt || goto :error

.venv\Scripts\pyinstaller --noconfirm --clean --onefile --windowed ^
    --name DownloadInParts ^
    --icon "%~dp0icon.ico" ^
    --add-data "%~dp0icon.ico;." ^
    --distpath dist --workpath build --specpath build ^
    download_in_parts.py || goto :error

echo.
echo Built dist\DownloadInParts.exe
exit /b 0

:error
echo Build failed.
exit /b 1
