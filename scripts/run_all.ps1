# agent 4개(main :3700, db :3701, analysis :3702, codegen :3703) + 웹 화면(:8000)을 백그라운드로 띄운다.
# 사용: powershell -ExecutionPolicy Bypass -File scripts\run_all.ps1
# 종료: powershell -ExecutionPolicy Bypass -File scripts\stop_all.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { Write-Error '먼저 scripts\setup.ps1 을 실행하세요 (.venv 없음).' }
if (-not (Test-Path '.env') -or -not (Select-String -Path '.env' -Pattern '^ANTHROPIC_API_KEY=\S+' -Quiet)) {
    Write-Error '.env에 ANTHROPIC_API_KEY가 없습니다. .env.example을 .env로 복사하고 키를 넣으세요.'
}

$services = [ordered]@{
    db       = @{ args = @('-m', 'agents.db_agent');       port = 3701 }
    analysis = @{ args = @('-m', 'agents.analysis_agent'); port = 3702 }
    codegen  = @{ args = @('-m', 'agents.codegen_agent');  port = 3703 }
    main     = @{ args = @('-m', 'agents.main_agent');     port = 3700 }
    web      = @{ args = @('-m', 'web.app');               port = 8000 }
}

# 포트가 이미 쓰이는지 (다른 실행이 떠 있으면 먼저 stop_all)
$busy = foreach ($s in $services.Values) {
    if (Get-NetTCPConnection -LocalPort $s.port -State Listen -ErrorAction SilentlyContinue) { $s.port }
}
if ($busy) { Write-Error "이미 사용 중인 포트: $($busy -join ', '). scripts\stop_all.ps1 로 먼저 종료하세요." }

$logDir = Join-Path $root 'shared\logs'
New-Item -ItemType Directory -Force $logDir | Out-Null
foreach ($name in $services.Keys) {
    Start-Process -FilePath $py -ArgumentList $services[$name].args -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardError (Join-Path $logDir "$name.stderr.log") -RedirectStandardOutput (Join-Path $logDir "$name.stdout.log")
}

$allOk = $true
foreach ($name in $services.Keys) {
    $port = $services[$name].port
    $path = if ($name -eq 'web') { '/api/health' } else { '/health' }
    $ok = $false
    for ($i = 0; $i -lt 60 -and -not $ok; $i++) {
        try { Invoke-RestMethod "http://127.0.0.1:$port$path" -TimeoutSec 1 | Out-Null; $ok = $true } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $ok) { $allOk = $false }
    Write-Output ("{0,-9} :{1}  {2}" -f $name, $port, $(if ($ok) { 'OK' } else { "실패 → shared\logs\$name.stderr.log 확인" }))
}
Write-Output ''
if ($allOk) { Write-Output '브라우저에서 열기: http://127.0.0.1:8000' } else { Write-Output '일부가 뜨지 않았습니다. 위 로그를 확인하세요.' }
