# 보낼 zip 만들기 (.env·.venv·shared·개인 문서는 빠진다)
# 사용:
#   powershell -ExecutionPolicy Bypass -File scripts\make_zip.ps1               → 마지막 커밋 내용만
#   powershell -ExecutionPolicy Bypass -File scripts\make_zip.ps1 -WorkingTree  → 지금 폴더의 파일 (커밋 안 한 변경·새 파일 포함)
# 결과: 프로젝트 상위 폴더에 fab_agents.zip (압축을 풀면 fab_agents\ 폴더)
param([switch]$WorkingTree)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$git = (Get-Command git -ErrorAction SilentlyContinue).Source
if (-not $git) { $git = 'C:\Program Files\Git\cmd\git.exe' }
$out = Join-Path (Split-Path -Parent $root) 'fab_agents.zip'

if (-not $WorkingTree) {
    $dirty = & $git status --porcelain --untracked-files=no
    if ($dirty) { Write-Output '주의: 커밋되지 않은 변경이 있습니다. zip에는 마지막 커밋 내용만 들어갑니다 (지금 파일을 담으려면 -WorkingTree).' }
    & $git archive --format=zip --prefix=fab_agents/ -o $out HEAD
    Write-Output "만듦: $out ($([math]::Round((Get-Item $out).Length / 1MB, 1)) MB)"
    return
}

# 지금 폴더: git이 추적하는 파일 + .gitignore에 안 걸린 새 파일. 개인·작업 중 문서는 뺀다
$exclude = '^(final_report/|docs/memory_trim_plan\.md$|\.claude/settings\.local\.json$)'
$files = & $git -c core.quotepath=false ls-files -c -o --exclude-standard |
    Where-Object { $_ -notmatch $exclude -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Sort-Object -Unique

# 비밀 키가 섞이지 않았는지
$leak = $files | Where-Object { $_ -notmatch '\.(db|parquet|pdf|zip|png|jpg)$' } |
    Where-Object { Select-String -LiteralPath $_ -Pattern 'sk-ant-[A-Za-z0-9_-]{10,}' -Quiet }
if ($leak) { Write-Error "API 키로 보이는 문자열이 있는 파일: $($leak -join ', ') — zip을 만들지 않았습니다." }

$list = Join-Path $env:TEMP 'fab_zip_files.txt'
[IO.File]::WriteAllLines($list, [string[]]$files, (New-Object Text.UTF8Encoding($false)))
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { $py = 'python' }
& $py -c @"
import sys, zipfile
root, lst, out = sys.argv[1], sys.argv[2], sys.argv[3]
names = [l for l in open(lst, encoding='utf-8').read().splitlines() if l]
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
    for n in names:
        z.write(root + '/' + n, 'fab_agents/' + n)
print(len(names))
"@ $root $list $out | ForEach-Object { Write-Output "파일 $_ 개" }
Remove-Item $list -ErrorAction SilentlyContinue
Write-Output "만듦: $out ($([math]::Round((Get-Item $out).Length / 1MB, 1)) MB) — 지금 폴더 기준"
