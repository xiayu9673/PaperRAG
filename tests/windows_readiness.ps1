$ErrorActionPreference = "Stop"
$source = Get-Content -LiteralPath (Join-Path $PSScriptRoot "..\install.ps1") -Raw -Encoding UTF8
$tokens = $null
$errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw "The Windows installer could not be parsed." }
$wait = $tree.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq "Wait-InstalledBackend"
}, $true)
if (-not $wait) { throw "Missing installer readiness check" }
. ([scriptblock]::Create($wait.Extent.Text))

# Only disposable processes created by this test are passed to the wait function.
$expectedVersion = "test"
$script:attempts = 0
function Get-ProjectBackendHealth {
    $script:attempts++
    if ($script:attempts -eq 2) { return @{version="test"} }
    return $null
}
$argsForChild = @("-NoProfile", "-NonInteractive", "-Command", "Start-Sleep -Seconds 40")
$one = Start-Process powershell.exe -PassThru -WindowStyle Hidden -ArgumentList $argsForChild
$two = Start-Process powershell.exe -PassThru -WindowStyle Hidden -ArgumentList $argsForChild
try {
    if (-not (Wait-InstalledBackend $one 10)) { throw "Delayed readiness failed" }
    if (Wait-InstalledBackend $two 1) { throw "Unexpected success on timeout" }
    if (-not $two.HasExited -or $one.HasExited) { throw "Timeout stopped the wrong process" }
    Write-Host "PASS: Windows delayed startup, timeout and process isolation"
} finally {
    foreach ($process in @($one, $two)) {
        if (-not $process.HasExited) { $process.Kill() }
        $process.Dispose()
    }
}
