@echo off
setlocal enabledelayedexpansion
chcp 65001 > nul
title AI News Curator v4

REM ─── バッチファイルのあるディレクトリへ移動 ───
cd /d "%~dp0"

echo ╔═══════════════════════════════════════════════════════╗
echo ║  AI News Curator v4 — 起動中                          ║
echo ╚═══════════════════════════════════════════════════════╝
echo.

REM ─── Python 存在確認 ───
where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python が見つかりません。Python 3.10+ をインストールしてください。
    pause
    exit /b 1
)

REM ─── 依存パッケージを確認（不足していたらインストール） ───
python -c "import flask, feedparser, requests" 2>nul
if errorlevel 1 (
    echo [INFO] 依存パッケージをインストールします...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] pip install に失敗しました。
        pause
        exit /b 1
    )
)

REM ─── Ollama 起動確認（未起動なら自動起動） ───
curl -s -o nul -w "%%{http_code}" http://localhost:11434/api/tags > "%TEMP%\ollama_check.txt" 2>nul
set /p OLLAMA_STATUS=<"%TEMP%\ollama_check.txt"
del "%TEMP%\ollama_check.txt" >nul 2>nul
if not "%OLLAMA_STATUS%"=="200" (
    REM --- ollama コマンドの存在確認 ---
    where ollama >nul 2>nul
    if errorlevel 1 (
        echo [WARN] Ollama が見つかりません。手動でインストール・起動してください。
        echo        https://ollama.com/download
        echo.
    ) else (
        echo [INFO] Ollama が未起動のため自動起動します...
        REM 別ウィンドウで serve を走らせる (このウィンドウを閉じないため最小化)
        start "Ollama Serve" /min cmd /c "ollama serve"
        REM 起動を待つ (最大15秒、1秒おきに確認)
        set OLLAMA_READY=0
        for /L %%i in (1,1,15) do (
            if "!OLLAMA_READY!"=="0" (
                timeout /t 1 /nobreak > nul
                curl -s -o nul -w "%%{http_code}" http://localhost:11434/api/tags > "%TEMP%\ollama_check.txt" 2>nul
                set /p OLLAMA_STATUS=<"%TEMP%\ollama_check.txt"
                del "%TEMP%\ollama_check.txt" >nul 2>nul
                if "!OLLAMA_STATUS!"=="200" (
                    echo [OK] Ollama 起動を確認しました
                    set OLLAMA_READY=1
                )
            )
        )
        if "!OLLAMA_READY!"=="0" (
            echo [WARN] Ollama の起動確認に失敗しました。後ほど手動で ollama serve を実行してください。
        )
        echo.
    )
)

REM ─── 数秒後にブラウザを自動で開く ───
start "" /b cmd /c "timeout /t 3 /nobreak > nul && start http://localhost:5001"

REM ─── アプリ起動 ───
echo [INFO] http://localhost:5001 で起動します。終了は Ctrl+C
echo.
python app.py

REM ─── 終了時に一時停止（エラー確認用） ───
echo.
echo アプリが終了しました。
pause
