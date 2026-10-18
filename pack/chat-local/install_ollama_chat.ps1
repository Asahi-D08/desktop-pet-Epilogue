# 安装本地聊天模型（Ollama + 视觉模型）
# 在 Windows 上双击运行；需要联网下载 Ollama 与模型（约 5–6 GB）。
# 详细说明见同目录 README.txt 或桌宠目录 docs/Windows安装教程.md

$ErrorActionPreference = "Stop"
$Model = "qwen2.5vl:7b"
$ContextVar = "OLLAMA_CONTEXT_LENGTH"
$ContextValue = "16384"

Write-Host ""
Write-Host "=== 真红桌宠 · 本地聊天模型安装 ===" -ForegroundColor Cyan
Write-Host ""

function Test-Ollama {
    try {
        $null = & ollama --version 2>$null
        return $true
    } catch {
        return $false
    }
}

if (-not (Test-Ollama)) {
    Write-Host "[1/4] 未检测到 Ollama，正在尝试用 winget 安装…" -ForegroundColor Yellow
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
        Write-Host "安装完成后请关闭本窗口，重新打开一个新的「命令提示符」或「PowerShell」，再双击本脚本一次。" -ForegroundColor Yellow
        Read-Host "按 Enter 退出"
        exit 0
    }
    Write-Host "未找到 winget。请手动安装 Ollama：" -ForegroundColor Red
    Write-Host "  https://ollama.com/download/windows"
    Write-Host "安装完成后重新运行本脚本。"
    Read-Host "按 Enter 退出"
    exit 1
}

Write-Host "[1/4] Ollama 已安装：$(ollama --version)" -ForegroundColor Green

Write-Host "[2/4] 设置上下文长度 $ContextVar=$ContextValue（看屏幕 + 人设需要）…" -ForegroundColor Cyan
[Environment]::SetEnvironmentVariable($ContextVar, $ContextValue, "User")
$env:OLLAMA_CONTEXT_LENGTH = $ContextValue
Write-Host "  已写入用户环境变量。若 Ollama 已在运行，请右键托盘图标 → Quit 后重新打开 Ollama。" -ForegroundColor Yellow

Write-Host "[3/4] 拉取视觉模型 $Model（约 5GB，请耐心等待）…" -ForegroundColor Cyan
& ollama pull $Model
if ($LASTEXITCODE -ne 0) {
    Write-Host "拉取失败。请检查网络后重试。" -ForegroundColor Red
    Read-Host "按 Enter 退出"
    exit 1
}

Write-Host "[4/4] 完成。" -ForegroundColor Green
Write-Host ""
Write-Host "在桌宠「设置 → 对话 API」里填写：" -ForegroundColor Cyan
Write-Host "  API 地址： http://127.0.0.1:11434/v1"
Write-Host "  API Key ： ollama （任意非空即可）"
Write-Host "  模型    ： $Model"
Write-Host "  然后点「获取模型列表」或「测试连接」。"
Write-Host ""
Write-Host "看屏幕主动搭话需要视觉模型；纯文字聊天可用 qwen2.5:14b 等，但本脚本默认装 $Model 。"
Write-Host ""
Read-Host "按 Enter 关闭"
