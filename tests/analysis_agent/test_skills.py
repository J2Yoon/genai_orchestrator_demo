"""A4 skill 문서 구조 + read_skill."""
import re

import pytest
import yaml

from agents.analysis_agent import state as st
from agents.analysis_agent.tools import SKILLS_DIR, read_skill_impl, skill_catalog
from contracts.config import PROJECT_ROOT

EXPECTED = {"root_cause_commonality", "sensor_threshold", "defect_pattern", "event_impact", "yield_trend",
            "sensor_correlation"}
REQUIRED_SECTIONS = ["언제 쓰는가", "근거 문서", "DB에 요청할 데이터", "계산", "판정", "차트", "결과 구성", "흔한 함정"]


def test_planner_knows_every_skill():
    from typing import get_args

    from agents.analysis_agent.planner import SkillName
    assert set(get_args(SkillName)) == EXPECTED


def test_every_skill_says_which_chart():
    for name in EXPECTED:
        text = (SKILLS_DIR / f"{name}.md").read_text(encoding="utf-8")
        chart = text.split("## 차트", 1)[1].split("\n## ", 1)[0]
        assert "make_chart(" in chart, name


def test_catalog_has_skills_with_descriptions():
    cat = skill_catalog()
    assert set(cat) == EXPECTED and all(len(v) > 10 for v in cat.values())


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_skill_has_required_sections(name):
    text = (SKILLS_DIR / f"{name}.md").read_text(encoding="utf-8")
    missing = [s for s in REQUIRED_SECTIONS if not re.search(rf"^## .*{s}", text, re.M)]
    assert not missing, missing
    assert "save_analysis" in text and "verdict" in text and "```python" in text


def test_skills_do_not_copy_eval_questions():
    """평가 문항을 skill 예시로 쓰지 않는다 (과적합 방지)."""
    spec = yaml.safe_load((PROJECT_ROOT / "eval" / "analysis_eval.yaml").read_text(encoding="utf-8"))
    all_text = "\n".join(p.read_text(encoding="utf-8") for p in SKILLS_DIR.glob("*.md"))
    for it in spec["items"]:
        assert it["task"] not in all_text, it["id"]
    # 정답 값(원인 챔버 조합)을 skill에 박아 두지 않는다
    assert "ETCH-02" not in all_text and "CH-B" not in all_text and "RF_REFL_PWR" not in all_text


def test_read_skill():
    with st.analysis_state("tr-sk") as s:
        body = read_skill_impl("event_impact")
        assert body.startswith("# 이벤트 영향 분석") and "description:" not in body
        assert s.skills_read == ["event_impact"]
        assert read_skill_impl("nope").startswith("[실패]")
