from __future__ import annotations

from .kakao import MapError
from .models import ResolvedLocation, haversine_m


def hours_summary(hospitals):
    def time_number(value):
        text = str(value or "").replace(":", "").strip()
        return int(text) if text.isdigit() and len(text) in (3, 4) else None
    late, saturday, sunday, holiday, unknown = 0, 0, 0, 0, 0
    for hospital in hospitals:
        known = any(hospital.get(f"dutyTime{i}{part}") for i in range(1, 9) for part in ("s", "c"))
        if not known:
            unknown += 1
            continue
        if any((time_number(hospital.get(f"dutyTime{i}c")) or 0) >= 2000 for i in range(1, 6)):
            late += 1
        for day, kind in ((6, "sat"), (7, "sun"), (8, "holiday")):
            start = time_number(hospital.get(f"dutyTime{day}s"))
            end = time_number(hospital.get(f"dutyTime{day}c"))
            if start is not None and end is not None and end > start:
                if kind == "sat":
                    saturday += 1
                elif kind == "sun":
                    sunday += 1
                else:
                    holiday += 1
    all_unknown = bool(hospitals) and unknown == len(hospitals)
    return {"late_weekday": None if all_unknown else late, "sat": None if all_unknown else saturday,
            "sun": None if all_unknown else sunday, "holiday": None if all_unknown else holiday,
            "hours_unknown": unknown, "basis": "제공된 정규 진료시간 기준·당일 운영 보장 아님"}


async def collect_life(center, region, conditions, maps, public):
    result = {}
    async def category(name, code, radius):
        try:
            result[name] = await maps.category(center, code, radius)
        except MapError as error:
            if error.fatal:
                raise
            result[name] = {"status": "unverified", "error": error.as_dict()}

    await category("mart_1km", "MT1", 1000)
    await category("nearest_station", "SW8", 1500)
    if result["nearest_station"].get("places"):
        nearest = min(result["nearest_station"]["places"], key=lambda p: p["straight_distance_m"])
        result["nearest_station"]["nearest"] = nearest
    has_kids = bool(conditions.family and conditions.family.kids)
    if has_kids:
        await category("daycare_500m", "PS3", 500)
        await category("academy_1km", "AC5", 1000)
        await category("schools_1km", "SC4", 1000)
        elementary = [p for p in result["schools_1km"].get("places", []) if "초등학교" in p["name"]]
        if elementary:
            closest = min(elementary, key=lambda p: p["straight_distance_m"])
            result["elementary"] = {**closest, "walk_min_estimate": round(closest["straight_distance_m"] / 67, 1),
                "basis": "직선거리÷67m/분의 참고 추정·보행경로와 배정 학교 아님"}
        else:
            result["elementary"] = {"status": "unverified", "reason": "반환된 학교 후보에서 초등학교를 확인하지 못했습니다."}
        try:
            data = await public.hospitals(region["sido"], region["sigungu"])
            nearby = []
            for row in data["items"]:
                if "소아" not in str(row.get("dutyName", "")):
                    continue
                try:
                    point = ResolvedLocation(name=row["dutyName"], longitude=float(row["wgs84Lon"]),
                                             latitude=float(row["wgs84Lat"]), resolution="공공 병의원 위치")
                except (KeyError, ValueError, TypeError):
                    continue
                if haversine_m(center, point) <= 1000:
                    nearby.append(row)
            # The list API may omit hours. Enrich a bounded number of hospitals via the official detail API.
            for index, row in enumerate(nearby):
                if (not any(row.get(f"dutyTime{i}c") for i in range(1, 9)) and row.get("hpid")
                        and getattr(public, "detail_calls", 0) < 10):
                    public.detail_calls = getattr(public, "detail_calls", 0) + 1
                    try:
                        detail = await public.hospital_detail(row["hpid"])
                        if detail["items"]:
                            nearby[index] = {**row, **detail["items"][0]}
                    except MapError:
                        pass  # Missing hours remain explicitly unknown below.
            result["pediatrics"] = {"status": "verified" if data["complete"] else "partial", "count_1km": len(nearby),
                **hours_summary(nearby), "retrieved_at": data["retrieved_at"],
                "source_url": "https://www.data.go.kr/data/15000736/openapi.do",
                "scope": "동일 시군구 내 소아 명칭 병의원·경계 너머 병원은 미포함·야간 미제공은 미확인"}
        except MapError as error:
            result["pediatrics"] = {"status": "unverified", "error": error.as_dict()}
    else:
        await category("convenience_500m", "CS2", 500)
        await category("pharmacy_1km", "PM9", 1000)
        result["late_pharmacy"] = {"status": "not_available", "reason": "약국별 야간 영업시간은 이 버전에서 검증하지 않습니다."}
    try:
        data = await public.stores(center.longitude, center.latitude)
        kinds = {"반찬": ["반찬"], "정육": ["정육", "육류"], "세탁": ["세탁"], "청과": ["과일", "채소", "청과"],
                 "빵": ["빵", "제과"], "헬스": ["헬스", "체력", "피트니스"], "코인세탁": ["셀프세탁", "코인세탁"]}
        counts = {name: 0 for name in kinds}
        seen = set()
        for row in data["items"]:
            identity = row.get("bizesId") or (row.get("bizesNm"), row.get("rdnmAdr"))
            if identity in seen:
                continue
            seen.add(identity)
            business = str(row.get("indsSclsNm", ""))
            for name, words in kinds.items():
                if any(word in business for word in words):
                    counts[name] += 1
        result["stores_500m"] = {"status": "verified" if data["complete"] else "partial", "counts": counts,
            "retrieved_at": data["retrieved_at"], "source_url": "https://www.data.go.kr/data/15012005/openapi.do",
            "basis": "상권업종 소분류 명칭 포함 기준·업종 등록 기준·실제 영업 여부 미검증"}
    except MapError as error:
        result["stores_500m"] = {"status": "unverified", "error": error.as_dict()}
    return result
