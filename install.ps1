param(
    [switch]$CheckOnly,
    [switch]$InitConfigOnly,
    [switch]$NoLaunch,
    [switch]$RestartBackend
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

function Initialize-UserConfig {
    if (Test-Path -LiteralPath $cfgToml -PathType Leaf) {
        Write-Ok "保留已有配置 config.toml"
        return
    }
    if (-not (Test-Path -LiteralPath $cfgExample -PathType Leaf)) {
        throw "缺少 config.example.toml，请重新解压完整安装包。"
    }
    [System.IO.File]::Copy($cfgExample, $cfgToml, $false)
    Write-Ok "已从 config.example.toml 生成默认配置文件 config.toml"
}

if ($InitConfigOnly) {
    if ($CheckOnly) { throw "-CheckOnly 与 -InitConfigOnly 不能同时使用。" }
    Initialize-UserConfig
    exit 0
}

function Get-ModelCacheStatus([string]$PythonExe) {
    if ($PythonExe) {
        try {
            $configPath = if (Test-Path -LiteralPath $cfgToml -PathType Leaf) { $cfgToml } else { $cfgExample }
            $result = & $PythonExe (Join-Path $ProjectDir "src\paper_rag\model_cache.py") $configPath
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
                    Write-Warn "已取消管理员权限授权（UAC），Visual C++ 运行库未能自动安装。"
                    throw "您取消了管理员权限提示（UAC）。请重新运行安装程序并在弹窗中点击「是」，或手动下载安装：$vcUrl"
                }
                throw "启动 Visual C++ 运行库安装程序失败：$($_.Exception.Message)。请手动下载安装：$vcUrl"
            }
        } finally {
            if (Test-Path $vcInstaller) {
                Remove-Item -Path $vcInstaller -Force -ErrorAction SilentlyContinue
            }
        }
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
        if ($LASTEXITCODE -ne 0) {
            throw "Python 3.12 自动下载安装失败（退出码 $LASTEXITCODE），请检查网络连接或代理设置后重试。"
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
            & $venvPy -m paper_rag.cli --config $cfgToml warmup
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
                Write-Warn "第 1 次模型下载失败（退出码 $warmupExit），已自动强制切换国内镜像 $($env:HF_ENDPOINT) 准备重试（剩余 $remainingAfter 次）..."
            } else {
                Write-Warn "第 $attempt 次模型下载未完成（退出码 $warmupExit），3 秒后自动断点续传重试（剩余 $remainingAfter 次）..."
            }
            Start-Sleep -Seconds 3
        }
    }
    if (-not $warmupOk) {
        throw "离线模型预热连续 $maxAttempts 次失败，请检查网络连接（或改用内置模型的 Full 完整离线安装包）后重试。"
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
    if ($listeners | Where-Object { $_.Port -eq $port -and $_.Address.ToString() -in @("127.0.0.1", "0.0.0.0", "::", "::1") }) {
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
