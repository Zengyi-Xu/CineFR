#Requires -Version 5.1
<#
.SYNOPSIS
  CineFR 网页双语字幕一键环境部署（无需 AI 助手，在 PowerShell 中运行即可）。

.DESCRIPTION
  自动完成：检测显存档位（12G / 8G / 6G / CPU-核显）→ 安装/检查 Python 3.13 与 Ollama → 创建 .venv 并安装精简依赖
  → 修复 OEM 电脑管家旧 MSVC DLL 注入问题 → 拉取所选档位的 Ollama 模型与本地 ASR 模型 → 运行 smoke_web.py 自检。
  最后给出浏览器扩展“加载解压缩的扩展”的手动步骤，并自动复制扩展目录路径到剪贴板。

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_web.ps1

.EXAMPLE
  .\setup_web.ps1 -GpuTier 6g

.EXAMPLE
  .\setup_web.ps1 -DryRun -GpuTier 8g   # 只打印计划，不修改系统、不下载文件
#>
[CmdletBinding()]
param(
    [ValidateSet("auto", "12g", "8g", "6g", "cpu")]
    [string]$GpuTier = "auto",
    [string]$PolishModel = "gemma4:e4b",
    [string]$MtModel = "",
    [switch]$SkipModelPull,
    [switch]$NoSmokeTest,
    [switch]$NoOpenBrowser,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
try { chcp 65001 | Out-Null; [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
Set-Location -LiteralPath $PSScriptRoot
$Root = (Get-Location).Path

function Write-Step($msg) { Write-Host "" ; Write-Host "===== $msg =====" -ForegroundColor Cyan }
function Write-Info($msg) { Write-Host $msg }
function Write-Warn2($msg) { Write-Host "[注意] $msg" -ForegroundColor Yellow }

function Refresh-EnvPath {
    $m = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $u = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = ($m + ";" + $u + ";" + $env:LOCALAPPDATA + "\Programs\Ollama;" + $env:LOCALAPPDATA + "\Programs\Python\Python313")
}

function Invoke-Native($exe, $argsList) {
    if ($DryRun) {
        Write-Host ("[DryRun] 执行: " + $exe + " " + ($argsList -join " "))
        return
    }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $exe @argsList
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) {
        throw "命令执行失败（退出码 $code）：$exe $($argsList -join ' ')"
    }
    return
}

function Test-Winget {
    return [bool](Get-Command winget.exe -ErrorAction SilentlyContinue)
}

function Get-NvidiaVramGiB {
    try {
        $out = & nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>$null
        $vals = @()
        foreach ($line in @($out)) {
            $v = 0.0
            if ([double]::TryParse($line.Trim(), [ref]$v)) { $vals += ($v / 1024.0) }
        }
        if ($vals.Count -gt 0) { return ($vals | Measure-Object -Maximum).Maximum }
    } catch {}
    return 0.0
}

function Resolve-Tier($vramGiB, $requested) {
    if ($requested -ne "auto") { return $requested }
    if ($vramGiB -ge 10.0) { return "12g" }
    if ($vramGiB -ge 7.0) { return "8g" }
    if ($vramGiB -ge 4.8) { return "6g" }
    return "cpu"
}

function Find-PythonCmd {
    $cands = @(
        @("$PSScriptRoot\.venv\Scripts\python.exe"),
        @("py", "-3.13"),
        @("py", "-3.12"),
        @("python"),
        @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe")
    )
    foreach ($c in $cands) {
        $exe = $c[0]
        if ($exe -ne "py" -and $exe -ne "python") {
            if (-not (Test-Path -LiteralPath $exe)) { continue }
        } else {
            if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        }
        $rest = @()
        if ($c.Count -gt 1) { $rest = $c[1..($c.Count - 1)] }
        try {
            $prev = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            $out = & $exe @rest -c "import sys,struct; print(sys.version_info[0]*100+sys.version_info[1], struct.calcsize('P')*8)" 2>$null
            $ErrorActionPreference = $prev
            $s = ($out | Select-Object -Last 1).ToString().Trim().Split(" ")
            $ver = [int]$s[0]
            $bits = [int]$s[1]
            if ($bits -eq 64 -and $ver -ge 312 -and $ver -lt 314) {
                return ,$c
            }
        } catch {}
    }
    return $null
}

function Find-OllamaExe {
    $p1 = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"
    if (Test-Path -LiteralPath $p1) { return $p1 }
    $cmd = Get-Command ollama.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Compare-DllVersion($aPath, $bPath) {
    $a = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($aPath)
    $b = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($bPath)
    $partsA = @($a.FileMajorPart, $a.FileMinorPart, $a.FileBuildPart, $a.FilePrivatePart)
    $partsB = @($b.FileMajorPart, $b.FileMinorPart, $b.FileBuildPart, $b.FilePrivatePart)
    for ($i = 0; $i -lt 4; $i++) {
        if ($partsA[$i] -ne $partsB[$i]) { return ($partsA[$i] - $partsB[$i]) }
    }
    return
}

function Repair-OllamaDlls($ollamaExePath) {
    $sys32 = Join-Path $env:SystemRoot "System32"
    $libDir = Join-Path (Split-Path -Parent $ollamaExePath) "lib\ollama"
    if (-not (Test-Path -LiteralPath $libDir)) { return }
    $names = @("msvcp140.dll","msvcp140_1.dll","msvcp140_2.dll","msvcp140_atomic_wait.dll","msvcp140_codecvt_ids.dll",
               "vcruntime140.dll","vcruntime140_1.dll","vcruntime140_threads.dll")
    $patched = 0
    foreach ($n in $names) {
        $src = Join-Path $sys32 $n
        $dst = Join-Path $libDir $n
        if (-not (Test-Path -LiteralPath $src)) { continue }
        $need = $true
        if (Test-Path -LiteralPath $dst) {
            try { $need = ((Compare-DllVersion $src $dst) -gt 0) } catch { $need = $false }
        }
        if ($need) {
            try {
                Copy-Item -LiteralPath $src -Destination $dst -Force -ErrorAction Stop
                $patched++
            } catch {
                Write-Warn2 "替换 $dst 失败（可能 Ollama 正在运行占用 DLL），退出 Ollama 后重跑本脚本可自动完成。"
            }
        }
    }
    if ($patched -gt 0) { Write-Info "PowerShell 已补齐/更新 $patched 个 MSVC 运行库 DLL 到 $libDir" }
}

Write-Host "===============================================" -ForegroundColor Green
Write-Host "  CineFR 网页双语字幕 · 一键环境部署" -ForegroundColor Green
Write-Host "===============================================" -ForegroundColor Green

$vram = Get-NvidiaVramGiB
$resolvedTier = Resolve-Tier $vram $GpuTier

$mtToPull = $MtModel
if ([string]::IsNullOrWhiteSpace($mtToPull)) {
    if ($resolvedTier -eq "12g") {
        $mtToPull = "hf.co/mradermacher/MiLMMT-46-12B-v1.0-GGUF:Q4_K_M"
    } else {
        $mtToPull = "translategemma:4b"
    }
}

$descMap = @{
    "12g" = "Whisper large-v3 (FP16) + MiLMMT-12B Q4_K_M 全量 GPU 初译 + Gemma4 E4B 核显/CPU 润色（显存占用约 11GB，需 32GB 内存或 ≥16GB 内存）"
    "8g"  = "Whisper large-v3-turbo (FP16) + TranslateGemma-4B 全量 GPU 初译 + Gemma4 E4B 核显/CPU 润色（初译+识别合计约 4.8GB 显存）"
    "6g"  = "Whisper large-v3-turbo (INT8) + TranslateGemma-4B 全量 GPU 初译 + Gemma4 E4B 核显/CPU 润色（合计约 4GB 显存）"
    "cpu" = "无独显或显存不足：OpenVINO Whisper（核显优先，无核显用 CPU）+ TranslateGemma-4B CPU 初译 + Gemma4 E4B 润色"
}
Write-Info ("检测到 N 卡显存: {0:N2} GiB；选定档位: {1}（GpuTier={2}）" -f $vram, $resolvedTier, $GpuTier)
Write-Info ("档位方案: " + $descMap[$resolvedTier])
Write-Info "润色模型: $PolishModel；初译模型: $mtToPull"

Write-Step "[1/7] 检查 Python 3.12–3.13（64 位）"
$pyCmd = Find-PythonCmd
if (-not $pyCmd) {
    if ($DryRun) {
        Write-Host "[DryRun] 未找到合适 Python，计划用 winget 安装 Python.Python.3.13"
        $pyCmd = @("py", "-3.13")
    } else {
        if (-not (Test-Winget)) {
            throw "未找到 Python 3.12–3.13，且系统无 winget。请先从 https://www.python.org/downloads/windows/ 安装 64 位 Python 3.13（勾选 Add python.exe to PATH）后重跑本脚本。"
        }
        Write-Info "正在通过 winget 安装 Python 3.13..."
        Invoke-Native "winget.exe" @("install", "--id", "Python.Python.3.13", "-e", "--source", "winget", "--accept-package-agreements", "--accept-source-agreements")
        Refresh-EnvPath
        $pyCmd = Find-PythonCmd
        if (-not $pyCmd) { throw "Python 安装后仍未在 PATH 找到，请重新打开一个 PowerShell 窗口再运行本脚本。" }
    }
}
Write-Info ("Python 命令: " + ($pyCmd -join " "))

Write-Step "[2/7] 检查 Ollama"
$ollamaExe = Find-OllamaExe
if (-not $ollamaExe) {
    if ($DryRun) {
        Write-Host "[DryRun] 未找到 Ollama，计划用 winget 安装 Ollama.Ollama"
        $ollamaExe = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"
    } else {
        if (-not (Test-Winget)) {
            throw "未找到 Ollama，且系统无 winget。请从 https://ollama.com/download/OllamaSetup.exe 下载安装后重跑本脚本。"
        }
        Write-Info "正在通过 winget 安装 Ollama..."
        Invoke-Native "winget.exe" @("install", "--id", "Ollama.Ollama", "-e", "--source", "winget", "--accept-package-agreements", "--accept-source-agreements")
        Refresh-EnvPath
        $ollamaExe = Find-OllamaExe
        if (-not $ollamaExe) { throw "Ollama 安装后未找到 ollama.exe，请重新打开 PowerShell 窗口再运行本脚本。" }
    }
}
Write-Info "Ollama: $ollamaExe"
if (-not $DryRun) { Repair-OllamaDlls $ollamaExe }

Write-Step "[3/7] 创建虚拟环境 .venv 并安装精简依赖"
$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
if ($DryRun) {
    Write-Host "[DryRun] 计划创建 $venvPy 并安装 requirements-web.txt"
    if ($resolvedTier -ne "cpu") { Write-Host "[DryRun] 计划安装 requirements-cuda.txt" }
} else {
    if (Test-Path -LiteralPath $venvPy) {
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $vout = & $venvPy -c "import sys,struct; print(sys.version_info[0]*100+sys.version_info[1], struct.calcsize('P')*8)" 2>$null
        $ErrorActionPreference = $prev
        $parts = ($vout | Select-Object -Last 1).ToString().Trim().Split(" ")
        $okVenv = ($parts.Count -ge 2 -and [int]$parts[0] -ge 312 -and [int]$parts[0] -lt 314 -and [int]$parts[1] -eq 64)
        if (-not $okVenv) {
            Write-Warn2 "已有 .venv 的 Python 版本不满足 3.12–3.13 64 位，正在自动重建..."
            Remove-Item -LiteralPath (Join-Path $Root '.venv') -Recurse -Force
        }
    }
    if (-not (Test-Path -LiteralPath $venvPy)) {
        $pyRest = @()
        if ($pyCmd.Count -gt 1) { $pyRest = $pyCmd[1..($pyCmd.Count - 1)] }
        Invoke-Native $pyCmd[0] ($pyRest + @("-m", "venv", ".venv"))
    }
    $wheelArgs = @()
    if (Test-Path -LiteralPath (Join-Path $Root ".wheels")) {
        $hasWhl = Get-ChildItem -Path (Join-Path $Root ".wheels") -Filter "*.whl" -ErrorAction SilentlyContinue
        if ($hasWhl) { $wheelArgs = @("--find-links", (Join-Path $Root ".wheels")) }
    }
    Invoke-Native $venvPy @("-m", "pip", "install", "--upgrade", "pip")
    Invoke-Native $venvPy (@("-m", "pip", "install") + $wheelArgs + @("-r", (Join-Path $Root "requirements-web.txt")))
    if ($resolvedTier -ne "cpu" -and ($resolvedTier -in @("12g", "8g", "6g"))) {
        Invoke-Native $venvPy (@("-m", "pip", "install", "--only-binary=:all:") + $wheelArgs + @("-r", (Join-Path $Root "requirements-cuda.txt")))
    }
    # 用项目自带运行时脚本做一次跨子目录 DLL 复查
    Invoke-Native $venvPy @((Join-Path $Root "runtime_fix.py"))
}

Write-Step "[4/7] 保存本机档位配置 cinefr_profile.json"
$cfgArgs = @((Join-Path $Root "hw_profile.py"), "--write-config", "--gpu-profile", $resolvedTier, "--polish-model", $PolishModel)
if (-not [string]::IsNullOrWhiteSpace($MtModel)) { $cfgArgs += @("--mt-model", $MtModel) }
if ($DryRun) {
    Write-Host ("[DryRun] 计划写入配置: " + ($cfgArgs -join " "))
} else {
    Invoke-Native $venvPy $cfgArgs
}

Write-Step "[5/7] 下载模型（Ollama 初译/润色 + 本地 ASR）"
if ($SkipModelPull) {
    Write-Warn2 "已指定 -SkipModelPull，跳过模型下载。"
} else {
    if (-not $DryRun) {
        $up = $false
        try { $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 2 -UseBasicParsing; $up = $true } catch {}
        if (-not $up) {
            Write-Info "正在启动 Ollama 后台服务..."
            Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden
            $deadline = (Get-Date).AddSeconds(40)
            while ((Get-Date) -lt $deadline) {
                Start-Sleep -Seconds 1
                try { $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 2 -UseBasicParsing; $up = $true; break } catch {}
            }
            if (-not $up) { throw "Ollama 服务 40 秒内未启动，请打开托盘 Ollama 应用后重跑本脚本（可加 -SkipModelPull 跳过下载先排错）。" }
        }
    }
    Invoke-Native $ollamaExe @("pull", $mtToPull)
    Invoke-Native $ollamaExe @("pull", $PolishModel)

    Invoke-Native $venvPy @("-X", "utf8", "-c", "from download import install_vad; install_vad()")
    if ($resolvedTier -eq "12g") {
        Invoke-Native $venvPy @("-X", "utf8", "-c", "from download import install, CUDA_REPOS; install('cuda_turbo', *CUDA_REPOS['cuda_turbo']); install('cuda_large', *CUDA_REPOS['cuda_large'])")
    } elseif ($resolvedTier -eq "8g" -or $resolvedTier -eq "6g") {
        Invoke-Native $venvPy @("-X", "utf8", "-c", "from download import install, CUDA_REPOS; install('cuda_turbo', *CUDA_REPOS['cuda_turbo'])")
    } else {
        Invoke-Native $venvPy @("-X", "utf8", "-c", "from download import install, REPOS; install('turbo', *REPOS['turbo'])")
    }
}

Write-Step "[6/7] 运行环境自检"
if ($DryRun) {
    Write-Host "[DryRun] 计划运行 smoke_web.py 做依赖、DLL、ASR、初译与润色实测"
} elseif ($NoSmokeTest) {
    Write-Warn2 "已指定 -NoSmokeTest，跳过自检。"
} else {
    $smokeArgs = @((Join-Path $Root "smoke_web.py"))
    if ($SkipModelPull) { $smokeArgs += "--quick" }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $venvPy -X utf8 @smokeArgs
    $smokeCode = $LASTEXITCODE
    $ErrorActionPreference = $prev
    if ($smokeCode -ne 0) {
        Write-Warn2 "自检发现未通过项（见上方输出）。可修复后运行：.venv\Scripts\python.exe smoke_web.py --fix"
    }
}

Write-Step "[7/7] 安装浏览器扩展（手动加载，约 1 分钟）"
$extDir = Join-Path $Root "extension"
Write-Host ""
Write-Host "扩展目录（已尝试复制到剪贴板，可直接 Ctrl+V 粘贴路径）：" -ForegroundColor Yellow
Write-Host "  $extDir" -ForegroundColor White
try { Set-Clipboard -Value $extDir } catch {}

Write-Host ""
Write-Host "请在 Edge（或 Chrome）按下面步骤操作：" -ForegroundColor Green
Write-Host "  1. 在浏览器地址栏输入 edge://extensions/ （Chrome 用 chrome://extensions/）并回车。"
Write-Host "  2. 打开页面左侧/右下角的「开发人员模式」开关。"
Write-Host "  3. 点击「加载解压缩的扩展」（Load unpacked）。"
Write-Host "     在弹出的文件夹选择框地址栏里 Ctrl+V 粘贴上面的扩展路径，回车后点「选择文件夹」。"
Write-Host "     （本扩展 manifest 已固定 key，加载后 ID 固定为 aegakdagpdbgpgdkkadafakbmpmjbmad，与本地桥接白名单一致。）"
Write-Host "  4. 点击浏览器右上角拼图图标，把 CineFR 固定到工具栏。"
Write-Host "  5. 启动本地字幕服务：在项目目录双击 CineFR-Web.cmd（窗口保持打开），或运行："
Write-Host "       $venvPy -X utf8 -u web_bridge.py" -ForegroundColor Gray
Write-Host "  6. 打开 B 站视频页并刷新一次，点工具栏上的 CineFR 图标，选好「源语言」和「字号」，" -ForegroundColor Green
Write-Host "     再点「暂停视频并提前听译」等面板显示已有几秒余量后播放；或直接点「边看边译」。"
Write-Host "  7. 以后看片只需要：启动 CineFR-Web.cmd（Ollama 托盘保持运行即可）+ 刷新 B 站视频页。"

if (-not $DryRun -and -not $NoOpenBrowser) {
    try { Start-Process "msedge.exe" -ArgumentList "edge://extensions/" } catch {
        try { Start-Process "edge://extensions/" } catch {}
    }
}

Write-Host ""
Write-Host "完成。仓库：https://github.com/Zengyi-Xu/CineFR" -ForegroundColor Green
