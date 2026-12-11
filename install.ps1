param(
    [switch]$CheckOnly,
    [switch]$NoLaunch,
    [switch]$RestartBackend
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir
$cfgToml = Join-Path $ProjectDir "config.toml"
$backendUrl = "http://127.0.0.1:8765"

function Write-Log([string]$Msg)  { Write-Host "[PaperRAG] $Msg" -ForegroundColor Cyan }
function Write-Ok([string]$Msg)   { Write-Host "  [OK] $Msg" -ForegroundColor Green }
function Write-Warn([string]$Msg) { Write-Host "  [!] $Msg" -ForegroundColor Yellow }
function Write-Err([string]$Msg)  { Write-Host "  [X] $Msg" -ForegroundColor Red }

function Get-ModelCacheStatus([string]$PythonExe) {
    if ($PythonExe) {
        try {
            $result = & $PythonExe (Join-Path $ProjectDir "src\paper_rag\model_cache.py") $cfgToml
            if ($LASTEXITCODE -eq 0) {
                return ($result | ConvertFrom-Json)
            }
        } catch {
            Write-Warn "无法检查本地模型缓存：$($_.Exception.Message)"
        }
    }
    return @{qwen = $false; bge = $false}
}

function Get-ProjectVersion {
    $initPy = Join-Path $ProjectDir "src\paper_rag\__init__.py"
    if (Test-Path $initPy) {
        $verMatch = Select-String -Path $initPy -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
        if ($verMatch) {
            return $verMatch.Matches[0].Groups[1].Value
        }
    }
    return ""
}

function Get-ProjectBackendHealth {
    try {
        $health = Invoke-RestMethod -Uri "$backendUrl/api/health" -TimeoutSec 1
        if ($health.ok -eq $true -and $health.app -eq "Paper RAG Studio" -and $health.config_path -eq $backendConfigPath) {
            return $health
        }
    } catch {
    }
    return $null
}

function Stop-ProjectBackend {
    $normRoot = [System.IO.Path]::GetFullPath($ProjectDir).TrimEnd('\').ToLowerInvariant()
    $procs = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue
    $stopped = $false
    foreach ($proc in $procs) {
        $cmdLine = [string]$proc.CommandLine
        $exePath = [string]$proc.ExecutablePath
        if ($cmdLine -like "*paper_rag.web_server*" -and (
            $cmdLine.ToLowerInvariant().Contains($normRoot) -or
            $exePath.ToLowerInvariant().StartsWith($normRoot + "\")
        )) {
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
            $stopped = $true
        }
    }
    if ($stopped) {
        $port = ([uri]$backendUrl).Port
        for ($i = 0; $i -lt 20; $i++) {
            $busy = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
                Where-Object { $_.Port -eq $port -and $_.Address.ToString() -in @("127.0.0.1", "0.0.0.0", "::") }
            if (-not $busy) { break }
            Start-Sleep -Milliseconds 250
        }
    }
    return $stopped
}

function Find-Browser {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
        "$env:LocalAppData\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "$env:LocalAppData\Google\Chrome\Application\chrome.exe"
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) {
            return $p
        }
    }
    return $null
}

function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $paths = @(
        "$env:USERPROFILE\.local\bin\uv.exe",
        "$env:USERPROFILE\.cargo\bin\uv.exe",
        "$env:LOCALAPPDATA\uv\uv.exe"
    )
    foreach ($p in $paths) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

Write-Host "================================================================"
Write-Host "  个人rag知识库 (Paper RAG Studio) — Windows 环境检测与一键部署"
Write-Host "================================================================"
Write-Host "工作目录: $ProjectDir"
Write-Host ""

$osCaption = (Get-CimInstance Win32_OperatingSystem).Caption
Write-Ok "操作系统: $osCaption ($env:PROCESSOR_ARCHITECTURE)"

$driveRoot = ([System.IO.Path]::GetPathRoot($ProjectDir)).TrimEnd('\')
$disk = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$driveRoot'" -ErrorAction SilentlyContinue
if ($disk -and $disk.FreeSpace) {
    $availGb = [math]::Round($disk.FreeSpace / 1GB, 1)
    Write-Ok "当前磁盘可用空间: $availGb GB（建议预留 >= 3 GB）"
}
Write-Host ""

# ---- Step 1: Browser & VC++ Runtime check ----
Write-Log "1/6 检测独立窗口浏览器与 Microsoft Visual C++ 运行库..."
$browserExe = Find-Browser
if ($browserExe) {
    Write-Ok "已就绪独立窗口浏览器: $browserExe"
} else {
    Write-Warn "未检测到 Edge 或 Chrome（如系统缺失，运行前请安装 Chrome 或 Edge 以获得最佳单窗体验）"
}

$vcDll = Join-Path $env:SystemRoot "System32\vcruntime140_1.dll"
$msvcpDll = Join-Path $env:SystemRoot "System32\msvcp140.dll"
if ((Test-Path $vcDll) -and (Test-Path $msvcpDll)) {
    Write-Ok "已就绪 Microsoft Visual C++ 运行库 (ONNX 本地引擎依赖)"
} else {
    Write-Warn "系统缺少 Microsoft Visual C++ 运行库 (vcruntime140_1.dll)，ONNX 本地向量引擎需要该组件"
    if (-not $CheckOnly) {
        Write-Log "正在自动下载并安装微软官方 Visual C++ 2015-2022 运行库 (约 24MB，弹出权限提示请点“是”)..."
        $vcUrl = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") {
            "https://aka.ms/vs/17/release/vc_redist.arm64.exe"
        } else {
            "https://aka.ms/vs/17/release/vc_redist.x64.exe"
        }
        $vcInstaller = Join-Path $env:TEMP "vc_redist.exe"
        Invoke-WebRequest -UseBasicParsing -Uri $vcUrl -OutFile $vcInstaller
        Start-Process -FilePath $vcInstaller -ArgumentList "/install /passive /norestart" -Wait -Verb RunAs
        if ((Test-Path $vcDll) -and (Test-Path $msvcpDll)) {
            Write-Ok "Microsoft Visual C++ 运行库安装完成"
        } else {
            throw "Visual C++ 运行库安装未完成，请手动安装 $vcUrl 后重新运行本脚本。"
        }
    }
}

# ---- Step 2: Check / Install uv & Python 3.12+ ----
Write-Log "2/6 检测 uv 与 Python 3.12+..."
$uvBin = Find-Uv
if ($uvBin) {
    $uvVer = & $uvBin --version
    Write-Ok "已安装 uv: $uvBin ($uvVer)"
} else {
    Write-Warn "未检测到 uv 包管理器"
    if (-not $CheckOnly) {
        Write-Log "正在自动安装 uv..."
        Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        $env:Path = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:Path"
        $uvBin = Find-Uv
        if (-not $uvBin) {
            throw "uv 安装失败，请检查网络连接或手动执行 irm https://astral.sh/uv/install.ps1 | iex"
        }
        Write-Ok "uv 安装完成: $uvBin"
    }
}

$pyFound = $null
if ($uvBin) {
    try {
        $pyFound = (& $uvBin python find ">=3.12" 2>$null | Select-Object -First 1)
    } catch {
        $pyFound = $null
    }
}
if ($pyFound) {
    Write-Ok "已就绪 Python >= 3.12: $pyFound"
} else {
    Write-Warn "未检测到 Python 3.12+"
    if (-not $CheckOnly) {
        Write-Log "正在通过 uv 下载安装 Python 3.12..."
        & $uvBin python install 3.12
        Write-Ok "Python 3.12 安装完成"
    }
}

if ($CheckOnly) {
    $cacheStatus = Get-ModelCacheStatus $pyFound
    Write-Host ""
    Write-Log "模型缓存检查:"
    if ($cacheStatus.qwen) { Write-Ok "Qwen3-Embedding-0.6B INT8 已就绪" } else { Write-Warn "Qwen3-Embedding-0.6B 缓存不完整或尚未核验" }
    if ($cacheStatus.bge) { Write-Ok "bge-reranker-v2-m3-int8 已就绪" } else { Write-Warn "bge-reranker-v2-m3-int8 缓存不完整或尚未核验" }
    Write-Host ""
    Write-Ok "环境预检结束（-CheckOnly 未修改任何文件）。"
    exit 0
}

# ---- Step 3: uv sync ----
Write-Host ""
Write-Log "3/6 创建 Python 3.12 虚拟环境并安装核心依赖（含 Windows 离线 OCR）..."
& $uvBin sync --python 3.12 --no-dev --extra win-ocr
if ($LASTEXITCODE -ne 0) {
    Write-Warn "默认 PyPI 源连接异常，自动切换清华大学 PyPI 镜像重试..."
    $env:UV_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"
    & $uvBin sync --python 3.12 --no-dev --extra win-ocr
    if ($LASTEXITCODE -ne 0) {
        throw "Python 依赖安装失败，请检查网络或 PyPI 镜像。"
    }
}
Write-Ok "Python 运行环境与依赖包安装完成"

$venvPy = Join-Path $ProjectDir ".venv\Scripts\python.exe"

# ---- Step 4: Pre-download offline AI models ----
Write-Log "4/6 检测并预下载本地离线 AI 向量与重排模型..."
$cacheStatus = Get-ModelCacheStatus $venvPy
$backendConfigPath = if ($cacheStatus.config_path) { $cacheStatus.config_path } else { $cfgToml }
if ($cacheStatus.qwen -and $cacheStatus.bge) {
    Write-Ok "检测到本地离线模型缓存已完整存在，跳过联网下载"
} else {
    try {
        $resp = Invoke-WebRequest -Uri "https://huggingface.co" -Method Head -TimeoutSec 3 -UseBasicParsing
    } catch {
        $env:HF_ENDPOINT = "https://hf-mirror.com"
        Write-Warn "直连 Hugging Face 较慢/受限，已自动启用国内镜像: $($env:HF_ENDPOINT)"
    }
    & $venvPy -m paper_rag.cli --config $cfgToml warmup
    if ($LASTEXITCODE -ne 0) {
        throw "离线模型预热失败。"
    }
    Write-Ok "本地 AI 模型预下载与校验完成"
}

# ---- Step 5: Seed templates + build Windows shortcuts & startup ----
Write-Log "5/6 初始化知识库模板、生成桌面快捷方式与开机自启..."
& $venvPy -m paper_rag.cli --config $cfgToml seed-templates --project default
if ($LASTEXITCODE -ne 0) {
    throw "初始化知识库模板失败。"
}
& $venvPy (Join-Path $ProjectDir "scripts\build_windows_app.py")
if ($LASTEXITCODE -ne 0) {
    throw "生成 Windows 桌面快捷方式失败。"
}
Write-Ok "桌面快捷方式、开始菜单及开机静默后台启动项创建完成"

# ---- Step 6: Start hidden backend & health check ----
Write-Log "6/6 启动本地后台服务..."
$backendVbs = Join-Path $ProjectDir "scripts\start_backend_hidden.vbs"
$launcherVbs = Join-Path $ProjectDir "scripts\launch_studio_windows.vbs"
$expectedVersion = Get-ProjectVersion
$runningHealth = Get-ProjectBackendHealth
$reuseRunning = $false
if ($null -ne $runningHealth) {
    $runningVer = [string]$runningHealth.version
    if (-not $RestartBackend -and (-not $expectedVersion -or $runningVer -eq $expectedVersion)) {
        $reuseRunning = $true
        Write-Ok "本项目的后台已在运行 (v$runningVer)，继续使用现有进程 ($backendUrl)"
    } else {
        Write-Log "检测到本项目正在运行旧版或需重启的后台 (v$runningVer -> v$expectedVersion)，正在重启..."
        $null = Stop-ProjectBackend
    }
}

if (-not $reuseRunning) {
    $port = ([uri]$backendUrl).Port
    $listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    if ($listeners | Where-Object { $_.Port -eq $port -and $_.Address.ToString() -in @("127.0.0.1", "0.0.0.0", "::") }) {
        throw "端口 $port 已被占用，请先关闭使用该端口的程序或另一份 PaperRAG，再重试安装。"
    }
    Start-Process -FilePath "wscript.exe" -ArgumentList "`"$backendVbs`"" -WindowStyle Hidden
    $healthy = $false
    for ($i = 0; $i -lt 30; $i++) {
        $probe = Get-ProjectBackendHealth
        if ($null -ne $probe) {
            $healthy = $true
            break
        }
        Start-Sleep -Milliseconds 300
    }
    if (-not $healthy) {
        throw "后台服务未能启动，请查看 knowledge_base\.index\studio.log 后重试。"
    }
    Write-Ok "本地后台服务已启动 ($backendUrl)"
}

$mcpExe = Join-Path $ProjectDir ".venv\Scripts\paper-rag-mcp.exe"

Write-Host ""
Write-Host "================================================================"
Write-Host "  安装成功！桌面已生成「个人rag知识库」快捷方式"
Write-Host "================================================================"
Write-Host "1) 以后只需双击桌面「个人rag知识库」即可打开使用。"
Write-Host "2) 如需接入 Codex / WorkBuddy / Antigravity / Claude 等 Agent，请在对应客户端 MCP 中填写："
Write-Host ""
Write-Host "   command: $mcpExe"
Write-Host "   env:"
Write-Host "     PAPER_RAG_CONFIG = $cfgToml"
Write-Host "     HF_HUB_OFFLINE   = 1"
Write-Host ""

if (-not $NoLaunch) {
    Write-Log "正在为你打开「个人rag知识库」..."
    Start-Process -FilePath "wscript.exe" -ArgumentList "`"$launcherVbs`""
}
