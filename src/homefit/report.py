"""검색 결과를 고정 형식의 마크다운으로 만든다.

빌더 에이전트는 report_markdown을 글자 그대로 싣고 총평만 덧붙인다.
그래서 표의 숫자·문구는 모두 이 모듈이 정하고, 같은 결과 dict면 항상 같은 글자가 나온다.
"""
from __future__ import annotations

import os
from decimal import ROUND_HALF_UP, Decimal

DISCLAIMER = ("> 현재 매물이 아니라 최근 신규 계약이 있었던 단지입니다. "
              "통근은 Google 지도의 지정 도착 시각 예상시간이고, 관리비는 포함하지 않았습니다.")


def half_up(value: float | int | None) -> int | None:
    if value is None:
        return None
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def money(man: float | int | None) -> str:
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
    if rate is not None and not (Decimal("0") < rate < Decimal("20")):
        rate = None
    return rate, os.getenv("HOMEFIT_BASE_RATE_SOURCE", "").strip()


def monthly_burden(deposit_man: float, rent_man: float, assets_man: int | None, rate: Decimal) -> dict:
    """월 부담 = 월세 + max(0, 보증금 − 모아 둔 돈) × 금리 / 1200. 반올림은 마지막에 한 번."""
    assets = assets_man or 0
    loan = max(Decimal("0"), Decimal(str(deposit_man)) - Decimal(assets))
    total = Decimal(str(rent_man)) + loan * rate / Decimal("1200")
    return {"monthly_man": half_up(total), "loan_man": half_up(loan), "rent_man": half_up(rent_man),
            "assets_assumed_zero": assets_man is None}


def attach_burden(result: dict, assets_man: int | None) -> None:
    rate, source = base_rate()
    result["burden_basis"] = None
    if rate is None:
        return
    result["burden_basis"] = {"base_rate_percent": str(rate), "source": source or "출처 미기재",
                              "formula": "월세 + max(0, 보증금 − 모아 둔 돈) × 기준 금리 / 12"}
    for item in result.get("results", []) + result.get("near_miss", []):
        price = item["price"]
        item["monthly_burden"] = monthly_burden(price["matching_deposit_median_man"],
                                                price["matching_rent_median_man"], assets_man, rate)


# ---------------------------------------------------------------------------
# 렌더링
# ---------------------------------------------------------------------------
def _count(life: dict, key: str) -> int | None:
    value = life.get(key) or {}
    return value.get("count") if value.get("status") == "verified" else None


def life_text(life: dict | None) -> str:
    if not life:
        return "확인 안 함"
    parts = []
    station = (life.get("nearest_station") or {}).get("nearest")
    if station:
        parts.append(f"{station['name']} {station['straight_distance_m']:,}m")
    for label, key in (("마트", "mart_1km"), ("편의점", "convenience_500m"), ("약국", "pharmacy_1km"),
                       ("어린이집", "daycare_500m"), ("학원", "academy_1km")):
        if key in life:
            n = _count(life, key)
            parts.append(f"{label} {n if n is not None else '?'}")
    ped = life.get("pediatrics")
    if ped:
        if ped.get("status") in ("verified", "partial"):
            extra = f"(일·공휴일 {ped['sun']})" if ped.get("sun") is not None else "(진료시간 미확인)"
            parts.append(f"소아과 {ped['count_1km']}{extra}")
        else:
            parts.append("소아과 ?")
    school = life.get("elementary")
    if school and school.get("walk_min_estimate") is not None:
        parts.append(f"{school['name']} 약 {half_up(school['walk_min_estimate'])}분")
    return " · ".join(parts) or "확인 불가"


def price_text(price: dict) -> str:
    matched, total = price["budget_matching_deals"], price["new_deals"]
    if price["deal"] == "전세":
        head = f"전세 {money(price['matching_deposit_median_man'])}"
    else:
        head = (f"보증금 {money(price['matching_deposit_median_man'])} / "
                f"월 {half_up(price['matching_rent_median_man'])}만")
    count = f"예산 안 {matched}건" if matched else "예산 +10% 이내만"
    return f"{head} ({count} / 신규 {total}건)"


def _row(rank: str, item: dict, labels: list[str], with_burden: bool) -> str:
    place = f"{item['sigungu']} {item['address'].rsplit(' ', 2)[-2]}"
    year = f", {item['build_year']}년" if item.get("build_year") else ""
    cells = [rank, f"{item['name']} ({place}{year})"]
    cells += [f"{half_up(item['commute'][label])}분" for label in labels]
    cells.append(price_text(item["price"]))
    if with_burden:
        burden = item.get("monthly_burden")
        cells.append(f"{burden['monthly_man']}만" if burden else "확인 불가")
    cells.append(life_text(item.get("life")))
    return "| " + " | ".join(cells) + " |"


def render(result: dict) -> str:
    if result.get("status") == "error":
        error = result.get("error") or {}
        lines = ["## 결과를 만들지 못했어요", "", error.get("message") or "알 수 없는 오류입니다."]
        for match in (error.get("matches") or [])[:5]:
            lines.append(f"- 장소 후보: {match.get('name')} / {match.get('address')}")
        lines += ["", "입력란의 직장 위치를 역 이름이나 도로명 주소로 더 정확히 적어 다시 실행해 주세요."]
        return "\n".join(lines)

    cond = result["conditions"]
    labels = [w["label"] for w in cond["workplaces"]]
    with_burden = bool(result.get("burden_basis"))
    lines = ["## 이렇게 가정했어요"]
    lines += [f"- {a}" for a in result.get("assumptions", [])] or ["- 입력값을 그대로 사용했어요."]
    if with_burden and cond.get("assets_man") is None:
        lines.append("- 모아 둔 돈을 입력하지 않아 보증금 전액을 대출로 보고 월 부담을 계산했어요.")

    lines += ["", "## 후보 비교"]
    header = ["순위", "단지 (위치)"] + [f"{label} 통근" for label in labels] + ["최근 신규 계약 (중앙값)"]
    if with_burden:
        header.append("월 부담")
    header.append("생활")
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + "---|" * len(header))
    results = result.get("results", [])
    for item in results:
        lines.append(_row(str(item["rank"]), item, labels, with_burden))
    if not results:
        lines.append("| - | 조건을 모두 통과한 단지가 없어요 |" + " |" * (len(header) - 2))
    if with_burden:
        basis = result["burden_basis"]
        lines.append(f"\n※ 월 부담 = 월세 + (보증금 − 모아 둔 돈) × 연 {basis['base_rate_percent']}% ÷ 12"
                     f" (기준 금리: {basis['source']})")

    near = result.get("near_miss", [])
    if near:
        lines += ["", "## 아깝게 놓친 후보"]
        for item in near:
            commute = " / ".join(f"{label} {half_up(item['commute'][label])}분" for label in labels)
            lines.append(f"- {item['name']} ({item['sigungu']}): {commute}, {price_text(item['price'])}"
                         f" — {' / '.join(item['why'])}")

    if results:
        lines += ["", "## 지도·매물 검색"]
        for item in results:
            lines.append(f"- {item['name']}: [지도]({item['links']['google_map']}) · "
                         f"[네이버 부동산 검색]({item['links']['naver_land_search']})")

    stats = result.get("stats", {})
    months = result.get("months", [])
    lines += ["", "## 데이터 기준",
              f"- 실거래: 국토교통부 전월세 실거래가, {months[0][:4]}.{months[0][4:]}~{months[-1][:4]}.{months[-1][4:]}"
              f" 신규 계약만 (갱신 {stats.get('renewals_removed', 0):,}건·이상치 {stats.get('outliers_removed', 0)}건 제외)"
              if months else "- 실거래: 국토교통부 전월세 실거래가",
              f"- 통근: Google Routes 대중교통, 출근 날짜 {cond.get('arrival_date')}",
              "- 주소·생활시설: 카카오 로컬, 소아과: 국립중앙의료원, 상권: 소상공인시장진흥공단",
              f"- 조사 범위: 시군구 {stats.get('regions', 0)}곳, 단지 {stats.get('complexes_seen', 0)}곳 중"
              f" {stats.get('routed', 0)}곳 통근 확인"]
    if result.get("unverified"):
        lines.append(f"- 조회하지 못한 항목 {len(result['unverified'])}개는 결과에서 뺐어요.")
    lines += ["", DISCLAIMER]
    return "\n".join(lines)
