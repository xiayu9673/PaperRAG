param(
    [switch]$CheckOnly,
    [switch]$InitConfigOnly,
    [switch]$NoLaunch,
    [switch]$RestartBackend,
    [switch]$CompatBrowser
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $ProjectDir
$cfgToml = Join-Path $ProjectDir "config.toml"
$cfgExample = Join-Path $ProjectDir "config.example.toml"
$backendUrl = "http://127.0.0.1:8765"

function Write-Log([string]$Msg)  { Write-Host "[PaperRAG] $Msg" -ForegroundColor Cyan }
function Write-Ok([string]$Msg)   { Write-Host "  [OK] $Msg" -ForegroundColor Green }
function Write-Warn([string]$Msg) { Write-Host "  [!] $Msg" -ForegroundColor Yellow }
function Write-Err([string]$Msg)  { Write-Host "  [X] $Msg" -ForegroundColor Red }

# A failed setup must return a nonzero exit code, without printing the PowerShell stack.
$script:SetupHint = $null
function Stop-PaperRagSetup([string]$Hint) {
    $script:SetupHint = $Hint
    throw "PaperRAG setup stopped"
}

trap {
    if ($script:SetupHint) {
        Write-Err $script:SetupHint
    } else {
        Write-Err "当前步骤未完成。请检查网络、磁盘空间和安装目录的写入权限，然后重试。"
    }
    exit 1
}

function Initialize-UserConfig {
    if (Test-Path -LiteralPath $cfgToml -PathType Leaf) {
        Write-Ok "保留已有配置 config.toml"
        return
    }
    if (-not (Test-Path -LiteralPath $cfgExample -PathType Leaf)) {
        Stop-PaperRagSetup "缺少 config.example.toml，请重新解压完整安装包。"
    }
    [System.IO.File]::Copy($cfgExample, $cfgToml, $false)
    Write-Ok "已从 config.example.toml 生成默认配置文件 config.toml"
}

if ($InitConfigOnly) {
    if ($CheckOnly) { Stop-PaperRagSetup "-CheckOnly 与 -InitConfigOnly 不能同时使用。" }
    Initialize-UserConfig
    exit 0
}

function Get-ModelCacheStatus([string]$PythonExe) {
    if ($PythonExe) {
        try {
            $configPath = if (Test-Path -LiteralPath $cfgToml -PathType Leaf) { $cfgToml } else { $cfgExample }
            $result = & $PythonExe (Join-Path $ProjectDir "src\paper_rag\model_cache.py") $configPath 2>$null
            if ($LASTEXITCODE -eq 0) {
                return ($result | ConvertFrom-Json)
            }
        } catch {
            Write-Warn "暂时无法确认检索模型是否完整，安装时会重新检查。"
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
    $resp = $null
    try {
        $req = [System.Net.WebRequest]::Create("$backendUrl/api/health")
        $req.Method = "GET"
        $req.Timeout = 1500
        $req.ReadWriteTimeout = 1500
        $req.Proxy = $null
        $resp = $req.GetResponse()
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        try {
            $body = $reader.ReadToEnd()
        } finally {
            $reader.Dispose()
        }
        $health = $body | ConvertFrom-Json
        if (
            $health.ok -eq $true -and
            $health.app -eq "Paper RAG Studio" -and
            [string]::Equals([string]$health.config_path, [string]$backendConfigPath, [System.StringComparison]::OrdinalIgnoreCase)
        ) {
            return $health
        }
    } catch {
    } finally {
        if ($null -ne $resp) {
            $resp.Close()
        }
    }
    return $null
}

function Test-PathBoundaryMatch([string]$Text, [string]$NormRoot) {
    if (-not $Text -or -not $NormRoot) { return $false }
    $escaped = [regex]::Escape($NormRoot)
    $pattern = "(?i)(^|[\s""'=])$escaped([\\/""'\s]|$)"
    return [regex]::IsMatch($Text, $pattern)
}

function Stop-ProjectBackend {
    $normRoot = [System.IO.Path]::GetFullPath($ProjectDir).TrimEnd('\').ToLowerInvariant()
    $procs = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe' OR Name='paper-rag-studio.exe'" -ErrorAction SilentlyContinue
    $stopped = $false
    foreach ($proc in $procs) {
        $procName = ([string]$proc.Name).ToLowerInvariant()
        $cmdLine = [string]$proc.CommandLine
        $exePath = [string]$proc.ExecutablePath
        $isStudioProc = (
            ($procName -eq "paper-rag-studio.exe") -or
            ($cmdLine -like "*paper_rag.web_server*") -or
            ($cmdLine -like "*paper-rag-studio*")
        )
        $belongsToProject = (
            $exePath.ToLowerInvariant().StartsWith($normRoot + "\") -or
            (Test-PathBoundaryMatch $cmdLine $normRoot)
        )
        if ($isStudioProc -and $belongsToProject) {
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
            $stopped = $true
        }
    }
    if ($stopped) {
        $port = ([uri]$backendUrl).Port
        for ($i = 0; $i -lt 20; $i++) {
            $busy = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
                Where-Object { $_.Port -eq $port -and $_.Address.ToString() -in @("127.0.0.1", "0.0.0.0", "::", "::1") }
            if (-not $busy) { break }
            Start-Sleep -Milliseconds 250
        }
    }
    return $stopped
}

function Wait-InstalledBackend([System.Diagnostics.Process]$Started, [int]$WaitSeconds = 60) {
    # Only the handle returned to this installation can be stopped on timeout.
    $clock = [Diagnostics.Stopwatch]::StartNew()
    do {
        $probe = Get-ProjectBackendHealth
        if ($null -ne $probe -and (-not $expectedVersion -or $probe.version -eq $expectedVersion)) {
            return $true
        }
        if ($Started.HasExited) { break }
        Start-Sleep -Milliseconds 500
    } while ($clock.Elapsed.TotalSeconds -lt $WaitSeconds)
    if (-not $Started.HasExited) {
        try {
            $Started.Kill()
            $null = $Started.WaitForExit(5000)
        } catch {
            Write-Warn "未能确认本次启动是否已退出，请稍后检查工作台。"
        }
    }
    return $false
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

function Get-WebView2RuntimeVersion {
    $guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    $regPaths = @(
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$guid",
        "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$guid",
        "HKCU:\Software\Microsoft\EdgeUpdate\Clients\$guid"
    )
    foreach ($rp in $regPaths) {
        try {
            if (Test-Path -LiteralPath $rp) {
                $props = Get-ItemProperty -LiteralPath $rp -Name "pv" -ErrorAction SilentlyContinue
                if ($props -and $props.pv -and ([string]$props.pv).Trim() -ne "" -and ([string]$props.pv).Trim() -ne "0.0.0.0") {
                    return ([string]$props.pv).Trim()
                }
            }
        } catch {
        }
    }
    return $null
}

function Find-DotNetCsc {
    $sysRoot = if ($env:SystemRoot) { $env:SystemRoot } else { "C:\Windows" }
    $candidates = @(
        (Join-Path $sysRoot "Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        (Join-Path $sysRoot "Microsoft.NET\Framework\v4.0.30319\csc.exe")
    )
    foreach ($p in $candidates) {
        if (Test-Path -LiteralPath $p -PathType Leaf) {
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
Write-Host ""

$osCaption = (Get-CimInstance Win32_OperatingSystem).Caption
Write-Ok "操作系统: $osCaption ($env:PROCESSOR_ARCHITECTURE)"

$driveRoot = ([System.IO.Path]::GetPathRoot($ProjectDir)).TrimEnd('\')
$disk = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$driveRoot'" -ErrorAction SilentlyContinue
if ($disk -and $disk.FreeSpace) {
    $availGb = [math]::Round($disk.FreeSpace / 1073741824, 1)  # bytes per GiB
    Write-Ok "当前磁盘可用空间: $availGb GB（建议预留 >= 3 GB）"
}
Write-Host ""

# ---- Step 1: WebView2 Runtime, Browser & VC++ Runtime check ----
Write-Log "1/6 检查 Windows 桌面窗口、浏览器与 Microsoft Visual C++ 运行库..."
$wv2Ver = Get-WebView2RuntimeVersion
$cscExe = Find-DotNetCsc
if ($CompatBrowser -or $env:PAPERRAG_WIN_COMPAT_BROWSER -eq "1") {
    Write-Log "已选择浏览器兼容模式，将使用 Edge 或 Chrome 打开工作台"
} elseif ($wv2Ver -and $cscExe) {
    Write-Ok "Windows 桌面组件已就绪 (WebView2 $wv2Ver)"
} elseif ($wv2Ver) {
    Write-Warn "检测到 WebView2 Runtime ($wv2Ver)，但缺少系统 .NET 编译组件，将自动改用浏览器窗口"
} else {
    Write-Warn "未检测到 WebView2 Runtime，将自动改用浏览器窗口（Edge/Chrome）"
}

$browserExe = Find-Browser
if ($browserExe) {
    Write-Ok "浏览器已就绪"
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
        Write-Log "正在自动下载并安装微软官方 Visual C++ 2015-2022 运行库 (约 24MB，弹出权限提示请点「是」)..."
        $isArm64 = ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") -or ($env:PROCESSOR_ARCHITEW6432 -eq "ARM64")
        try {
            $osArch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture
            if (([string]$osArch) -ieq "Arm64") {
                $isArm64 = $true
            }
        } catch {
            # .NET Framework 4.7.1 以下可能不支持 RuntimeInformation，保持环境变量检测结果
        }
        $vcUrl = if ($isArm64) {
            "https://aka.ms/vs/17/release/vc_redist.arm64.exe"
        } else {
            "https://aka.ms/vs/17/release/vc_redist.x64.exe"
        }
        $vcInstaller = Join-Path $env:TEMP "vc_redist.exe"
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $vcUrl -OutFile $vcInstaller
            try {
                Start-Process -FilePath $vcInstaller -ArgumentList "/install /passive /norestart" -Wait -Verb RunAs
            } catch [System.ComponentModel.Win32Exception] {
                if ($_.Exception.NativeErrorCode -eq 1223) {
                    Stop-PaperRagSetup "安装系统组件的授权已取消。如需继续，请重新运行安装程序，或从微软下载安装 $vcUrl 。"
                }
                Stop-PaperRagSetup "无法启动系统组件安装程序。请从微软下载并安装 $vcUrl 后重试。"
            }
        } finally {
            if (Test-Path $vcInstaller) {
                Remove-Item -Path $vcInstaller -Force -ErrorAction SilentlyContinue
            }
        }
        if ((Test-Path $vcDll) -and (Test-Path $msvcpDll)) {
            Write-Ok "Microsoft Visual C++ 运行库安装完成"
        } else {
            Stop-PaperRagSetup "Visual C++ 运行库安装未完成，请手动安装 $vcUrl 后重新运行本脚本。"
        }
    }
}

# ---- Step 2: Check / Install uv & Python 3.12+ ----
Write-Log "2/6 检测 uv 与 Python 3.12+..."
$uvBin = Find-Uv
if ($uvBin) {
    $uvVer = & $uvBin --version
    Write-Ok "安装工具已就绪"
} else {
    Write-Warn "未检测到 uv 包管理器"
    if (-not $CheckOnly) {
        Write-Log "正在自动安装 uv..."
        Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        $env:Path = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:Path"
        $uvBin = Find-Uv
        if (-not $uvBin) {
            Stop-PaperRagSetup "安装工具未能下载，请检查网络后重新运行安装程序。"
        }
        Write-Ok "安装工具已就绪"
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
    Write-Ok "Python 运行环境已就绪"
} else {
    Write-Warn "未检测到 Python 3.12+"
    if (-not $CheckOnly) {
        Write-Log "正在通过 uv 下载安装 Python 3.12..."
        & $uvBin python install 3.12 *> $null
        if ($LASTEXITCODE -ne 0) {
            Stop-PaperRagSetup "运行环境下载未完成。请检查网络和磁盘空间后重试。"
        }
        Write-Ok "Python 3.12 安装完成"
    }
}

if ($CheckOnly) {
    $checkPy = $pyFound
    if (-not $checkPy) {
        $existingVenvPy = Join-Path $ProjectDir ".venv\Scripts\python.exe"
        if (Test-Path $existingVenvPy) { $checkPy = $existingVenvPy }
    }
    $cacheStatus = Get-ModelCacheStatus $checkPy
    $nativeExeCheck = Join-Path $ProjectDir "knowledge_base\.cache\win_app\PaperRAGDesktop.exe"
    $modeJsonCheck = Join-Path $ProjectDir "knowledge_base\.cache\win_app\desktop_mode.json"
    Write-Host ""
    Write-Log "桌面外壳状态检查:"
    if ($wv2Ver) { Write-Ok "WebView2 Runtime 已安装 ($wv2Ver)" } else { Write-Warn "未检测到 WebView2 Runtime（将使用 Edge/Chrome 兼容模式）" }
    if ($cscExe) { Write-Ok "系统 .NET 4.x 编译组件已就绪" } else { Write-Warn "未检测到系统 .NET 4.x 编译组件（将使用 Edge/Chrome 兼容模式）" }
    if (Test-Path -LiteralPath $nativeExeCheck -PathType Leaf) {
        $detectedMode = "compat"
        if (Test-Path -LiteralPath $modeJsonCheck -PathType Leaf) {
            try {
                $modeObj = (Get-Content -LiteralPath $modeJsonCheck -Raw -Encoding UTF8) | ConvertFrom-Json
                if ($modeObj -and $modeObj.mode) { $detectedMode = [string]$modeObj.mode }
            } catch {
            }
        }
        if ($detectedMode -eq "native") {
            Write-Ok "当前快捷方式使用 Windows 原生窗口"
        } else {
            Write-Ok "当前快捷方式使用浏览器兼容模式"
        }
    } else {
        Write-Log "未发现原生启动程序。运行安装程序时会自动检测，必要时使用浏览器兼容模式。"
    }
    Write-Host ""
    Write-Log "模型缓存检查:"
    if ($cacheStatus.qwen) { Write-Ok "Qwen3-Embedding-0.6B INT8 已就绪" } else { Write-Warn "Qwen3-Embedding-0.6B 缓存不完整或尚未核验" }
    if ($cacheStatus.bge) { Write-Ok "bge-reranker-v2-m3-int8 已就绪" } else { Write-Warn "bge-reranker-v2-m3-int8 缓存不完整或尚未核验" }
    Write-Host ""
    Write-Ok "环境预检结束（-CheckOnly 未修改任何文件）。"
    exit 0
}

Initialize-UserConfig

# ---- Step 3: uv sync ----
Write-Host ""
Write-Log "3/6 创建 Python 3.12 虚拟环境并安装核心依赖（含 Windows 离线 OCR）..."
& $uvBin sync --python 3.12 --no-dev --extra win-ocr *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Warn "组件安装未完成，正在换一个下载地址重试…"
    $env:UV_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"
    & $uvBin sync --python 3.12 --no-dev --extra win-ocr *> $null
    if ($LASTEXITCODE -ne 0) {
        Stop-PaperRagSetup "组件安装未完成。请检查网络和安装目录写入权限，再重新运行安装程序。"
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
    $env:HF_HUB_DOWNLOAD_TIMEOUT = "120"
    $env:HF_HUB_ETAG_TIMEOUT = "30"
    $env:HF_HUB_DISABLE_XET = "1"
    try {
        $resp = Invoke-WebRequest -Uri "https://huggingface.co" -Method Head -TimeoutSec 3 -UseBasicParsing
    } catch {
        $env:HF_ENDPOINT = "https://hf-mirror.com"
        Write-Warn "直连 Hugging Face 较慢/受限，已自动启用国内镜像: $($env:HF_ENDPOINT)"
    }
    $maxAttempts = 3
    $warmupOk = $false
    for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
        if ($attempt -gt 1) {
            $remaining = $maxAttempts - $attempt + 1
            Write-Log "正在进行第 $attempt/$maxAttempts 次离线模型下载尝试（支持断点续传，剩余 $remaining 次机会）..."
        }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $venvPy -m paper_rag.cli --config $cfgToml warmup 2>$null
            $warmupExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($warmupExit -eq 0) {
            $warmupOk = $true
            break
        }
        if ($attempt -lt $maxAttempts) {
            $remainingAfter = $maxAttempts - $attempt
            if ($attempt -eq 1 -and $env:HF_ENDPOINT -ne "https://hf-mirror.com") {
                $env:HF_ENDPOINT = "https://hf-mirror.com"
                Write-Warn "第 1 次模型下载失败，正在换一个下载地址重试（剩余 $remainingAfter 次）..."
            } else {
                Write-Warn "第 $attempt 次模型下载未完成，3 秒后自动断点续传重试（剩余 $remainingAfter 次）..."
            }
            Start-Sleep -Seconds 3
        }
    }
    if (-not $warmupOk) {
        Stop-PaperRagSetup "本地检索模型下载连续 $maxAttempts 次失败，请检查网络连接（或改用内置模型的 Full 完整离线安装包）后重试。"
    }
    Write-Ok "本地 AI 模型预下载与校验完成"
}

# ---- Step 5: Seed templates + build Windows shortcuts & startup ----
Write-Log "5/6 初始化知识库模板、生成桌面快捷方式与开机自启..."
& $venvPy -m paper_rag.cli --config $cfgToml seed-templates --project default *> $null
if ($LASTEXITCODE -ne 0) {
    Stop-PaperRagSetup "未能初始化知识库。请确认安装文件夹可以写入后重试。"
}
if ($wv2Ver -and $cscExe -and -not $CompatBrowser -and $env:PAPERRAG_WIN_COMPAT_BROWSER -ne "1") {
    Write-Log "正在准备 Windows 桌面窗口，首次可能从微软 NuGet 下载并核对组件..."
}
$buildWinArgs = @((Join-Path $ProjectDir "scripts\build_windows_app.py"))
if ($CompatBrowser) {
    $buildWinArgs += "--compat-browser"
}
& $venvPy @buildWinArgs *> $null
if ($LASTEXITCODE -ne 0) {
    Stop-PaperRagSetup "未能创建桌面快捷方式。请确认桌面允许写入后重试。"
}
$nativeDesktopExe = Join-Path $ProjectDir "knowledge_base\.cache\win_app\PaperRAGDesktop.exe"
$desktopModeJson = Join-Path $ProjectDir "knowledge_base\.cache\win_app\desktop_mode.json"
$desktopShellMode = "compat"
if (-not $CompatBrowser -and (Test-Path -LiteralPath $nativeDesktopExe -PathType Leaf) -and (Test-Path -LiteralPath $desktopModeJson -PathType Leaf)) {
    try {
        $modeMeta = (Get-Content -LiteralPath $desktopModeJson -Raw -Encoding UTF8) | ConvertFrom-Json
        if ($modeMeta -and $modeMeta.mode -eq "native") {
            $desktopShellMode = "native"
        }
    } catch {
        $desktopShellMode = "compat"
    }
}
if ($desktopShellMode -eq "native") {
    Write-Ok "已创建 Windows 原生窗口、桌面和开始菜单快捷方式及后台启动项"
} else {
    Write-Ok "已创建浏览器兼容模式的快捷方式和后台启动项，知识库位置不变"
    if (-not $CompatBrowser -and $env:PAPERRAG_WIN_COMPAT_BROWSER -ne "1") {
        Write-Warn "暂时未能启用原生窗口。请先用浏览器模式，之后关闭旧窗口、检查网络和 WebView2 运行库，再双击安装程序。"
    }
}

# ---- Step 6: Start hidden backend & health check ----
Write-Log "6/6 启动本地后台服务..."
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
    if ($listeners | Where-Object { $_.Port -eq $port -and $_.Address.ToString() -in @("127.0.0.1", "0.0.0.0", "::", "::1") }) {
        Stop-PaperRagSetup "工作台的连接地址正被占用。请先关闭另一份 PaperRAG，再重新安装。"
    }
    $serverExe = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path -LiteralPath $serverExe -PathType Leaf)) { $serverExe = $venvPy }
    $env:PAPER_RAG_CONFIG = $cfgToml
    $env:HF_HUB_OFFLINE = "1"
    $env:HF_HUB_DISABLE_PROGRESS_BARS = "1"
    $env:HF_HUB_DISABLE_XET = "1"
    $started = Start-Process -FilePath $serverExe -WindowStyle Hidden -PassThru -WorkingDirectory $ProjectDir -ArgumentList @(
        "-m", "paper_rag.web_server", "--host", "127.0.0.1", "--port", "$port", "--config", "`"$cfgToml`""
    )
    if (-not (Wait-InstalledBackend $started)) {
        Stop-PaperRagSetup "快捷方式已创建，但工作台还未启动。请稍后双击桌面图标重新检查。"
    }
    Write-Ok "本地后台服务已启动 ($backendUrl)"
}

Write-Host ""
Write-Host "================================================================"
Write-Host "  安装成功！桌面已生成「个人rag知识库」快捷方式"
Write-Host "================================================================"
Write-Host "1) 以后只需双击桌面「个人rag知识库」即可打开使用。"
Write-Host "2) 采集网页和文献，请打开「扩展与设置 → 浏览器文献采集」。升级后在 Edge 或 Chrome 重新加载插件。"
Write-Host "3) 接入 AI 助手，请打开「扩展与设置 → MCP 接入」。手动配置默认只读，仍可读取资料原文。"
Write-Host ""

if (-not $NoLaunch) {
    Write-Log "正在为你打开「个人rag知识库」..."
    if ($desktopShellMode -eq "native" -and (Test-Path -LiteralPath $nativeDesktopExe -PathType Leaf)) {
        Start-Process -FilePath $nativeDesktopExe -WorkingDirectory $ProjectDir
    } else {
        Start-Process -FilePath "wscript.exe" -ArgumentList "`"$launcherVbs`""
    }
}
