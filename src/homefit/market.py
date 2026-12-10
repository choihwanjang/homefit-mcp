from __future__ import annotations

import re
from collections import defaultdict
from statistics import median, quantiles

from .conditions import SHARE_DETACHED_MAX_M2, HomeConditions, parse_money
from .public_data import RENT_SERVICES

# ---------------------------------------------------------------------------
# 동네 이름 (이름을 만드는 곳은 여기 하나)
# ---------------------------------------------------------------------------
SIDO_SHORT = {
    "서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "인천광역시": "인천", "광주광역시": "광주",
    "대전광역시": "대전", "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기", "강원특별자치도": "강원",
    "강원도": "강원", "전남광주통합특별시": "전남광주", "충청북도": "충북", "충청남도": "충남", "전북특별자치도": "전북", "전라북도": "전북",
    "전라남도": "전남", "경상북도": "경북", "경상남도": "경남", "제주특별자치도": "제주", "제주도": "제주",
}
# 시도마다 있어서 '중구'만으로는 어느 곳인지 알 수 없는 시군구
SAME_NAME = {"중구", "동구", "서구", "남구", "북구", "강서구", "고성군"}


def sido_short(sido: str) -> str:
    sido = (sido or "").strip()
    return SIDO_SHORT.get(sido) or sido[:2]


def dong_name(sido: str, sigungu: str, dong: str) -> str:
    """'영등포구 여의도동' / '세종 아름동' / '부산 중구 남포동'. 시군구가 비면 시도를, 이름이 겹치는 구면 시도를 붙인다."""
    sigungu = (sigungu or "").strip()
    if not sigungu:
        name = f"{sido_short(sido)} {dong}"
    elif sigungu in SAME_NAME:
        name = f"{sido_short(sido)} {sigungu} {dong}"
    else:
        name = f"{sigungu} {dong}"
    return " ".join(name.split())


def full_place_name(sido: str, sigungu: str, dong: str) -> str:
    """지도 검색어. 시도·시군구·동을 모두 쓴다."""
    return " ".join(f"{sido} {sigungu} {dong}".split())


# ---------------------------------------------------------------------------
# 입주 자격이 필요한 임대 단지
# ---------------------------------------------------------------------------
# LH·휴먼시아·주공·리츠·SH·국민은 분양 단지에도 붙는 말이라(상지리츠빌, BLESSHOME, 국민주택) 판정에 쓰지 않는다.
RESTRICTED_PATTERN = re.compile(r"행복주택|청년주택|공무원|영구임대|영구\(|임대|사택|관사|기숙사|사원아파트|뉴스테이")
# tests/data_check_restricted.py로 캐시 전체의 단지 이름을 훑어 잘못 걸린 이름을 여기에 넣는다.
RESTRICTED_EXCEPT: set[str] = {"한라파인빌(구한라공조사원아파트)", "청년주택협동조합그랑"}  # 2026-12 캐시 훑어 본 결과


def restricted_kind(name: str) -> str | None:
    """이름에 자격 임대를 뜻하는 말이 있으면 그 말(행복주택·공무원·임대 …), 없으면 None."""
    squeezed = re.sub(r"\s+", "", name or "")
    if squeezed in RESTRICTED_EXCEPT:
        return None
    found = RESTRICTED_PATTERN.search(squeezed)
    if not found:
        return None
    word = found.group(0)
    return "영구임대" if word.startswith("영구") else word


EVIDENCE_SOLID = 3  # 예산 안 계약이 이만큼 이상이면 '충분'
EVIDENCE_WIDE = 8   # 예산 안 계약(예산이 없으면 전체 계약)이 이만큼 이상이면 순서에서 앞 묶음. 표본 없이 정한 값이라 실데이터로 확인해 바꾼다.


def evidence_band(item: dict) -> int:
    """순서에서 쓰는 근거 구간. 3개월 예산 안 계약(예산이 없으면 전체 계약)이 EVIDENCE_WIDE건 이상이면 0, 그 밖은 1.
    '충분(6개월)'은 3개월 계약이 적었던 동네라 늘 1이다. 맞지 않는 동네는 호출하는 쪽이 0으로 둔다."""
    return 0 if item.get("evidence_n", 0) >= EVIDENCE_WIDE else 1


def evidence_tier(count: int) -> str:
    return "충분" if count >= EVIDENCE_SOLID else "참고"


def deal_day(row: dict) -> str | None:
    """계약일 'YYYY-MM-DD'. 응답에 연·월·일이 없거나 읽을 수 없으면 None."""
    try:
        return f"{int(row['dealYear']):04d}-{int(row['dealMonth']):02d}-{int(row['dealDay']):02d}"
    except (KeyError, ValueError, TypeError):
        return None


def clean_complexes(raw: list[dict], conditions: HomeConditions):
    groups = defaultdict(list)
    stats = {"raw_records": len(raw), "duplicates_removed": 0, "renewals_removed": 0, "unknown_contract_removed": 0,
             "invalid_removed": 0, "area_or_deal_removed": 0, "outliers_removed": 0}
    seen = set()
    for row in raw:
        # 국토부 응답에 같은 계약이 여러 번 들어 있다(2026-12 응봉동 대림2차 11/12 5억 12층이 4행, 계약기간 표기만 다름).
        # 단지·면적·층·계약일·금액·계약유형이 모두 같으면 같은 계약으로 보고 한 번만 센다.
        identity = (row.get("_region_code"), row.get("_house_type")) + tuple(
            str(row.get(k, "")).strip() for k in ("aptSeq", "aptNm", "offiNm", "mhouseNm", "umdNm", "jibun",
                                                  "excluUseAr", "floor", "dealYear", "dealMonth", "dealDay",
                                                  "deposit", "monthlyRent", "contractType"))
        if identity in seen:
            stats["duplicates_removed"] += 1
            continue
        seen.add(identity)
        contract = str(row.get("contractType", "")).strip()
        if contract != "신규":
            stats["renewals_removed" if contract == "갱신" else "unknown_contract_removed"] += 1
            continue
        deposit, rent = parse_money(row.get("deposit")), parse_money(row.get("monthlyRent"))
        area = parse_money(row.get("excluUseAr"))
        house_type = row["_house_type"]
        no_unit = RENT_SERVICES[house_type][1] is None  # 단독·다가구: 건물명·지번·면적 없음
        name = "단독·다가구" if no_unit else str(row.get(RENT_SERVICES[house_type][1], "")).strip()
        jibun, dong = str(row.get("jibun", "")).strip(), str(row.get("umdNm", "")).strip()
        if (deposit is None or rent is None or (area is None and not no_unit) or not name
                or (not jibun and not no_unit) or not dong
                or str(row.get("cdealType", "")).strip() == "Y" or str(row.get("cdealDay", "")).strip()):
            stats["invalid_removed"] += 1
            continue
        if ((not no_unit and not conditions.area_m2[0] <= area <= conditions.area_m2[1])
                or (conditions.deal == "전세" and rent != 0) or (conditions.deal == "월세" and rent <= 0)):
            stats["area_or_deal_removed"] += 1
            continue
        key = (row["_region_code"], house_type, name, jibun, dong)
        groups[key].append({**row, "_deposit": deposit, "_rent": rent, "_area": area})
    complexes = []
    for key, deals in sorted(groups.items()):
        price_field = "_deposit" if conditions.deal == "전세" else "_rent"
        mid = median(d[price_field] for d in deals)
        valid = [d for d in deals if d[price_field] >= mid * 0.5]
        stats["outliers_removed"] += len(deals) - len(valid)
        # Same contract must satisfy BOTH deposit and rent; never mix fields across records.
        def within(d, factor):
            return budget_ratio(d["_deposit"], d["_rent"], conditions) <= factor
        matching = [d for d in valid if within(d, 1)]
        near = [d for d in valid if within(d, 1.1)]
        region_code, house_type, name, jibun, dong = key
        source = valid[0]
        address = f"{source['_region_name']} {dong} {jibun}".strip()
        chosen = matching or near or valid
        prices = [d[price_field] for d in valid]
        years = [int(d["buildYear"]) for d in valid if str(d.get("buildYear", "")).isdigit()]
        no_unit = RENT_SERVICES[house_type][1] is None
        complexes.append({"key": "|".join(key), "name": name, "address": address, "house_type": house_type,
            "region_code": region_code, "region_name": source["_region_name"], "sido": source["_sido"],
            "sigungu": source["_sigungu"],
            "build_year": None if no_unit or not years else min(years),
            "budget_match": bool(matching), "dong": dong,
            "restricted": None if no_unit else restricted_kind(name), "no_area": no_unit,
            "_deals": [{"deposit": d["_deposit"], "rent": d["_rent"], "month": d["_month"],
                        "day": deal_day(d), "retrieved_at": d["_retrieved_at"]} for d in valid],
            "price": {
                "deal": conditions.deal, "unit": "만원", "median_man": median(prices), "min_man": min(prices),
                "max_man": max(prices), "new_deals": len(valid), "budget_matching_deals": len(matching),
                "matching_deposit_median_man": median(d["_deposit"] for d in chosen),
                "matching_rent_median_man": median(d["_rent"] for d in chosen),
                "months": sorted({d["_month"] for d in valid}), "source_url": RENT_SERVICES[house_type][2],
                "retrieved_at": max(d["_retrieved_at"] for d in valid),
                "basis": "면적·거래유형이 같은 신규 신고계약. 관리비 미포함·현재 매물 또는 호가 아님",
                "outlier_rule": "동일 단지·면적 범위의 신규 계약 중앙값 50% 미만 제외·휴리스틱",
            }})
    return complexes, stats


# 월세에서 보증금이 예산을 넘은 만큼을 월세로 바꿔 보는 연이율(가정). 300만 초과면 월 1.25만 원 꼴.
DEPOSIT_TO_RENT_RATE = 0.05


# 보증금이 max(예산 × 2, 예산 + 500만)을 넘는 월세 계약은 월세가 아무리 낮아도 예산 밖이다(규칙 4판).
DEPOSIT_STRETCH = 2.0
DEPOSIT_STRETCH_MIN_MAN = 500


def deposit_cap(conditions: HomeConditions) -> float | None:
    """월세에서 이 보증금(만원)을 넘으면 예산 밖. 보증금 예산을 말하지 않았거나 전세면 상한이 없다."""
    if conditions.deal == "전세" or conditions.deposit_max_man is None:
        return None
    if getattr(conditions, "deposit_strict", None):   # 보증금 상한을 엄격히 보면 상한 그대로가 한도다
        return conditions.deposit_max_man
    return max(conditions.deposit_max_man * DEPOSIT_STRETCH, conditions.deposit_max_man + DEPOSIT_STRETCH_MIN_MAN)


def rent_extra_for(deposit: float, deposit_max_man: float | None) -> float:
    """보증금이 상한을 넘은 만큼을 연 5%로 바꾼 월 부담 추가분(만원). 조건 dict에서도 쓴다."""
    if deposit_max_man is None:
        return 0.0
    return max(0.0, deposit - deposit_max_man) * DEPOSIT_TO_RENT_RATE / 12


def rent_extra(deposit: float, conditions: HomeConditions) -> float:
    """보증금이 예산을 넘은 만큼을 연 5%로 바꾼 월 부담 추가분(만원)."""
    return rent_extra_for(deposit, conditions.deposit_max_man)


def rent_per_1000_man() -> float:
    """보증금 1,000만을 더 낼 때 환산한 월세(만원). 요약 설명에 쓴다(5%면 4.2)."""
    return 1000 * DEPOSIT_TO_RENT_RATE / 12


def monthly_medians(deals: list[dict], price_field: str) -> list[dict]:
    """달마다 {'month': '2026-09', 'n', 'median_man'}. 오래된 달부터."""
    by_month: dict[str, list[float]] = defaultdict(list)
    for d in deals:
        by_month[d["month"]].append(d[price_field])
    return [{"month": f"{m[:4]}-{m[4:]}", "n": len(v), "median_man": median(v)} for m, v in sorted(by_month.items())]


def uncapped_ratio(deposit: float, rent: float, conditions: HomeConditions) -> float:
    """보증금 상한을 적용하기 전의 예산 비율."""
    if conditions.deal == "전세":
        return 0.0 if conditions.deposit_max_man is None else deposit / max(conditions.deposit_max_man, 1)
    extra = rent_extra(deposit, conditions)
    if conditions.rent_max_man is not None:
        return (rent + extra) / max(conditions.rent_max_man, 1)
    if conditions.deposit_max_man is None:
        return 0.0
    return (rent + extra) / max(rent, 1)


def budget_ratio(deposit: float, rent: float, conditions: HomeConditions) -> float:
    """계약 1건이 예산의 몇 배인지. 1 이하면 예산 안. 말하지 않은 예산은 거르지 않는다.
    월세는 보증금 초과분을 연 5%로 월세에 더한 '월 부담'으로 본다. 보증금 300만 초과를 43% 초과처럼
    세면 학교 앞 동네가 통근 40분 넘는 동네보다 뒤로 밀린다(2026-12 건대 화양동 사례).
    다만 보증금이 상한(deposit_cap)을 넘으면 월세와 상관없이 예산 밖이다. 많이 넘을수록 값이 커진다."""
    ratio = uncapped_ratio(deposit, rent, conditions)
    cap = deposit_cap(conditions)
    if cap is not None and deposit > cap:
        return max(ratio, deposit / cap)
    return ratio


def strict_ok(deposit: float, rent: float, conditions: HomeConditions) -> bool:
    """말한 상한을 환산 없이 그대로 지키는 계약인가. 월세는 보증금·월세가 각자 상한 이하, 전세는 예산 안."""
    if conditions.deal == "전세":
        return budget_ratio(deposit, rent, conditions) <= 1
    return ((conditions.deposit_max_man is None or deposit <= conditions.deposit_max_man)
            and (conditions.rent_max_man is None or rent <= conditions.rent_max_man))


def is_capped_out(deposit: float, rent: float, conditions: HomeConditions) -> bool:
    """월 부담 환산으로는 예산 안이지만 보증금 상한 때문에 빠지는 계약인가."""
    return uncapped_ratio(deposit, rent, conditions) <= 1 < budget_ratio(deposit, rent, conditions)


def spread(values: list[float]) -> tuple[float, float]:
    """가운데 절반(25~75%) 범위. 4건 미만이면 최소~최대."""
    ordered = sorted(values)
    if len(ordered) < 4:
        return ordered[0], ordered[-1]
    q = quantiles(ordered, n=4, method="inclusive")
    return q[0], q[2]


def excludes_detached(conditions: HomeConditions) -> bool:
    """신혼·가족은 방 크기를 알아야 하므로 면적 없는 단독·다가구 계약을 예산 판단에서 뺀다(1인은 포함).
    셰어는 크기가 원룸대(40㎡ 이하)면 포함하고, 투룸·쓰리룸대면 뺀다."""
    household = getattr(conditions, "household", None)
    if household == "셰어":
        area = getattr(conditions, "area_m2", None)
        return bool(area) and area[1] > SHARE_DETACHED_MAX_M2
    return household in ("신혼", "가족")


def split_deals(items: list[dict], conditions: HomeConditions):
    """단지를 (일반, 자격 필요 임대, 면적 없어 뺀 단독·다가구)로 나눈다."""
    open_items, restricted_items, detached_items = [], [], []
    for item in items:
        if item.get("restricted"):
            restricted_items.append(item)
        elif item["house_type"] == "단독다가구" and excludes_detached(conditions):
            detached_items.append(item)
        else:
            open_items.append(item)
    return open_items, restricted_items, detached_items


def exclusion_totals(complexes: list[dict], conditions: HomeConditions) -> dict:
    """조사한 전체에서 예산 판단에서 뺀 계약 수(데이터 기준에 적는다)."""
    _, restricted_items, detached_items = split_deals(complexes, conditions)
    open_items, _, _ = split_deals(complexes, conditions)
    return {"restricted_deals": sum(len(c["_deals"]) for c in restricted_items),
            "detached_excluded_deals": sum(len(c["_deals"]) for c in detached_items),
            "deposit_capped_deals": sum(1 for c in open_items for d in c["_deals"]
                                        if is_capped_out(d["deposit"], d["rent"], conditions))}


def representative_deal(deals: list[dict], conditions: HomeConditions) -> dict | None:
    """예시로 쓸 계약 1건(보증금과 월세가 같은 계약의 값). 월세만 쓴다.
    예산 안 계약이 있으면 그 안에서, 보증금이 예산 이하인 계약만 남기고(없으면 예산 안 전체)
    환산 월 부담 → 보증금 → 월세 순으로 줄 세워 가운데(짝수면 아래쪽 가운데)를 고른다.
    예산 안 계약이 없으면 전체를 월세 순으로 줄 세워 같은 방식으로 고른다."""
    if not deals:
        return None
    in_budget = [d for d in deals if budget_ratio(d["deposit"], d["rent"], conditions) <= 1]
    if in_budget:
        pool = in_budget
        if conditions.deposit_max_man is not None:
            within = [d for d in pool if d["deposit"] <= conditions.deposit_max_man]
            pool = within or pool
        ordered = sorted(pool, key=lambda d: (budget_ratio(d["deposit"], d["rent"], conditions),
                                              d["deposit"], d["rent"]))
    else:
        ordered = sorted(deals, key=lambda d: (d["rent"], d["deposit"]))
    return ordered[(len(ordered) - 1) // 2]


def complex_row(c: dict, conditions: HomeConditions) -> dict:
    price_field = "deposit" if conditions.deal == "전세" else "rent"
    in_budget = [d for d in c["_deals"] if budget_ratio(d["deposit"], d["rent"], conditions) <= 1]
    row = {"name": c["name"], "address": c["address"], "build_year": c["build_year"],
           "median_man": c["price"]["median_man"], "deals": c["price"]["new_deals"], "house_type": c["house_type"],
           "budget_deals": len(in_budget),
           "budget_strict_deals": sum(1 for d in in_budget if strict_ok(d["deposit"], d["rent"], conditions)),
           "budget_median_man": median(d[price_field] for d in in_budget) if in_budget else None}
    if conditions.deal != "전세":
        deal = representative_deal(c["_deals"], conditions)
        if deal:
            row.update({"example_deposit_man": deal["deposit"], "example_rent_man": deal["rent"],
                        # 판정에 쓴 환산 월 부담(월세 + 초과 보증금 × 5% ÷ 12)
                        "example_burden_man": deal["rent"] + rent_extra(deal["deposit"], conditions)})
    return row


def group_dongs(complexes: list[dict], conditions: HomeConditions) -> list[dict]:
    """단지를 법정동으로 묶어 동네 시세를 만든다. 실매물이 아니라 최근 신규 계약의 분포다.
    입주 자격이 필요한 임대 단지(와 신혼·가족의 면적 없는 단독·다가구)는 예산 판정·시세·대표 단지에서 뺀다."""
    groups = defaultdict(list)
    for item in complexes:
        groups[(item["region_code"], item["dong"])].append(item)
    price_field = "deposit" if conditions.deal == "전세" else "rent"
    dongs = []
    for (region_code, dong), items in sorted(groups.items()):
        open_items, restricted_items, detached_items = split_deals(items, conditions)
        deals = [d for item in open_items for d in item["_deals"]]
        if not deals:  # 일반인이 구할 수 있는 계약이 없는 동네는 후보가 아니다
            continue
        ratios = [budget_ratio(d["deposit"], d["rent"], conditions) for d in deals]
        matching = [d for d, r in zip(deals, ratios, strict=True) if r <= 1]
        # 계약 1건만 예산 안이어도 '맞음'이 되지 않게, 싼 쪽 1/4(하위 25%) 계약이 예산 안이어야 맞는 동네로 본다.
        cheap_quarter = spread(ratios)[0]
        capped_n = sum(1 for d in deals if is_capped_out(d["deposit"], d["rent"], conditions))
        # 싼 쪽 1/4 값이 보증금 상한 때문에 올라갔는가(그러면 '월 부담 ○% 높음'이 아니라 보증금 얘기로 쓴다)
        cheap_capped = cheap_quarter > 1 and cheap_quarter > spread(
            [uncapped_ratio(d["deposit"], d["rent"], conditions) for d in deals])[0] + 1e-9
        by_ratio = sorted(zip(ratios, deals, strict=True), key=lambda pair: pair[0])
        cheap_deposit = by_ratio[(len(by_ratio) - 1) // 4][1]["deposit"] if cheap_capped else None
        chosen = matching or deals
        low, high = spread([d[price_field] for d in deals])
        rows = [complex_row(c, conditions) for c in open_items]
        keys = {c["key"]: row for c, row in zip(open_items, rows, strict=True)}
        # 예산 안 계약이 많은 단지가 대표 단지(통근도 거기서 잰다). 예산 안 단지가 없으면 계약이 많은 순이 된다.
        order = sorted(open_items, key=lambda c: (-keys[c["key"]]["budget_deals"], -c["price"]["new_deals"],
                                                  c["price"]["median_man"], c["key"]))
        first = open_items[0]
        budget_match = cheap_quarter <= 1
        evidence_n = len(matching)
        strict_n = sum(1 for d in matching if strict_ok(d["deposit"], d["rent"], conditions))
        # 예산을 말하지 않았으면 가를 것이 없다. 예산을 말했으면 상한 그대로 맞는 계약이 충분히 있어야 '상한 그대로 맞음'이다.
        strict_solid = True if not conditions.budget_given else budget_match and strict_n >= EVIDENCE_SOLID
        example = representative_deal(deals, conditions) if conditions.deal != "전세" else None
        restricted_deals = [d for item in restricted_items for d in item["_deals"]]
        restricted_names = sorted({c["name"] for c in restricted_items},
                                  key=lambda n: (-sum(len(c["_deals"]) for c in restricted_items if c["name"] == n), n))
        price = {
            "deal": conditions.deal, "unit": "만원", "median_man": median(d[price_field] for d in deals),
            "low_man": low, "high_man": high, "min_man": min(d[price_field] for d in deals),
            "max_man": max(d[price_field] for d in deals), "deposit_median_man": median(d["deposit"] for d in deals),
            "new_deals": len(deals), "budget_matching_deals": len(matching), "complex_count": len(open_items),
            "matching_deposit_median_man": median(d["deposit"] for d in chosen),
            "matching_rent_median_man": median(d["rent"] for d in chosen),
            "months": sorted({d["month"] for d in deals}), "retrieved_at": max(d["retrieved_at"] for d in deals),
            "source_url": RENT_SERVICES[first["house_type"]][2],
            "basis": "이 동네에서 같은 크기·거래유형으로 최근 3개월 신고된 신규 계약의 분포·현재 매물·호가 아님",
            "median_over_budget": median(ratios) > 1,
            "restricted_deals": len(restricted_deals), "restricted_names": restricted_names[:2],
            "restricted_median_man": median(d[price_field] for d in restricted_deals) if restricted_deals else None,
            "restricted_low_man": min((d[price_field] for d in restricted_deals), default=None),
            "restricted_high_man": max((d[price_field] for d in restricted_deals), default=None),
            "detached_excluded_deals": sum(len(c["_deals"]) for c in detached_items),
            "deposit_capped_deals": capped_n, "budget_strict_deals": strict_n,
            "example_deposit_man": None if example is None else example["deposit"],
            "example_rent_man": None if example is None else example["rent"],
            # 가장 최근 계약일과(전세만) 달마다 가운데 값. 이미 받은 계약에서 센 값이다.
            "latest_deal": max((d["day"] for d in deals if d.get("day")), default=None),
            "monthly": monthly_medians(deals, "deposit") if conditions.deal == "전세" else None,
        }
        if matching:
            match_low, match_high = spread([d[price_field] for d in matching]) if len(matching) >= 4 else (
                min(d[price_field] for d in matching), max(d[price_field] for d in matching))
            price.update({"matching_low_man": match_low, "matching_high_man": match_high,
                          "matching_deposit_low_man": min(d["deposit"] for d in matching),
                          "matching_median_man": median(d[price_field] for d in matching)})
        dongs.append({
            "key": f"{region_code}|{dong}", "name": dong_name(first["sido"], first["sigungu"], dong), "dong": dong,
            "region_code": region_code, "region_name": first["region_name"], "sido": first["sido"],
            "sigungu": first["sigungu"], "budget_match": budget_match,
            # 맞지 않으면 싼 쪽 1/4 시세가 예산을 몇 % 넘는지
            "budget_over_pct": 0.0 if budget_match else round((cheap_quarter - 1) * 100, 1),
            "cheap_quarter_capped": cheap_capped, "cheap_quarter_deposit_man": cheap_deposit,
            "evidence_n": evidence_n, "evidence": evidence_tier(evidence_n) if budget_match else None,
            "strict_solid": strict_solid,
            "complexes": [keys[c["key"]] for c in order],
            "price": price,
            "_deals": deals,
        })
    return dongs


def merge_backfill(dong: dict, extra: dict | None, conditions: HomeConditions) -> dict:
    """3개월 값은 그대로 두고, 4~6개월 전 계약을 더해 6개월 합계(계약 수·예산 안 수·중앙값)를 센다."""
    price_field = "deposit" if conditions.deal == "전세" else "rent"
    deals = dong["_deals"] + (extra["_deals"] if extra else [])
    in_budget = [d for d in deals if budget_ratio(d["deposit"], d["rent"], conditions) <= 1]
    strict = [d for d in in_budget if strict_ok(d["deposit"], d["rent"], conditions)]
    return {"deals": len(deals), "budget_deals": len(in_budget), "strict_deals": len(strict), "months": 6,
            "median_man": median(d[price_field] for d in (in_budget or deals))}
