# 보낼 zip 만들기 — git에 올라간 파일만 담는다 (.env·.venv·shared·개인 문서는 자동으로 빠짐)
# 사용: powershell -ExecutionPolicy Bypass -File scripts\make_zip.ps1   → 프로젝트 상위 폴더에 fab_agents.zip
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$git = (Get-Command git -ErrorAction SilentlyContinue).Source
if (-not $git) { $git = 'C:\Program Files\Git\cmd\git.exe' }
$dirty = & $git status --porcelain --untracked-files=no
if ($dirty) { Write-Output '주의: 커밋되지 않은 변경이 있습니다. zip에는 마지막 커밋 내용만 들어갑니다.' }
$out = Join-Path (Split-Path -Parent $root) 'fab_agents.zip'
& $git archive --format=zip --prefix=fab_agents/ -o $out HEAD
Write-Output "만듦: $out ($([math]::Round((Get-Item $out).Length / 1MB, 1)) MB)"
