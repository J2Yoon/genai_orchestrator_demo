# mock 에이전트 3개(db :3701, analysis :3702, codegen :3703)를 백그라운드로 띄운다.
# 사용: powershell -ExecutionPolicy Bypass -File scripts\run_mocks.ps1
# 종료: Get-Process python | Where-Object { $_.CommandLine -match 'mocks.server' } | Stop-Process
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$py = Join-Path $root '.venv\Scripts\python.exe'
$logDir = Join-Path $root 'shared\logs'
New-Item -ItemType Directory -Force $logDir | Out-Null

Push-Location $root
& $py -m mocks.server prepare
Pop-Location

foreach ($agent in @('db', 'analysis', 'codegen')) {
    Start-Process -FilePath $py -ArgumentList '-m', 'mocks.server', $agent -WorkingDirectory $root `
        -WindowStyle Hidden -RedirectStandardError (Join-Path $logDir "mock_$agent.stderr.log")
}

$ports = @{ db = 3701; analysis = 3702; codegen = 3703 }
foreach ($agent in $ports.Keys) {
    $ok = $false
    for ($i = 0; $i -lt 30 -and -not $ok; $i++) {
        try { $ok = (Invoke-RestMethod "http://127.0.0.1:$($ports[$agent])/health" -TimeoutSec 1).status -eq 'ok' } catch { Start-Sleep -Milliseconds 500 }
    }
    Write-Output ("{0,-9} :{1} {2}" -f $agent, $ports[$agent], $(if ($ok) { 'OK' } else { 'FAILED' }))
}
