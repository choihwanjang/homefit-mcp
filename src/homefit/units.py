"""숫자·낱말 규칙. 검색(home_search)과 보고서(report)가 같은 규칙을 쓰도록 한 곳에 둔다."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def half_up(value: float | None) -> int | None:
    """.5는 올림(파이썬 기본 반올림은 짝수 쪽). 경로 분과 금액은 모두 이 규칙으로 정수로 만든다."""
    if value is None:
        return None
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def move_word(place: dict | None) -> str:
    """장소 종류에 맞는 낱말. 직장은 통근, 학교는 통학, 그 밖은 이동."""
    kind = (place or {}).get("kind") or "직장"
    return {"직장": "통근", "학교": "통학"}.get(kind, "이동")


def time_word(place: dict | None) -> str:
    """'17:00 도착 시간대'. 도착 시각이 없으면 '그 시간대'."""
    arrive = (place or {}).get("arrive_by")
    return f"{arrive} 도착 시간대" if arrive else "그 시간대"


# 보고서의 범위 표기. 자판 물결표(~)는 한 문단에 둘이 되면 표시기가 취소선으로 그린다. 코드 울타리 밖에서는 늘 이 기호를 쓴다.
RANGE_MARK = "∼"  # ∼
RANGE_CHARS = "~∼～〜-–—"  # 입력에서 범위 구분으로 받는 글자(~ ∼ ～ 〜 - – —)


def span(low, high, unit: str = "") -> str:
    """'53∼61분'. 두 값(글자)이 같으면 값 하나만 쓴다."""
    low, high = str(low), str(high)
    return f"{low}{unit}" if low == high else f"{low}{RANGE_MARK}{high}{unit}"
