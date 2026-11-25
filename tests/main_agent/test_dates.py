"""상대 날짜 표는 코드가 계산한다 (LLM이 '지난주'를 하루 밀려 계산한 M4 오답 방지)."""
from agents.main_agent.dates import date_facts
from agents.main_agent.prompts import build_system_prompt


def test_last_week_is_previous_mon_to_sun():
    f = date_facts("2026-11-24")  # 화요일
    assert f["오늘"].startswith("2026-11-24 (화요일)")
    assert f["지난주"].startswith("2026-11-16 ~ 2026-11-22")
    assert f["이번주"].startswith("2026-11-23 ~ 2026-11-24")
    assert f["어제"] == "2026-11-23"
    assert f["이번달"] == "2026-11-01 ~ 2026-11-24" and f["지난달"] == "2026-10-01 ~ 2026-10-31"


def test_monday_and_sunday_edges():
    assert date_facts("2026-11-23")["지난주"].startswith("2026-11-16 ~ 2026-11-22")  # 월요일
    assert date_facts("2026-11-22")["지난주"].startswith("2026-11-09 ~ 2026-11-15")  # 일요일
    assert date_facts("2026-01-01")["지난달"] == "2025-12-01 ~ 2025-12-31"


def test_prompt_contains_table():
    p = build_system_prompt("2026-11-24")
    assert "지난주: 2026-11-16 ~ 2026-11-22" in p and "기간을 지어 넣지 않는다" in p
