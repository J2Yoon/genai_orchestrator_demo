# 반도체 불량 분석 데모용 mock 데이터 생성기
# 사용: powershell -ExecutionPolicy Bypass -File mock_data\db\generate_mock_db.ps1
# 출력: mock_data\db\csv\*.csv, mock_data\eval\ground_truth.json
# 시드 고정(42) → 매번 같은 데이터.
#
# 심어둔 시나리오(정답):
#  S1 (주 시나리오) ETCH-02 CH-B RF 반사전력(RF_REFL_PWR) 드리프트
#      2026-11-16부터 점진 상승 → Edge 영역 PARTICLE 결함 증가 → 수율 하락(최대 약 -20%p)
#      RF_REFL_PWR은 레시피 스펙(USL 30W) 안이라 기존 스펙 인터록으로는 못 잡음 → FDC 인터록 필요
#      11-18, 11-20, 11-21 RF matcher 경고 알람(자동 해제)
#  S2 (부 시나리오) CMP-01 패드 수명 말기
#      2026-11-09 00:00 ~ 11-11 09:00 CMP-01 진행 Wafer 일부에 선형 SCRATCH, PAD_TEMP 상승
#      11-11 09:00 패드 교체 후 정상화

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$csvDir = Join-Path $root 'csv'
$evalDir = Join-Path (Split-Path -Parent $root) 'eval'
New-Item -ItemType Directory -Force $csvDir | Out-Null
New-Item -ItemType Directory -Force $evalDir | Out-Null

$inv = [Globalization.CultureInfo]::InvariantCulture
$rng = New-Object System.Random 42
function Get-U { $script:rng.NextDouble() }
function Get-N([double]$mu, [double]$sd) {
    $u1 = 1.0 - $script:rng.NextDouble(); $u2 = $script:rng.NextDouble()
    return $mu + $sd * [Math]::Sqrt(-2.0 * [Math]::Log($u1)) * [Math]::Cos(2.0 * [Math]::PI * $u2)
}
function F([double]$v, [string]$fmt = '0.###') { $v.ToString($fmt, $script:inv) }
function T([datetime]$t) { $t.ToString('yyyy-MM-dd HH:mm:ss', $script:inv) }
function Pick($arr) { $arr[$script:rng.Next($arr.Count)] }

$sb = @{}
function Add-Row([string]$table, [string]$line) { [void]$script:sb[$table].AppendLine($line) }
function Init-Table([string]$table, [string]$header) {
    $script:sb[$table] = New-Object System.Text.StringBuilder
    [void]$script:sb[$table].AppendLine($header)
}

# ---------------- 마스터 ----------------
Init-Table 'product' 'product_id,product_type,die_per_wafer'
$products = @(
    @{ id = 'D1X-8G'; type = 'DRAM'; die = 620; base = 91.5; sd = 2.0; w = 0.7 },
    @{ id = 'N2Y-512'; type = 'NAND'; die = 480; base = 89.0; sd = 2.2; w = 0.3 }
)
foreach ($p in $products) { Add-Row 'product' "$($p.id),$($p.type),$($p.die)" }

Init-Table 'process_step' 'step_id,step_seq,step_name,eqp_type'
$steps = @(
    @{ id = 'PHOTO_GATE'; seq = 1; name = 'Gate Photo'; type = 'PHOTO'; eqps = @('PHOTO-01', 'PHOTO-02'); ch = @('CH-A') },
    @{ id = 'ETCH_GATE'; seq = 2; name = 'Gate Etch'; type = 'ETCH'; eqps = @('ETCH-01', 'ETCH-02'); ch = @('CH-A', 'CH-B') },
    @{ id = 'CVD_ILD'; seq = 3; name = 'ILD Oxide CVD'; type = 'CVD'; eqps = @('CVD-01', 'CVD-02'); ch = @('CH-A', 'CH-B') },
    @{ id = 'CMP_ILD'; seq = 4; name = 'ILD CMP'; type = 'CMP'; eqps = @('CMP-01', 'CMP-02'); ch = @('CH-A') },
    @{ id = 'IMPLANT_SD'; seq = 5; name = 'S/D Implant'; type = 'IMPLANT'; eqps = @('IMP-01'); ch = @('CH-A') },
    @{ id = 'METAL_DEP'; seq = 6; name = 'Metal1 PVD'; type = 'PVD'; eqps = @('PVD-01'); ch = @('CH-A', 'CH-B') }
)
Init-Table 'equipment' 'eqp_id,chamber,eqp_type,step_id,install_date'
foreach ($s in $steps) {
    Add-Row 'process_step' "$($s.id),$($s.seq),$($s.name),$($s.type)"
    foreach ($e in $s.eqps) { foreach ($c in $s.ch) { Add-Row 'equipment' "$e,$c,$($s.type),$($s.id),2023-0$([int](1 + $rng.Next(8)))-15" } }
}

# 센서 / 레시피 스펙: sensor_id, name, unit, target, lsl, usl, 정상 sd
$sensorDefs = @{
    'ETCH' = @(
        @('RF_FWD_PWR', 'RF Forward Power', 'W', 800, 760, 840, 6),
        @('RF_REFL_PWR', 'RF Reflected Power', 'W', 10, 0, 30, 1.2),
        @('CHAMBER_PRESS', 'Chamber Pressure', 'mTorr', 30, 27, 33, 0.4),
        @('ESC_TEMP', 'ESC Temperature', 'degC', 60, 57, 63, 0.5),
        @('CF4_FLOW', 'CF4 Gas Flow', 'sccm', 100, 95, 105, 0.8)
    )
    'CVD'  = @(
        @('HEATER_TEMP', 'Heater Temperature', 'degC', 400, 395, 405, 0.8),
        @('CHAMBER_PRESS', 'Chamber Pressure', 'Torr', 2.5, 2.3, 2.7, 0.03),
        @('SIH4_FLOW', 'SiH4 Gas Flow', 'sccm', 250, 240, 260, 1.5)
    )
    'CMP'  = @(
        @('DOWN_FORCE', 'Head Down Force', 'psi', 3.0, 2.7, 3.3, 0.04),
        @('PAD_TEMP', 'Pad Temperature', 'degC', 45, 41, 49, 0.6),
        @('SLURRY_FLOW', 'Slurry Flow', 'ml/min', 200, 185, 215, 2.0)
    )
}
$recipeOf = @{
    'PHOTO_GATE' = 'RCP_PHOTO_GATE_V2'; 'ETCH_GATE' = 'RCP_ETCH_GATE_V3'; 'CVD_ILD' = 'RCP_CVD_ILD_V1'
    'CMP_ILD' = 'RCP_CMP_ILD_V4'; 'IMPLANT_SD' = 'RCP_IMP_SD_V2'; 'METAL_DEP' = 'RCP_PVD_M1_V1'
}
$fdcStep = @{ 'ETCH_GATE' = 'ETCH'; 'CVD_ILD' = 'CVD'; 'CMP_ILD' = 'CMP' }
Init-Table 'sensor' 'eqp_type,sensor_id,sensor_name,unit,data_type'
Init-Table 'recipe_spec' 'recipe_id,step_id,sensor_id,target,lsl,usl'
foreach ($st in $fdcStep.Keys) {
    $t = $fdcStep[$st]
    foreach ($d in $sensorDefs[$t]) {
        Add-Row 'sensor' "$t,$($d[0]),$($d[1]),$($d[2]),REAL"
        Add-Row 'recipe_spec' "$($recipeOf[$st]),$st,$($d[0]),$(F $d[3]),$(F $d[4]),$(F $d[5])"
    }
}

Init-Table 'defect_class' 'class_code,class_name,killer_ratio'
Add-Row 'defect_class' 'PARTICLE,Particle,0.45'
Add-Row 'defect_class' 'SCRATCH,Scratch,0.60'
Add-Row 'defect_class' 'RESIDUE,Etch Residue,0.30'
Add-Row 'defect_class' 'PATTERN_DEFECT,Pattern Defect,0.50'
Add-Row 'defect_class' 'VOID,Void,0.35'

Init-Table 'bin_code' 'bin_no,bin_name'
foreach ($b in @('1,GOOD', '3,FUNCTION_FAIL', '4,LEAKAGE_FAIL', '5,SPEED_FAIL', '7,PARTICLE_RELATED_FAIL', '8,SCRATCH_RELATED_FAIL')) { Add-Row 'bin_code' $b }

# ---------------- 트랜잭션 ----------------
Init-Table 'lot' 'lot_id,product_id,start_time,wafer_count'
Init-Table 'wafer' 'wafer_id,lot_id,slot_no'
Init-Table 'wafer_history' 'wafer_id,step_id,eqp_id,chamber,recipe_id,track_in,track_out'
Init-Table 'fdc_summary' 'wafer_id,step_id,eqp_id,chamber,sensor_id,mean_val,max_val,std_val'
Init-Table 'defect' 'defect_id,wafer_id,inspect_step,x_mm,y_mm,size_um,class_code'
Init-Table 'wafer_yield' 'wafer_id,test_time,total_die,good_die,yield_pct'
Init-Table 'wafer_bin' 'wafer_id,bin_no,die_count'

$driftStart = [datetime]'2026-11-16 00:00:00'
$driftSpanH = 6 * 24.0
$padWornFrom = [datetime]'2026-11-09 00:00:00'
$padWornTo = [datetime]'2026-11-11 09:00:00'
$day0 = [datetime]'2026-11-02'
$defectId = 0
$gt = @{ s1_wafers = New-Object System.Collections.ArrayList; s2_wafers = New-Object System.Collections.ArrayList }
$randClasses = @('PARTICLE', 'PARTICLE', 'RESIDUE', 'RESIDUE', 'PATTERN_DEFECT', 'PATTERN_DEFECT', 'VOID')

function Add-Defect($waferId, $step, $x, $y, $size, $cls) {
    $script:defectId++
    Add-Row 'defect' "$($script:defectId),$waferId,$step,$(F $x '0.0'),$(F $y '0.0'),$(F $size '0.00'),$cls"
}
function Get-DiskPoint([double]$rMin, [double]$rMax) {
    [double]$u = $script:rng.NextDouble()
    [double]$rad = [Math]::Sqrt($rMin * $rMin + $u * ($rMax * $rMax - $rMin * $rMin))
    [double]$ang = $script:rng.NextDouble() * 2 * [Math]::PI
    return , @(($rad * [Math]::Cos($ang)), ($rad * [Math]::Sin($ang)))
}

for ($day = 0; $day -lt 21; $day++) {
    for ($k = 0; $k -lt 4; $k++) {
        $start = $day0.AddDays($day).AddHours(6 * $k + $rng.Next(0, 3))
        $lotId = 'LT' + $start.ToString('MMdd') + '-0' + ($k + 1)
        $prod = if ((Get-U) -lt 0.7) { $products[0] } else { $products[1] }
        Add-Row 'lot' "$lotId,$($prod.id),$(T $start),25"
        # Lot 단위 설비 배정(챔버는 Wafer마다 번갈아)
        $lotEqp = @{}
        foreach ($s in $steps) { $lotEqp[$s.id] = Pick $s.eqps }

        for ($slot = 1; $slot -le 25; $slot++) {
            $wid = '{0}-W{1:00}' -f $lotId, $slot
            Add-Row 'wafer' "$wid,$lotId,$slot"
            $s1 = 0.0; $s2 = $false; $etchIn = $null; $cmpIn = $null

            foreach ($s in $steps) {
                $eqp = $lotEqp[$s.id]
                $ch = if ($s.ch.Count -gt 1) { $s.ch[($slot + $day) % 2] } else { 'CH-A' }
                $tin = $start.AddHours(8 * ($s.seq - 1)).AddMinutes(4 * $slot)
                $tout = $tin.AddMinutes(3 + $rng.Next(0, 3))
                Add-Row 'wafer_history' "$wid,$($s.id),$eqp,$ch,$($recipeOf[$s.id]),$(T $tin),$(T $tout)"

                if ($s.id -eq 'ETCH_GATE') {
                    $etchIn = $tin
                    if ($eqp -eq 'ETCH-02' -and $ch -eq 'CH-B' -and $tin -ge $driftStart) {
                        $s1 = [Math]::Min(1.0, ($tin - $driftStart).TotalHours / $driftSpanH)
                    }
                }
                if ($s.id -eq 'CMP_ILD') {
                    $cmpIn = $tin
                    if ($eqp -eq 'CMP-01' -and $tin -ge $padWornFrom -and $tin -lt $padWornTo -and (Get-U) -lt 0.55) { $s2 = $true }
                }

                if ($fdcStep.ContainsKey($s.id)) {
                    foreach ($d in $sensorDefs[$fdcStep[$s.id]]) {
                        $mu = [double]$d[3]; $sd = [double]$d[6]
                        $mean = Get-N $mu $sd
                        $mx = $mean + [Math]::Abs((Get-N 0 $sd)) * 2
                        $sdev = [Math]::Abs((Get-N ($sd * 0.8) ($sd * 0.1)))
                        if ($s.id -eq 'ETCH_GATE' -and $d[0] -eq 'RF_REFL_PWR' -and $s1 -gt 0) {
                            $mean = Get-N (10 + 17 * $s1) 1.2
                            $mx = $mean + 2 + 4 * $s1 + [Math]::Abs((Get-N 0 1))
                            $sdev = 1.0 + 2.5 * $s1
                        }
                        if ($s.id -eq 'CMP_ILD' -and $d[0] -eq 'PAD_TEMP' -and $eqp -eq 'CMP-01' -and $tin -ge $padWornFrom -and $tin -lt $padWornTo) {
                            $mean = Get-N 47.5 0.7
                            $mx = $mean + 1.5 + [Math]::Abs((Get-N 0 0.8))
                        }
                        Add-Row 'fdc_summary' "$wid,$($s.id),$eqp,$ch,$($d[0]),$(F $mean),$(F $mx),$(F $sdev)"
                    }
                }
            }

            # ---- 결함: ETCH_GATE 후 검사 ----
            $nBase = [Math]::Max(0, [int][Math]::Round((Get-N 7 2.5)))
            for ($i = 0; $i -lt $nBase; $i++) {
                $p = Get-DiskPoint 0 148
                Add-Defect $wid 'ETCH_GATE' $p[0] $p[1] ([Math]::Abs((Get-N 0.25 0.12)) + 0.05) (Pick $randClasses)
            }
            if ($s1 -gt 0) {
                [void]$gt.s1_wafers.Add($wid)
                $nEdge = [Math]::Max(0, [int][Math]::Round(45 * [Math]::Pow($s1, 1.2) + (Get-N 0 3)))
                for ($i = 0; $i -lt $nEdge; $i++) {
                    $p = Get-DiskPoint 128 149
                    Add-Defect $wid 'ETCH_GATE' $p[0] $p[1] ([Math]::Abs((Get-N 0.35 0.15)) + 0.08) 'PARTICLE'
                }
            }
            # ---- 결함: CMP_ILD 후 검사 ----
            $nCmp = [Math]::Max(0, [int][Math]::Round((Get-N 2 1.2)))
            for ($i = 0; $i -lt $nCmp; $i++) {
                $p = Get-DiskPoint 0 148
                Add-Defect $wid 'CMP_ILD' $p[0] $p[1] ([Math]::Abs((Get-N 0.3 0.1)) + 0.05) (Pick @('PARTICLE', 'RESIDUE', 'VOID'))
            }
            if ($s2) {
                [void]$gt.s2_wafers.Add($wid)
                $p0 = Get-DiskPoint 0 90
                $ang = (Get-U) * [Math]::PI
                $len = 60 + (Get-U) * 60
                $nScr = 12 + $rng.Next(0, 19)
                for ($i = 0; $i -lt $nScr; $i++) {
                    $tt = ($i / [double]$nScr - 0.5) * $len
                    Add-Defect $wid 'CMP_ILD' ($p0[0] + $tt * [Math]::Cos($ang) + (Get-N 0 0.6)) ($p0[1] + $tt * [Math]::Sin($ang) + (Get-N 0 0.6)) ([Math]::Abs((Get-N 1.5 0.5)) + 0.3) 'SCRATCH'
                }
            }

            # ---- 수율 / Bin ----
            $total = $prod.die
            $y = Get-N $prod.base $prod.sd
            $lossP = 0.0; $lossS = 0.0
            if ($s1 -gt 0) { $lossP = [Math]::Max(0, 20 * $s1 + (Get-N 0 1.5)) }
            if ($s2) { $lossS = 6 + (Get-U) * 6 }
            $y = [Math]::Max(20, [Math]::Min(99, $y - $lossP - $lossS))
            $good = [int][Math]::Round($total * $y / 100)
            $fail = $total - $good
            $fP = [Math]::Min($fail, [int][Math]::Round($total * $lossP / 100))
            $fS = [Math]::Min($fail - $fP, [int][Math]::Round($total * $lossS / 100))
            $rest = $fail - $fP - $fS
            $r3 = [int][Math]::Round($rest * (0.4 + 0.2 * (Get-U)))
            $r4 = [int][Math]::Round(($rest - $r3) * (0.5 + 0.2 * (Get-U)))
            $r5 = $rest - $r3 - $r4
            $testT = $start.AddHours(8 * 6 + 24).AddMinutes(3 * $slot)
            Add-Row 'wafer_yield' "$wid,$(T $testT),$total,$good,$(F (100.0 * $good / $total) '0.00')"
            Add-Row 'wafer_bin' "$wid,1,$good"
            foreach ($pair in @(@(3, $r3), @(4, $r4), @(5, $r5), @(7, $fP), @(8, $fS))) {
                if ($pair[1] -gt 0) { Add-Row 'wafer_bin' "$wid,$($pair[0]),$($pair[1])" }
            }
        }
    }
}

# ---------------- 설비 이벤트 ----------------
Init-Table 'equipment_event' 'event_id,eqp_id,chamber,event_time,event_type,description'
$events = @(
    @('ETCH-01', 'CH-A', '2026-11-05 08:00:00', 'PM', 'Routine 2-week PM - chamber wet clean'),
    @('ETCH-01', 'CH-B', '2026-11-05 13:00:00', 'PM', 'Routine 2-week PM - chamber wet clean'),
    @('ETCH-02', 'CH-A', '2026-11-03 09:00:00', 'PM', 'Routine 2-week PM - chamber wet clean'),
    @('ETCH-02', 'CH-B', '2026-11-03 14:00:00', 'PM', 'Routine 2-week PM - chamber wet clean'),
    @('ETCH-02', 'CH-A', '2026-11-17 09:00:00', 'PM', 'Routine 2-week PM - chamber wet clean'),
    @('ETCH-02', 'CH-B', '2026-11-18 10:12:00', 'ALARM', 'RF matcher reflected power warning (auto-cleared)'),
    @('ETCH-02', 'CH-B', '2026-11-20 02:47:00', 'ALARM', 'RF matcher reflected power warning (auto-cleared)'),
    @('ETCH-02', 'CH-B', '2026-11-21 16:05:00', 'ALARM', 'RF matcher reflected power warning (auto-cleared)'),
    @('ETCH-01', 'CH-A', '2026-11-12 04:30:00', 'ALARM', 'He backside flow low (auto-cleared)'),
    @('CVD-01', 'CH-A', '2026-11-07 10:00:00', 'PM', 'Showerhead clean'),
    @('CVD-02', 'CH-B', '2026-11-14 10:00:00', 'PM', 'Showerhead clean'),
    @('CVD-02', 'CH-A', '2026-11-19 22:10:00', 'ALARM', 'Heater zone2 temp deviation (auto-cleared)'),
    @('CMP-01', 'CH-A', '2026-11-10 15:20:00', 'ALARM', 'Pad temperature high warning'),
    @('CMP-01', 'CH-A', '2026-11-11 09:00:00', 'PART_REPLACE', 'Polishing pad replaced (end of life)'),
    @('CMP-02', 'CH-A', '2026-11-15 09:00:00', 'PART_REPLACE', 'Polishing pad replaced (scheduled)'),
    @('PHOTO-02', 'CH-A', '2026-11-08 11:00:00', 'PM', 'Lens calibration'),
    @('PVD-01', 'CH-B', '2026-11-13 09:00:00', 'PART_REPLACE', 'Target replaced')
)
$eid = 0
foreach ($e in ($events | Sort-Object { $_[2] })) { $eid++; Add-Row 'equipment_event' "$eid,$($e[0]),$($e[1]),$($e[2]),$($e[3]),$($e[4])" }

# ---------------- 저장 ----------------
$utf8 = New-Object System.Text.UTF8Encoding $false
foreach ($name in $sb.Keys) {
    [IO.File]::WriteAllText((Join-Path $csvDir "$name.csv"), $sb[$name].ToString(), $utf8)
}

$gtObj = [ordered]@{
    description = 'mock 데이터에 심어둔 불량 시나리오 정답. 분석 agent 채점용. 에이전트에게 노출 금지.'
    seed = 42
    period = @{ from = '2026-11-02'; to = '2026-11-23' }
    scenarios = @(
        [ordered]@{
            id = 'S1'
            title = 'ETCH-02 CH-B RF 반사전력 드리프트로 인한 Edge Particle 및 수율 하락'
            root_cause = [ordered]@{ step = 'ETCH_GATE'; eqp_id = 'ETCH-02'; chamber = 'CH-B'; sensor = 'RF_REFL_PWR' }
            onset = '2026-11-16 00:00:00'
            signature = [ordered]@{ defect_class = 'PARTICLE'; map_pattern = 'EDGE (r >= 128mm)'; bin = 7 }
            sensor_behavior = 'RF_REFL_PWR mean 10W -> 약 27W (6일간 선형 상승). 레시피 USL 30W 이내라 스펙 인터록 미검출'
            max_yield_loss_pctp = 20
            related_events = @('ETCH-02 CH-B ALARM 2026-11-18/20/21 RF matcher warning')
            expected_interlock = [ordered]@{ sensor = 'RF_REFL_PWR'; stat = 'mean'; reasonable_alarm_range_W = @(13, 18) }
            affected_wafer_count = $gt.s1_wafers.Count
            affected_wafers = $gt.s1_wafers
        },
        [ordered]@{
            id = 'S2'
            title = 'CMP-01 패드 수명 말기로 인한 선형 Scratch'
            root_cause = [ordered]@{ step = 'CMP_ILD'; eqp_id = 'CMP-01'; chamber = 'CH-A'; sensor = 'PAD_TEMP' }
            window = @('2026-11-09 00:00:00', '2026-11-11 09:00:00')
            signature = [ordered]@{ defect_class = 'SCRATCH'; map_pattern = 'LINE'; bin = 8 }
            sensor_behavior = 'PAD_TEMP mean 45 -> 약 47.5degC (USL 49 이내)'
            yield_loss_pctp = @(6, 12)
            related_events = @('CMP-01 ALARM 2026-11-10 Pad temperature high', 'CMP-01 PART_REPLACE 2026-11-11 pad')
            affected_wafer_count = $gt.s2_wafers.Count
            affected_wafers = $gt.s2_wafers
        }
    )
    distractors = @(
        'ETCH-01 CH-A He backside flow 알람(11-12)은 수율 영향 없음',
        'CVD-02 CH-A heater 알람(11-19)은 수율 영향 없음',
        'ETCH-02 CH-A는 정상 (같은 설비 다른 챔버 비교 대상)'
    )
}
[IO.File]::WriteAllText((Join-Path $evalDir 'ground_truth.json'), ($gtObj | ConvertTo-Json -Depth 6), $utf8)

foreach ($name in ($sb.Keys | Sort-Object)) {
    $lines = ($sb[$name].ToString() -split "`n").Count - 2
    Write-Output ("{0,-16} {1,7} rows" -f $name, $lines)
}
Write-Output "S1 wafers: $($gt.s1_wafers.Count) / S2 wafers: $($gt.s2_wafers.Count)"
