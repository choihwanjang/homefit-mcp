"""검색 결과를 고정 형식의 마크다운으로 만든다.

빌더 에이전트는 report_markdown을 글자 그대로 싣고 총평만 덧붙인다.
그래서 표의 숫자·문구는 모두 이 모듈이 정하고, 같은 결과 dict면 항상 같은 글자가 나온다.
"""
from __future__ import annotations

import os
import re
from datetime import date
from decimal import Decimal

from . import amenities as amenity_data
from .conditions import ROOM_HOUSEHOLDS, josa
from .market import DEPOSIT_STRETCH, DEPOSIT_STRETCH_MIN_MAN, EVIDENCE_SOLID, EVIDENCE_WIDE, dong_name
from .school_report import basis_line, school_cell, school_points
from .units import RANGE_MARK, half_up, move_word, span, time_word

DISCLAIMER = ("> 동네 시세는 현재 매물이 아니라 최근 신규 계약의 분포입니다. 실제 매물은 네이버 부동산 링크에서 확인하세요. "
              "통근은 Google 지도의 대중교통 지정 도착 시각 예상시간이고(자동차 시간은 계산하지 않았습니다), 관리비는 포함하지 않았습니다.")


def money(man: float | None) -> str:
    """만원 → '2억 5,000만' / '9,500만'."""
    value = half_up(man)
    if value is None:
        return "확인 불가"
    eok, rest = divmod(value, 10000)
    if eok and rest:
        return f"{eok}억 {rest:,}만"
    if eok:
        return f"{eok}억"
    return f"{rest:,}만"


# ---------------------------------------------------------------------------
# 월 부담 (보증금 이자 환산)
# ---------------------------------------------------------------------------
def base_rate() -> tuple[Decimal | None, str]:
    """기준 금리(연 %, 예: 4.0)와 출처 문구. 환경변수에 없으면 월 부담을 계산하지 않는다."""
    raw = os.getenv("HOMEFIT_BASE_RATE", "").strip()
    try:
        rate = Decimal(raw) if raw else None
    except ArithmeticError:
        rate = None
    if rate is not None and not (Decimal(0) < rate < Decimal(20)):
        rate = None
    return rate, os.getenv("HOMEFIT_BASE_RATE_SOURCE", "").strip()


def monthly_burden(deposit_man: float, rent_man: float, assets_man: int | None, rate: Decimal) -> dict:
    """월 부담 = 월세 + max(0, 보증금 − 모아 둔 돈) × 금리 / 1200. 반올림은 마지막에 한 번."""
    assets = assets_man or 0
    loan = max(Decimal(0), Decimal(str(deposit_man)) - Decimal(assets))
    total = Decimal(str(rent_man)) + loan * rate / Decimal(1200)
    return {"monthly_man": half_up(total), "loan_man": half_up(loan), "rent_man": half_up(rent_man),
            "assets_assumed_zero": assets_man is None}


def attach_burden(result: dict, assets_man: int | None) -> None:
    rate, source = base_rate()
    result["burden_basis"] = None
    if rate is None:
        return
    result["burden_basis"] = {"base_rate_percent": str(rate), "source": source or "출처 미기재",
                              "formula": "월세 + max(0, 보증금 − 모아 둔 돈) × 기준 금리 / 12"}
    for item in result.get("results", []):
        price = item["price"]
        item["monthly_burden"] = monthly_burden(price["matching_deposit_median_man"],
                                                price["matching_rent_median_man"], assets_man, rate)


# ---------------------------------------------------------------------------
# 렌더링
# ---------------------------------------------------------------------------
def _count(life: dict, key: str) -> int | None:
    value = life.get(key) or {}
    return value.get("count") if value.get("status") == "verified" else None


def distance_text(meters: int) -> str:
    return f"{meters:,}m" if meters < 1000 else f"{meters / 1000:.1f}km"


def around_text(label: str, found: dict | None) -> str | None:
    """'마트 1km 2곳·2km 6곳' / '소아과 1km 안 없음·가장 가까운 1.2km·2km 9곳' / '소아과 2km 안 없음'."""
    if not found:
        return None
    if found.get("status") != "verified" or "count_far" not in found:
        return f"{label} ?"
    near_km, far_km = found["near_m"] // 1000, found["far_m"] // 1000
    if not found["count_far"]:
        return f"{label} {far_km}km 안 없음"
    if found["count_near"] == 0:
        return (f"{label} {near_km}km 안 없음·가장 가까운 {distance_text(found['nearest_m'])}"
                f"·{far_km}km {found['count_far']}곳")
    near = f"{found['count_near']}곳" if found["count_near"] is not None else f"{found['count_near_min']}곳 이상"
    return f"{label} {near_km}km {near}·{far_km}km {found['count_far']}곳"


def life_text(life: dict | None, with_school: bool = True) -> str:
    if not life:
        return "확인 안 함"
    parts = []
    stations = sorted((life.get("nearest_station") or {}).get("places") or [],
                      key=lambda p: (p["straight_distance_m"], p["name"]))
    picked = []
    for station in stations:  # 직선거리라 강 건너 역이 먼저 올 수 있어 서로 다른 역 2곳까지 보여 준다
        if station["name"].split()[0] not in {p["name"].split()[0] for p in picked}:
            picked.append(station)
        if len(picked) == 2:
            break
    if not picked and (life.get("nearest_station") or {}).get("nearest"):
        picked = [life["nearest_station"]["nearest"]]
    if picked:
        parts.append("·".join(f"{p['name']} {p['straight_distance_m']:,}m" for p in picked))
    mart = around_text("마트", life.get("mart"))
    if mart:
        parts.append(mart)
    for label, key in (("편의점 500m", "convenience_500m"), ("약국 1km", "pharmacy_1km"),
                       ("어린이집 500m", "daycare_500m")):
        if key in life:
            n = _count(life, key)
            parts.append(f"{label} {f'{n}곳' if n is not None else '?'}")
    academy = life.get("academy_edu_1km")
    if academy:
        count = academy.get("count")
        parts.append("입시·교과학원 1km " + ("?" if academy.get("status") not in ("verified", "partial") or count is None
                                        else f"{count:,}곳" + (" 이상" if academy["status"] == "partial" else "")))
    ped = around_text("소아과", life.get("pediatrics_map"))
    if ped:
        hours = life.get("pediatrics") or {}
        if hours.get("status") in ("verified", "partial") and hours.get("sun") is not None:
            ped += f"(일요일 진료 확인 {hours['sun']}곳)"
        parts.append(ped)
    if with_school and life.get("school"):
        cell = school_cell(life["school"])
        if cell:
            parts.append(cell)
    shops = shops_text(life.get("stores_500m"))
    if shops:
        parts.append(shops)
    named = amenity_data.named_text(life)
    if named:
        parts.append(named)
    return " · ".join(parts) or "확인 불가"


SHOP_NAMES = {"코인세탁": "빨래방", "헬스": "헬스장", "반찬": "반찬가게", "정육": "정육점", "청과": "과일·채소가게",
              "빵": "빵집", "세탁": "세탁소"}


def shops_text(stores: dict | None) -> str | None:
    """'500m 안 빨래방 2곳·헬스장 3곳'. 가구에 따라 보여 줄 업종(show)은 life.py가 정한다."""
    show = (stores or {}).get("show")
    if not show:
        return None
    if stores.get("status") not in ("verified", "partial"):
        return "500m 안 " + "·".join(SHOP_NAMES[kind] for kind in show) + " ?"
    more = " 이상" if stores["status"] == "partial" else ""  # 자료를 끝까지 받지 못했으면 센 것보다 많을 수 있다
    return "500m 안 " + "·".join(f"{SHOP_NAMES[kind]} {stores['counts'][kind]}곳{more}" for kind in show)


def price_text(price: dict, budget_given: bool = True) -> str:
    """'전세 3억 5,000만 (3억∼4억 · 계약 12건, 예산 안 7건)' / '보증금 1,000만 / 월 55만 (월 45만∼65만 · …)'.
    동네 중앙값이 예산을 넘어도 예산 안 계약이 있으면 예산 안 계약을 앞에 쓰고 동네 전체 중앙값은 뒤로 뺀다."""
    in_budget = price.get("budget_matching_deals") or 0
    if (budget_given and in_budget >= 1 and price.get("median_over_budget")
            and price.get("matching_low_man") is not None):
        total = f"동네 전체 {price['new_deals']:,}건의 가운데 값"
        if price["deal"] == "전세":
            low, high = money(price["matching_low_man"]), money(price["matching_high_man"])
            return f"예산 안 {in_budget:,}건은 전세 {span(low, high)} · {total} {money(price['median_man'])}"
        low, high = half_up(price["matching_low_man"]), half_up(price["matching_high_man"])
        return (f"예산 안 {in_budget:,}건은 보증금 {money(price['matching_deposit_median_man'])} / "
                f"월 {span(f'{low}만', f'{high}만')} · {total} 월 {half_up(price['median_man'])}만")
    count = f"계약 {price['new_deals']:,}건"
    if budget_given:
        count += f", 예산 안 {price['budget_matching_deals']:,}건"
    if price["deal"] == "전세":
        return f"전세 {money(price['median_man'])} ({span(money(price['low_man']), money(price['high_man']))} · {count})"
    low, high = half_up(price["low_man"]), half_up(price["high_man"])
    return (f"보증금 {money(price['deposit_median_man'])} / 월 {half_up(price['median_man'])}만"
            f" (월 {span(f'{low}만', f'{high}만')} · {count})")


def return_text(item: dict, label: str) -> str:
    trip = (item.get("return_trip") or {}).get(label)
    if not trip:
        return ""
    if trip.get("minutes") is not None:
        return f" (귀가 {trip['minutes']}분)"
    return " (귀가: 막차 뒤일 수 있어요)" if trip.get("night") else " (귀가 경로를 찾지 못했어요)"


def commute_range_text(item: dict, label: str) -> str:
    """대표 단지별로 잰 범위가 있으면 '45∼52분', 없거나 같으면 한 값.
    맞는 동네는 상한을 모두 지킨 단지의 범위(commute_range_ok)가 있으면 그것을 쓴다(표에 상한 밖 분이 서지 않게)."""
    span_ = (item.get("commute_range_ok") if item.get("fits") else None) or item.get("commute_range")
    span_ = (span_ or {}).get(label)
    if span_:
        return span(half_up(span_[0]), half_up(span_[1])) + "분"
    return f"{half_up(item['commute'][label])}분"


def commute_text(item: dict, label: str) -> str:
    """commute_range_text에 귀가 시간을 재었으면 뒤에 붙인다."""
    return commute_range_text(item, label) + return_text(item, label)


def evidence_of(item: dict) -> str | None:
    """맞는 동네의 근거 등급. 등급이 없는 값(옛 결과)은 충분으로 본다."""
    return item.get("evidence", "충분") if item.get("fits") else None






def budget_text(deal: str, deposit, rent) -> str:
    if deal == "전세":
        return f"전세 {money(deposit) if deposit is not None else '○억'}"
    return (f"월세 보증금 {money(deposit) if deposit is not None else '○만'}"
            f"·월 {f'{half_up(rent)}만' if rent is not None else '○만'}")


def names_text(names: list[str], limit: int = 3) -> str:
    shown = ", ".join(names[:limit])
    return shown + (" 등" if len(names) > limit else "")


MAX_BUDGET_PCT = 30   # 이보다 크게 예산을 올리라는 제안은 쓰지 않는다(쓸 수 없는 제안으로 읽힌다)


def is_auto_label(place) -> bool:
    """서버가 붙인 '직장1' 같은 이름인가(사람이 쓴 호칭이 아니다). place는 dict 또는 HomeWorkplace."""
    get = place.get if isinstance(place, dict) else lambda key, default=None: getattr(place, key, default)
    return re.fullmatch(rf"{get('kind') or '직장'}\d+", get("label") or "") is not None


def hides_label(cond: dict | None) -> bool:
    """장소가 1곳이고 서버가 붙인 이름이면 호칭을 쓰지 않는다."""
    places = (cond or {}).get("workplaces") or []
    return len(places) == 1 and is_auto_label(places[0])


def auto_names(cond: dict | None) -> dict[str, str]:
    """장소가 둘 이상일 때 서버가 붙인 이름(직장1 등) → 사용자가 말한 장소 이름. 이름이 겹치면 바꾸지 않는다."""
    places = (cond or {}).get("workplaces") or []
    queries = [p.get("query") for p in places]
    if len(places) < 2 or len(set(queries)) != len(queries):
        return {}
    return {p["label"]: p["query"] for p in places if is_auto_label(p) and p.get("query")}


def humanize(text: str, cond: dict | None) -> str:
    """글 안의 자동 이름표를 장소 이름(광화문역 등)으로 바꾼다. 장소가 하나면 이름표를 아예 쓰지 않으므로 건드리지 않는다."""
    names = auto_names(cond)
    if not names or not text:
        return text
    pattern = "|".join(re.escape(label) for label in sorted(names, key=len, reverse=True))
    return re.sub(rf"(?<![0-9A-Za-z가-힣])({pattern})(?!\d)", lambda m: names[m[1]], text)


def tradeoff_lines(tradeoffs: list[dict], cond: dict | None = None, brief: bool = False) -> list[str]:
    """조건을 바꾸면 맞는 동네가 어떻게 달라지는지. 값은 모두 tradeoffs에 계산돼 있다.
    앞 숫자(바꾸기 전 동네 수)는 쓰지 않는다: 보여 주는 결과의 수와 달라 머리 줄과 어긋나 보인다.
    brief=True(채팅 요약)면 'N곳이 되려면 …' 둘째 문장을 뺀다. 이미 N곳이 보일 때 헷갈리기 때문이다."""
    lines = []
    hide = hides_label(cond)
    for t in tradeoffs:
        kind = t["kind"]
        if kind == "commute":
            who = "" if hide else f"{t['label']} "
            word = t["move"]
            extra = t["fits_after"] - t["fits_before"]
            gain = f"{names_text(t['gained'])}도 맞아요." if t.get("gained") else f"맞는 동네가 {extra}곳 더 있어요."
            more = ""
            if not brief and t.get("top_k_at") and t["top_k_at"] > t["to"]:
                more = f" {t['top_k']}곳이 되려면 {t['top_k_at']}분이 필요해요."
            lines.append(f"- {who}{word}을 {t['to']}분까지 늘리면 {gain}{more}")
        elif kind == "budget":
            if t["pct"] > MAX_BUDGET_PCT:
                continue
            after = budget_text(t["deal"], t["deposit_to"], t["rent_to"])
            after = after.replace("전세 ", "", 1) if t["deal"] == "전세" else after.replace("월세 ", "", 1)
            extra = t["fits_after"] - t["fits_before"]
            gain = f"{names_text(t['gained'])}도 맞아요." if t.get("gained") else f"맞는 동네가 {extra}곳 더 있어요."
            more = ""
            if not brief and t.get("top_k_at_pct") and t["pct"] < t["top_k_at_pct"] <= MAX_BUDGET_PCT:
                more = f" {t['top_k']}곳이 되려면 {t['top_k_at_pct']}% 올려야 해요."
            lines.append(f"- 예산을 {after}{josa(after, '으로', '로')} 올리면 {gain}{more}")
        elif kind == "min_budget":
            if t["deal"] == "전세":
                price = f"전세 {money(t['low_man'])}"
            else:
                price = f"월 {half_up(t['low_man'])}만"
            lines.append(f"- 통근 상한을 모두 지키는 동네 가운데 가장 싼 곳은 {t['name']}이고, "
                         f"싼 쪽 계약이 {price}부터예요.")
        elif kind == "min_commute":
            times = ", ".join(f"{label} {minutes}분" for label, minutes in t["commute"].items())
            lines.append(f"- 예산 안 계약이 3건 이상인 동네 가운데 통근이 가장 짧은 곳은 {t['name']}이에요({times}).")
        elif kind == "area":
            low, high = t["area_m2"]
            lines.append(f"- 크기를 전용 {span(half_up(low), half_up(high))}㎡로 줄이면 통근을 지키는 동네 가운데 "
                         f"예산이 맞는 곳이 {t['count']}곳 있어요({', '.join(t['names'])}). "
                         "양식의 크기를 고쳐 다시 실행하면 정확한 값을 볼 수 있어요.")
        elif kind == "house_type":
            lines.append(f"- 주택 유형을 연립·다세대(빌라)까지 넓히면 통근을 지키는 동네 가운데 예산이 맞는 곳이 "
                         f"{t['count']}곳 있어요({names_text(t['names'])}). 양식의 주택 유형을 고쳐 다시 실행해 보세요.")
    return lines


def empty_text(hint: dict | None, cond: dict) -> str | None:
    """동네가 한 곳도 없을 때의 안내(기간·크기·주택 유형을 바꾸면 계약이 몇 건 있는지)."""
    if not hint:
        return None
    low, high = hint["area_m2"]
    types = "·".join(hint["house_types"])
    area = span(half_up(low), half_up(high))
    if hint.get("now_deals"):
        return (f"닿을 수 있는 시군구 {hint['regions']}곳의 최근 3개월 전용 {area}㎡ {types} {hint['deal']} 신규 계약"
                f" {hint['now_deals']:,}건은 모두 입주 자격이 필요한 임대 등이라 예산 판단에서 뺐어요. "
                "양식에서 크기나 주택 유형을 고쳐 다시 실행해 보세요.")
    parts = []
    if hint.get("months6_deals") is not None:
        parts.append(f"6개월로 넓히면 {hint['months6_deals']:,}건")
    if hint.get("small_area"):
        sl, sh = hint["small_area"]["area_m2"]
        parts.append(f"전용 {span(half_up(sl), half_up(sh))}㎡로 바꾸면 {hint['small_area']['deals']:,}건")
    if hint.get("house_type"):
        parts.append(f"연립·다세대까지 넓히면 {hint['house_type']['deals']:,}건")
    tail = f" {', '.join(parts)}이 있어요." if parts else ""
    return (f"닿을 수 있는 시군구 {hint['regions']}곳에서 최근 3개월에 전용 {area}㎡ {types} {hint['deal']} 신규 계약이 "
            f"없었어요.{tail} 양식에서 크기나 주택 유형을 고쳐 다시 실행해 보세요.")


def what_if_lines(changes: list[dict]) -> list[str]:
    """(이전 판 호환) '남편 최대 통근을 50분 → 60분으로 늘리면: 조건을 모두 맞춘 동네 1곳 → 3곳 (+ 송정동, 여의도동)'."""
    lines = []
    for change in changes:
        if change["kind"] == "commute":
            what = f"{change['label']} 최대 통근을 {change['from']}분 → {change['to']}분으로 늘리면"
        else:
            scale = 1 + change["pct"] / 100
            after = budget_text(change["deal"],
                                None if change["deposit_from"] is None else change["deposit_from"] * scale,
                                None if change["rent_from"] is None else change["rent_from"] * scale)
            what = f"예산을 {change['pct']}% 올려 {after.replace('○억', '').replace('·월 ○만', '')}까지 보면"
        names = change["gained"][:3]
        more = f" 외 {len(change['gained']) - 3}곳" if len(change["gained"]) > 3 else ""
        lines.append(f"- {what}: 조건을 모두 맞춘 동네 {change['fits_before']}곳 → {change['fits_after']}곳"
                     f" (+ {', '.join(names)}{more})")
    return lines


HOUSEHOLD_TEXT = {"1인": "1인", "신혼": "신혼·예비부부", "가족": "자녀 있는 가족", "셰어": "친구·룸메이트와 함께"}
PRIORITY_TEXT = {"both": "모두 상한 안", "fair": "서로 비슷하게"}


def input_form(cond: dict) -> str:
    """이번 실행에 쓴 값(가정 포함)을 한 줄에 한 항목씩 채운 입력 양식. 빈 칸은 ○.
    코드 울타리 안이라 범위는 자판 물결표(~) 그대로 쓴다(울타리 안은 취소선이 걸리지 않고 고치기 쉽다)."""
    lines = [f"가구: {HOUSEHOLD_TEXT.get(cond.get('household'), '○ (1인 / 신혼·예비부부 / 자녀 있는 가족 / 친구·룸메이트)')}"]
    if cond.get("household") == "가족":
        stage = (cond.get("family") or {}).get("stage")
        lines.append(f"아이 시기: {stage or '○ (영유아 / 초등 / 중고등)'}")
    if cond.get("household") == "셰어":
        lines.append(f"함께 살 인원: {cond.get('occupants') or '○'}")
    for index, place in enumerate(cond["workplaces"], 1):
        kind = place.get("kind") or "직장"
        # 서버가 붙인 '직장1' 같은 이름은 사람이 쓴 호칭이 아니므로 빈 칸으로 둔다.
        auto_label = re.fullmatch(rf"{kind}\d+", place["label"] or "") is not None
        if place.get("max_min") is not None:
            limit = f"{place['max_min']}분"
        else:
            limit = "없음 (참고로만 비교)" if place.get("hard_limit") is False else "○"
        word = "통학" if kind == "학교" else "통근"
        lines += ["", f"자주 가는 곳 {index}: {place['query']}",
                  f"  누가: {'○ (예: 남편, 아내, 나)' if auto_label else place['label']}",
                  f"  종류: {kind}",
                  f"  주 몇 회: {place.get('days_per_week') or 5}",
                  *([f"  함께 가는 인원: {place['people']}"] if (place.get("people") or 1) >= 2 else []),
                  f"  도착 시각: {place.get('arrive_by') or '08:30'}",
                  f"  끝나는 시각: {place.get('leave_time') or '○ (선택, 예: 22:00)'}",
                  f"  최대 {word}: {limit}"]
    priority = cond.get("priority") or "both"
    lines += ["", f"통근 기준: {PRIORITY_TEXT.get(priority) or priority.split(':', 1)[1] + ' 쪽 가깝게'}",
              f"거래: {cond['deal']}"]
    deposit, rent = cond.get("deposit_max_man"), cond.get("rent_max_man")
    if cond["deal"] == "전세":
        lines.append(f"예산: {money(deposit) if deposit is not None else '○ (예: 4억)'}")
    else:
        lines.append(f"보증금: {money(deposit) if deposit is not None else '○ (예: 1,000만)'}")
        lines.append(f"월세: {f'{half_up(rent)}만' if rent is not None else '○ (예: 50만)'}")
    if cond.get("area_m2"):
        low, high = cond["area_m2"]
        lines.append(f"크기: 전용 {half_up(low)}~{half_up(high)}㎡")
    if cond.get("house_types"):
        lines.append(f"주택 유형: {', '.join(cond['house_types'])}")
    lines.append("중요한 것: ○")
    return "\n".join(lines)




RETRY_LATER = "잠시 뒤 같은 입력으로 다시 실행해 주세요."


def error_text(error: dict) -> tuple[str, str]:
    """오류 코드별 (설명, 다음에 할 일). 서버 안쪽 사정(키, 한도, 인자 이름)은 사용자 글에 넣지 않는다."""
    code = str(error.get("code") or "")
    message = error.get("message") or "알 수 없는 오류입니다."
    if code in ("LOCATION_NOT_FOUND", "AMBIGUOUS_LOCATION"):
        return message, "자주 가는 곳을 역 이름이나 도로명 주소로 더 정확히 적어 다시 실행해 주세요."
    if code in ("INVALID_INPUT", "INVALID_CONDITIONS"):
        return message, ("위 칸을 고쳐 다시 실행해 주세요." if error.get("fields") else "조건을 고쳐 다시 실행해 주세요.")
    if code == "TOOL_TIMEOUT":
        return ("조회가 오래 걸려 제한 시간 안에 끝내지 못했어요.",
                "그동안 받은 자료는 저장해 두었어요. 잠시 뒤 같은 입력으로 다시 실행하면 더 빨리 끝나요.")
    if code.startswith("MISSING_") or code == "MAP_AUTH_ERROR":
        diagnostic = f" (진단 코드: {error['diagnostic']})" if error.get("diagnostic") else ""
        return (f"서버 설정에 문제가 있어 조회하지 못했어요.{diagnostic}",
                "다시 실행해도 같으면 서비스 운영자에게 알려 주세요.")
    if code.startswith("PUBLIC_") or code == "INVALID_PUBLIC_RESPONSE":
        return "실거래 자료를 주는 공공데이터 서비스가 지금 제대로 응답하지 않아요.", RETRY_LATER
    if code.startswith("GOOGLE_") or code == "INVALID_GOOGLE_RESPONSE":
        return "통근 시간을 계산하는 지도 서비스가 지금 제대로 응답하지 않아요.", RETRY_LATER
    if code.startswith("MAP_") or code in ("CALL_BUDGET_EXCEEDED", "INVALID_MAP_RESPONSE"):
        return "주소와 주변 시설을 찾는 지도 서비스가 지금 제대로 응답하지 않아요.", RETRY_LATER
    if code == "INTERNAL_ERROR":
        diagnostic = f" (진단 코드: {error['diagnostic']})" if error.get("diagnostic") else ""
        return f"서버에서 예상하지 못한 문제가 생겼어요.{diagnostic}", RETRY_LATER
    return message, RETRY_LATER


def render_error(error: dict) -> str:
    message, next_step = error_text(error)
    lines = ["## 결과를 만들지 못했어요", "", message]
    for field in (error.get("fields") or [])[:10]:
        given = f" 받은 값: {field['given']}" if field.get("given") else ""
        lines.append(f"- {field.get('name') or field.get('field')}: {field.get('message')}{given} (`{field.get('field')}`)")
    for match in (error.get("matches") or [])[:5]:
        lines.append(f"- 장소 후보: {match.get('name')} / {match.get('address')}")
    lines += ["", next_step]
    return sanitize_tilde("\n".join(lines))


# ---------------------------------------------------------------------------
# 동네 둘러볼 때 확인할 점
#
# 예전에는 LLM이 표를 보고 썼다. 근거가 모두 결과 값에 있으므로 서버가 규칙으로 만든다.
# 여기 나오는 숫자는 전부 item과 cond에서 온 값이고, 새로 계산해 만드는 숫자는 없다.
# 모든 동네에 똑같이 해당하는 말은 절 머리에 한 번만 쓰고, 동네별로는 그 동네의 사실만 쓴다.
# ---------------------------------------------------------------------------
OLD_YEARS = 35
LIFE_LABELS = (("mart", "마트"), ("nearest_station", "지하철역"), ("convenience_500m", "편의점"),
               ("pharmacy_1km", "약국"), ("daycare_500m", "어린이집"), ("academy_edu_1km", "입시·교과학원"),
               ("pediatrics_map", "소아과"), ("stores_500m", "주변 가게"))


def shows_school_walk(results: list[dict]) -> bool:
    """보고서에 '학교까지 걷는 시간'(가까운 학교 방식의 직선거리 어림값)이 실제로 나오는 동네가 있는가."""
    return any((school or {}).get("walk_min_estimate") is not None
               for item in results for school in [(item.get("life") or {}).get("elementary"),
                                                  (item.get("life") or {}).get("middle_school")])


def general_points(cond: dict, zone_mode: bool = False, results: list[dict] | None = None) -> str:
    """가구가 아니라 걷는 시간 값이 보고서에 나오는지를 본다(results를 주지 않으면 값이 없는 것으로 본다)."""
    text = "모든 동네에 해당: 통근 시간은 지도 예상값이고, 시세는 최근 계약 기준이에요."
    if not zone_mode and shows_school_walk(results or []):
        text += " 학교까지 걷는 시간은 직선거리 어림값이라 배정 학교와 통학로는 따로 확인하세요."
    return text


def station_stations(life: dict) -> list[dict]:
    station = life.get("nearest_station") or {}
    return sorted(station.get("places") or ([station["nearest"]] if station.get("nearest") else []),
                  key=lambda p: (p["straight_distance_m"], p["name"]))


def no_station(item: dict) -> bool:
    station = (item.get("life") or {}).get("nearest_station") or {}
    return station.get("status") == "verified" and not station_stations(item.get("life") or {})


def reference_year(cond: dict) -> int:
    arrival = str(cond.get("arrival_date") or "")
    return int(arrival[:4]) if arrival[:4].isdigit() else date.today().year


def old_complex_point(item: dict, cond: dict, budget_given: bool) -> str | None:
    """대표 단지 계약의 절반 이상이 준공 35년 이상인 단지에서 나왔으면 알린다(재건축·집 상태)."""
    year = reference_year(cond)
    rows = item.get("complexes") or []
    weights = []
    for c in rows:
        n = c.get("budget_deals", c.get("deals")) if budget_given else c.get("deals")
        weights.append((c, n or 0))
    total = sum(n for _, n in weights)
    old = [(c, n) for c, n in weights if c.get("build_year") and year - c["build_year"] >= OLD_YEARS]
    if not total or sum(n for _, n in old) * 2 < total:
        return None
    main = max(old, key=lambda pair: (pair[1], -pair[0]["build_year"]))[0]
    basis = "예산 안 계약" if budget_given else "계약"
    return (f"{basis}이 주로 {main['build_year']}년에 지은 단지({main['name']})에서 나왔어요. "
            "재건축 일정이 있는지, 계약 기간을 다 살 수 있는지, 집 상태가 어떤지 확인하세요.")


def ok_names_text(item: dict, ok_n: int) -> str:
    """'(가단지, 나단지)'. 이름이 겹치거나 개수와 어긋나면 괄호를 뺀다. 옛 결과(새 필드 없음)는 1곳일 때만 기준 단지 이름."""
    names = item.get("commute_ok_names")
    if names is None:
        names = [item["best_complex"]] if ok_n == 1 and item.get("best_complex") else []
    if not names or len(names) != ok_n or len(set(names)) != len(names):
        return ""
    return "(" + ", ".join(names) + ")"


def basis_rows(item: dict) -> list[dict]:
    """통근을 잰 단지 가운데 판정에 쓴 단지(예산 안 계약이 있는 단지). 옛 결과는 잰 단지 모두."""
    return [c for c in item.get("complexes") or [] if c.get("commute") and c.get("commute_basis", True)]


def over_complex_text(item: dict, label: str, word: str, limit_min: int, worst: int) -> str:
    """상한을 넘은 단지 이야기. 이 장소에서 넘은 단지가 1곳이면 그 단지 이름과 분, 2곳 이상이면 '까지'."""
    over = [c for c in basis_rows(item) if c["commute"].get(label, 0) > limit_min]
    if len(over) != 1:
        return f"다른 단지는 {label} {word}이 {worst}분까지 걸려요."
    name, minutes = over[0]["name"], over[0]["commute"][label]
    if name in (item.get("commute_ok_names") or []):  # 지킨 단지와 이름이 같으면 이름으로 가를 수 없다
        return f"다른 단지는 {label} {word}이 {minutes}분 걸려요."
    return f"{name}{josa(name, '은', '는')} {label} {word}이 {minutes}분 걸려요."


REMOTE_KM = 20.0   # 주 횟수가 가장 많은 곳에서 이만큼 멀면 '멀리 있는 동네'로 먼저 말한다(값은 L1~L6을 돌려 보고 조정)
REMOTE_NOTE = "외곽 노선은 열차·버스 간격이 길 수 있어요. 타려는 시간대의 간격을 지도 앱에서 확인하세요."
DEAL_ENDED_NOTE = "위 값은 계약이 끝난 금액이에요. 지금 나온 집은 층·향·수리 상태에 따라 이보다 높게 나올 수 있어요."
SAFETY_NOTE = "밤길과 치안은 자료로 판단하지 않았어요. 생활안전지도(safemap.go.kr)와 저녁 시간 현장에서 확인하세요."
JEONSE_GUARD = "계약 전에 등기부등본(근저당·압류)과 전세보증금 반환보증에 가입할 수 있는 집인지 확인하세요."
GUARD_TYPES = {"연립다세대", "단독다가구", "오피스텔"}


def place_trips(place: dict) -> int:
    """한 곳의 주간 이동 수(인원 × 주 횟수)."""
    return (place.get("days_per_week") or 5) * (place.get("people") or 1)


def freq_text(place: dict) -> str:
    """'주 3회', 여럿이 함께 가면 '3명 주 3회'."""
    days, people = place.get("days_per_week") or 5, place.get("people") or 1
    return f"{people}명 주 {days}회" if people >= 2 else f"주 {days}회"


def main_place(cond: dict) -> dict | None:
    """통근 판정에 쓰는 장소 가운데 주 횟수가 가장 많은 곳(같으면 앞). 장소가 없으면 None."""
    places = cond.get("workplaces") or []
    hard = [p for p in places if p.get("hard_limit") is not False] or places
    best = None
    for place in hard:
        if best is None or place_trips(place) > place_trips(best):
            best = place
    return best


def remote_info(item: dict, cond: dict) -> dict | None:
    """읍·면 지역이거나 주 장소에서 직선 REMOTE_KM 이상이면 {'area': '읍'|'면'|None, 'km': 정수 km 또는 None, 'label': 장소 호칭}."""
    tokens = [t for t in str(item.get("name") or "").split() if t[-1:] in "읍면" and len(t) >= 2]
    area = ("읍" if tokens[0].endswith("읍") else "면") if tokens else None
    place = main_place(cond)
    km = ((item.get("distance_km") or {}).get(place["label"]) if place else None)
    far = half_up(km) if km is not None and km >= REMOTE_KM else None
    if area is None and far is None:
        return None
    return {"area": area, "km": far, "label": place["label"] if place else None}


def deposit_cap_man(cond: dict) -> float | None:
    """월세에서 예산 안으로 세는 보증금의 위쪽 끝(만원). 엄격이면 예산 그대로, 아니면 market.deposit_cap과 같은 값. 상한이 없으면 None."""
    budget = cond.get("deposit_max_man")
    if budget is None:
        return None
    if cond.get("deposit_strict"):
        return budget
    return max(budget * DEPOSIT_STRETCH, budget + DEPOSIT_STRETCH_MIN_MAN)


def jeonse_guard_detail(cond: dict) -> bool:
    """상세에 전세 안전 안내를 붙일지: 전세이거나, 월세인데 보증금 상한이 5,000만 이상."""
    if cond.get("deal") == "전세":
        return True
    return (cond.get("deposit_max_man") or 0) >= 5000


def jeonse_guard_summary(cond: dict) -> bool:
    """요약 꼬리에 전세 안전 안내를 붙일지: 전세이고 아파트가 아닌 유형이 하나라도 들어 있다."""
    return cond.get("deal") == "전세" and bool(GUARD_TYPES & set(cond.get("house_types") or []))


def collect_points(item: dict, cond: dict, station_note: bool = True) -> list[tuple[int, str, str, str | None]]:
    """확인할 점 후보 전부. (순서값, 주제, 문장, 짧은 글). 짧은 글은 요약 한 줄에 쓰는 것이고 없으면 None이다."""
    found: list[tuple[int, str, str, str | None]] = []

    def add(order: int, topic: str, text: str, short: str | None = None):
        found.append((order, topic, text, short))

    price, life = item.get("price") or {}, item.get("life") or {}
    deals, in_budget = price.get("new_deals"), price.get("budget_matching_deals")
    budget_given = cond.get("deposit_max_man") is not None or cond.get("rent_max_man") is not None
    solo = cond.get("household") in ROOM_HOUSEHOLDS

    for place in cond.get("workplaces") or []:
        label, limit_min = place["label"], place.get("max_min")
        minutes = (item.get("commute") or {}).get(label)
        if minutes is None:
            continue
        word = move_word(place)
        if place.get("hard_limit") is False:
            add(60, "통근", f"{label}({freq_text(place)})까지는 {commute_text(item, label)} 걸려요. "
                            "상한 없이 참고로만 비교한 값이니 괜찮은 시간인지 확인하세요.")
            continue
        if limit_min is None:
            continue
        measured = [c["commute"][label] for c in basis_rows(item)]
        n = item.get("commute_measured_complexes") or len(measured) or 1
        ok_n = item.get("commute_ok_complexes")
        if minutes > limit_min and (ok_n in (0, None)):
            overs = [m - limit_min for m in measured if m > limit_min] or [minutes - limit_min]
            if n >= 2 and len(overs) == n:
                add(10, "통근", f"{label} {word}이 잰 단지 {n}곳 모두에서 상한 {limit_min}분보다 "
                                f"{span(min(overs), max(overs))}분 길어요. 실제로 다닐 만한지 {time_word(place)}에 직접 가 보세요.")
            else:
                add(10, "통근", f"{label} {word}이 상한 {limit_min}분보다 {half_up(minutes - limit_min)}분 길어요. "
                                f"실제로 다닐 만한지 {time_word(place)}에 직접 가 보세요.")
        elif ok_n and n > ok_n and measured and max(measured) > limit_min:
            hard_places = [p for p in cond.get("workplaces") or [] if p.get("hard_limit") is not False
                           and p.get("max_min") is not None]
            limits = {p["max_min"] for p in hard_places}
            if len(limits) != 1:
                within = "원하신 시간 안"
            elif len(hard_places) == 2:
                within = f"두 사람 모두 {limit_min}분 안"
            elif len(hard_places) > 2:
                within = f"모두 {limit_min}분 안"
            else:
                within = f"{limit_min}분 안"
            who = "" if hides_label(cond) else f"{label} "
            add(20, "통근", f"{word}을 잰 단지 {n}곳 가운데 {ok_n}곳{ok_names_text(item, ok_n)}이 {within}이에요. "
                            f"{over_complex_text(item, label, word, limit_min, max(measured))}",
                f"단지 {n}곳 중 {n - ok_n}곳은 {who}{max(measured)}분")
        elif not ok_n:
            span_ = (item.get("commute_range") or {}).get(label)
            if span_ and half_up(span_[1]) > limit_min:
                who = "" if hides_label(cond) else f"{label} "
                add(20, "통근", f"{label} {word}이 단지에 따라 {half_up(span_[1])}분까지 걸려요(상한 {limit_min}분). "
                                "역이나 정류장에서 가까운 쪽 집을 보세요.",
                    f"단지에 따라 {who}{half_up(span_[1])}분까지")
        trip = (item.get("return_trip") or {}).get(label)
        if trip and trip.get("minutes") is not None:
            base = place.get("query") or label
            diff = trip["minutes"] - minutes
            gap = (f"갈 때보다 {diff}분 길어요." if diff > 0 else f"갈 때보다 {-diff}분 짧아요." if diff < 0
                   else "갈 때와 같아요.")
            add(15, "통근", f"{trip['leave_time']}에 {base}에서 돌아오는 길은 {trip['minutes']}분이에요. {gap}",
                f"귀가 {trip['minutes']}분")
        elif trip and trip.get("night"):
            add(15, "통근", f"{trip['leave_time']}에 {place.get('query') or label}에서 출발하는 대중교통 경로를 찾지 못했어요. "
                            "막차 뒤일 수 있으니 귀가 방법을 미리 확인하세요.")

    if remote_info(item, cond):
        add(16, "통근", REMOTE_NOTE)

    evidence = evidence_of(item)
    six = price.get("six_month") or {}
    first = (item.get("complexes") or [{}])[0]
    if evidence == "참고" or (evidence == "충분(6개월)" and six):
        n3 = in_budget if budget_given else deals
        what = "예산 안 계약" if budget_given else "계약"
        if evidence == "충분(6개월)":
            n6 = six["budget_deals"] if budget_given else six["deals"]
            add(12, "시세", f"최근 3개월 {what}은 {n3:,}건이고, 6개월로 넓히면 {n6:,}건이에요"
                            f"(가운데 값 {money(six['median_man']) if price.get('deal', '전세') == '전세' else str(half_up(six['median_man'])) + '만'}).",
                f"최근 3개월 {n3:,}건(6개월 {n6:,}건)")
        else:
            who = ""
            if first.get("name"):
                year = f", {first['build_year']}년" if first.get("build_year") else ""
                who = f"({first['name']}{year})"
            if six:
                n6 = six["budget_deals"] if budget_given else six["deals"]
                tail = f"6개월로 넓혀도 {n6:,}건이라 같은 값의 집이 다시 나올지 알 수 없어요."
            else:
                tail = "같은 값의 집이 다시 나올지 알 수 없어요."
            add(12, "시세", f"최근 3개월에 {what}이 {n3:,}건뿐이에요{who}. {tail} 지금 나온 집을 먼저 확인하세요.",
                f"{what}이 {n3:,}건뿐")
    old = old_complex_point(item, cond, budget_given)
    if old:
        built = re.search(r"주로 (\d+)년에", old)
        add(13, "집 상태", old, f"{'예산 안 계약' if budget_given else '계약'}이 주로 {built[1]}년 준공 단지" if built else None)
    if item.get("fetch_gap_months"):
        months = "·".join(f"{int(m[4:])}월" for m in item["fetch_gap_months"])
        add(14, "시세", f"이 지역은 {months} 계약 자료를 받지 못해 계약 수가 실제보다 적게 나왔을 수 있어요.",
            f"{months} 자료 누락")

    thin_budget = bool(budget_given and in_budget is not None and EVIDENCE_SOLID <= in_budget < EVIDENCE_WIDE)
    if deals is not None:
        if budget_given and not item.get("budget_match", True) and in_budget is not None:
            if in_budget == 0:
                add(11, "시세", f"최근 3개월 신규 계약 {deals:,}건 가운데 예산 안 계약이 없었어요. "
                                "예산을 올릴지 더 작은 집을 볼지 먼저 정하세요.")
            else:
                add(11, "시세", f"예산 안 계약이 {deals:,}건 가운데 {in_budget:,}건뿐이에요. "
                                "예산에 맞는 집이 나와 있는지 먼저 확인하세요.")
        elif evidence != "참고" and evidence != "충분(6개월)" and deals < 5:
            add(40, "시세", f"최근 3개월 신규 계약이 {deals:,}건뿐이라 시세가 실제와 다를 수 있어요. "
                            "지금 나온 집의 가격을 네이버 부동산 링크에서 확인하세요.", f"최근 계약 {deals:,}건뿐")
        elif evidence != "참고" and evidence != "충분(6개월)" and thin_budget:
            # 계약은 충분하지만 예산 안 계약이 EVIDENCE_WIDE건 미만이라 순서에서 뒤로 가는 동네
            add(40, "시세", f"최근 3개월 예산 안 계약이 {in_budget:,}건뿐이라 시세가 실제와 다를 수 있어요. "
                            "지금 나온 집의 가격을 네이버 부동산 링크에서 확인하세요.", f"예산 안 계약 {in_budget:,}건뿐")
        elif budget_given and in_budget is not None and in_budget <= 2 and "evidence" not in item:
            add(45, "시세", f"예산 안 계약은 {deals:,}건 가운데 {in_budget:,}건이에요. 예산에 맞는 집이 드물 수 있어요.")
    capped = price.get("deposit_capped_deals") or 0
    if capped:
        budget_dep = cond.get("deposit_max_man")
        limit_dep = deposit_cap_man(cond)
        amount = money(limit_dep) if limit_dep is not None else "상한"
        # 어떤 기준으로 뺐는지 밝힌다(예산이 1,000만인데 2,000만이라고만 하면 이유를 모른다)
        if budget_dep is None or cond.get("deposit_strict"):
            rule = f"보증금이 {amount}{josa(amount, '을', '를')} 넘는"
        elif budget_dep * DEPOSIT_STRETCH >= budget_dep + DEPOSIT_STRETCH_MIN_MAN:
            rule = f"보증금이 예산의 {DEPOSIT_STRETCH:g}배({amount})를 넘는"
        else:
            rule = f"보증금이 예산보다 {money(DEPOSIT_STRETCH_MIN_MAN)} 넘게 높은({amount} 초과)"
        text = (f"월세는 낮지만 {rule} 계약 {capped:,}건은 예산 안으로 세지 않았어요. "
                "보증금을 더 낼 수 있으면 보증금 예산을 올려 다시 찾아보세요.")
        add(43, "시세", text)   # 요약 줄에는 쓰지 않는다(거르는 규칙은 요약 기준 블록이 한 번 말한다)
    restricted = price.get("restricted_deals") or 0
    if restricted:
        names = price.get("restricted_names") or []
        low, high = price.get("restricted_low_man"), price.get("restricted_high_man")
        if price.get("deal") == "전세":
            band = span(money(low), money(high))
            band = f"전세 {band}"
        else:
            band = f"월 {span(str(half_up(low)) + '만', str(half_up(high)) + '만')}" if low is not None else ""
        who = f"({names[0]} 등, {band})" if names and band else ""
        tail = ("청년·대학생이면 신청 자격이 될 수 있으니 따로 알아보세요."
                if solo and any(k in n for n in names for k in ("행복주택", "청년주택")) else
                "자격이 되면 따로 알아보세요.")
        add(42, "시세", f"이 동네에는 입주 자격이 필요한 임대 단지 계약이 {restricted:,}건 있어요{who}. "
                        f"예산 판단에서는 뺐어요. {tail}")
    low, high = price.get("low_man"), price.get("high_man")
    if low and high and high >= low * 1.5:
        if price.get("deal") == "전세":
            span_text = span(money(low), money(high))
        else:
            span_text = f"월 {span(str(half_up(low)) + '만', str(half_up(high)) + '만')}"
        # low_man~high_man은 동네 전체 계약의 가운데 절반(싼 쪽 1/4·비싼 쪽 1/4를 뺌, 4건 미만이면 최소~최대)이다.
        # 예산 안 계약만 본 범위와 다르므로 무엇의 범위인지 밝혀 숫자끼리 어긋나 보이지 않게 한다.
        basis = "동네 전체 계약의 가운데 절반이" if (price.get("new_deals") or 0) >= 4 else "동네 전체 계약이"
        add(70, "시세", f"{basis} {span_text}에 걸쳐 있을 만큼 값 차이가 커요. 집 상태와 크기에 따라 차이가 크니 원하는 조건을 정하고 보세요.")
    if any(c.get("house_type") == "단독다가구" for c in item.get("complexes") or []):
        add(38 if solo else 65, "크기",
            "단독·다가구 계약은 자료에 면적이 없어 방 크기가 섞여 있어요. 같은 가격이라도 크기를 꼭 확인하세요.")

    pediatrics = life.get("pediatrics_map") or {}
    if pediatrics.get("status") == "verified" and "count_far" in pediatrics:
        hours = life.get("pediatrics") or {}
        if not pediatrics["count_far"]:
            add(30, "아이", f"{pediatrics['far_m'] // 1000}km 안에 소아과가 없어요. 아이가 아플 때 갈 병원을 미리 알아 두세요.",
                f"소아과 {pediatrics['far_m'] // 1000}km 안 없음")
        else:
            if hours.get("status") in ("verified", "partial") and hours.get("sun") == 0:
                add(31, "아이", "주변 소아과 가운데 일요일 진료를 확인한 곳이 없어요. 주말에 갈 병원을 미리 알아 두세요.")
            if pediatrics.get("count_near") == 0 and pediatrics.get("nearest_m") is not None:
                add(32, "아이", f"소아과가 {pediatrics['near_m'] // 1000}km 안에 없고 가장 가까운 곳이 "
                                f"{distance_text(pediatrics['nearest_m'])} 떨어져 있어요.",
                    f"소아과 가장 가까운 곳 {distance_text(pediatrics['nearest_m'])}")
    for order, text in school_points(item):
        add(order, "아이", text)
    for key, kind in (("elementary", "초등학교"), ("middle_school", "중학교")):
        school = life.get(key)
        if not school:
            continue
        walk = school.get("walk_min_estimate")
        if walk is None:
            add(33, "아이", f"1km 안에서 {kind}를 찾지 못했어요. 다닐 학교와 통학 거리를 확인하세요.")
        elif half_up(walk) >= 10:
            add(34, "아이", f"{school['name']}까지 직선거리로 걸어서 약 {half_up(walk)}분이에요. "
                            "실제 통학로와 배정 학교를 확인하세요.")
    if _count(life, "daycare_500m") == 0:
        add(35, "아이", "500m 안에 어린이집이 없어요. 보낼 수 있는 어린이집과 거리를 확인하세요.")
    if _count(life, "academy_edu_1km") == 0:
        add(36, "아이", "1km 안에 입시·교과학원이 없어요. 학원을 어디로 다닐지 확인하세요.")
    if _count(life, "convenience_500m") == 0:
        add(55, "생활", "500m 안에 편의점이 없어요. 밤에 들를 가게가 있는지 확인하세요.", "편의점 500m 안 없음")
    for name in cond.get("amenities") or []:
        # 말한 시설이 자료를 끝까지 받고도 정확히 0곳일 때만(이상·확인 못 함은 없다고 말하지 않는다)
        if amenity_data.count_of(life, name) != (0, False):
            continue
        # 이미 같은 말을 하는 기존 주의(편의점 55·어린이집 35·마트 56·소아과 30/32)와 겹치지 않게 한다
        spec = amenity_data.AMENITY_SPECS[name]
        if spec.reuse_key and life.get(spec.reuse_key) is not None and (
                name in ("편의점", "어린이집", "소아과") or (name == "마트" and (life["mart"].get("count_far") == 0))):
            continue
        add(57, "생활", f"{amenity_data.radius_text(name)} 안에 {name}{josa(name, '이', '가')} 없어요. 가까운 곳을 지도에서 확인하세요.")

    stations = station_stations(life)
    if no_station(item):
        if station_note:
            add(50, "생활", f"{(life.get('nearest_station') or {}).get('radius_m', 1500) / 1000:g}km 안에 지하철역이 없어요. "
                            "버스로 다닐 만한지 확인하세요.")
    elif stations and stations[0]["straight_distance_m"] > 800:
        add(80, "생활", f"가장 가까운 {stations[0]['name']}까지 직선거리로 {stations[0]['straight_distance_m']:,}m예요. "
                        "걸어 다닐 만한지 확인하세요.")
    mart = life.get("mart") or {}
    if mart.get("status") == "verified" and mart.get("count_far") == 0:
        add(56, "생활", f"{mart['far_m'] // 1000}km 안에 마트가 없어요. 장 볼 곳을 확인하세요.",
            f"마트 {mart['far_m'] // 1000}km 안 없음")
    unknown = [name for key, name in LIFE_LABELS if (life.get(key) or {}).get("status") == "unverified"]
    if unknown:
        add(85, "생활", f"{'·'.join(unknown)} 정보는 이번에 확인하지 못했어요. 지도에서 직접 확인하세요.")

    return found


def check_points(item: dict, cond: dict, limit: int = 3, said: set[str] | None = None,
                 station_note: bool = True) -> list[str]:
    """이 동네를 보러 갈 때 확인할 점. 중요한 것부터 limit개, 되도록 서로 다른 주제로 고른다.
    모든 동네에 똑같은 말(일반 주의)은 절 머리로 올렸으므로 여기에는 그 동네의 사실만 든다. 없으면 빈 목록이다.
    said에는 앞 동네에서 이미 쓴 문장을 넣는다. 글자까지 같은 문장은 되풀이하지 않는다."""
    found = sorted(collect_points(item, cond, station_note), key=lambda point: point[0])
    fresh = [point for point in found if point[2] not in (said or ())]
    picked: list[tuple[int, str, str, str | None]] = []
    for point in fresh:  # 먼저 주제가 겹치지 않게 고른다
        if len(picked) < limit and point[1] not in {p[1] for p in picked}:
            picked.append(point)
    for point in fresh:  # 모자라면 남은 것 중 중요한 순서로 채운다(같은 문장을 되풀이해 채우지 않는다)
        if len(picked) < limit and point not in picked:
            picked.append(point)
    return [point[2] for point in sorted(picked, key=lambda point: point[0])]


def short_cautions(item: dict, cond: dict, limit: int = 1, skip_topics=(), skip_orders=()) -> list[str]:
    """요약 한 줄에 쓰는 짧은 주의. check_points와 같은 후보에서 짧은 글이 있는 것만 중요한 순서로 고른다.
    가족이 아니고 자녀 정보도 없으면 아이 관련 주의는 뺀다. skip_topics·skip_orders에 든 주제·순서값의 주의도 뺀다."""
    family = cond.get("family") or {}
    has_kids = cond.get("household") == "가족" or bool(family.get("kids") or family.get("stage"))
    points = sorted(collect_points(item, cond), key=lambda point: point[0])
    return [point[3] for point in points if point[3] and (has_kids or point[1] != "아이")
            and point[1] not in skip_topics and point[0] not in skip_orders][:limit]


def example_text(example: dict, deal: str, budget_given: bool = False, deposit_max_man: float | None = None) -> str:
    """'무학(1998년) 3억 5,000만·2건' / 예산을 줬으면 '건영1(1984년) 3억·예산 안 3건'.
    월세는 실제 계약 1건의 보증금과 월세를 함께 쓴다: 'TK반포(2023년) 보증금 1,000만 / 월 55만·예산 안 1건'.
    대표 계약의 보증금이 예산을 넘으면 판정에 쓴 환산 월 부담을 괄호로 덧붙인다.
    파이썬 3.11에서도 돌도록 f-string 안에서 같은 따옴표를 겹쳐 쓰지 않는다."""
    built = f"({example['build_year']}년)" if example.get("build_year") else ""
    if deal != "전세" and example.get("example_deposit_man") is not None and example.get("example_rent_man") is not None:
        deposit, rent = example["example_deposit_man"], example["example_rent_man"]
        contract = f"보증금 {money(deposit)} / 월 {half_up(rent)}만"
        if budget_given and "budget_deals" in example:
            if example["budget_deals"]:
                note = ""
                if (deposit_max_man is not None and deposit > deposit_max_man
                        and example.get("example_burden_man") is not None):
                    note = f"(보증금 {money(deposit_max_man)}이면 월 {half_up(example['example_burden_man'])}만쯤)"
                strict = example.get("budget_strict_deals")
                more = (f"(보증금 {money(deposit_max_man)} 이하 {strict:,}건)"
                        if strict is not None and deposit_max_man is not None and strict < example["budget_deals"] else "")
                return f"{example['name']}{built} {contract}{note}·예산 안 {example['budget_deals']:,}건{more}"
            return f"{example['name']}{built} {contract}·{example['deals']:,}건(예산 밖)"
        return f"{example['name']}{built} {contract}·{example['deals']:,}건"
    if budget_given and "budget_deals" in example:
        if example["budget_deals"]:
            median = example["budget_median_man"]
            price = money(median) if deal == "전세" else f"{half_up(median)}만"
            return f"{example['name']}{built} {price}·예산 안 {example['budget_deals']:,}건"
        price = money(example["median_man"]) if deal == "전세" else f"{half_up(example['median_man'])}만"
        return f"{example['name']}{built} {price}·{example['deals']:,}건(예산 밖)"
    price = money(example["median_man"]) if deal == "전세" else f"{half_up(example['median_man'])}만"
    return f"{example['name']}{built} {price}·{example['deals']:,}건"


def title_text(results: list[dict]) -> str:
    solid = sum(1 for i in results if i.get("fits") and evidence_of(i) in ("충분", "충분(6개월)"))
    thin = sum(1 for i in results if evidence_of(i) == "참고")
    miss = sum(1 for i in results if not i.get("fits"))
    if not results:
        return "## 추천할 동네를 찾지 못했어요"
    if solid == len(results):
        return "## 추천 동네"
    if solid == 0 and miss == 0 and thin:
        return f"## 조건에 맞는 계약이 드물어요. 계약이 {span(1, 2):,}건뿐인 동네를 참고로 골랐어요"
    if solid == 0 and thin == 0:
        return "## 조건을 모두 맞춘 동네는 없어서, 가장 가까운 동네를 골랐어요"
    parts = []
    if solid:
        parts.append(f"조건을 모두 맞춘 {solid}곳")
    if thin:
        parts.append(f"계약이 적어 참고로 볼 {thin}곳")
    if miss:
        parts.append(f"가장 가까운 {miss}곳")
    return f"## 추천 동네 ({' + '.join(parts)})"


def unverified_lines(unverified: list[dict]) -> list[str]:
    """조회하지 못한 항목을 종류별로. 이름은 종류마다 최대 3개."""
    groups: dict[str, list[str]] = {"dong_route": [], "dong_unlocated": [], "fetch": [], "complex_route": [], "other": []}
    for item in unverified:
        kind = item.get("kind")
        if kind == "fetch":
            groups["fetch"].append(f"{item.get('region_short') or item.get('region')} {month_text(item['month'])}({item.get('house_type')})")
        elif kind == "complex_route":
            groups["complex_route"].append(f"{item['name']}({item.get('dong')}의 다른 단지 값으로 판단했어요)")
        elif kind in groups:
            groups[kind].append(item["name"])
        else:
            groups["other"].append(item.get("name") or item.get("query") or item.get("region") or "항목")

    def listed(names):
        names = list(dict.fromkeys(names))
        return ", ".join(names[:3]) + (f" 외 {len(names) - 3}곳" if len(names) > 3 else "")

    lines = []
    labels = (("dong_route", "통근을 확인하지 못해 뺀 동네"), ("dong_unlocated", "위치를 찾지 못해 뺀 동네"),
              ("fetch", "실거래를 받지 못한 지역"), ("complex_route", "통근을 재지 못한 단지"))
    for key, label in labels:
        if groups[key]:
            lines.append(f"- {label}: {listed(groups[key])}")
    if groups["other"]:
        lines.append(f"- 그 밖에 조회하지 못한 항목 {len(groups['other'])}개는 결과에서 뺐어요.")
    return lines


def month_text(month: str) -> str:
    return f"{month[:4]}.{month[4:]}"


FENCE = "```"


def sanitize_tilde(text: str) -> str:
    """코드 울타리와 링크 주소를 뺀 글의 자판 물결표(~)를 ∼로 바꾼다(한 문단에 둘이면 취소선으로 그려진다)."""
    out, fenced = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith(FENCE):
            fenced = not fenced
            out.append(line)
        elif fenced or "~" not in line:
            out.append(line)
        else:
            out.append(re.sub(r"\]\([^)]*\)|~", lambda m: m.group(0) if m.group(0) != "~" else RANGE_MARK, line))
    return "\n".join(out)


def region_names(regions: list[dict], limit: int = 20) -> str:
    """조사한 시군구의 짧은 이름들(같은 이름이 여러 시도에 있는 구는 시도를 붙인다)."""
    names = [dong_name(r.get("sido") or "", r.get("sigungu") or "", "") or r.get("name") or "" for r in regions[:limit]]
    return ", ".join(name for name in names if name)


def render(result: dict) -> str:
    """전체 보고서(v2). 요약 본문 → 동네별 자세히 → 가정한 것 → 조건을 더 알려 주시면 → 데이터 기준.
    에이전트 응답은 요약만 쓰고(brief.render_summary), 이 보고서는 로컬 화면과 search_homes_text·search_homes_report가 쓴다."""
    if result.get("status") == "error":
        return render_error(result.get("error") or {})
    from .brief import detail_parts, summary_parts  # brief가 이 모듈의 값 만드는 함수를 쓴다

    cond = result["conditions"]
    with_burden = bool(result.get("burden_basis"))
    stats = result.get("stats", {})
    results = result.get("results", [])
    lines, _tail = summary_parts(result, 0)
    lines = list(lines)
    if results:
        zone_mode = any((i.get("life") or {}).get("school") for i in results)
        lines += ["", "## 동네별 자세히", general_points(cond, zone_mode, results)]
        all_no_station = all(no_station(item) for item in results)
        if all_no_station:
            brt = "(세종은 BRT) " if any(str(i.get("sido", "")).startswith("세종") for i in results) else ""
            lines.append(f"이번 동네들은 모두 1.5km 안에 지하철역이 없어요. 버스{brt}정류장과 배차 간격을 확인하세요.")
        blocks, school_notes = [], []
        for item in results:
            block, notes, _basis = detail_parts(result, item, 0, station_note=not all_no_station)
            blocks.append(["###" + line[2:] if line.startswith("## ") else line for line in block])
            school_notes += [note for note in notes if note not in school_notes]
        lines += school_notes
        for block in blocks:
            lines += ["", *block]

    lines += ["", "## 가정한 것"]
    lines += [f"- {a}" for a in result.get("assumptions", [])] or ["- 입력값을 그대로 사용했어요."]
    if with_burden and cond.get("assets_man") is None:
        lines.append("- 모아 둔 돈을 입력하지 않아 보증금 전액을 대출로 보고 월 부담을 계산했어요.")
    if result.get("refine"):
        lines += ["", "## 조건을 더 알려 주시면 더 정확해져요"]
        lines += [f"- {hint}" for hint in result["refine"]]
        lines += ["", "아래 양식을 복사해서 ○ 칸과 바꾸고 싶은 값을 고친 뒤 다시 실행해 주세요. 지금 결과는 이 값으로 찾았어요.",
                  "```", input_form(cond), "```"]

    months = result.get("months", [])
    kinds = {w.get("kind") or "직장" for w in cond["workplaces"]}
    move = "통근" if kinds == {"직장"} else "통근·통학"
    arrivals = ", ".join(f"{w['label']} {w.get('arrive_by') or '08:30'}" for w in cond["workplaces"])
    lines += ["", "## 데이터 기준",
              f"- 실거래: 국토교통부 전월세 실거래가, {span(month_text(months[0]), month_text(months[-1]))}"
              f" 신규 계약만 (갱신 {stats.get('renewals_removed', 0):,}건·중복 {stats.get('duplicates_removed', 0):,}건"
              f"·이상치 {stats.get('outliers_removed', 0):,}건 제외)"
              if months else "- 실거래: 국토교통부 전월세 실거래가",
              f"- {move}: Google Routes 대중교통, 기준 날짜 {cond.get('arrival_date')} (도착 시각: {arrivals})",
              "- 주소·생활시설: 카카오 로컬, 소아과 위치: 카카오 로컬, 소아과 진료시간: 국립중앙의료원, "  # noqa: ISC004
              "주변 가게·입시·교과학원 수: 소상공인시장진흥공단(등록 업종 기준)"]
    school_basis = basis_line(results)
    if school_basis:
        lines.append(school_basis)
    measured = stats.get("dongs_measured", stats.get("routed", 0))
    if stats.get("region_method") == "queries" or not stats.get("reachable_regions"):
        lines.append(f"- 조사 범위: 시군구 {stats.get('regions', 0)}곳, 동네 {stats.get('dongs_seen', 0)}곳 중 {measured}곳 통근 확인")
    else:
        lines.append(f"- 조사 범위: 통근 상한으로 닿을 수 있는 시군구 {stats['reachable_regions']}곳 중 {stats.get('regions', 0)}곳, "
                     f"동네 {stats.get('dongs_seen', 0)}곳 중 {measured}곳 통근 확인")
    names = region_names(result.get("regions") or [])
    if names:
        lines.append(f"- 조사한 시군구: {names}")
    lines.append(f"- 통근은 예산 안 계약이 나온 단지 1{RANGE_MARK}3곳에서 각각 쟀어요(예산을 적지 않았으면 계약이 많은 단지). "
                 "한 단지에서 모든 상한을 지켜야 맞는 동네로 봤고, 같은 값의 집이 지금 나와 있다는 뜻은 아니에요.")
    if stats.get("restricted_deals"):
        lines.append(f"- 입주 자격이 필요한 임대 단지(이름에 행복주택·공무원·임대 등) 계약 {stats['restricted_deals']:,}건은 "
                     "예산 판단에서 뺐어요.")
    if stats.get("detached_excluded_deals"):
        lines.append(f"- 단독·다가구 계약 {stats['detached_excluded_deals']:,}건은 방 크기를 알 수 없어 예산 판단에서 뺐어요.")
    if cond.get("deal") == "월세" and cond.get("deposit_max_man") is not None:
        capped_total = stats.get("deposit_capped_deals") or 0
        tail = f" 이번 조사에서는 {capped_total:,}건이 여기에 해당했어요." if capped_total else ""
        if cond.get("deposit_strict"):
            lines.append("- 월세 예산 비교: 보증금이 상한을 넘는 계약은 월세가 낮아도 예산 밖으로 봤어요." + tail)
        else:
            lines.append("- 월세 예산 비교: 보증금이 예산을 넘은 만큼은 연 5%로 월세에 더해 봤어요(300만 초과 ≈ 월 1.25만). "
                         "보증금이 예산의 2배(적어도 500만 더한 값)를 넘는 계약은 예산 밖으로 봤어요. "
                         "말한 상한 그대로 맞는 계약은 따로 세어 함께 적었어요." + tail)
    if with_burden:
        basis = result["burden_basis"]
        lines.append(f"- 월 부담 = 월세 + (보증금 − 모아 둔 돈) × 연 {basis['base_rate_percent']}% ÷ 12"
                     f" (기준 금리: {basis['source']})")
    lines += unverified_lines(result.get("unverified") or [])
    lines += ["", DISCLAIMER]
    return sanitize_tilde("\n".join(lines))


# ---------------------------------------------------------------------------
# 긴 보고서를 조각으로 나누기(2안 고정 파이프의 길이 제한 대비)
# ---------------------------------------------------------------------------
def _atoms(lines: list[str]):
    """절 하나를 자르면 안 되는 덩어리로 쪼갠다. (줄들, 표 머리 두 줄 또는 None) 목록."""
    atoms, i = [], 0
    while i < len(lines):
        line = lines[i]
        if line.lstrip().startswith(FENCE):  # 코드 울타리는 통째로
            j = i + 1
            while j < len(lines) and not lines[j].lstrip().startswith(FENCE):
                j += 1
            atoms.append((lines[i:j + 1], None))
            i = j + 1
        elif re.match(r"### \d+\. ", line):  # 동네 상세 덩이: 다음 제목 전까지 한 덩이로
            j = i + 1
            while j < len(lines) and not lines[j].startswith("#"):
                j += 1
            while j > i + 1 and not lines[j - 1].strip():
                j -= 1
            atoms.append((lines[i:j], None))
            i = j
        elif line.startswith("|"):
            j = i
            while j < len(lines) and lines[j].startswith("|"):
                j += 1
            block = lines[i:j]
            head = block[:2] if len(block) >= 2 else None
            if head:
                atoms.append((head, None))
            atoms += [([row], head) for row in block[2:]] if head else [([row], None) for row in block]
            i = j
        elif line.startswith("- "):  # 맨 윗단계 항목(동네)과 그 아래 들여쓴 줄
            j = i + 1
            while j < len(lines) and lines[j].startswith("  "):
                j += 1
            atoms.append((lines[i:j], None))
            i = j
        else:
            atoms.append(([line], None))
            i += 1
    return atoms


def split_report(markdown: str, limit: int) -> list[str]:
    """보고서를 limit자 이하 조각으로 나눈다. '## ' 제목 단위로 자르고, 한 절이 넘치면 표는 행 경계에서(다음 조각 머리에
    표 머리 두 줄을 다시 쓴다), 목록은 맨 윗단계 항목 경계에서 자른다. 코드 울타리는 자르지 않는다. 같은 입력이면 같은 자리에서 자른다."""
    if limit <= 0 or len(markdown) <= limit:
        return [markdown]
    sections, current, fenced = [], [], False
    for line in markdown.split("\n"):
        if line.lstrip().startswith(FENCE):
            fenced = not fenced
        if line.startswith("## ") and not fenced and current:
            sections.append(current)
            current = []
        current.append(line)
    sections.append(current)

    pieces: list[list[str]] = []
    cur: list[str] = []

    def size(lines):
        return len("\n".join(lines))

    def flush():
        nonlocal cur
        if any(line.strip() for line in cur):
            pieces.append(cur)
        cur = []

    for section in sections:
        if cur and size(cur + section) <= limit:
            cur = cur + section
            continue
        if cur:
            flush()
        if size(section) <= limit:
            cur = list(section)
            continue
        carried_head = None
        for atom_lines, head in _atoms(section):
            if cur and size(cur + atom_lines) > limit:
                flush()
                if head:
                    cur = list(head)  # 새 조각 머리에 표 머리를 다시 쓴다
            elif not cur and head:
                cur = list(head)
            carried_head = head
            cur = cur + atom_lines
        del carried_head
    flush()
    return ["\n".join(piece).strip("\n") for piece in pieces]
