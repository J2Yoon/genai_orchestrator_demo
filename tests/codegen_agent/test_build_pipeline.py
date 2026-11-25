"""G1: 정답 빈칸으로 템플릿 → 빌드 → 단위 테스트 → 과거 데이터 재생 (LLM 없음, 실제 g++ 빌드).
GoogleTest 캐시가 없으면 건너뛴다 (python -m agents.codegen_agent.setup_deps)."""
import pytest

from agents.codegen_agent import builder
from agents.codegen_agent.headergen import render
from agents.codegen_agent.setup_deps import is_ready
from tests.codegen_agent.golden import FACTS, MODULE, SENSORS, SLOTS, replay_data

pytestmark = pytest.mark.skipif(not is_ready(), reason="GoogleTest 캐시 없음")


@pytest.fixture(scope="module")
def built():
    work = builder.new_work_dir("tr-g1-golden")
    header = render(SENSORS, [(FACTS["EQP_ID"], FACTS["CHAMBER"])], "test")
    builder.assemble(work, MODULE, SLOTS, header)
    fdc, labels = replay_data()
    builder.write_replay_data(work, fdc, labels)
    return builder.build_and_test(work, MODULE), fdc, labels


def test_build_test_replay_all_pass(built):
    res, _, _ = built
    times = {s.name: s.seconds for s in res.steps}
    assert res.ok, f"{res.stage}: {res.error_text()}"
    assert res.tests_total == 5 and res.tests_passed == 5
    assert sum(times.values()) < 120, times  # 요청 예산(210초) 안에 여유 있게


def test_replay_blocks_bad_wafers_with_few_false_holds(built):
    res, fdc, labels = built
    r = res.replay
    assert r["evaluated"] == len(fdc)
    # 실측(2026-11-25): 불량 165장 중 110장(67%)이 첫 HOLD(LT1117-04) 이후 → 사전 차단 가능.
    # 드리프트 초기(약한 구간)의 불량은 HOLD 16W 전이라 못 막는다 — 임계치는 분석 agent의 몫.
    assert r["bad_total"] > 50 and r["bad_caught_before_or_at"] >= 0.6 * r["bad_total"]
    good = r["evaluated"] - r["bad_total"]
    assert r["good_held"] <= max(0.005 * good, 2), r  # 정책: 정상 오차단 0.5% 이하 (실측 2/393)
    assert r["first_hold_wafer"].startswith("LT11")


def test_compile_error_is_reported():
    work = builder.new_work_dir("tr-g1-broken")
    bad = dict(SLOTS, EVALUATE_BODY="return Verdict::kOk  // 세미콜론 없음")
    builder.assemble(work, MODULE, bad, render(SENSORS, [], "test"))
    res = builder.build_and_test(work, MODULE, with_replay=False)
    assert not res.ok and res.stage == "build" and "error" in res.error_text().lower()


def test_unfilled_slot_is_rejected():
    with pytest.raises(ValueError, match="채워지지 않은 빈칸"):
        builder.fill("x {{CLASS_NAME}} {{NOPE}}", {"CLASS_NAME": "A"})


def test_sources_exclude_build_and_data(built):
    res, _, _ = built
    files = builder.collect_sources(res.work_dir)
    assert f"include/{MODULE}.hpp" in files and "include/sensors.generated.hpp" in files
    assert not any(k.startswith(("build/", "data/")) for k in files)
    assert '"RF_REFL_PWR"' in files["include/sensors.generated.hpp"]
