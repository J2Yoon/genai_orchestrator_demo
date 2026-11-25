"""상대 날짜 표(코드로 계산). LLM이 요일 계산을 틀리므로("지난주"를 하루 밀려 계산) 프롬프트에 정답 표를 넣는다."""
from datetime import date, timedelta

_WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]


def date_facts(today_str: str) -> dict[str, str]:
    t = date.fromisoformat(today_str)
    this_mon = t - timedelta(days=t.weekday())
    last_mon, last_sun = this_mon - timedelta(days=7), this_mon - timedelta(days=1)
    first = t.replace(day=1)
    prev_last = first - timedelta(days=1)
    return {
        "오늘": f"{t} ({_WEEKDAYS[t.weekday()]}요일)",
        "어제": f"{t - timedelta(days=1)}",
        "이번주": f"{this_mon} ~ {t} (월요일부터 오늘까지)",
        "지난주": f"{last_mon} ~ {last_sun} (월요일~일요일)",
        "이번달": f"{first} ~ {t}",
        "지난달": f"{prev_last.replace(day=1)} ~ {prev_last}",
        "최근 N일": f"오늘 전날({t - timedelta(days=1)})까지 거꾸로 N일",
    }


def date_table(today_str: str) -> str:
    return "\n".join(f"- {k}: {v}" for k, v in date_facts(today_str).items())
