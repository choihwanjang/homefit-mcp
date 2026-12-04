from __future__ import annotations

from collections import defaultdict
from statistics import median

from .conditions import HomeConditions, parse_money
from .public_data import RENT_SERVICES


def clean_complexes(raw: list[dict], conditions: HomeConditions):
    groups = defaultdict(list)
    stats = {"raw_records": len(raw), "renewals_removed": 0, "unknown_contract_removed": 0,
             "invalid_removed": 0, "area_or_deal_removed": 0, "outliers_removed": 0}
    for row in raw:
        contract = str(row.get("contractType", "")).strip()
        if contract != "신규":
            stats["renewals_removed" if contract == "갱신" else "unknown_contract_removed"] += 1
            continue
        deposit, rent = parse_money(row.get("deposit")), parse_money(row.get("monthlyRent"))
        area = parse_money(row.get("excluUseAr"))
        house_type = row["_house_type"]
        name = str(row.get(RENT_SERVICES[house_type][1], "")).strip()
        jibun, dong = str(row.get("jibun", "")).strip(), str(row.get("umdNm", "")).strip()
        if (deposit is None or rent is None or area is None or not name or not jibun or not dong
                or str(row.get("cdealType", "")).strip() == "Y" or str(row.get("cdealDay", "")).strip()):
            stats["invalid_removed"] += 1
            continue
        if (not conditions.area_m2[0] <= area <= conditions.area_m2[1]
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
            return (d["_deposit"] <= conditions.deposit_max_man * factor
                    and (conditions.deal == "전세" or d["_rent"] <= conditions.rent_max_man * factor))
        matching = [d for d in valid if within(d, 1)]
        near = [d for d in valid if within(d, 1.1)]
        if not matching and not near:
            continue
        region_code, house_type, name, jibun, dong = key
        source = valid[0]
        address = f"{source['_region_name']} {dong} {jibun}"
        chosen = matching or near
        prices = [d[price_field] for d in valid]
        years = [int(d["buildYear"]) for d in valid if str(d.get("buildYear", "")).isdigit()]
        complexes.append({"key": "|".join(key), "name": name, "address": address, "house_type": house_type,
            "region_code": region_code, "region_name": source["_region_name"], "sido": source["_sido"],
            "sigungu": source["_sigungu"], "build_year": min(years) if years else None,
            "budget_match": bool(matching), "price": {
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
