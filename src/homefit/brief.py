"""채팅에 그대로 실을 요약과 동네 하나의 상세를 만든다.

빌더 에이전트는 이 글을 그대로 내보내고 한 문장만 보탠다. 표의 숫자와 문구는 모두 이 모듈이 정하고,
같은 결과 dict면 항상 같은 글자가 나온다(report.py의 규칙과 같다). 새로 계산하는 숫자는 없고 결과 값을 옮겨 적기만 한다.

- render_summary: 묶음별 개수, 3열 표, 동네별 한 줄, 조건을 바꾸면, 기준, 다시 찾기 한 줄
- render_detail / pick_item: 동네 하나의 단지 예시·단지별 통근·생활·학교·확인할 점
- build_given / resume_line: 사용자가 직접 준 값만 한 줄로 되돌려 쓴다(서버가 가정한 값은 넣지 않는다)
"""
from __future__ import annotations

import os
import re
from datetime import date

from . import amenities as amenity_data
from .conditions import PREFERENCE_NOTES, ROOM_HOUSEHOLDS, area_reason, josa
from .market import EVIDENCE_WIDE, evidence_band, rent_extra_for, rent_per_1000_man
from .report import (
    DEAL_ENDED_NOTE,
    JEONSE_GUARD,
    SAFETY_NOTE,
    check_points,
    commute_range_text,
    commute_text,
    deposit_cap_man,
    distance_text,
    empty_text,
    evidence_of,
    example_text,
    hides_label,
    humanize,
    is_auto_label,
    jeonse_guard_detail,
    jeonse_guard_summary,
    life_text,
    money,
    month_text,
    no_station,
    price_text,
    reference_year,
    remote_info,
    sanitize_tilde,
    short_cautions,
    station_stations,
    tradeoff_lines,
    unverified_lines,
)
from .school_report import (
    GRAD_NOTE,
    SCHOOL_HEAD,
    school_brief,
    school_facts_years,
    school_item_lines,
    zone_basis_month,
)
from .units import RANGE_MARK, half_up, move_word, span

SUMMARY_LIMIT = 2000   # 요약에서 화면에 보이는 글자 수 상한(HOMEFIT_SUMMARY_LIMIT). 링크 주소는 세지 않는다
SUMMARY_RAW_LIMIT = 3200   # 링크 주소까지 센 원문 상한(HOMEFIT_SUMMARY_RAW_LIMIT). 에이전트 경로 실측 5,300자 온전 통과보다 낮게
DETAIL_LIMIT = 2500    # 상세 글자 수 상한(HOMEFIT_DETAIL_LIMIT)
MAX_LEVEL = 5          # 요약을 줄이는 단계 수
WEEKDAYS = "월화수목금토일"
GUIDE_LINE = "동네 이름을 말하면 더 자세히 보여 드려요. 조건은 바꿀 것만 말하거나 아래 문장을 고쳐 보내 주세요."
BASIS_HEAD = "**기준**"
JEONSE_GUARD_BULLET = "전세 계약 전에 등기부등본(근저당·압류)과 전세보증금 반환보증 가입 가능 여부를 확인하세요."
GROUP_FIT, GROUP_MORE, GROUP_ALT = "### 조건에 맞는 동네", "### 보증금을 더 내면 맞는 동네", "### 조건을 조금 벗어난 대안"
GROUP_THIN = "### 계약이 적어 참고로 볼 동네"


def limit_from_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default


def table_mode() -> bool:
    """HOMEFIT_SUMMARY_TABLE=0이면 표 대신 번호 목록으로 쓴다(휴대전화 폭에서 표가 넘칠 때)."""
    return os.getenv("HOMEFIT_SUMMARY_TABLE", "").strip() != "0"


# ---------------------------------------------------------------------------
# 사용자가 직접 준 값
# ---------------------------------------------------------------------------
def build_given(raw) -> dict:
    """정규화 전 조건(HomeConditions)에서 사용자가 직접 준 값을 표시한다."""
    family = raw.family
    return {"household": raw.household is not None or bool(family and (family.kids or family.stage)),
            "occupants": raw.occupants is not None, "rooms": raw.rooms is not None,
            "area_m2": raw.area_given, "house_types": raw.house_types is not None,
            "top_k": "top_k" in raw.model_fields_set and raw.top_k != 5,
            "region_queries": raw.region_queries is not None, "school_focus": bool(raw.school_focus), "amenities": bool(raw.amenities),
            "places": [{"label": not is_auto_label(w), "arrive_by": w.arrive_by is not None,
                        "max_min": w.max_min is not None, "days_per_week": w.days_per_week is not None,
                        "people": w.people is not None}
                       for w in raw.workplaces]}


def build_notes(raw, place_notes: list[str], plan_notes: list[str], priority: str | None) -> list[str]:
    """기본값이 아닌 알림만 모은다: 장소를 다르게 풀었을 때, 너그럽게 고쳐 읽은 입력, 지역 계획, 통근 기준 설명."""
    notes = [*place_notes, *raw._notes]
    for place in raw.workplaces:
        notes += [f"{place.label}: {note}" for note in place._notes]
    notes += plan_notes
    if priority:
        notes.append(priority)
    return notes


def place_text(place: dict, flags: dict) -> str:
    parts = [place["query"]]
    label = place.get("label") or ""
    # 호칭이 장소 이름과 같으면(구의 → 구의) 이름이 두 번 나오지 않게 뺀다.
    if flags.get("label") and label and label.split("·")[0].replace(" ", "") != place["query"].replace(" ", ""):
        parts.insert(0, label)
    if (place.get("kind") or "직장") != "직장":
        parts.append(f"({place['kind']})")
    if flags.get("arrive_by") and place.get("arrive_by"):
        parts.append(f"{place['arrive_by']} 도착")
    if flags.get("max_min") and place.get("max_min") is not None:
        parts.append(f"{place['max_min']}분 이내")
    people = place.get("people") if flags.get("people") else None
    days = place.get("days_per_week") if flags.get("days_per_week") else None
    if people and people >= 2:
        parts.append(f"{people}명 주 {days}회" if days else f"{people}명")
    elif days:
        parts.append(f"주 {days}회")
    if place.get("leave_time"):
        parts.append(f"끝나는 시각 {place['leave_time']}")
    return " ".join(parts)


def household_text(cond: dict, given: dict | None = None) -> str | None:
    household = cond.get("household")
    if household == "1인":
        return "1인"
    if household == "셰어":
        count = cond.get("occupants")
        return f"{count}명이 함께" if count and (given is None or given.get("occupants")) else "친구·룸메이트와 함께"
    if household == "신혼":
        return "신혼부부"
    if household == "가족":
        stage = (cond.get("family") or {}).get("stage")
        return f"가족({stage} 자녀)" if stage else "가족"
    return None


def budget_resume(cond: dict) -> str:
    deal, deposit, rent = cond["deal"], cond.get("deposit_max_man"), cond.get("rent_max_man")
    if deal == "전세":
        text = f"전세 {money(deposit)}" if deposit is not None else "전세"
    else:
        pieces = ([f"보증금 {money(deposit)}"] if deposit is not None else []) + (
            [f"월 {half_up(rent)}만"] if rent is not None else [])
        text = "월세" + (" " + "·".join(pieces) if pieces else "")
    if cond.get("deposit_strict") and deal == "월세" and deposit is not None:
        text += " (보증금 상한 엄격히)"
    return text


def resume_line(cond: dict, given: dict) -> str:
    """'판교역 09:00 도착 40분 이내 / 신혼부부 / 월세 보증금 3,000만·월 100만'. 사용자가 준 값만 쓴다."""
    flags = given.get("places") or []
    places = [place_text(place, flags[i] if i < len(flags) else {}) for i, place in enumerate(cond["workplaces"])]
    parts = [", ".join(places)]
    if given.get("household") and household_text(cond, given):
        parts.append(household_text(cond, given))
    elif given.get("occupants") and cond.get("occupants"):
        parts.append(f"{cond['occupants']}명이 함께")
    if given.get("rooms") and cond.get("rooms"):
        parts.append(cond["rooms"])
    parts.append(budget_resume(cond))
    if given.get("house_types") and cond.get("house_types"):
        parts.append("·".join(cond["house_types"]))
    if given.get("area_m2") and cond.get("area_m2"):
        low, high = cond["area_m2"]
        parts.append(f"전용 {span(f'{low:g}', f'{high:g}')}㎡")
    more = []
    goal = cond.get("ranking_goal")
    if given.get("school_focus") and cond.get("school_focus") and goal != "academy":   # academy는 아래 '학원 접근성 우선'이 같은 말이다
        more.append("학원 접근성 중요")
    if goal:
        more.append({"cost": "비용 우선", "commute": "통근 우선", "academy": "학원 접근성 우선"}[goal])
    if given.get("amenities") and cond.get("amenities"):
        more.append("·".join(cond["amenities"]) + " 가까이")
    for preference in cond.get("preferences") or ():
        more.append({"school_distance": "학교 가까움", "safety": "밤길 안전", "school_quality": "학군·학교 수준 중요"}[preference])
    priority = cond.get("priority") or "both"
    if priority == "fair":
        more.append("통근 비슷하게")
    elif priority.startswith("favor:"):
        more.append(f"{priority.split(':', 1)[1]} 쪽 가깝게")
    if given.get("region_queries") and cond.get("region_queries"):
        more.append("지역 " + ", ".join(cond["region_queries"]))
    if given.get("top_k"):
        more.append(f"{cond['top_k']}곳")
    parts += more
    return sanitize_tilde(" / ".join(parts))


# ---------------------------------------------------------------------------
# 동네 하나를 말하는 글 조각
# ---------------------------------------------------------------------------
def group_of(item: dict) -> str:
    """fit(상한 그대로 맞음) / more(보증금을 더 내면 맞음) / thin(계약이 적어 참고) / alt(조건을 벗어난 대안)."""
    if not item.get("fits"):
        return "alt"
    if evidence_of(item) == "참고":
        return "thin"
    return "fit" if item.get("strict_solid", True) else "more"


def short_names(results: list[dict]) -> list[str]:
    """결과 안에서 동 이름이 겹치지 않으면 동 이름, 겹치면 시군구가 붙은 이름."""
    dongs = [item.get("dong") or item["name"] for item in results]
    return [dong if dongs.count(dong) == 1 else item["name"] for item, dong in zip(results, dongs, strict=True)]


def has_range(item: dict, cond: dict) -> bool:
    return RANGE_MARK in commute_cell(item, cond)


def commute_head(cond: dict, rows: list[dict] | None = None) -> str:
    places = cond["workplaces"]
    words = {move_word(place) for place in places}
    word = next(iter(words)) if len(words) == 1 else "이동"
    ranged = any(has_range(item, cond) for item in rows or [])
    if len(places) == 1:
        return f"{word}(단지에 따라)" if ranged else word
    names = "·".join(place["label"] for place in places)
    return f"{word}({names}, 단지에 따라)" if ranged else f"{word}({names})"


def commute_cell(item: dict, cond: dict) -> str:
    return " · ".join(commute_range_text(item, place["label"]) for place in cond["workplaces"])


def has_example(item: dict) -> bool:
    price = item["price"]
    return price.get("example_deposit_man") is not None and price.get("example_rent_man") is not None


def price_head(cond: dict, rows: list[dict] | None = None) -> str:
    if cond["deal"] == "전세":
        return "전세"
    flags = [has_example(item) for item in rows or []]
    if flags and all(flags):
        return "흔한 계약(보증금 / 월세)"
    if flags and not any(flags):
        return "가운데 값(보증금 / 월세)"
    return "보증금 / 월세"


def price_cell(item: dict, cond: dict) -> str:
    price = item["price"]
    if price["deal"] == "전세":
        if (price.get("median_over_budget") and (price.get("budget_matching_deals") or 0) >= 1
                and price.get("matching_low_man") is not None):
            return span(money(price["matching_low_man"]), money(price["matching_high_man"]))
        return money(price["median_man"])
    if has_example(item):
        return f"{money(price['example_deposit_man'])} / 월 {half_up(price['example_rent_man'])}만"
    return f"{money(price['deposit_median_man'])} / 월 {half_up(price['median_man'])}만"


def table_lines(rows: list[tuple[dict, str, str]], cond: dict) -> list[str]:
    """rows = (결과 동네, 짧은 이름, 이름 뒤에 붙일 말). 표 또는 번호 목록."""
    if not table_mode():
        return [f"{item['rank']}. {name}{suffix} — {commute_cell(item, cond)} — {price_cell(item, cond)}"
                for item, name, suffix in rows]
    items = [item for item, _, _ in rows]
    lines = [f"| 동네 | {commute_head(cond, items)} | {price_head(cond, items)} |", "|---|---|---|"]
    lines += [f"| {item['rank']}. {name}{suffix} | {commute_cell(item, cond)} | {price_cell(item, cond)} |"
              for item, name, suffix in rows]
    return lines


def map_link(item: dict, level: int = 0) -> str | None:
    """요약의 네이버 지도 링크. 보증금을 더 내야 맞는 동네는 보증금 상한을 뺀다. 글자가 모자라면 1단계부터 면적을 뺀
    짧은 주소(면적은 '걸러 보세요' 줄에 남는다), 4단계부터 필터 없는 주소로 되돌린다."""
    links = item.get("links") or {}
    plain = links.get("naver_land_map_plain")
    if plain and level >= 4:
        return plain
    short = "_short" if level >= 1 else ""
    if uses_no_deposit(item):
        return (links.get(f"naver_land_map{short}_no_deposit") or links.get("naver_land_map_no_deposit")
                or links.get("naver_land_map"))
    return links.get(f"naver_land_map{short}") or links.get("naver_land_map")


def uses_no_deposit(item: dict) -> bool:
    """이 동네의 지도 링크가 보증금 상한을 뺀 주소인가(보증금을 더 내야 맞는 동네, 보증금 상한 이하 계약이 0건인 참고 동네)."""
    group = group_of(item)
    return group == "more" or (group == "thin" and budget_strict_zero(item))


def budget_strict_zero(item: dict) -> bool:
    """예산 안 계약은 있는데 보증금 상한 이하 계약은 하나도 없는가(월세만 해당)."""
    price = item.get("price") or {}
    return price.get("deal") == "월세" and (price.get("budget_matching_deals") or 0) > 0 and price.get("budget_strict_deals") == 0


def contract_piece(item: dict, cond: dict, budget_given: bool, group: str = "fit") -> str:
    """'최근 계약 26건 중 13건이 예산 안'. 보증금 더·참고 묶음에서만 보증금 상한 이하 계약 수를 괄호로 덧붙인다."""
    price = item["price"]
    total = price.get("new_deals")
    if not budget_given:
        return f"최근 계약 {total:,}건"
    n = price.get("budget_matching_deals") or 0
    if n == total and total > 1:
        text = f"최근 계약 {total:,}건 모두 예산 안"
    elif n == total:
        text = f"최근 계약 {total:,}건이 예산 안"
    else:
        text = f"최근 계약 {total:,}건 중 {n:,}건이 예산 안"
    if price.get("deal") != "전세" and group in ("more", "thin"):
        strict, deposit = price.get("budget_strict_deals"), cond.get("deposit_max_man")
        if deposit is not None and strict is not None and strict < n:
            if strict == 0:   # 보증금 상한 이하 계약이 하나도 없다: 보증금을 더 내야 맞는다는 것을 줄에서 바로 보이게
                text += f"(모두 보증금 {money(deposit)} 초과)"
            else:
                text += f"({strict:,}건만 보증금 {money(deposit)} 이하)"
    return text


def station_piece(item: dict) -> str | None:
    life = item.get("life") or {}
    if no_station(item):
        radius = (life.get("nearest_station") or {}).get("radius_m", 1500)
        return f"지하철역 {radius / 1000:g}km 안 없음"
    stations = station_stations(life)
    if stations:
        return f"{stations[0]['name']} {distance_text(stations[0]['straight_distance_m'])}"
    return None


def wants_school(cond: dict, given: dict) -> bool:
    """통학구역 학교 조각은 가족 가구에만 낸다. 학군 중시(school_focus)는 입시·교과학원 수 조각으로 보여 준다."""
    return cond.get("household") == "가족"


ACADEMY_REFERENCE = (("대치역", 861), ("신림역", 89))   # 같은 방법으로 잰 기준 값(반경 1km 입시·교과학원 수)
ACADEMY_REFERENCE_MONTH = "2026-12"
ACADEMY_RANK_NOTE = ("학원 접근성이 중요해서, 조건에 맞는 동네 안에서는 반경 1km 입시·교과학원이 200곳 이상인 동네, "
                     "90곳 이상인 동네, 그 밖의 순서로 두고, 90곳 미만인 동네끼리는 그중 가장 많은 곳의 절반 이상인 동네를 앞에 뒀어요"
                     "(가장 많은 곳이 20곳 미만이면 나누지 않아요). 같은 구간에서는 통근이 짧은 순서로 정했어요.")
ACADEMY_SKIP_NOTE = "입시·교과학원 수를 확인하지 못한 동네가 있어 순서는 통근 기준 그대로예요."
ACADEMY_PARTIAL_NOTE = ("입시·교과학원 수를 확인하지 못한 동네 {n}곳은 확인한 동네 뒤에 뒀어요. "
                        "1분쯤 뒤 같은 조건으로 다시 찾으면 다시 확인해요.")
ACADEMY_PARTIAL_SHORT = " 학원 수를 확인하지 못한 {n}곳은 그 뒤에 뒀어요."
ACADEMY_REASON_TAG = " (진단 코드: {reason})"
# 요약용 짧은 문구. 순서를 바꿨는지는 위 긴 문구가 assumptions에 들어 있는지로 알아본다(report·home_search가 그 긴 문구를 쓴다).
ACADEMY_DETAIL_NOTE = "입시·교과학원 수는 대표 단지 반경 1km 등록 기준이라 영업 여부는 확인하지 않았어요."
ACADEMY_RANK_SHORT = "학원 접근성이 중요해서 반경 1km 입시·교과학원이 많은 동네를 앞에 뒀어요(200곳 이상 → 90곳 이상 → 그 밖). 같은 구간은 통근 순이에요."
ACADEMY_RANK_SHORT_REL = ("학원 접근성이 중요해서 반경 1km 입시·교과학원이 많은 동네를 앞에 뒀어요"
                          "(200곳 이상 → 90곳 이상 → {cut}곳 이상 → 그 밖). 같은 구간은 통근 순이에요.")


def academy_piece(item: dict, focus: bool) -> str | None:
    """'학원 256곳'. 일부만 받았으면 '이상', 못 받았으면 학군을 중시했을 때만 '확인 못 함'."""
    info = (item.get("life") or {}).get("academy_edu_1km")
    if not info:
        return None
    status = info.get("status")
    if status == "verified" and info.get("count") is not None:
        return f"학원 {info['count']:,}곳"
    if status == "partial" and info.get("count") is not None:
        return f"학원 {info['count']:,}곳 이상"
    return "학원 수 확인 못 함" if focus else None


def academy_note(level: int = 0, assumptions=(), relative_min: int | None = None, rank: dict | None = None) -> str:
    """학군을 중시한 요약에서 학원 수를 한 번만 풀어 쓰는 주석. 순서를 바꿨거나 못 바꿨으면 그 사실을 맨 앞에 적는다
    (순서의 근거가 요약에 보여야 한다). level 2부터 기준 값 비교 괄호를 뺀다."""
    if ACADEMY_RANK_NOTE in assumptions:
        order = ACADEMY_RANK_SHORT if relative_min is None else ACADEMY_RANK_SHORT_REL.format(cut=relative_min)
        what = "학원 수는 등록 기준이라"
        if (rank or {}).get("state") == "partial" and rank.get("uncounted"):
            order += ACADEMY_PARTIAL_SHORT.format(n=rank["uncounted"])
    else:
        order = ACADEMY_SKIP_NOTE if ACADEMY_SKIP_NOTE in assumptions else ""
        if order and level < 2 and (rank or {}).get("reason"):   # 못 센 까닭을 알아볼 수 있게 코드만 붙인다(키·주소는 담지 않는다)
            order += ACADEMY_REASON_TAG.format(reason=rank["reason"])
        what = "학원 수는 반경 1km 입시·교과학원 등록 기준이라"
    text = f"{what} 영업 여부는 확인하지 않았어요"
    if level < 2:
        (name1, n1), (name2, n2) = ACADEMY_REFERENCE
        text += f"(같은 방법으로 {name1} 주변 {n1:,}곳, {name2} 주변 {n2:,}곳)"
    text += "."
    return f"{order} {text}" if order else text


# ---------------------------------------------------------------------------
# 가까이 있기를 바란 시설 조각 (표시 전용: 순서에는 쓰지 않는다)
# ---------------------------------------------------------------------------
AMENITY_UNKNOWN = amenity_data.UNKNOWN
def amenity_count(life: dict, name: str):
    """(개수, 이상 여부) / 조회가 실패했으면 AMENITY_UNKNOWN / 이번 조회에 없는 시설이면 None."""
    return amenity_data.count_of(life, name)


def amenity_phrase(name: str, value) -> str:
    return amenity_data.phrase(name, value)


def default_amenities(cond: dict, life: dict) -> list[str]:
    """말하지 않았을 때 가구에 맞게 기본으로 보여 줄 시설. 조회된 것만 쓴다."""
    household = cond.get("household")
    # 아이 시설은 아이가 있는 가족에게만 기본으로 보인다(신혼의 아이 주의를 숨기는 규칙과 같은 기준). 신혼은 말했을 때만.
    names = ["편의점", "빨래방"] if household in ROOM_HOUSEHOLDS else ["어린이집", "소아과"] if household == "가족" else []
    return [name for name in names if amenity_count(life, name) is not None]


def amenity_piece(item: dict, cond: dict) -> tuple[str | None, bool]:
    """('500m 안 편의점 6곳·빨래방 2곳 · 1km 안 약국 3곳', 말한 시설이 있는가). 말한 시설이 있으면 그것만 보여 준다.
    같은 반경은 한 묶음으로 쓴다. 이번 조회에 없는 시설은 조각에서 뺀다. 말한 시설이 모두 확인 못 함이면 한 덩이로 줄인다."""
    life = item.get("life") or {}
    said = list(cond.get("amenities") or [])
    names = said or default_amenities(cond, life)
    groups: dict[str, list[str]] = {}
    values = {name: amenity_count(life, name) for name in names}
    values = {name: value for name, value in values.items() if value is not None}
    if said and values and all(value == AMENITY_UNKNOWN for value in values.values()):
        return "·".join(values) + " 확인 못 함", True
    for name, value in values.items():
        groups.setdefault(amenity_data.radius_text(name), []).append(amenity_phrase(name, value))
    pieces = [f"{radius} 안 " + "·".join(phrases) for radius, phrases in sorted(groups.items(), key=lambda g: amenity_data.radius_value(g[0]))]
    return (" · ".join(pieces) or None), bool(said)


def amenity_notes(cond: dict, results: list[dict], level: int = 0) -> list[str]:
    """말한 시설을 풀어 쓰는 주석(요약에서 한 번). 이번에 조회하지 않은 시설은 따로 알린다."""
    said = list(cond.get("amenities") or [])
    lives = [item.get("life") or {} for item in results]
    seen = [name for name in said if any(amenity_count(life, name) is not None for life in lives)]
    missing = [name for name in said if name not in seen]
    notes = []
    if seen:
        radii = "·".join(dict.fromkeys(amenity_data.radius_text(name) for name in
                                       sorted(seen, key=lambda n: amenity_data.AMENITY_SPECS[n].radius_m)))
        shops = [name for name in seen if amenity_data.AMENITY_SPECS[name].source == "shop"]
        maps_ = [name for name in seen if name not in shops]
        names = "·".join(seen)
        if shops and maps_:
            map_names, shop_names = "·".join(maps_), "·".join(shops)
            basis = (f"{map_names}{josa(map_names, '은', '는')} 지도 등록, "
                     f"{shop_names}{josa(shop_names, '은', '는')} 업종 등록 기준이라")
        else:
            basis = "가게 수는 업종 등록 기준이라" if shops else "시설 수는 지도 등록 기준이라"
        text = f"말씀하신 {names}{josa(names, '은', '는')} 대표 단지 {radii} 안 개수예요. {basis} 영업 여부는 확인하지 않았어요."
        if level < 2:
            if "병원" in seen:
                text += " 병원 수에는 의원·치과·한의원·동물병원이 함께 들어 있어요."
            if "은행" in seen:
                text += " 은행 수에는 현금인출기가 함께 들어 있을 수 있어요."
            if "도서관" in seen:
                text += " 도서관 수에는 아파트 작은도서관이 함께 들어 있어요."
        notes.append(text)
    if missing:
        names = "·".join(missing)
        notes.append(f"말씀하신 {names}{josa(names, '은', '는')} 이번에 확인하지 못했어요. 지도에서 직접 확인하세요.")
    return notes


def misses_text(item: dict, cond: dict) -> str:
    """대안 동네가 조건과 어긋난 점. 장소가 1곳이고 호칭이 서버가 붙인 이름이면 호칭을 뺀다."""
    texts = list(item.get("misses") or [])
    if hides_label(cond):
        label = cond["workplaces"][0]["label"]
        texts = [text[len(label) + 1:] if text.startswith(f"{label} ") else text for text in texts]
    return " / ".join(texts)


# ---------------------------------------------------------------------------
# 왜 이 동네인가 (P1): 결과 값에서만 고른다. LLM은 관여하지 않고, 같은 결과면 늘 같은 글자가 나온다.
# 견줌은 같은 묶음 안에서만 한다. 학교 값은 쓰지 않는다(학교 견주기 금지).
# ---------------------------------------------------------------------------
BRANCHED = {"1호선", "2호선", "5호선", "경의중앙선"}   # 같은 이름이어도 갈라지는 노선. 모르면 여기에 넣는다(R1을 안 쓸 뿐이다).
SAME_LINE_M = 1000     # R1: 동네 역 거리(직선 m) 이하
GAP_MIN = 3            # R2: 둘째와 이만큼(분) 이상 차이
LOW_PCT = 0.05         # R3: 둘째보다 이만큼 이상 낮음
NEW_YEARS = 10         # R6: 준공 후 이만큼 이하면 새 단지
MAX_REASONS = 1        # 동네 줄의 장점 조각은 하나만


def station_parts(name: str) -> tuple[str, str | None]:
    """'곤지암역 경강선' → ('곤지암역', '경강선'). 빈칸이 없으면 노선 없음."""
    head, _, line = str(name or "").strip().partition(" ")
    return head, (line.strip() or None)


def places_of(result: dict) -> list[dict]:
    return result.get("places") or []


def place_by_label(result: dict, label: str) -> dict | None:
    return next((p for p in places_of(result) if p.get("label") == label), None)


def place_name(result: dict, place: dict) -> str:
    """장소 이름(풀린 이름). 장소가 여럿이고 호칭을 쓰는 경우는 호칭을 앞에 붙인다."""
    found = place_by_label(result, place["label"])
    name = (found or {}).get("name") or place.get("query") or place["label"]
    return name if hides_label(result["conditions"]) else f"{place['label']} {name}"


def same_line_piece(item: dict, result: dict) -> str | None:
    """R1: 동네 역이 자주 가는 곳의 역과 같은 노선이면 '곤지암역(313m)과 판교역이 같은 경강선'."""
    cond = result["conditions"]
    stations = [s for s in station_stations(item.get("life") or {}) if s["straight_distance_m"] <= SAME_LINE_M]
    many = len(cond["workplaces"]) > 1
    for place in cond["workplaces"]:
        found = place_by_label(result, place["label"])
        lines = (found or {}).get("station_lines") or {}
        if not lines:
            continue
        for station in stations:
            name, line = station_parts(station["name"])
            if not line or line in BRANCHED or line not in lines or lines[line] == name:
                continue
            there = lines[line]
            dist = distance_text(station["straight_distance_m"])
            if many:
                return f"{place['label']} {there}{josa(there, '과', '와')} 같은 {line}({name} {dist})"
            return f"{name}({dist})과 {there}{josa(there, '이', '가')} 같은 {line}"
    return None


def commute_main(item: dict, cond: dict) -> float | None:
    """통근 순위값. both는 가장 오래 걸리는 곳의 분이다(home_search.rank_main은 여기에 주 횟수 평균을 반씩 섞는다)."""
    places = cond["workplaces"]
    hard = [p for p in places if p.get("hard_limit") is not False] or places
    times = [item["commute"][p["label"]] for p in hard if p["label"] in (item.get("commute") or {})]
    if not times:
        return None
    priority = cond.get("priority") or "both"
    if priority == "fair":
        return max(times) - min(times)
    if priority.startswith("favor:"):
        return item["commute"].get(priority.split(":", 1)[1], max(times))
    return max(times)


def only_lowest(values: list[float | None], index: int, gap: float, ratio: bool = False) -> bool:
    """index번째가 혼자 가장 작고 둘째보다 gap 이상(ratio면 비율) 작은가. 값이 없는 것이 있으면 아니다."""
    if len(values) < 2 or any(v is None for v in values):
        return False
    mine = values[index]
    others = sorted(v for i, v in enumerate(values) if i != index)
    second = others[0]
    if mine >= second:
        return False
    return mine <= second * (1 - gap) if ratio else second - mine >= gap


def fastest_piece(item: dict, result: dict, group_items: list[dict]) -> str | None:
    """R2: 묶음에서 통근이 혼자 가장 짧을 때(둘째와 3분 이상). 통근 기준이 '모두 상한 안'일 때만 쓴다."""
    cond = result["conditions"]
    if len(group_items) < 2 or (cond.get("priority") or "both") != "both":
        return None
    values = [commute_main(other, cond) for other in group_items]
    mine = next((i for i, other in enumerate(group_items) if other is item), None)
    if mine is None or not only_lowest(values, mine, GAP_MIN):
        return None
    hard = [p for p in cond["workplaces"] if p.get("hard_limit") is not False] or cond["workplaces"]
    if len(hard) == 1:
        return f"이 중 {move_word(hard[0])}이 가장 짧아요"
    return f"{'·'.join(p['label'] for p in hard)} 모두 {half_up(values[mine])}분 안"


def price_low(item: dict, cond: dict) -> float | None:
    """R3에서 견주는 값. 전세는 표의 가격 칸의 낮은 쪽, 월세는 대표 계약의 환산 월 부담(월세 + 보증금 초과분 환산)."""
    price = item["price"]
    if price["deal"] == "전세":
        if (price.get("median_over_budget") and (price.get("budget_matching_deals") or 0) >= 1
                and price.get("matching_low_man") is not None):
            return price["matching_low_man"]
        return price["median_man"]
    if has_example(item):
        deposit, rent = price["example_deposit_man"], price["example_rent_man"]
    else:
        deposit, rent = price.get("deposit_median_man"), price.get("median_man")
    if deposit is None or rent is None:
        return None
    return rent + rent_extra_for(deposit, cond.get("deposit_max_man"))


def cheapest_piece(item: dict, cond: dict, group_items: list[dict]) -> str | None:
    if len(group_items) < 2:
        return None
    values = [price_low(other, cond) for other in group_items]
    mine = next((i for i, other in enumerate(group_items) if other is item), None)
    if mine is None or not only_lowest(values, mine, LOW_PCT, ratio=True):
        return None
    return "이 중 전세가 가장 낮아요" if item["price"]["deal"] == "전세" else "이 중 월 부담이 가장 낮아요"


def new_complex_piece(item: dict, cond: dict, budget_given: bool) -> str | None:
    """R6: 예산 안 계약(예산이 없으면 모든 계약)의 절반 이상이 준공 10년 이하 단지에서 나왔을 때."""
    year = reference_year(cond)
    weights = [(c, (c.get("budget_deals", c.get("deals")) if budget_given else c.get("deals")) or 0)
               for c in item.get("complexes") or []]
    total = sum(n for _, n in weights)
    recent = sum(n for c, n in weights if c.get("build_year") and year - c["build_year"] <= NEW_YEARS)
    if not total or recent * 2 < total:
        return None
    return "지은 지 10년 안 된 단지 위주"


def surprise_piece(item: dict, result: dict) -> str | None:
    """'여긴 왜?'를 부르는 동네(읍·면 지역이거나 주 장소에서 직선 20km 이상)를 먼저 말한다. 순위는 바꾸지 않는다."""
    cond = result["conditions"]
    info = remote_info(item, cond)
    if not info:
        return None
    area = f"{info['area']} 지역" if info["area"] else None
    if info["km"] is None:
        return area
    place = next((p for p in cond["workplaces"] if p["label"] == info["label"]), None)
    where = place_name(result, place) if place else "자주 가는 곳"
    text = f"{where}에서 직선 {info['km']}km"
    return f"{text}인 {area}" if area else text


def lead_pieces(item: dict, result: dict, group_items: list[dict], budget_given: bool, level: int) -> tuple[list[str], bool]:
    """(동네 줄 맨 앞 조각 최대 1개, 같은 노선 조각을 썼는가). 대안 묶음과 5단계에서는 없다.
    우선순위: 멀리·읍면 → 같은 노선 → 새 단지 → 가장 싼 → 가장 짧은. 표와 겹치는 최저·최단은 뒤로 둔다."""
    if level >= 5 or group_of(item) == "alt":
        return [], False
    cond = result["conditions"]
    remote = surprise_piece(item, result)
    if remote:   # 멀리 있는 동네는 왜 순위에 들었는지를 통근 시간으로 한 문장에 같이 말한다
        return [f"{remote}이지만 대중교통 {commute_cell(item, cond)}이라 순위에 들었어요"], False
    first = same_line_piece(item, result)
    if first:
        return [first], True
    for piece in (new_complex_piece(item, cond, budget_given), cheapest_piece(item, cond, group_items),
                  fastest_piece(item, result, group_items)):
        if piece:
            return [piece], False
    return [], False


def bullet_line(item: dict, cond: dict, given: dict, group: str, budget_given: bool,
                with_life: bool = True, with_caution: bool = True, lead: list[str] | None = None,
                skip_station: bool = False, link: str | None = None, with_academy: bool | None = None,
                with_amenity: bool = False, with_school: bool | None = None, compact_school: bool = False) -> str:
    pieces = []
    if group == "alt" and item.get("misses"):
        pieces.append(misses_text(item, cond))
    pieces += lead or []
    pieces.append(contract_piece(item, cond, budget_given, group))
    if with_life:
        station = None if skip_station else station_piece(item)
        if station:
            pieces.append(station)
    amenity, _named = amenity_piece(item, cond) if with_amenity else (None, False)
    if amenity:
        pieces.append(amenity)
    if (with_life if with_school is None else with_school) and wants_school(cond, given) and (item.get("life") or {}).get("school"):
        school = school_brief(item["life"]["school"], compact=compact_school)
        pieces.append(school or "통학구역 확인 못 함")
    focus = cond.get("school_focus") is True   # 학원 수는 학군을 중시했을 때만 요약에 낸다(상세 생활 줄에는 늘 있다)
    academy = academy_piece(item, focus) if focus and (with_life if with_academy is None else with_academy) else None
    if academy:
        pieces.append(academy)
    if with_caution:
        # 참고 묶음은 묶음 제목과 계약 조각이 '계약이 적다'를 이미 말하므로 같은 뜻의 시세 주의(order 12·40)를 뺀다
        skip = (12, 40) if group == "thin" else ()
        if amenity and "편의점 없음" in amenity:
            skip += (55,)   # 편의점 0곳을 위 조각이 이미 말했다
        if amenity and any(f"{name} 없음" in amenity for name in cond.get("amenities") or []):
            skip += (57,)   # 말한 시설 0곳도 위 조각이 이미 말했다
        pieces += short_cautions(item, cond, 1, skip_orders=skip)
    link = link or (item.get("links") or {}).get("naver_land_map")
    if link:
        pieces.append(f"[매물 지도]({link})")
    return f"- **{item['name']}**: " + " · ".join(pieces)


# ---------------------------------------------------------------------------
# 지도에서 거를 값, 계약 값 문단, 빠진 지역 한 줄
# ---------------------------------------------------------------------------
MAP_TYPE = {"연립다세대": "빌라", "단독다가구": "단독·다가구"}


def filter_text(cond: dict, with_deposit: bool = True, given: dict | None = None) -> str:
    """매물 지도 링크에 건 조건. 주택 유형과 면적은 사용자가 직접 줬을 때만 쓴다(given이 없으면 둘 다 쓴다).
    with_deposit=False면 보증금 상한을 뺀다(보증금을 더 내야 맞는 동네의 링크와 맞춘다)."""
    pieces = [cond["deal"]]
    show_types = given is None or bool(given.get("house_types"))
    show_area = given is None or bool(given.get("area_m2"))
    types = [MAP_TYPE.get(t, t) for t in cond.get("house_types") or []] if show_types else []
    if types:
        pieces.append("/".join(types))
    elif not show_types:
        pieces.append("주택 유형 전체")   # 링크에는 확인된 주거 유형을 모두 건다(links.HOUSE_TYPE_ORDER)
    deposit, rent = cond.get("deposit_max_man"), cond.get("rent_max_man")
    if not with_deposit:
        deposit = None
    if cond["deal"] == "전세":
        if deposit is not None:
            pieces.append(f"{money(deposit)} 이하")
    else:
        if deposit is not None:
            pieces.append(f"보증금 {money(deposit)} 이하")
        if rent is not None:
            pieces.append(f"월 {half_up(rent)}만 이하")
    if show_area and cond.get("area_m2"):
        low, high = cond["area_m2"]
        pieces.append(f"전용 {span(f'{low:g}', f'{high:g}')}㎡")
    return " · ".join(pieces)


def listing_line(cond: dict, given: dict | None = None) -> str:
    """요약 꼬리의 매물 지도 조건 문장. 링크에는 확인된 필터가 붙지만 글자가 모자라면 면적이나 필터 전체가 빠질 수 있어,
    전체 조건을 늘 적고 풀려 있으면 그 값으로 거르라고 안내한다."""
    return f"매물 지도 링크는 `{filter_text(cond, given=given)}` 조건으로 열려요. 조건이 풀려 있으면 이 값으로 걸러 보세요."


def months_text(months: list[str]) -> str:
    """'2026.09∼11'(같은 해는 뒤쪽 연도를 줄임) / 한 달이면 '2026.11'. 달이 없으면 빈 글."""
    if not months:
        return ""
    first, last = months[0], months[-1]
    if first == last:
        return month_text(first)
    if first[:4] == last[:4]:
        return f"{month_text(first)}{RANGE_MARK}{last[4:]}"
    return f"{month_text(first)}{RANGE_MARK}{month_text(last)}"


def deal_basis_line(result: dict, with_filter: bool = True) -> str:
    """계약 값과 부르는 값의 차이를 방향까지 말한다(P5). 호가 자료는 쓰지 않는다."""
    when = months_text(result.get("months") or [])
    first = f"값은 {when}에 실제 계약된 금액이에요." if when else "값은 최근에 실제 계약된 금액이에요."
    text = f"{first} 지도에 나온 매물은 집주인이 부르는 값이라 더 높을 수 있어요."
    if with_filter:
        text += f" {listing_line(result['conditions'], result.get('given'))}"
    return text


def absent_line(result: dict) -> str | None:
    """기대한 지역이 결과에 없는 이유 한 줄(P3의 absent). 값은 모두 home_search.absent_regions가 계산해 둔 것이다."""
    absent = (result.get("absent") or [None])[0]
    if not absent:
        return None
    place, region = absent.get("place") or "자주 가는 곳", absent["region"]
    where = f"{place}{josa(place, '이', '가')} 있는 {region}{josa(region, '은', '는')}"
    kind = absent["kind"]
    if kind == "budget":
        pct = half_up(absent["over_pct"])
        return f"{where} 통근은 맞지만 싼 쪽 계약도 예산보다 {pct}% 높아 빠졌어요(통근이 맞는 동네 중 예산에 가장 가까운 {absent['name']} 기준)."
    if kind == "thin":
        return f"{where} 통근은 맞지만 예산 안 계약이 적어 뒤로 밀렸어요(예: {absent['name']})."
    if kind == "rank":
        return f"{where} 통근과 예산이 맞는 동네가 있지만 순위에서 밀렸어요(예: {absent['name']})."
    limit = absent.get("limit_min")
    bound = f"{limit}분을" if limit is not None else "원하신 시간을"
    return f"{region}에서 {absent['word']}을 잰 동네 {absent['measured']}곳은 {absent['word']}이 {bound} 넘었어요."


def same_dong_absent(result: dict) -> bool:
    """absent가 '순위에서 밀림'이고 그 동네가 omitted에도 있으면 True."""
    absent = (result.get("absent") or [None])[0]
    return bool(absent and absent.get("kind") == "rank"
                and absent.get("name") in {o.get("dong") for o in result.get("omitted") or []})


def omitted_line(result: dict) -> str | None:
    """조건에 맞고 계약도 많은데 표에 들지 못한 동네를 한 줄로(home_search.omitted_dongs가 계산해 둔 값)."""
    omitted = result.get("omitted") or []
    if not omitted:
        return None
    # 같은 이름의 동네가 여러 시·구에 있어(수원·성남 정자동 등) 시·구까지 적는다.
    joined = group_names(omitted)
    what = "예산 안 " if omitted[0].get("budget_given", True) else ""
    counts = "·".join(f"{o['evidence_n']}건" for o in omitted)
    shown = len(result.get("results") or [])
    why, cond = omitted[0].get("why"), result["conditions"]
    if why == "cost":
        if cond.get("deal") == "전세":
            amounts = [money(o["value"]) for o in omitted]
            reason = f"예산 안 전세 계약의 가운데 값이 {'·'.join(amounts)}으로 더 높아"
        else:
            values = [half_up(o["value"]) for o in omitted]
            low, high = min(values), max(values)
            reason = f"예시 계약의 월 부담이 월 {span(f'{low}만', f'{high}만')}으로 더 높아"
    elif why == "academy":
        reason = "반경 1km 학원이 " + "·".join(f"{o['value']:g}곳" for o in omitted) + "으로 표의 동네보다 적어"
    elif why == "commute":
        reason = "통근이 " + "·".join(f"{half_up(o['value'])}분" for o in omitted) + "으로 더 길어"
    else:
        reason = "순서에서 뒤라"
    return f"{joined}도 조건에 맞고 계약이 많지만({what}{counts}) {reason} 이번 {shown}곳에는 들지 않았어요."


def group_names(items: list[dict]) -> str:
    """같은 시·구면 "분당구 서현동·수내동"처럼 한 번만, 다르면 시·구까지 각각 적는다."""
    heads = {o["name"].rsplit(" ", 1)[0] if " " in o["name"] else "" for o in items}
    if len(heads) == 1 and next(iter(heads)):
        return f"{next(iter(heads))} " + "·".join(o["dong"] for o in items)
    return "·".join(o["name"] for o in items)


def pricier_line(result: dict) -> str | None:
    """예산을 조금 넘어 처음부터 뺀, 거래가 많은 동네를 한 줄로(home_search.pricier_dongs가 계산해 둔 값)."""
    pricier = result.get("pricier") or []
    if not pricier:
        return None
    cond = result["conditions"]
    if cond.get("deal") == "전세":
        lows = [o["median_man"] for o in pricier]
        value = money(min(lows)) if min(lows) == max(lows) else span(money(min(lows)), money(max(lows)))
        what = f"전세 가운데 값이 {value}"
    else:
        lows = [half_up(o["median_man"]) for o in pricier]
        value = f"월 {lows[0]}만" if min(lows) == max(lows) else f"월 {span(f'{min(lows)}만', f'{max(lows)}만')}"
        what = f"월세 가운데 값이 {value}"
    # 싼 쪽 1/4 시세가 예산을 넘은 동네다(가운데 값이 예산보다 낮을 수도 있어 "예산 안 계약이 드물어"로 적는다).
    return (f"{group_names(pricier)}{josa(pricier[-1]['dong'], '은', '는')} 같은 크기 계약 가운데 예산 안이 드물어"
            f"({what}) 이번 비교에서 뺐어요. 통근은 재지 않았어요.")


def region_guide_line(result: dict) -> str | None:
    """멀게 느껴지는 동네가 있고 사용자가 지역을 말하지 않았으면, 지역을 말해 달라는 한 줄."""
    given = result.get("given") or {}
    cond = result["conditions"]
    items = result.get("results") or []
    if given.get("region_queries") or not any(remote_info(item, cond) for item in items):
        return None

    def city(sigungu: str) -> str:
        head = (sigungu or "").split()[0] if sigungu else ""
        return head[:-1] if head.endswith("시") and len(head) > 2 else head

    names = [city(p.get("sigungu") or "") for p in places_of(result)]
    names = [n for n in dict.fromkeys(names) if n]
    counts: dict[str, int] = {}
    for item in items:
        name = city(item.get("sigungu") or "")
        if name and name not in names:
            counts[name] = counts.get(name, 0) + 1
    if counts:
        names.append(max(sorted(counts), key=lambda n: counts[n]))
    names = names[:2]
    if not names:
        return None
    return f"멀게 느껴지는 곳이 있으면 \"{'·'.join(names)} 안에서만\"처럼 지역을 말해 주세요."


def basis_text(result: dict) -> str:
    """'기준: 통근은 2026-12-07(월) 대중교통 예상(자동차는 재지 않음) · 아파트, 전용 54∼64㎡로 가정(말하면 바꿔요) · 갱신 계약·관리비 제외'."""
    cond, given = result["conditions"], result.get("given") or {}
    kinds = {(w.get("kind") or "직장") for w in cond["workplaces"]}
    move = "통근" if kinds == {"직장"} else "통근·통학"
    arrival = str(cond.get("arrival_date") or "")
    try:
        day = date.fromisoformat(arrival)
        pieces = [f"{move}은 {arrival}({WEEKDAYS[day.weekday()]}) 대중교통 예상(자동차는 재지 않음)"]
    except ValueError:
        pieces = [f"{move}은 대중교통 예상(자동차는 재지 않음)"]
    pieces += assumed_pieces(cond, given)
    pieces.append("갱신 계약·관리비 제외")
    return "기준: " + " · ".join(pieces)


def size_reason(cond: dict, given: dict) -> str | None:
    """방 구성이나 함께 사는 인원으로 크기를 정했을 때의 이유 한 문장(끝 마침표 없음). 그 밖에는 None."""
    household = cond.get("household")
    if given.get("area_m2") or not cond.get("area_m2") or not (cond.get("rooms") or household == "셰어"):
        return None
    said = cond.get("occupants") if given.get("occupants") else None   # 서버가 채운 인원은 크기에 쓰지 않았다
    return area_reason(household, said, cond.get("rooms"), cond["area_m2"]).rstrip(".")


def assumed_pieces(cond: dict, given: dict) -> list[str]:
    """사용자가 정하지 않아 서버가 가정한 값. 준 값은 쓰지 않는다. 가정이 하나라도 있으면 '(말하면 바꿔요)'를 붙인다."""
    out = []
    core = []
    if not given.get("house_types") and cond.get("house_types"):
        core.append(", ".join(cond["house_types"]))
    reason = size_reason(cond, given)
    if not given.get("area_m2") and cond.get("area_m2") and not reason:
        low, high = cond["area_m2"]
        core.append(f"전용 {span(f'{low:g}', f'{high:g}')}㎡")
    if core:
        out.append(", ".join(core) + "로 가정")
    if reason:
        out.append(reason)
    flags = given.get("places") or []
    hide = hides_label(cond)
    for i, place in enumerate(cond["workplaces"]):
        flag = flags[i] if i < len(flags) else {}
        who = "" if hide else f"{place['label']} "
        if not flag.get("arrive_by") and place.get("arrive_by"):
            out.append(f"{who}{place['arrive_by']} 도착 가정")
        if not flag.get("max_min") and place.get("hard_limit") and place.get("max_min") is not None:
            out.append(f"{who}편도 {place['max_min']}분 가정")
    if out:
        out[-1] += "(말하면 바꿔요)"
    if cond.get("deposit_max_man") is None and cond.get("rent_max_man") is None:
        out.append("예산 없이 통근 기준")
    return out


def exchange_line(cond: dict) -> str | None:
    """월세에서 보증금 상한을 환산해 본 경우의 설명 한 줄(이전 판 호환; 요약은 basis_block을 쓴다)."""
    deposit = cond.get("deposit_max_man")
    if cond["deal"] != "월세" or deposit is None or cond.get("deposit_strict"):
        return None
    amount = money(deposit)
    return (f"보증금이 {amount}보다 높은 집은 더 내는 보증금 1,000만마다 월세 약 {rent_per_1000_man():.1f}만을 "
            "더한 값으로 예산과 견줬어요.")


def exchange_applies(items: list[dict], cond: dict) -> bool:
    """환산 글머리를 낼지: 월세이고 보증금 상한이 있으며 엄격하지 않고, 보이는 동네에 보증금을 더 내야 맞는 동네가 있거나
    예산 안 계약 가운데 보증금 상한을 넘는 계약이 섞인 동네가 있을 때."""
    if cond.get("deal") != "월세" or cond.get("deposit_max_man") is None or cond.get("deposit_strict"):
        return False
    for item in items:
        price = item.get("price") or {}
        strict = price.get("budget_strict_deals")
        if group_of(item) == "more" or (strict is not None and (price.get("budget_matching_deals") or 0) > strict):
            return True
    return False


def no_deposit_names(items: list[dict], names: dict[int, str]) -> list[str]:
    """지도 링크가 보증금 상한 없이 열리는 동네 이름(링크가 있는 동네만)."""
    return [names[id(item)] for item in items
            if uses_no_deposit(item) and any((item.get("links") or {}).get(key)
                                            for key in ("naver_land_map_no_deposit", "naver_land_map"))]


def range_cells(items: list[dict]) -> bool:
    """표의 가격 칸이 예산 안 계약만 본 범위를 쓰는 동네가 있는가(price_cell의 범위 분기와 같은 조건)."""
    return any((item["price"]["deal"] == "전세" and item["price"].get("median_over_budget")
                and (item["price"].get("budget_matching_deals") or 0) >= 1
                and item["price"].get("matching_low_man") is not None) for item in items)


def assumed_sentences(cond: dict, given: dict) -> list[str]:
    """'말씀 안 하신 조건' 글머리의 문장들. 사용자가 정하지 않아 서버가 가정한 값만 쓴다."""
    out = []
    core = []
    if not given.get("house_types") and cond.get("house_types"):
        core.append("·".join(cond["house_types"]))
    reason = size_reason(cond, given)
    if not given.get("area_m2") and cond.get("area_m2") and not reason:
        low, high = cond["area_m2"]
        core.append(f"전용 {span(f'{low:g}', f'{high:g}')}㎡")
    if core:
        out.append(f"{', '.join(core)}로 봤어요")
    if reason:
        out.append(reason)
    flags = given.get("places") or []
    per_place = []
    for i, place in enumerate(cond["workplaces"]):
        flag = flags[i] if i < len(flags) else {}
        bits = []
        if not flag.get("arrive_by") and place.get("arrive_by"):
            bits.append(f"{place['arrive_by']} 도착")
        if not flag.get("max_min") and place.get("hard_limit") and place.get("max_min") is not None:
            bits.append(f"편도 {place['max_min']}분 이내")
        if bits:
            per_place.append((place["label"], "·".join(bits)))
    if per_place and (hides_label(cond) or len({text for _, text in per_place}) == 1):
        out.append(f"{per_place[0][1]} 기준으로 봤어요")   # 장소가 하나이거나 모두 같은 값이면 이름 없이 한 번만
    else:
        out += [f"{label} {text} 기준으로 봤어요" for label, text in per_place]
    if out:
        out[-1] += "(말하면 바꿔요)"
    if cond.get("deposit_max_man") is None and cond.get("rent_max_man") is None:
        out.append("예산 없이 통근만 기준으로 봤어요")
    return [f"{text}." for text in out]


def basis_block(result: dict, level: int, shown: list[dict], names: dict[int, str]) -> str:
    """요약 꼬리의 '**기준**' 글머리 블록(줄바꿈 하나로 이은 문자열). 가격·통근·가정·환산·지도 필터·전세 안전 순서다.
    줄이기: level 3 전세 글머리 삭제, level 4 필터 글머리를 '걸러 주세요' 한 줄로, level 5 필터 글머리 삭제."""
    cond, given = result["conditions"], result.get("given") or {}
    lines = [BASIS_HEAD]
    if shown:
        when = months_text(result.get("months") or [])
        first = f"{when}에 실제 계약된 값이에요" if when else "최근에 실제 계약된 값이에요"
        if cond.get("deal") == "월세":
            text = f"{first}(갱신 계약 제외). 관리비는 이 자료에 없어 월세와 따로 들어요. 지금 나온 매물은 이보다 높을 수 있어요."
        else:
            text = f"{first}(갱신 계약·관리비 제외). 지금 나온 매물은 이보다 높을 수 있어요."
        if range_cells(shown):
            text += " 표의 범위는 예산 안 계약만 본 값이에요."
        lines.append(f"- 가격: {text}")
    kinds = {(w.get("kind") or "직장") for w in cond["workplaces"]}
    move = "통근" if kinds == {"직장"} else "통근·통학"
    try:
        day = date.fromisoformat(str(cond.get("arrival_date") or ""))
        lines.append(f"- {move}: {day.isoformat()}({WEEKDAYS[day.weekday()]}) 대중교통 예상 시간이에요.")
    except ValueError:
        lines.append(f"- {move}: 대중교통 예상 시간이에요.")
    order_line = band_note(result) if level < 3 else None
    if order_line:
        lines.append(order_line)
    assumed = assumed_sentences(cond, given)
    if assumed:
        lines.append(f"- 말씀 안 하신 조건: {' '.join(assumed)}")
    if shown and cond.get("deal") == "월세" and cond.get("deposit_max_man") is not None:
        capped = any((item.get("price") or {}).get("deposit_capped_deals") for item in shown)
        amount = money(cond["deposit_max_man"])
        if cond.get("deposit_strict"):
            if capped:
                lines.append(f"- 보증금이 {amount}{josa(amount, '을', '를')} 넘는 계약은 세지 않았어요.")
        elif exchange_applies(shown, cond):
            text = (f"보증금이 {amount}{josa(amount, '을', '를')} 넘는 계약은 넘는 1,000만마다 월세 약 "
                    f"{rent_per_1000_man():.1f}만을 더해 예산과 견줬어요")
            if capped:
                text += f"({money(deposit_cap_man(cond))} 초과는 제외)"
            lines.append(f"- {text}.")
    if shown and level < 5:
        shown_filter = filter_text(cond, given=given)
        if level >= 4:
            lines.append(f"- 지도에서 `{shown_filter}`로 걸러 주세요.")
        else:
            skipped = no_deposit_names(shown, names) if cond.get("deposit_max_man") is not None else []
            note = ""
            if skipped:
                label = "·".join(skipped[:3]) + (" 등" if len(skipped) > 3 else "")
                note = f"({label}{josa(label, '은', '는')} 보증금 조건 없이)"
            lines.append(f"- 매물 지도는 `{shown_filter}`로 열려요{note}. 풀려 있으면 이 값으로 걸러 주세요.")
    if shown and level < 3 and jeonse_guard_summary(cond):
        lines.append(f"- {JEONSE_GUARD_BULLET}")
    return "\n".join(humanize(line, cond) for line in lines)


def ranking_note(cond: dict) -> str | None:
    if cond.get("ranking_goal") != "cost":
        return None
    thin = f"예산 안 계약이 {EVIDENCE_WIDE}건 미만인 동네는 그 뒤예요."
    if cond.get("deal") == "전세":
        return f"비용 우선: 조건에 맞는 동네를 예산 안 전세 계약의 가운데 값이 낮은 순으로 뒀어요. {thin}"
    return ("비용 우선: 조건에 맞는 동네를 동네마다 고른 예시 계약의 월 부담(월세 + 상한을 넘는 보증금의 연 5%)이 낮은 순으로 뒀어요. "
            + thin)


def band_note(result: dict) -> str | None:
    """비용 우선이 아닌데 표시된 맞는 동네에 계약이 많은 동네와 적은 동네가 섞여 있을 때의 순서 설명 한 줄."""
    cond = result["conditions"]
    if cond.get("ranking_goal") == "cost":
        return None
    bands = {evidence_band(item) for item in result.get("results") or [] if item.get("fits")}
    if bands != {0, 1}:
        return None
    what = "예산 안 계약" if result.get("budget_given", True) else "계약"
    return f"- 순서: {what}이 {EVIDENCE_WIDE}건 미만인 동네는 뒤에 뒀어요."


def notes_lines(result: dict) -> list[str]:
    """경고와 알림을 '> ' 줄로 최대 3줄. 같은 장소를 두 번 말하는 알림은 경고만 남긴다."""
    warnings = list(result.get("place_warnings") or [])
    quoted = {m[1] for text in warnings if (m := re.search(r"'([^']+)'", text))}
    cond = result.get("conditions") or {}
    policy = ([ranking_note(cond)] if ranking_note(cond) else []) + [
        PREFERENCE_NOTES[p] for p in cond.get("preferences") or ()]
    notes = [text for text in result.get("notes") or [] if text not in policy
             and not ((m := re.search(r"'([^']+)'", text)) and m[1] in quoted)]
    # 요구별 미확인 안내와 기존 장소 경고를 모두 남긴다. 일반 알림의 기존 3줄 제한은 유지한다.
    return [f"> {text}" for text in [*policy, *[*warnings, *notes][:3]]]


def head_text(shown: list[dict]) -> str:
    groups = [group_of(item) for item in shown]
    fit, more, thin, alt = (groups.count(name) for name in ("fit", "more", "thin", "alt"))
    if not shown:
        return "**추천할 동네를 찾지 못했어요.**"
    if fit + more + thin == 0:
        return f"**조건을 모두 맞춘 동네는 없어요. 가장 가까운 대안 {alt}곳이에요.**"
    parts = []
    if fit:
        parts.append(f"조건에 맞는 동네 {fit}곳")
    if more:
        parts.append(f"보증금을 더 내면 맞는 {more}곳")
    if thin:
        parts.append(f"계약이 적어 참고로 볼 {thin}곳")
    if alt:
        parts.append(f"조건을 조금 벗어난 대안 {alt}곳")
    return "**" + " · ".join(parts) + "**"


def more_note(cond: dict) -> str:
    deposit = cond.get("deposit_max_man")
    amount = f"{money(deposit)}{josa(money(deposit), '을', '를')}" if deposit is not None else "예산을"
    return f"월세는 예산보다 낮지만 보증금이 {amount} 넘는 계약이 많은 곳이에요."


def summary_parts(result: dict, level: int = 0) -> tuple[list[str], list[str]]:
    """(본문 줄들, 꼬리 줄들). level이 오를수록 줄인다(0 = 줄이지 않음).
    1: 지역 안내 줄·조건을 바꾸면 한 줄 / 2: 빠진 지역 줄·벗어난 대안 목록 / 3: 장점 조각 1개·생활·학교 안내·전세 안내
    4: 대안 3곳까지·필터 붙은 지도 링크를 필터 없는 주소로 / 5: 주의·장점·'멀리' 조각, 계약 값 문단의 거를 값 문장."""
    cond, given = result["conditions"], result.get("given") or {}
    budget_given = result.get("budget_given", True)
    results = result.get("results") or []
    if level >= 4:   # 대안 묶음은 3곳까지
        alt_kept = [item for item in results if group_of(item) == "alt"][:3]
        results = [item for item in results if group_of(item) != "alt"] + alt_kept
    names = dict(zip((id(item) for item in results), short_names(results), strict=True))
    body = [head_text(results)]
    if not results:
        text = empty_text(result.get("empty_hint"), cond)
        if text:
            body += ["", text]
    notes = notes_lines(result)
    if notes:
        body += ["", *notes]
    # 상한 그대로 맞는 동네(계약이 적은 '참고' 포함)와 보증금을 더 내야 맞는 동네를 다른 표로 나눈다.
    # 한 표에 섞으면 '조건에 맞는 동네' 제목 아래 보증금 상한을 넘는 동네가 서게 된다.
    main = [item for item in results if group_of(item) == "fit"]
    more = [item for item in results if group_of(item) == "more"]
    thins = [item for item in results if group_of(item) == "thin"]
    alts = [item for item in results if group_of(item) == "alt"]
    school_seen = False
    focus = cond.get("school_focus") is True
    said_amenity = bool(cond.get("amenities"))
    with_school = level <= 4   # 통학구역 조각은 가족에게 4단계까지 남긴다(wants_school일 때만 실제로 쓰인다)
    academy_shown = False
    for title, items in ((GROUP_FIT, main), (GROUP_MORE, more), (GROUP_THIN, thins), (GROUP_ALT, alts)):
        if not items:
            continue
        rows = [(item, names[id(item)], "") for item in items]
        body += ["", title]
        if title == GROUP_MORE:
            body += [more_note(cond), ""]
        body += table_lines(rows, cond)
        if title == GROUP_ALT and level >= 2:
            continue
        bullets = []
        for item in items:
            group = group_of(item)
            lead, used_line = lead_pieces(item, result, items, budget_given, level)
            link = map_link(item, level)
            with_life = not (level >= 3 and group != "alt") and not (level >= 5)
            # 학군을 중시했으면 학원 수 조각은 4단계까지 남긴다(순서에 쓴 값이라). 아니면 생활 조각과 함께 빠진다.
            with_academy = focus and (with_life or level <= 4)
            # 말한 시설은 4단계까지 남기고, 가구 기본 시설 조각은 2단계에서 가장 먼저 뺀다
            with_amenity = (level <= 4) if said_amenity else (with_life and level < 2)
            bullets.append(bullet_line(item, cond, given, group, budget_given, with_life=with_life,
                                       with_caution=not (level >= 5 and group != "alt"),
                                       lead=lead, skip_station=used_line, link=link, with_academy=with_academy,
                                       with_amenity=with_amenity, with_school=with_school,
                                       compact_school=level >= 3))
            academy_shown |= with_academy and (item.get("life") or {}).get("academy_edu_1km", {}).get("status") in (
                "verified", "partial")
        body += ["", *bullets]
        if (title != GROUP_ALT and not school_seen and level <= 4
                and any(school_brief_in(item, cond, given) for item in items)):
            body += ["", school_note(results, level)]
            school_seen = True
    if not school_seen and any(school_brief_in(item, cond, given) for item in alts) and level < 2:
        body += ["", school_note(results, level)]
    if said_amenity and level < 3:
        body += ["", *amenity_notes(cond, results, level)]
    assumed = result.get("assumptions") or ()
    if (academy_shown or ACADEMY_SKIP_NOTE in assumed) and level < 3:
        rank = result.get("academy_rank") or {}
        body += ["", academy_note(level, assumed, rank.get("relative_min"), rank)]
    if results:
        omitted = omitted_line(result) if level < 2 else None
        absent = absent_line(result) if level < 2 else None
        if absent and omitted and same_dong_absent(result):
            absent = None   # 같은 동네를 두 번 말하지 않는다
        if absent:
            body += ["", absent]
        if omitted:
            body += ["", omitted]
        pricier = pricier_line(result) if level < 2 else None
        if pricier:
            body += ["", pricier]
        solid_all = all(evidence_of(item) in ("충분", "충분(6개월)") for item in results)
        lines = tradeoff_lines(result.get("tradeoffs") or [], cond, brief=True)
        if not solid_all and not lines:
            measured = (result.get("stats") or {}).get("dongs_measured", 0)
            lines = [f"- 통근을 잰 동네 {measured}곳 안에서는 통근·예산을 조금 바꿔도 맞는 곳이 없었어요."]
        if lines:
            body += ["", "### 조건을 바꾸면", *lines[:1 if level >= 1 else 2]]
    tail = [basis_block(result, level, results, names)]
    unverified = unverified_lines(result.get("unverified") or [])
    if unverified:
        tail.append(unverified[0].removeprefix("- "))
    guide = region_guide_line(result) if level < 1 else None
    if guide:
        tail.append(guide)
    tail.append(GUIDE_LINE)
    resume = f"다시 찾기: `{result.get('resume_line') or resume_line(cond, given)}`"
    # 서버가 붙인 이름표(직장1)는 글에서 장소 이름으로 바꾼다(다시 찾기 문장은 그대로)
    return [humanize(line, cond) for line in body], [*(humanize(line, cond) for line in tail), resume]


def school_brief_in(item: dict, cond: dict, given: dict) -> bool:
    school = (item.get("life") or {}).get("school")
    return bool(school and wants_school(cond, given) and school_brief(school))


def school_note(results: list[dict], level: int = 0) -> str:
    if level >= 3:
        return "학교는 통학구역 자료 기준이에요. 계약 전에 집 주소로 확인하세요."
    month = zone_basis_month(results)
    zone = f"통학구역({month} 자료)" if month else "통학구역"
    return f"학교는 {zone}·학교알리미 기준이에요. 계약 전에 집 주소로 통학구역을 확인하세요(schoolzone.emac.kr)."


def render_summary(result: dict) -> str:
    """채팅에 그대로 실을 요약. 보이는 글자 상한(HOMEFIT_SUMMARY_LIMIT, 기본 2,000자)이나 링크 주소까지 센 원문 상한
    (HOMEFIT_SUMMARY_RAW_LIMIT, 기본 3,200자)을 넘으면 정해진 순서로 한 단계씩 줄인다."""
    limit = limit_from_env("HOMEFIT_SUMMARY_LIMIT", SUMMARY_LIMIT)
    raw_limit = max(limit, limit_from_env("HOMEFIT_SUMMARY_RAW_LIMIT", SUMMARY_RAW_LIMIT))
    text = ""
    # 예산을 조금 넘어 뺀 동네 줄은 덧붙임이라, 단계마다 넣어 보고 넘치면 그 줄만 빼고 같은 단계를 다시 본다.
    # 둘 다 넣을 자리가 없으면 예산 때문에 뺀 동네(사용자가 "왜 없지?" 하고 찾는 곳)를 먼저 남긴다.
    tries = [result]
    if result.get("pricier"):
        if result.get("omitted"):
            tries.append({**result, "omitted": []})
        tries.append({**result, "pricier": []})
    for level in range(MAX_LEVEL + 1):
        for trial in tries:
            body, tail = summary_parts(trial, level)
            # 꼬리 줄은 빈 줄로 띄운다. 줄바꿈 하나는 마크다운 화면에서 한 문단으로 합쳐 그려진다.
            text = sanitize_tilde("\n".join([*body, "", "\n\n".join(tail)]))
            if visible_length(text) <= limit and len(text) <= raw_limit:
                return text
    return text


LINK_TARGET = re.compile(r"\]\((https?://[^)\s]+)\)")


def visible_length(text: str) -> int:
    """마크다운 화면에 보이는 글자 수: [이름](주소)의 주소 부분은 그려지지 않으므로 뺀다."""
    return len(LINK_TARGET.sub("]", text))


# ---------------------------------------------------------------------------
# 동네 하나의 상세
# ---------------------------------------------------------------------------
def verdict_text(item: dict, cond: dict) -> str:
    group = group_of(item)
    if group == "alt":
        return "조건을 벗어남: " + (misses_text(item, cond) or "조건과 어긋난 점이 있음")
    return {"fit": "조건에 맞음", "more": "보증금을 더 내면 맞음", "thin": "계약이 적어 참고"}[group]


def detail_commute_lines(item: dict, cond: dict) -> list[str]:
    hide = hides_label(cond)
    rows = [c for c in item.get("complexes") or [] if c.get("commute")]
    pieces = []
    for place in cond["workplaces"]:
        label = place["label"]
        text = commute_text(item, label)
        if place.get("hard_limit") is False:
            text += "(참고)"
        elif place.get("max_min") is not None:
            text += f"(상한 {place['max_min']}분)"
        pieces.append(text if hide else f"{label} {text}")
    line = "- 통근: " + " · ".join(pieces)
    lines = []
    if len(rows) == 1:
        line += f" ({rows[0]['name']} 기준)"
    elif len(rows) >= 2:
        per = []
        for c in rows:
            minutes = [f"{c['commute'][p['label']]}분" if hide else f"{p['label']} {c['commute'][p['label']]}분"
                       for p in cond["workplaces"] if p["label"] in c["commute"]]
            per.append(f"{c['name']} " + "·".join(minutes))
        lines.append("  - 단지별: " + ", ".join(per))
    return [line, *lines]


def location_line(result: dict, item: dict) -> str | None:
    """'- 위치: 판교역에서 직선 4.2km'. 값은 동네 대표 단지에서 잰 직선거리(distance_km)다."""
    cond, distances = result["conditions"], item.get("distance_km") or {}
    pieces = []
    for place in cond["workplaces"]:
        km = distances.get(place["label"])
        if km is None:
            continue
        found = place_by_label(result, place["label"])
        name = (found or {}).get("name") or place.get("query") or place["label"]
        pieces.append(f"{name}에서 직선 {km:.1f}km" if hides_label(cond) else f"{place['label']} {name} 직선 {km:.1f}km")
    return "- 위치: " + " · ".join(pieces) if pieces else None


def car_line(result: dict, item: dict) -> str | None:
    """'- 자동차 길: [엄마 판교역까지](url) · … — 자동차 시간은 재지 않았어요.' 링크만 주고 시간은 재지 않는다."""
    cars = (item.get("links") or {}).get("car") or []
    if not cars:
        return None
    hide = hides_label(result["conditions"])
    links = " · ".join(f"[{c['name'] if hide else c['label'] + ' ' + c['name']}까지]({c['url']})" for c in cars)
    return f"- 자동차 길: {links} — 자동차 시간은 재지 않았어요. 출근 시간대에 지도에서 확인하세요."


def monthly_line(price: dict) -> str | None:
    """전세 '달마다' 가운데 값. 처음 달과 끝 달이 모두 5건 이상일 때만, 두 값만 보여 준다(오르는 중이라고 쓰지 않는다)."""
    months = price.get("monthly") or []
    if price.get("deal") != "전세" or len(months) < 2 or months[0]["n"] < 5 or months[-1]["n"] < 5:
        return None
    first, last = months[0], months[-1]
    return (f"  - 달마다: {int(first['month'][5:])}월 가운데 값 {money(first['median_man'])}({first['n']:,}건) → "
            f"{int(last['month'][5:])}월 {money(last['median_man'])}({last['n']:,}건)")


def detail_parts(result: dict, item: dict, level: int = 0, station_note: bool = True) -> tuple[list[str], list[str], str]:
    """(상세 본문 줄들, 학교 유의 문장들, 기준 줄). level 1: 달마다 줄 / 2: 확인할 점 2개 / 3: 시세 예시 2곳 / 4: 치안 줄을 뺀다."""
    cond = result["conditions"]
    budget_given = result.get("budget_given", True)
    points_limit, example_limit = (3 if level < 2 else 2), (3 if level < 3 else 2)
    lines = [f"## {item['rank']}. {item['name']} · {verdict_text(item, cond)}"]
    lines += detail_commute_lines(item, cond)
    where = location_line(result, item)
    if where:
        lines.append(where)
    price_line = f"- 시세: {price_text(item['price'], budget_given)}"
    latest = item["price"].get("latest_deal")
    if latest:
        price_line += f" · 가장 최근 계약 {int(latest[5:7])}월 {int(latest[8:10])}일"
    lines.append(price_line)
    monthly = monthly_line(item["price"]) if level < 1 else None
    if monthly:
        lines.append(monthly)
    burden = item.get("monthly_burden")
    if burden:
        lines.append(f"- 월 부담: {burden['monthly_man']}만")
    examples = ", ".join(example_text(c, item["price"]["deal"], budget_given, cond.get("deposit_max_man"))
                         for c in (item.get("complexes") or [])[:example_limit])
    if examples:
        lines.append(f"- 시세 예시: {examples}")
    years = school_facts_years([item])
    school_lines, grad_shown = school_item_lines(item, max(years) if years else None)
    # 학교 줄이 있으면 통학구역은 거기서 말한다. 없으면(아이 시기를 적지 않은 신혼) 생활 줄의 한 조각으로 둔다.
    lines.append(f"- 생활: {life_text(item.get('life'), with_school=not school_lines)}")
    if school_lines:
        basis = ((item.get("life") or {}).get("school") or {}).get("basis_complex")
        lines.append("- 학교" + (f" ({basis} 기준)" if basis else ""))
        lines += [line if line.startswith("  ") else f"  - {line}" for line in school_lines]
    points = check_points(item, cond, limit=points_limit, station_note=station_note)
    # 아래 고정 문장들은 확인할 점의 개수 제한에 밀려 빠지지 않게 따로 붙인다.
    fixed = [DEAL_ENDED_NOTE]
    if jeonse_guard_detail(cond):
        fixed.append(JEONSE_GUARD)
    if level < 4:
        fixed.append(SAFETY_NOTE)
    lines.append("- 확인할 점")
    lines += [f"  - {point}" for point in [*points, *fixed]]
    car = car_line(result, item)
    if car:
        lines.append(car)
    link = map_link(item)
    if link:
        no_deposit = uses_no_deposit(item)
        shown = filter_text(cond, with_deposit=not no_deposit, given=result.get("given"))
        tail = f"`{shown}` 조건으로 열려요" + (". 위 단지 이름으로 찾아보세요." if examples else ".")
        lines.append(f"- 매물 확인: [네이버 부동산 지도]({link}) — {tail}")
    notes = ([SCHOOL_HEAD] if school_lines else []) + ([GRAD_NOTE] if grad_shown else [])
    if (item.get("life") or {}).get("academy_edu_1km"):   # 요약은 학군 중시가 아니면 학원 수를 말하지 않으므로 여기서 한 번 풀어 쓴다
        notes.append(ACADEMY_DETAIL_NOTE)
    notes.append(deal_basis_line(result, with_filter=False))
    return ([humanize(line, cond) for line in lines], [humanize(line, cond) for line in notes],
            humanize(basis_text(result), cond))


def render_detail(result: dict, item: dict) -> str:
    """동네 하나의 상세. 길이 상한(HOMEFIT_DETAIL_LIMIT, 기본 2,500자)을 넘으면 달마다 줄, 확인할 점, 시세 예시, 치안 줄 순으로 줄인다."""
    limit = limit_from_env("HOMEFIT_DETAIL_LIMIT", DETAIL_LIMIT)
    text = ""
    for level in range(5):
        lines, notes, basis = detail_parts(result, item, level)
        text = sanitize_tilde("\n".join([*lines, "", *notes, basis]))
        if len(text) <= limit:
            break
    return text


def pick_item(results: list[dict], focus) -> dict | None:
    """focus(순위 번호 또는 동네 이름)에 해당하는 동네. 없으면 None."""
    text = re.sub(r"\s+", "", str(focus or ""))
    if not text:
        return None
    number = re.fullmatch(r"(\d+)(번째|번|위)?", text)
    if number:
        return next((item for item in results if item.get("rank") == int(number[1])), None)
    found = [item for item in results
             if text in re.sub(r"\s+", "", item["name"]) or text == re.sub(r"\s+", "", item.get("dong") or "")]
    return min(found, key=lambda item: item.get("rank", 99)) if found else None


def unknown_focus_text(results: list[dict], focus) -> str:
    listing = ", ".join(f"{item.get('rank', index)}. {item['name']}" for index, item in enumerate(results, 1))
    return f"'{focus}'은(는) 이번 결과에 없어요. 이번 결과의 동네: {listing}" if listing else \
        f"'{focus}'은(는) 이번 결과에 없어요. 이번 결과에는 동네가 없어요."
