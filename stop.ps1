# 结束本目录启动的操作台、检测进程及其子进程。双击「结束检测软件.bat」即可。
$ErrorActionPreference = 'SilentlyContinue'
$root = $PSScriptRoot

try {
    Invoke-WebRequest 'http://127.0.0.1:8765/api/runtime/stop' -Method POST -UseBasicParsing -TimeoutSec 5 | Out-Null
    Start-Sleep -Seconds 1
} catch {}

$patterns = @(
    ([regex]::Escape($root) + '\\start\.ps1'),
    ([regex]::Escape((Join-Path $root '启动检测软件.bat'))),
    'uvicorn\s+backend\.main:app',
    'vision_core\.(runner|snapshot)'
)

$all = @(Get-CimInstance Win32_Process)
$match = [System.Collections.Generic.HashSet[int]]::new()
foreach ($proc in $all) {
    $cmd = $proc.CommandLine
    if (-not $cmd) { continue }
    foreach ($pattern in $patterns) {
        if ($cmd -match $pattern) {
            [void]$match.Add([int]$proc.ProcessId)
            break
        }
    }
}

# 相机 worker 由检测进程拉起，命令行里没有工程路径，要顺着父进程一起结束。
$changed = $true
while ($changed) {
    $changed = $false
    foreach ($proc in $all) {
        $pidValue = [int]$proc.ProcessId
        $parent = [int]$proc.ParentProcessId
        if ($match.Contains($parent) -and -not $match.Contains($pidValue)) {
            [void]$match.Add($pidValue)
            $changed = $true
        }
    }
}

# 不要结束正在执行本脚本的窗口。
$keep = [System.Collections.Generic.HashSet[int]]::new()
$cursor = $PID
while ($cursor -and -not $keep.Contains($cursor)) {
    [void]$keep.Add($cursor)
    $parent = [int](($all | Where-Object { $_.ProcessId -eq $cursor } | Select-Object -First 1).ParentProcessId)
    if ($parent -le 0) { break }
    $cursor = $parent
}

$targets = @($match | Where-Object { -not $keep.Contains($_) })
if (-not $targets) {
    Write-Host '没有发现正在运行的检测软件进程。'
    exit 0
}

foreach ($procId in $targets) {
    & taskkill.exe /PID $procId /T /F | Out-Null
}
Write-Host ("已结束 {0} 个相关进程。" -f $targets.Count)
exit 0
