# 처음 한 번: 가상환경 + 패키지 설치 + .env 준비 (+ 코드 생성용 GoogleTest 캐시)
# 사용: powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

# 1) Python 3.12 이상 — PATH의 python이 Microsoft Store 자리표시자(WindowsApps)인 PC가 많아 설치 위치도 직접 찾는다
function Test-Py([string]$exe, [string[]]$pre = @()) {
    try {
        $v = (& $exe @pre --version) 2>$null
        return ($v -match 'Python 3\.(1[2-9]|[2-9]\d)')
    } catch { return $false }
}
$candidates = @()
foreach ($launcher in @((Get-Command py -ErrorAction SilentlyContinue).Source, "$env:LOCALAPPDATA\Programs\Python\Launcher\py.exe", "$env:WINDIR\py.exe")) {
    if ($launcher -and (Test-Path $launcher)) { $candidates += , @($launcher, @('-3')) }
}
$onPath = (Get-Command python -ErrorAction SilentlyContinue).Source
if ($onPath -and $onPath -notmatch 'WindowsApps') { $candidates += , @($onPath, @()) }
foreach ($dir in @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles", "${env:ProgramFiles(x86)}")) {
    Get-ChildItem $dir -Directory -Filter 'Python3*' -ErrorAction SilentlyContinue | Sort-Object Name -Descending |
        ForEach-Object { $candidates += , @((Join-Path $_.FullName 'python.exe'), @()) }
}
$pyExe = $null; $pyPre = @()
foreach ($c in $candidates) {
    if ((Test-Path $c[0]) -and (Test-Py $c[0] $c[1])) { $pyExe = $c[0]; $pyPre = $c[1]; break }
}
if (-not $pyExe) { Write-Error 'Python 3.12 이상이 필요합니다. https://www.python.org/downloads/ 에서 설치하세요 (설치 후 새 PowerShell 창에서 다시).' }
Write-Output "Python: $pyExe $($pyPre -join ' ')"

# 2) 가상환경 + 패키지
if (-not (Test-Path '.venv\Scripts\python.exe')) {
    Write-Output '가상환경 만드는 중 (.venv)...'
    & $pyExe @pyPre -m venv .venv
    if ($LASTEXITCODE -ne 0) { Write-Error '가상환경을 만들지 못했습니다.' }
}
$py = Join-Path $root '.venv\Scripts\python.exe'
Write-Output '패키지 설치 중 (1~3분)...'
& $py -m pip install --upgrade pip --quiet
& $py -m pip install -e '.[dev]' --quiet
if ($LASTEXITCODE -ne 0) { Write-Error '패키지 설치 실패' }

# 3) .env (API 키)
if (-not (Test-Path '.env')) {
    Copy-Item '.env.example' '.env'
    Write-Output '.env를 만들었습니다 → 메모장으로 열어 ANTHROPIC_API_KEY= 뒤에 키를 넣으세요.'
} elseif (-not (Select-String -Path '.env' -Pattern '^ANTHROPIC_API_KEY=\S+' -Quiet)) {
    Write-Output '.env에 ANTHROPIC_API_KEY가 비어 있습니다. 키를 넣으세요.'
} else {
    Write-Output '.env: API 키 확인됨'
}

# 4) 코드 생성 agent용 C++ 도구 (없어도 조회·분석은 동작)
$ok = & $py -c "from agents.codegen_agent.builder import tool; import shutil; print(all(shutil.which(tool(t)) for t in ('cmake','ninja','g++')))"
if ($ok -eq 'True') {
    Write-Output 'C++ 도구(cmake·ninja·g++) 확인됨 → GoogleTest 준비 중 (처음 한 번, 1~2분)...'
    & $py -m agents.codegen_agent.setup_deps
} else {
    Write-Output 'C++ 도구가 없습니다 → 코드 생성만 동작하지 않습니다. 필요하면:'
    Write-Output '  winget install BrechtSanders.WinLibs.POSIX.UCRT'
    Write-Output '  (설치 후 새 PowerShell 창에서 scripts\setup.ps1 을 다시 실행)'
}
Write-Output ''
Write-Output '준비 끝. 실행: powershell -ExecutionPolicy Bypass -File scripts\run_all.ps1'
