param(
    [string]$Python = '',
    [int]$Port = 8765,
    [string]$Listen = '127.0.0.1',
    [switch]$Build,
    [switch]$NoBrowser
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Find-Python {
    $candidates = @($env:VISION_PYTHON)
    if ($env:CONDA_PREFIX) { $candidates += Join-Path $env:CONDA_PREFIX 'python.exe' }
    foreach ($base in @("$env:USERPROFILE\anaconda3", "$env:USERPROFILE\miniconda3", "D:\Users\$env:USERNAME\anaconda3", 'C:\ProgramData\anaconda3', 'D:\anaconda3')) {
        $candidates += Join-Path $base 'envs\yolo_env\python.exe'
    }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) { return $candidate }
    }
    return 'python'
}

if (-not $Python) { $Python = Find-Python }
& $Python -c "import fastapi, uvicorn, ultralytics, cv2" 2>$null
if ($LASTEXITCODE) {
    Write-Host "Python 环境缺少依赖：$Python" -ForegroundColor Red
    Write-Host "请使用 -Python 指定 yolo_env 的 python.exe，或执行：$Python -m pip install -r backend/requirements.txt"
    exit 1
}

if ($Build -or -not (Test-Path 'frontend/dist/index.html')) {
    $npm = (Get-Command npm.cmd -ErrorAction SilentlyContinue).Source
    if (-not $npm) { $npm = "$env:ProgramFiles/nodejs/npm.cmd" }
    if (-not (Test-Path $npm)) { Write-Host '未找到 Node.js，无法构建前端（frontend/dist 缺失）' -ForegroundColor Red; exit 1 }
    $env:Path = "$(Split-Path $npm);$env:Path"
    Push-Location frontend
    try {
        if (-not (Test-Path 'node_modules')) { & $npm ci --no-audit --no-fund; if ($LASTEXITCODE) { throw 'npm ci failed' } }
        & $npm run build
        if ($LASTEXITCODE) { throw '前端构建失败' }
    } finally { Pop-Location }
}

$url = "http://${Listen}:$Port"
if ($Listen -eq '0.0.0.0') { $url = "http://127.0.0.1:$Port" }
$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($busy) {
    Write-Host "端口 $Port 已被进程 $($busy.OwningProcess) 占用，浏览器会连到旧服务并提示 Not Found。" -ForegroundColor Red
    Write-Host "请先关掉之前的操作台窗口（或结束该进程），再重新双击启动。" -ForegroundColor Red
    exit 1
}

Write-Host "链轨视觉检测操作台  $url   (Python: $Python)" -ForegroundColor Cyan
Write-Host '关闭本窗口或按 Ctrl+C 将停止检测并退出软件。'
$server = Start-Process -FilePath $Python -ArgumentList '-m', 'uvicorn', 'backend.main:app', '--host', $Listen, '--port', $Port -NoNewWindow -PassThru

$ready = $false
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline -and -not $server.HasExited) {
    try {
        $probe = Invoke-WebRequest "$url/api/settings" -UseBasicParsing -TimeoutSec 2
        if ($probe.StatusCode -eq 200) { $ready = $true; break }
    } catch { Start-Sleep -Milliseconds 400 }
}
if (-not $ready) {
    if (-not $server.HasExited) { Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue }
    Write-Host "操作台服务没有在 30 秒内就绪。若窗口里有报错，请把那段文字发出来。" -ForegroundColor Red
    exit 1
}
Write-Host "操作台已就绪。" -ForegroundColor Green

if (-not $NoBrowser) {
    $edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($edge) { Start-Process $edge "--app=$url --start-maximized" } else { Start-Process $url }
}

$server.WaitForExit()
exit $server.ExitCode
