@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo.
echo === 真红桌宠 · 本地聊天模型安装 ===
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_ollama_chat.ps1"
pause
