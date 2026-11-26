# 이 폴더에서 띄운 agent·웹 프로세스만 종료한다 (다른 폴더의 실행은 건드리지 않음).
# 사용: powershell -ExecutionPolicy Bypass -File scripts\stop_all.ps1
# 주의: 처리 중인 요청이 있으면 끊긴다 — Main은 다음 질문 때 끊긴 대화 기록을 스스로 복구한다 (B38)
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$venvPy = [regex]::Escape((Join-Path $root '.venv\Scripts\python.exe'))
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match $venvPy -and $_.CommandLine -match 'agents\.(main|db|analysis|codegen)_agent|web\.app' }
foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
# venv의 python.exe는 실제 파이썬을 자식으로 띄우므로, 위에서 안 잡힌 자식도 포트로 정리
foreach ($port in 3700, 3701, 3702, 3703, 8000) {
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)"
        if ($owner.CommandLine -match 'agents\.|web\.app') { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    }
}
Write-Output "종료: $(@($procs).Count)개 프로세스"
