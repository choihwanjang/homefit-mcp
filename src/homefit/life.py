from __future__ import annotations

from types import SimpleNamespace

from . import amenities as amenity_data
from . import schools as school_data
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


def education_plan(conditions):
    """가구·아이 시기별로 볼 교육 인프라. 1인가구는 빈 집합이라 교육 쪽 API를 부르지 않는다."""
    household = getattr(conditions, "household", None)
    family = conditions.family
    stage = family.stage if family else None
    if household not in ("신혼", "가족") and not (family and (family.kids or stage)):
        return set()
    if stage == "영유아":
        return {"daycare", "pediatrics", "elementary"}
    if stage == "초등":
        return {"elementary", "academy", "pediatrics"}
    if stage == "중고등":
        return {"middle", "academy"}
    return {"daycare", "academy", "elementary", "pediatrics"}


def shown_shops(conditions):
    """보고서에 개수를 보여 줄 가게. 혼자 살면 빨래방·헬스장, 둘 이상이 살면 장 보는 가게를 본다."""
    return ["반찬", "정육", "청과"] if education_plan(conditions) else ["코인세탁", "헬스"]


ACADEMY_SOURCE = "https://www.data.go.kr/data/15012005/openapi.do"
ACADEMY_BASIS = "대표 단지 반경 1km 입시·교과학원 등록 수·업종 등록 기준·실제 영업 여부 미검증"


async def academy_edu(public, longitude, latitude) -> dict:
    """반경 1km 입시·교과학원 수(소상공인시장진흥공단 상가정보). 못 받으면 unverified로 두고 검색은 이어 간다
    (순위에도 쓰지 않는다). 같은 점은 30일 보관한 값을 쓰므로 호출은 거의 없다."""
    try:
        data = await public.academy_count(longitude, latitude)
    except MapError as error:
        return {"status": "unverified", "error": error.as_dict(), "radius_m": 1000}
    out = {"status": "verified" if data["complete"] else "partial", "count": data["count"], "complete": data["complete"],
           "radius_m": 1000, "retrieved_at": data["retrieved_at"], "source_url": ACADEMY_SOURCE, "basis": ACADEMY_BASIS}
    if data.get("stale"):
        out["stale"] = True
    return out


def point4(center):
    """말한 시설 검색에 쓰는 좌표: 소수 4자리(약 10m). 같은 점은 카카오 캐시를 그대로 쓴다."""
    return SimpleNamespace(longitude=round(float(center.longitude), 4), latitude=round(float(center.latitude), 4))


async def named_amenities(center, names, result, maps) -> dict:
    """말한 시설마다 가구와 무관하게 대표 단지 반경 안 개수를 낸다(표시 전용, 순서에는 쓰지 않는다).
    이미 조회한 값이 있으면 옮기고(추가 호출 없음), 가게형은 이미 받은 상가 행에서 세며, 나머지는 카카오 1회씩이다.
    이 함수 안의 MapError는 치명적이어도 삼켜 그 시설만 확인 못 함으로 두고, 치명적이면 남은 호출을 건너뛴다."""
    out = {}
    point = point4(center)
    for name in names:
        spec = amenity_data.AMENITY_SPECS[name]
        base = {"radius_m": spec.radius_m}
        if spec.source == "shop":
            stores = result.get("stores_500m") or {}
            found = amenity_data.from_life(result, name)
            if stores.get("status") in ("verified", "partial") and isinstance(found, tuple):
                out[name] = {**base, "status": stores["status"], "count": found[0], "at_least": found[1], "basis": "shop",
                             "reused": None, "retrieved_at": stores.get("retrieved_at")}
            else:
                out[name] = {**base, "status": "unverified", "basis": "shop", "reused": None}
            continue
        reused = amenity_data.from_life(result, name)
        if reused is not None:
            key = spec.reuse_key
            if isinstance(reused, tuple):
                out[name] = {**base, "status": "verified", "count": reused[0], "at_least": reused[1], "basis": "map",
                             "reused": key, "retrieved_at": (result.get(key) or {}).get("retrieved_at")}
            else:
                out[name] = {**base, "status": "unverified", "basis": "map", "reused": key}
            continue
        if getattr(maps, "named_off", False):
            out[name] = {**base, "status": "unverified", "basis": "map", "reused": None}
            continue
        try:
            if spec.source == "kw":
                data = await maps.keyword_near(point, spec.query, spec.radius_m)
                shown = [p for p in data["places"] if any(word in p.get("category_name", "") for word in spec.words)]
                count, at_least = len(shown), data["count"] > len(data["places"])
            else:
                data = await (maps.category(point, spec.arg, spec.radius_m, query=spec.query) if spec.query
                              else maps.category(point, spec.arg, spec.radius_m))
                count = data["count"]
                at_least = count >= amenity_data.CATEGORY_CAP and data.get("pageable_count") == count
            out[name] = {**base, "status": "verified", "count": count, "at_least": at_least, "basis": "map",
                         "reused": None, "retrieved_at": data.get("retrieved_at")}
        except MapError as error:
            if error.fatal:
                try:
                    maps.named_off = True   # 이 요청의 남은 말한 시설 호출은 건너뛴다(검색 자체는 이어 간다)
                except AttributeError:
                    pass
            out[name] = {**base, "status": "unverified", "basis": "map", "reused": None}
    return out


async def collect_life(center, region, conditions, maps, public, schoolinfo=None, complexes=None, academy=None):
    """complexes: 대표 단지 좌표 [{name, longitude, latitude}] (첫째가 기준 단지). 통학구역 찾기에 쓴다.
    schoolinfo: 학교알리미 공시 값 읽기(SchoolInfo). academy: 순위를 정하며 이미 센 입시·교과학원 수(없으면 여기서 센다).
    모두 없어도 동작한다."""
    result = {}
    async def category(name, code, radius, query=None):
        try:
            result[name] = (await maps.category(center, code, radius, query=query) if query
                            else await maps.category(center, code, radius))
        except MapError as error:
            if error.fatal:
                raise
            result[name] = {"status": "unverified", "error": error.as_dict()}

    async def around(name, code, query=None, near=1000, far=2000):
        """1km 안만 세면 동네 경계·중심 위치 때문에 0이 나오기 쉽다(송정동 소아과: 1km 0곳, 2km 9곳).
        한 번의 2km 검색으로 1km·2km 개수와 가장 가까운 거리를 함께 낸다. 호출 수는 그대로다."""
        await category(name, code, far, query)
        found = result[name]
        if found.get("status") != "verified":
            return
        places = found.get("places", [])
        within = [p for p in places if p["straight_distance_m"] <= near]
        # 결과는 최대 15곳만 오므로 15곳 모두 1km 안이면 1km 개수는 '15곳 이상'으로만 안다.
        capped = len(places) == 15 and len(within) == 15 and found["count"] > 15
        found.update({"count_near": None if capped else len(within), "count_near_min": len(within),
                      "near_m": near, "far_m": far, "count_far": found["count"],
                      "nearest_m": places[0]["straight_distance_m"] if places else None})

    await around("mart", "MT1")
    await category("nearest_station", "SW8", 1500)
    if result["nearest_station"].get("places"):
        nearest = min(result["nearest_station"]["places"], key=lambda p: p["straight_distance_m"])
        result["nearest_station"]["nearest"] = nearest
    # 교육 인프라는 신혼·가족만, 그것도 아이 시기에 필요한 것만 본다. 1인가구는 호출하지 않는다.
    plan = education_plan(conditions)
    if plan:
        if "daycare" in plan:
            await category("daycare_500m", "PS3", 500)
        zones = school_data.get_zone_db() if plan & {"elementary", "middle"} else None
        school_plan = school_data.school_plan(conditions, plan) if zones else {}
        if zones and school_plan:
            # 통학구역 자료로만 학교를 보여 준다(가까운 학교를 카카오로 찾지 않는다). 외부 호출 없음.
            points = complexes or [{"name": getattr(center, "name", ""), "longitude": center.longitude,
                                    "latitude": center.latitude}]
            result["school"] = await school_data.school_summary(zones, points, school_plan, region.get("code"), schoolinfo)
    # 학원 수: 학군 중시를 말했거나(순위에 쓴다) 신혼·가족의 학원 항목일 때만. 1인가구는 부르지 않는다.
    if getattr(conditions, "school_focus", None) is True or "academy" in plan:
        result["academy_edu_1km"] = academy if academy is not None else await academy_edu(
            public, center.longitude, center.latitude)
    if "pediatrics" in plan:
        # 개수·거리는 카카오 장소(구 경계와 무관), 일요일 진료는 공공 병의원 진료시간으로 본다.
        await around("pediatrics_map", "HP8", query="소아청소년과")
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
                if haversine_m(center, point) <= 2000:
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
            result["pediatrics"] = {"status": "verified" if data["complete"] else "partial", "count_2km_public": len(nearby),
                **hours_summary(nearby), "retrieved_at": data["retrieved_at"],
                "source_url": "https://www.data.go.kr/data/15000736/openapi.do",
                "scope": "진료시간은 동일 시군구 공공 병의원 중 소아 명칭·2km 안만 확인·경계 너머 병원 진료시간은 미포함"}
        except MapError as error:
            result["pediatrics"] = {"status": "unverified", "error": error.as_dict()}
    if not plan:
        await category("convenience_500m", "CS2", 500)
        await category("pharmacy_1km", "PM9", 1000)
        result["late_pharmacy"] = {"status": "not_available", "reason": "약국별 야간 영업시간은 이 버전에서 검증하지 않습니다."}
    try:
        data = await public.stores(center.longitude, center.latitude)
        # 업종 소분류 이름 기준(2026-12 응답에서 확인: '셀프 빨래방', '세탁소', '헬스장', '반찬/식료품 소매업',
        # '정육점', '채소/과일 소매업', '빵/도넛'). 예전 낱말 '셀프세탁'은 실제 이름과 달라 늘 0곳이었다.
        kinds = {"반찬": ["반찬"], "정육": ["정육", "육류"], "세탁": ["세탁소"], "청과": ["과일", "채소", "청과"],
                 "빵": ["빵", "제과"], "헬스": ["헬스", "체력", "피트니스"],
                 "코인세탁": ["빨래방", "셀프세탁", "코인세탁"]}
        excluded = {}
        for said in getattr(conditions, "amenities", None) or []:
            spec = amenity_data.AMENITY_SPECS[said]
            if spec.source == "shop" and spec.arg not in kinds:   # 말한 가게 업종만 더 센다(상가 행은 이미 받았다)
                kinds[spec.arg] = amenity_data.SHOP_WORDS[spec.arg]
                excluded[spec.arg] = amenity_data.SHOP_EXCLUDE.get(spec.arg, [])
        counts = {name: 0 for name in kinds}
        seen = set()
        for row in data["items"]:
            identity = row.get("bizesId") or (row.get("bizesNm"), row.get("rdnmAdr"))
            if identity in seen:
                continue
            seen.add(identity)
            business = str(row.get("indsSclsNm", "")).replace(" ", "")
            for name, words in kinds.items():
                if any(word in business for word in words) and not any(w in business for w in excluded.get(name, ())):
                    counts[name] += 1
        result["stores_500m"] = {"status": "verified" if data["complete"] else "partial", "counts": counts,
            "show": shown_shops(conditions),
            "retrieved_at": data["retrieved_at"], "source_url": "https://www.data.go.kr/data/15012005/openapi.do",
            "basis": "상권업종 소분류 명칭 포함 기준·업종 등록 기준·실제 영업 여부 미검증"}
    except MapError as error:
        result["stores_500m"] = {"status": "unverified", "error": error.as_dict(), "show": shown_shops(conditions)}
    said = getattr(conditions, "amenities", None)
    if said:
        result["named"] = await named_amenities(center, said, result, maps)
    return result
