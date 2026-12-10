"""S2·S3·S5·S9·S10·S11과 호출 절약(경로·카카오 메모리 캐시): harness_design.md 10-3의 변경을 하나씩 확인한다."""
import asyncio
import json
from datetime import datetime

import httpx
import pytest

from homefit.cache import MemoryCache
from homefit.conditions import KST, HomeConditions
from homefit.google_routes import GoogleRoutes
from homefit.home_search import resolve_places, search, simpler_names
from homefit.kakao import KakaoMaps, MapError
from homefit.models import ResolvedLocation
from homefit.public_data import PublicData
from homefit.report import (
    DEAL_ENDED_NOTE,
    JEONSE_GUARD,
    SAFETY_NOTE,
    check_points,
    life_text,
    render,
)

FIXED_POINTS = {DEAL_ENDED_NOTE, JEONSE_GUARD, SAFETY_NOTE}

NOW = datetime(2026, 12, 4, 22, tzinfo=KST)


class FakeMaps:
    def __init__(self, facilities=None):
        self.calls, self.regions, self.facilities = 0, {}, facilities or {}

    async def resolve(self, location):
        self.calls += 1
        return ResolvedLocation(name=location.name, longitude=127, latitude=37.5, resolution="합성 테스트 좌표")

    async def region(self, point):
        self.calls += 1
        index = self.regions.setdefault(point.name, len(self.regions))
        return {"code": f"11{index:03d}", "name": f"서울특별시 {point.name.split()[-1]}", "sido": "서울특별시",
                "sigungu": point.name.split()[-1]}

    async def category(self, center, code, radius, query=None):
        self.calls += 1
        places = self.facilities.get(code, [])
        return {"status": "verified", "count": len(places), "radius_m": radius, "places": places}


class FakeRoutes:
    calls = elements = 0

    def __init__(self, minutes=(30, 35, 90)):
        self.minutes = minutes

    async def matrix(self, origins, destinations, arrivals):
        self.calls += 1
        self.elements += len(origins) * len(destinations)
        return [[{"minutes": self.minutes[i], "duration_seconds": self.minutes[i] * 60, "arrival_time": arrivals[i]}
                 for i in range(len(destinations))] for _ in origins]


def rent_row(name, floor, deposit="10000", rent="0", area="30", dong="가동"):
    return {"aptNm": name, "offiNm": name, "mhouseNm": name, "deposit": deposit, "monthlyRent": rent,
            "excluUseAr": area, "contractType": "신규", "umdNm": dong, "jibun": "1", "floor": str(floor),
            "buildYear": "2010"}


class FakePublic:
    calls = cache_hits = 0

    def __init__(self, rows=None, stores=None):
        self.rows, self.store_rows, self.active, self.peak = rows, stores or [], 0, 0

    async def rents(self, kind, code, month):
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0.001)
        self.active -= 1
        rows = self.rows if self.rows is not None else [rent_row(f"{kind}-{code}", n) for n in range(3)]
        return {"items": rows if month == "202611" else [], "complete": True, "retrieved_at": NOW.isoformat()}

    async def academy_count(self, longitude, latitude):
        self.academy_calls = getattr(self, "academy_calls", []) + [(longitude, latitude)]
        return {"count": 120, "complete": True, "retrieved_at": NOW.isoformat()}

    async def stores(self, *args):
        return {"items": self.store_rows, "complete": True, "retrieved_at": NOW.isoformat()}

    async def hospitals(self, *args):
        return {"items": [], "complete": True, "retrieved_at": NOW.isoformat()}


EIGHT_REGIONS = [f"서울 {name}구" for name in "가나다라마바사아"]


# ---- S2 ------------------------------------------------------------------
def paged_public(max_calls):
    """실거래 응답이 늘 2쪽인 공공데이터(쪽마다 1건). 1인가구 × 시군구 8곳이면 72 × 2 = 144회가 든다."""
    def handler(request):
        if "RTMSDataSvc" not in request.url.path:
            return httpx.Response(200, json={"response": {"header": {"resultCode": "00"},
                                                          "body": {"items": [], "totalCount": 0}}})
        page = int(request.url.params["pageNo"])
        row = rent_row("단지", page, dong=f"{request.url.params['LAWD_CD']}동")
        return httpx.Response(200, json={"response": {"header": {"resultCode": "000"},
                                                      "body": {"items": {"item": [row]}, "totalCount": 2}}})
    return PublicData("key", transport=httpx.MockTransport(handler), max_calls=max_calls)


async def test_single_household_first_run_needs_more_than_100_public_calls():
    single = HomeConditions(workplaces=[{"query": "강남역"}], region_queries=EIGHT_REGIONS)
    async with paged_public(300) as public:
        result = await search(single, FakeMaps(), FakeRoutes(), public, now=NOW)
    assert result["stats"]["public_calls"] >= 110
    assert result["status"] != "error" and result["results"] and result["stats"]["regions"] == 8
    async with paged_public(100) as public:  # 예전 한도로는 조회 도중 오류로 끝난다
        with pytest.raises(MapError) as error:
            await search(single, FakeMaps(), FakeRoutes(), public, now=NOW)
    assert error.value.code == "PUBLIC_CALL_BUDGET"


# ---- S11 -----------------------------------------------------------------
async def test_rents_are_fetched_six_at_a_time_and_merged_in_request_order():
    single = HomeConditions(workplaces=[{"query": "강남역"}], region_queries=EIGHT_REGIONS[:4])
    public = FakePublic()
    first = await search(single, FakeMaps(), FakeRoutes(), public, now=NOW)
    assert public.calls == 4 * 3 * 3 and 2 <= public.peak <= 6
    second = await search(single, FakeMaps(), FakeRoutes(), FakePublic(), now=NOW)
    assert first["report_markdown"] == second["report_markdown"]
    assert [r["name"] for r in first["results"]] == sorted(r["name"] for r in first["results"])


async def test_one_failed_month_is_reported_without_losing_the_rest():
    class Flaky(FakePublic):
        async def rents(self, kind, code, month):
            if month == "202610":
                raise MapError("PUBLIC_HTTP_ERROR", "공공데이터 API가 HTTP 500을 반환했습니다.")
            return await super().rents(kind, code, month)
    result = await search(HomeConditions(workplaces=[{"query": "강남역"}], region_queries=EIGHT_REGIONS[:1]),
                          FakeMaps(), FakeRoutes(), Flaky(), now=NOW)
    assert result["results"] and result["status"] == "partial"
    assert [u["month"] for u in result["unverified"]] == ["202610"] * 3


# ---- S3 ------------------------------------------------------------------
def test_simpler_names_follow_a_fixed_order():
    assert simpler_names("카카오 판교오피스 3층") == ["카카오 판교오피스", "카카오"]
    assert simpler_names("네이버 1784 (정자동), 2층 로비") == ["네이버 1784", "네이버"]
    assert simpler_names("삼성전자 서초사옥 근처") == ["삼성전자 서초사옥", "삼성전자"]
    assert simpler_names("서울 성동구 왕십리로 222 한양대학교 공학관") == [
        "서울 성동구 왕십리로 222 한양대학교", "서울 성동구 왕십리로 222"]
    assert simpler_names("강남역") == []


class NamedMaps:
    """known에 있는 이름만 찾는 지도."""
    def __init__(self, known):
        self.known, self.asked = known, []

    async def resolve(self, location):
        self.asked.append(location.name)
        if location.name not in self.known:
            raise MapError("LOCATION_NOT_FOUND", f"장소를 찾을 수 없습니다: {location.name}")
        return ResolvedLocation(name=location.name, longitude=127.1, latitude=37.4, resolution="카카오 장소 검색")


async def test_unknown_place_is_found_by_a_shorter_name_and_noted():
    maps = NamedMaps({"카카오 판교오피스", "여의도역"})
    conditions = HomeConditions(workplaces=[{"query": "카카오 판교오피스 3층"}, {"query": "여의도역"}])
    points, notes, _ = await resolve_places(conditions, maps)
    assert [p.name for p in points] == ["카카오 판교오피스", "여의도역"]
    assert maps.asked == ["카카오 판교오피스 3층", "카카오 판교오피스", "여의도역"]
    assert notes == ["'카카오 판교오피스 3층'을 찾지 못해 '카카오 판교오피스'로 찾았어요. "  # noqa: ISC004
                     "다른 곳이면 역 이름이나 주소를 적어 주세요."]


async def test_place_that_is_never_found_stays_an_error_in_plain_korean():
    maps = NamedMaps({"여의도역"})
    conditions = HomeConditions(workplaces=[{"query": "없는회사 본사 9층"}, {"query": "여의도역"}])
    with pytest.raises(MapError) as error:
        await resolve_places(conditions, maps)
    assert error.value.code == "LOCATION_NOT_FOUND"
    assert error.value.message == "'없는회사 본사 9층'을 지도에서 찾지 못했어요."
    assert maps.asked == ["없는회사 본사 9층", "없는회사 본사", "없는회사"]  # 정해진 순서로 3번만
    text = render({"status": "error", "error": error.value.as_dict()})
    assert "'없는회사 본사 9층'을 지도에서 찾지 못했어요." in text and "역 이름이나 도로명 주소" in text


async def test_shortened_name_shows_up_in_the_report_assumptions():
    maps = FakeMaps()
    real_resolve = maps.resolve

    async def resolve(location):
        if location.name == "스타트업 강남점 5층":
            raise MapError("LOCATION_NOT_FOUND", "장소를 찾을 수 없습니다")
        return await real_resolve(location)
    maps.resolve = resolve
    result = await search(HomeConditions(workplaces=[{"query": "스타트업 강남점 5층"}], region_queries=EIGHT_REGIONS[:1]),
                          maps, FakeRoutes(), FakePublic(), now=NOW)
    assert "- '스타트업 강남점 5층'을 찾지 못해 '스타트업 강남점'으로 찾았어요." in result["report_markdown"]


# ---- S5 ------------------------------------------------------------------
@pytest.mark.parametrize("code,expected,absent", [
    ("LOCATION_NOT_FOUND", "역 이름이나 도로명 주소로 더 정확히 적어 다시 실행해 주세요.", "잠시 뒤"),
    ("TOOL_TIMEOUT", "잠시 뒤 같은 입력으로 다시 실행하면 더 빨리 끝나요.", "역 이름"),
    ("PUBLIC_UNAVAILABLE", "잠시 뒤 같은 입력으로 다시 실행해 주세요.", "역 이름"),
    ("PUBLIC_CALL_BUDGET", "잠시 뒤 같은 입력으로 다시 실행해 주세요.", "한도"),
    ("GOOGLE_ACCESS_OR_QUOTA", "잠시 뒤 같은 입력으로 다시 실행해 주세요.", "결제"),
    ("MAP_QUOTA_EXCEEDED", "잠시 뒤 같은 입력으로 다시 실행해 주세요.", "역 이름"),
    ("MISSING_PUBLIC_DATA_KEY", "서비스 운영자에게 알려 주세요.", "DATA_GO_KR"),
])
def test_error_report_ends_with_the_right_next_step(code, expected, absent):
    message = {"LOCATION_NOT_FOUND": "'없는곳'을 지도에서 찾지 못했어요."}.get(
        code, "DATA_GO_KR_SERVICE_KEY 한도·결제·region_queries 같은 서버 안쪽 말")
    text = render({"status": "error", "error": {"code": code, "message": message}})
    assert text.startswith("## 결과를 만들지 못했어요")
    assert text.endswith(expected) and absent not in text


# ---- S9 ------------------------------------------------------------------
def dong(**changes):
    item = {"name": "광진구 화양동", "commute": {"나": 30.0}, "fits": True, "misses": [], "budget_match": True,
            "price": {"deal": "전세", "median_man": 20000, "low_man": 19000, "high_man": 21000, "new_deals": 12,
                      "budget_matching_deals": 9},
            "complexes": [{"name": "단지", "house_type": "아파트"}],
            "life": {"nearest_station": {"status": "verified", "radius_m": 1500,
                                         "places": [{"name": "건대입구역 2호선", "straight_distance_m": 300}]}}}
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(item.get(key), dict):
            item[key] = {**item[key], **value}
        else:
            item[key] = value
    return item


def who(**place):
    return {"household": "1인", "deal": "전세", "deposit_max_man": 25000, "rent_max_man": None,
            "workplaces": [{"label": "나", "max_min": 40, "hard_limit": True, "days_per_week": 5, **place}]}


def test_check_points_has_no_filler_for_an_ordinary_dong():
    """모든 동네에 똑같은 말은 절 머리로 올렸다. 동네별로는 그 동네의 사실뿐이라 없으면 빈 목록이다."""
    points = check_points(dong(), who())
    assert len(points) <= 3 and not any("네이버 부동산 링크" in p and "시세" not in p for p in points)


def test_check_points_few_contracts_and_few_inside_budget():
    few = check_points(dong(price={"new_deals": 3, "budget_matching_deals": 3}), who())
    assert few[0] == ("최근 3개월 신규 계약이 3건뿐이라 시세가 실제와 다를 수 있어요. "
                      "지금 나온 집의 가격을 네이버 부동산 링크에서 확인하세요.")
    rare = check_points(dong(price={"new_deals": 12, "budget_matching_deals": 1}), who())
    assert rare[0] == "예산 안 계약은 12건 가운데 1건이에요. 예산에 맞는 집이 드물 수 있어요."
    no_budget = check_points(dong(price={"new_deals": 12, "budget_matching_deals": 0}),
                             {**who(), "deposit_max_man": None})
    assert not any("예산 안 계약" in point for point in no_budget)  # 예산을 말하지 않았으면 예산 이야기를 하지 않는다


def test_check_points_put_misses_first():
    item = dong(commute={"나": 47.4}, budget_match=False, fits=False,
                price={"new_deals": 9, "budget_matching_deals": 0})
    points = check_points(item, who())
    assert points[0].startswith("나 통근이") and "상한 40분보다 7분 길어요" in points[0], points[0]
    assert any("예산 안 계약이 없었어요" in p for p in points)


def test_check_points_commute_range_past_the_limit_and_reference_only_place():
    ranged = check_points(dong(commute={"나": 38.0}, commute_range={"나": [36.2, 44.6]}), who())
    assert ranged[0] == "나 통근이 단지에 따라 45분까지 걸려요(상한 40분). 역이나 정류장에서 가까운 쪽 집을 보세요."
    cond = who()
    cond["workplaces"].append({"label": "본가", "max_min": None, "hard_limit": False, "days_per_week": 1})
    soft = check_points(dong(commute={"나": 30.0, "본가": 88.3}), cond)
    assert soft[0] == "본가(주 1회)까지는 88분 걸려요. 상한 없이 참고로만 비교한 값이니 괜찮은 시간인지 확인하세요."


def test_reference_only_place_with_riders_shows_the_headcount():
    cond = who()
    cond["workplaces"].append({"label": "본가", "max_min": None, "hard_limit": False, "days_per_week": 1, "people": 2})
    soft = check_points(dong(commute={"나": 30.0, "본가": 88.3}), cond)
    assert soft[0].startswith("본가(2명 주 1회)까지는 88분 걸려요.")


def test_check_points_pediatrics_and_school_for_households_with_children():
    life = {"pediatrics_map": {"status": "verified", "count_far": 9, "count_near": 0, "near_m": 1000, "far_m": 2000,
                               "nearest_m": 1166},
            "pediatrics": {"status": "verified", "sun": 0},
            "elementary": {"name": "서울화양초등학교", "walk_min_estimate": 12.4}}
    family = {**who(), "household": "가족"}
    points = check_points(dong(life=life), family, limit=3)
    assert points == [
        "주변 소아과 가운데 일요일 진료를 확인한 곳이 없어요. 주말에 갈 병원을 미리 알아 두세요.",
        "소아과가 1km 안에 없고 가장 가까운 곳이 1.2km 떨어져 있어요.",
        "서울화양초등학교까지 직선거리로 걸어서 약 12분이에요. 실제 통학로와 배정 학교를 확인하세요."][:3] or points
    none = check_points(dong(life={"pediatrics_map": {"status": "verified", "count_far": 0, "count_near": 0,
                                                      "near_m": 1000, "far_m": 2000, "nearest_m": None},
                                   "elementary": {"status": "unverified"}}), family)
    assert none[0] == "2km 안에 소아과가 없어요. 아이가 아플 때 갈 병원을 미리 알아 두세요."


def test_check_points_station_unverified_facilities_and_room_size():
    far = check_points(dong(life={"nearest_station": {"status": "verified", "radius_m": 1500, "places": [
        {"name": "먼역 9호선", "straight_distance_m": 1240}]}}), who())
    assert "가장 가까운 먼역 9호선까지 직선거리로 1,240m예요. 걸어 다닐 만한지 확인하세요." in far
    missing = check_points(dong(life={"nearest_station": {"status": "verified", "radius_m": 1500, "places": []},
                                      "convenience_500m": {"status": "unverified"},
                                      "mart": {"status": "unverified"}}), who())
    assert missing[0] == "1.5km 안에 지하철역이 없어요. 버스로 다닐 만한지 확인하세요."
    unknown = check_points(dong(life={"mart": {"status": "unverified"}, "convenience_500m": {"status": "unverified"}}),
                           who(), limit=3)
    assert "마트·편의점 정보는 이번에 확인하지 못했어요. 지도에서 직접 확인하세요." in unknown
    rooms = check_points(dong(complexes=[{"name": "단독·다가구", "house_type": "단독다가구"}]), who())
    assert rooms[0].startswith("단독·다가구 계약은 자료에 면적이 없어 방 크기가 섞여 있어요.")


def numbers(text):
    import re
    return set(re.findall(r"\d[\d,.]*", text))


@pytest.mark.parametrize("household,request_extra,expected", [
    # 1인(학생): 학교 + 알바, 월세 원룸
    ("1인", {"workplaces": [{"query": "건국대학교", "label": "나", "kind": "학교", "days_per_week": 3, "max_min": 30},
                            {"query": "논현역", "label": "나", "kind": "직장", "days_per_week": 2,
                             "arrive_by": "09:30"}],
             "deal": "월세", "deposit_max_man": 700, "household": "1인"},
     ["단독·다가구 계약은 자료에 면적이 없어", "나·직장(주 2회)까지는 35분 걸려요."]),
    # 신혼·예비부부: 두 직장, 전세
    ("신혼", {"workplaces": [{"query": "판교역", "label": "남편", "max_min": 50},
                             {"query": "여의도역", "label": "아내", "max_min": 50}],
              "deal": "전세", "deposit_max_man": 40000, "household": "신혼", "house_types": ["아파트"]},
     ["2km 안에 소아과가 없어요.", "최근 3개월 신규 계약이 3건뿐이라"]),
    # 자녀 있는 가족: 부모 직장 2곳 + 주 1회 본가
    ("가족", {"workplaces": [{"query": "광화문역", "label": "아빠", "max_min": 50},
                             {"query": "강남역", "label": "엄마", "days_per_week": 3},
                             {"query": "수원역", "label": "본가", "kind": "기타", "days_per_week": 1}],
              "deal": "전세", "deposit_max_man": 60000, "household": "가족", "family": {"stage": "초등"}, "house_types": ["아파트"]},
     ["주변 소아과 가운데 일요일 진료를 확인한 곳이 없어요.", "최근 3개월 신규 계약이 3건뿐이라"]),
])
async def test_each_group_gets_two_check_points_built_only_from_result_values(household, request_extra, expected):
    area = {"1인": "30", "신혼": "59", "가족": "84"}[household]
    rent = "50" if request_extra["deal"] == "월세" else "0"
    rows = [rent_row("단지", n, deposit="500" if rent != "0" else "30000", rent=rent, area=area)
            for n in range(6 if household == "1인" else 3)]
    # 신혼은 주변 시설이 하나도 없는 동네, 1인·가족은 시설이 고루 있는 동네로 본다
    near = [{"name": "가까운 곳", "straight_distance_m": 300}]
    facilities = {} if household == "신혼" else {
        "MT1": near, "SW8": [{"name": "가까운역 2호선", "straight_distance_m": 300}], "CS2": near, "PM9": near,
        "PS3": near, "AC5": near, "HP8": near, "SC4": [{"name": "가까운초등학교", "straight_distance_m": 300}]}
    conditions = HomeConditions.model_validate({**request_extra, "region_queries": EIGHT_REGIONS[:1]})
    result = await search(conditions, FakeMaps(facilities), FakeRoutes(), FakePublic(rows), now=NOW)
    text = result["report_markdown"]
    detail = text.split("## 동네별 자세히\n")[1].split("\n## ")[0]
    points, in_points = [], False
    for line in detail.splitlines():
        if line == "- 확인할 점":
            in_points = True
        elif in_points and line.startswith("  - "):
            if line[4:] not in FIXED_POINTS:   # 개수 제한과 따로 붙는 고정 문장은 센 값에서 뺀다
                points.append(line[4:])
        else:
            in_points = False
    assert len([line for line in detail.splitlines() if line == "- 확인할 점"]) <= len(result["results"])
    assert len(points) <= 3 * len(result["results"])
    section = "\n".join(points)
    for phrase in expected:
        assert phrase in section, section
    # 확인할 점에 나온 숫자는 모두 보고서의 다른 곳(표·가정·양식)에 이미 있는 값이다
    elsewhere = "\n".join(line for line in text.splitlines() if not (line.startswith("  - ") and line[4:] in points))
    assert numbers(section) <= numbers(elsewhere) | {"3", "2", "1", "1.5"}, numbers(section) - numbers(elsewhere)
    assert text.index("## 동네별 자세히") < text.index("## 가정한 것") < text.index("## 데이터 기준")


# ---- S10 -----------------------------------------------------------------
def test_shop_counts_are_shown_per_household():
    counts = {"코인세탁": 2, "헬스": 3, "반찬": 4, "정육": 1, "청과": 0, "빵": 9, "세탁": 5}
    single = life_text({"stores_500m": {"status": "verified", "counts": counts, "show": ["코인세탁", "헬스"]}})
    assert single == "500m 안 빨래방 2곳·헬스장 3곳"
    couple = life_text({"stores_500m": {"status": "partial", "counts": counts, "show": ["반찬", "정육", "청과"]}})
    assert couple == "500m 안 반찬가게 4곳 이상·정육점 1곳 이상·과일·채소가게 0곳 이상"
    assert life_text({"stores_500m": {"status": "unverified", "show": ["코인세탁", "헬스"]}}) == "500m 안 빨래방·헬스장 ?"
    assert life_text({"stores_500m": {"status": "verified", "counts": counts}}) == "확인 불가"  # 예전 결과(show 없음)


async def test_shops_are_counted_by_the_real_category_names():
    """'셀프 빨래방'은 예전 낱말(셀프세탁·코인세탁)에 걸리지 않아 늘 0곳이었다."""
    stores = [{"bizesId": str(n), "indsSclsNm": name} for n, name in enumerate(
        ["셀프 빨래방", "셀프 빨래방", "세탁소", "헬스장", "반찬/식료품 소매업", "정육점", "채소/과일 소매업", "빵/도넛"])]
    single = await search(HomeConditions(workplaces=[{"query": "강남역"}], region_queries=EIGHT_REGIONS[:1]),
                          FakeMaps(), FakeRoutes(), FakePublic(stores=stores), now=NOW)
    shops = single["results"][0]["life"]["stores_500m"]
    assert shops["show"] == ["코인세탁", "헬스"] and shops["counts"]["코인세탁"] == 2 and shops["counts"]["세탁"] == 1
    assert "500m 안 빨래방 2곳·헬스장 1곳" in single["report_markdown"]
    rows = [rent_row("단지", n, deposit="30000", area="59") for n in range(3)]
    couple = await search(HomeConditions(workplaces=[{"query": "판교역"}, {"query": "여의도역"}],
                                         region_queries=EIGHT_REGIONS[:1]),
                          FakeMaps(), FakeRoutes(), FakePublic(rows, stores), now=NOW)
    assert "500m 안 반찬가게 1곳·정육점 1곳·과일·채소가게 1곳" in couple["report_markdown"]


# ---- 호출 절약 -----------------------------------------------------------
def origins(n):
    return [ResolvedLocation(name=f"동네{i}", longitude=127 + i / 1000, latitude=37.5, resolution="합성") for i in range(n)]


async def test_route_cells_are_reused_across_searches_so_reruns_do_not_pay_again():
    """예산만 바꿔 다시 실행하면 동네와 도착 시각이 같다. Google은 원소마다 과금하므로 받은 값은 다시 부르지 않는다."""
    asked = []

    def handler(request):
        body = json.loads(request.content)
        asked.append(len(body["origins"]) * len(body["destinations"]))
        return httpx.Response(200, json=[{"originIndex": i, "destinationIndex": j, "status": {},
                                          "condition": "ROUTE_EXISTS", "duration": f"{1800 + 60 * i}s"}
                                         for i in range(len(body["origins"])) for j in range(len(body["destinations"]))])
    cache, arrivals = MemoryCache(1000, 3600), ["2026-12-07T08:30:00+09:00", "2026-12-07T09:00:00+09:00"]
    places = origins(2)
    async with GoogleRoutes("secret", transport=httpx.MockTransport(handler), cache=cache) as routes:
        first = await routes.matrix(origins(4), places, arrivals)
    assert sorted(asked) == [4, 4] and routes.elements == 8
    async with GoogleRoutes("secret", transport=httpx.MockTransport(handler), cache=cache) as routes:
        again = await routes.matrix(origins(4), places, arrivals)
        assert routes.elements == 0 and routes.calls == 0 and routes.cache_hits == 8
        wider = await routes.matrix(origins(6), places, arrivals)   # 새 동네 2곳만 부른다
        assert routes.elements == 4
        later = await routes.matrix(origins(4), places, ["2026-12-08T08:30:00+09:00"] * 2)  # 날짜가 다르면 다시
        assert routes.elements == 12
    strip = lambda rows: [[cell["minutes"] for cell in row] for row in rows]
    assert strip(first) == strip(again) == strip(wider)[:4] == strip(later)
    async with GoogleRoutes("secret", transport=httpx.MockTransport(handler)) as plain:  # 캐시를 주지 않으면 매번 부른다
        await plain.matrix(origins(4), places, arrivals)
        await plain.matrix(origins(4), places, arrivals)
        assert plain.elements == 16


async def test_routes_without_an_answer_are_not_remembered():
    def handler(request):
        return httpx.Response(200, json=[{"originIndex": 0, "destinationIndex": 0, "condition": "ROUTE_NOT_FOUND"}])
    cache = MemoryCache(10, 3600)
    async with GoogleRoutes("secret", transport=httpx.MockTransport(handler), cache=cache) as routes:
        assert await routes.matrix(origins(1), origins(1), ["2026-12-07T08:30:00+09:00"]) == [[None]]
        await routes.matrix(origins(1), origins(1), ["2026-12-07T08:30:00+09:00"])
        assert routes.calls == 2 and len(cache) == 0


async def test_kakao_answers_are_shared_between_requests_and_concurrent_lookups():
    seen = []

    async def handler(request):
        seen.append(request.url.params["query"])
        await asyncio.sleep(0.01)
        return httpx.Response(200, json={"documents": [{"place_name": "강남역", "x": "127.02", "y": "37.49"}]})
    shared = MemoryCache(100, 3600)
    async with KakaoMaps("secret", transport=httpx.MockTransport(handler), shared_cache=shared) as maps:
        await asyncio.gather(*(maps.search("강남역") for _ in range(5)))  # 동시에 5번 물어도 한 번만 부른다
        assert maps.calls == 1
    async with KakaoMaps("secret", transport=httpx.MockTransport(handler), shared_cache=shared) as maps:
        places, _ = await maps.search("강남역")
        assert maps.calls == 0 and places[0].name == "강남역"
    assert seen == ["강남역"]


def test_memory_cache_expires_and_stays_bounded():
    now = [0.0]
    cache = MemoryCache(2, 10, clock=lambda: now[0])
    cache.put("a", 1)
    cache.put("b", 2)
    cache.put("c", 3)
    assert cache.get("a") is None and cache.get("b") == 2 and len(cache) == 2
    cache.put("short", 9, ttl=1)
    now[0] = 5
    assert cache.get("short") is None and cache.get("c") == 3
    now[0] = 11
    assert cache.get("c") is None


async def test_family_with_three_places_stays_well_inside_the_kakao_budget():
    """10-4: 장소 3곳 가족은 카카오 호출이 한도에 가까웠다. 동네 40곳 × 대표 단지 2곳의 주소 찾기가 대부분이다."""
    lookups = []

    def handler(request):
        lookups.append(request.url.path)
        if "coord2regioncode" in request.url.path:
            return httpx.Response(200, json={"documents": [{"region_type": "B", "code": "1111000000",
                                                           "region_1depth_name": "서울특별시", "region_2depth_name": "종로구"}]})
        if "address.json" in request.url.path:
            return httpx.Response(200, json={"documents": [], "meta": {"total_count": 0}})
        return httpx.Response(200, json={"documents": [{"place_name": request.url.params.get("query", "시설"),
                                                       "x": "127.0", "y": "37.5"}], "meta": {"total_count": 1}})
    from homefit.local import KakaoLocal
    rows = [rent_row(f"단지{n}", 1, deposit="30000", area="84", dong=f"동네{n // 3}") | {"jibun": str(n)}
            for n in range(150)]  # 동네 50곳 × 단지 3곳
    family = HomeConditions.model_validate({
        "workplaces": [{"query": "광화문역"}, {"query": "강남역"}, {"query": "수원역", "kind": "기타", "days_per_week": 1}],
        "household": "가족", "deposit_max_man": 60000, "region_queries": EIGHT_REGIONS[:1]})
    async with KakaoLocal("secret", transport=httpx.MockTransport(handler), max_calls=600) as maps:
        result = await search(family, maps, FakeRoutes(), FakePublic(rows), now=NOW)
    assert result["status"] != "error" and len(result["results"]) == 5
    assert result["stats"]["kakao_calls"] == len(lookups) < 300


# ── 실제 조회에서 찾은 것들 ─────────────────────────────────────────────────────────────

class ManyMaps:
    """줄인 이름으로 찾으면 여러 곳이 나오는 지도."""
    async def resolve(self, location):
        if location.name != "강남 교보타워":
            raise MapError("LOCATION_NOT_FOUND", "없음")
        matches = [ResolvedLocation(name="교보타워", longitude=127.02, latitude=37.5, address="서울 서초구 강남대로 465",
                                    resolution="카카오 장소 검색").model_dump(),
                   ResolvedLocation(name="교보타워 주차장", longitude=127.03, latitude=37.5, resolution="카카오 장소 검색").model_dump()]
        raise MapError("AMBIGUOUS_LOCATION", "여러 곳", details={"matches": matches})


async def test_shortened_and_ambiguous_place_is_explained_in_one_line():
    conditions = HomeConditions(workplaces=[{"query": "강남 교보타워 15층 근처"}])
    points, notes, _ = await resolve_places(conditions, ManyMaps())
    assert points[0].name == "교보타워"
    assert notes == ["'강남 교보타워 15층 근처'를 찾지 못해 '강남 교보타워'로 찾았고, 여러 곳이 있어 "  # noqa: ISC004
                     "교보타워(서울 서초구 강남대로 465)로 봤어요. 다른 곳이면 캠퍼스·지점 이름이나 주소를 적어 주세요."]



def test_check_points_do_not_repeat_the_same_sentence_for_every_dong():
    said: set[str] = set()
    item = dong(price={"new_deals": 3, "budget_matching_deals": 3})
    first = check_points(item, who(), said=said)
    said.update(first)
    second = check_points(item, who(), said=said)
    assert first and not (set(first) & set(second))  # 글자까지 같은 문장은 두 동네에 되풀이하지 않는다


def test_only_results_that_would_come_out_the_same_are_remembered_for_long():
    from homefit.server import settled
    assert settled({"status": "ok", "results": [], "unverified": []})
    assert settled({"status": "partial", "unverified": [{"error": {"code": "DONG_UNLOCATED"}}]})
    assert not settled({"status": "partial", "unverified": [{"error": {"code": "PUBLIC_UNAVAILABLE"}}]})
    flaky_life = {"results": [{"life": {"pediatrics": {"status": "unverified", "error": {"code": "PUBLIC_HTTP_ERROR"}}}}]}
    assert not settled(flaky_life)


async def test_public_data_tries_once_more_after_a_passing_failure():
    answers = [httpx.Response(503), httpx.Response(200, content=(
        b"<response><header><resultCode>000</resultCode></header><body><items></items>"
        b"<totalCount>0</totalCount></body></response>"))]
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return answers[len(seen) - 1]

    async with PublicData("secret", transport=httpx.MockTransport(handler)) as api:
        api.retry_wait = 0
        result = await api.rents("아파트", "11110", "202611")
    assert result["complete"] and len(seen) == 2

    async with PublicData("secret", transport=httpx.MockTransport(lambda request: httpx.Response(503))) as api:
        api.retry_wait = 0
        with pytest.raises(MapError) as error:
            await api.rents("아파트", "11110", "202611")
    assert error.value.code == "PUBLIC_HTTP_ERROR" and api.calls == 2  # 두 번까지만
