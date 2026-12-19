@echo off
setlocal EnableExtensions

set "ROOT=E:\BebezaoCUTS"
cd /d "%ROOT%"

if not exist "%ROOT%\musicas" mkdir "%ROOT%\musicas"
if not exist "%ROOT%\brutos" mkdir "%ROOT%\brutos"
if not exist "%ROOT%\assets" mkdir "%ROOT%\assets"
if not exist "%ROOT%\cache\scenes" mkdir "%ROOT%\cache\scenes"
if not exist "%ROOT%\cache\audio" mkdir "%ROOT%\cache\audio"
if not exist "%ROOT%\cache\pycache" mkdir "%ROOT%\cache\pycache"
if not exist "%ROOT%\cache\xdg" mkdir "%ROOT%\cache\xdg"
if not exist "%ROOT%\cache\pip" mkdir "%ROOT%\cache\pip"
if not exist "%ROOT%\temp" mkdir "%ROOT%\temp"
if not exist "%ROOT%\renders" mkdir "%ROOT%\renders"

REM === REGRA CRITICA: ZERO DISCO C: PARA TEMPS/CACHES ===
set "TEMP=%ROOT%\temp"
set "TMP=%ROOT%\temp"
set "TMPDIR=%ROOT%\temp"
set "PYTHONPYCACHEPREFIX=%ROOT%\cache\pycache"
set "PIP_CACHE_DIR=%ROOT%\cache\pip"
set "XDG_CACHE_HOME=%ROOT%\cache\xdg"
set "PYTHONDONTWRITEBYTECODE=0"

echo ==================================================
echo   BebezaoCUTS (100%% local em E:\)
echo ==================================================
echo TEMP/TMP/Cache isolados em: %ROOT%
echo.

where py >nul 2>&1
if %errorlevel%==0 (
    set "PY_CMD=py -3"
) else (
    set "PY_CMD=python"
)

REM Garante que nenhuma instancia antiga do servidor fique segurando a porta 8765 com codigo velho
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='py.exe'\" | Where-Object { $_.CommandLine -like '*BebezaoCUTS*server.py*' -or $_.CommandLine -like '*TikTokMusicStudio*server.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

start "" "http://127.0.0.1:8765"
%PY_CMD% "%ROOT%\scripts\server.py" --host 127.0.0.1 --port 8765

if %errorlevel% neq 0 (
    echo.
    echo [ERRO] Falha ao iniciar o servidor Python.
    pause
)
endlocal
