@echo off
chcp 65001 >nul
title USB Audio Streamer

cd /d "%~dp0"

REM Adiciona o adb instalado pelo WinGet ao PATH, caso ainda nao esteja
where adb >nul 2>&1
if errorlevel 1 (
    for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools_*") do (
        if exist "%%D\platform-tools\adb.exe" (
            set "PATH=%%D\platform-tools;%PATH%"
        )
    )
)

REM Encerra qualquer instancia anterior usando a porta 8080
echo [USB Audio Streamer] Verificando porta 8080...
for /f "tokens=5" %%P in ('netstat -aon ^| findstr ":8080 " ^| findstr "LISTENING"') do (
    echo [USB Audio Streamer] Reiniciando instancia anterior ^(PID %%P^)...
    taskkill /F /PID %%P >nul 2>&1
)

REM Verifica se o ambiente virtual existe
if not exist ".venv\Scripts\python.exe" (
    echo [ERRO] Ambiente virtual .venv nao encontrado.
    echo Rode: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

echo [USB Audio Streamer] Iniciando servidor e tunel ADB...
echo Abra http://localhost:8080 no navegador do celular.
echo Pressione Ctrl+C para encerrar.
echo.

".venv\Scripts\python.exe" -m src.main
set "EXIT_CODE=%ERRORLEVEL%"

echo.
echo [USB Audio Streamer] Servidor encerrado ^(codigo %EXIT_CODE%^).
pause
