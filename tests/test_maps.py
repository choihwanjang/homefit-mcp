import json

import httpx
import pytest

from homefit.kakao import KakaoMaps, MapError
from homefit.models import Location, ResolvedLocation

POINT = ResolvedLocation(name="테스트 지점", longitude=127.0, latitude=37.5, resolution="합성 테스트 좌표")


@pytest.mark.parametrize("key", ["", "your-key", "여기에_키_입력"])
def test_missing_key_is_not_fake_data(key):
    with pytest.raises(MapError, match="KAKAO_REST_API_KEY"):
        KakaoMaps(key)


async def test_route_seconds_are_not_minutes_and_fastest_route_is_selected():
    def handler(request):
        assert request.headers["Authorization"] == "KakaoAK test-secret"
        assert request.url.params["start_x"] == "127.0"
        return httpx.Response(200, json={"status": "OK", "properties": {"landingURL": "https://map.kakao.com/"},
                                       "routes": [{"properties": {"totalTime": 2401, "transfers": 0}},
                                                  {"properties": {"totalTime": 1800, "transfers": 1}}]})
    async with KakaoMaps("test-secret", transport=httpx.MockTransport(handler)) as maps:
        result = await maps.transit(POINT, POINT)
    assert result["duration_minutes"] == 30
    assert result["duration_seconds"] == 1800
    assert result["transfers"] == 1
    assert result["retrieved_at"]


@pytest.mark.parametrize("payload", [
    {"status": "NO_RESULTS"},
    {"status": "OK", "routes": []},
    {"status": "OK", "routes": [{"properties": {"totalTime": 0, "transfers": 0}}]},
    {"status": "OK", "routes": [{"properties": {"totalTime": "40", "transfers": 0}}]},
])
async def test_unavailable_routes_are_errors_not_zero_minutes(payload):
    async with KakaoMaps("secret", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as maps:
        with pytest.raises(MapError):
            await maps.transit(POINT, POINT)


@pytest.mark.parametrize("status,code", [(401, "MAP_AUTH_ERROR"), (403, "MAP_AUTH_ERROR"), (429, "MAP_QUOTA_EXCEEDED")])
async def test_fatal_errors_stop_and_do_not_echo_provider_body(status, code):
    async with KakaoMaps("private-secret", transport=httpx.MockTransport(
        lambda _: httpx.Response(status, text="private-secret and sensitive body")
    )) as maps:
        with pytest.raises(MapError) as error:
            await maps.search("강남역")
        assert error.value.code == code
        assert error.value.fatal
        assert maps.calls == 1
        assert "private-secret" not in json.dumps(error.value.as_dict())


async def test_request_cache_and_hard_call_budget():
    async with KakaoMaps("secret", max_calls=1, transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"documents": []})
    )) as maps:
        await maps.search("강남역")
        await maps.search("강남역")
        assert maps.calls == 1
        with pytest.raises(MapError) as error:
            await maps.search("여의도역")
        assert error.value.code == "CALL_BUDGET_EXCEEDED"


async def test_ambiguous_place_requires_user_choice():
    def handler(request):
        docs = [] if "address.json" in request.url.path else [
            {"place_name": "같은 이름", "x": "127", "y": "37.5"},
            {"place_name": "같은 이름", "x": "128", "y": "37.5"},
        ]
        return httpx.Response(200, json={"documents": docs})
    async with KakaoMaps("secret", transport=httpx.MockTransport(handler)) as maps:
        with pytest.raises(MapError) as error:
            await maps.resolve(Location(name="같은 이름"))
        assert error.value.code == "AMBIGUOUS_LOCATION"
        assert len(error.value.details["matches"]) == 2


async def test_same_station_with_named_lines_is_resolved_as_one_nearby_cluster():
    def handler(request):
        docs = [] if "address.json" in request.url.path else [
            {"place_name": "판교역 신분당선", "x": "127.111", "y": "37.394"},
            {"place_name": "판교역 경강선", "x": "127.1111", "y": "37.3941"},
        ]
        return httpx.Response(200, json={"documents": docs})
    async with KakaoMaps("secret", transport=httpx.MockTransport(handler)) as maps:
        point = await maps.resolve(Location(name="판교역"))
    assert point.name == "판교역 신분당선"
    assert "동일 역" in point.resolution


async def test_facility_search_discloses_distance_and_filters_outside_radius():
    def handler(request):
        assert request.url.path == "/v2/local/search/category.json"
        return httpx.Response(200, json={"documents": [
            {"place_name": "가까운 마트", "x": "127.001", "y": "37.5", "place_url": "https://place.map.kakao.com/1"},
            {"place_name": "먼 마트", "x": "128", "y": "37.5"},
        ]})
    async with KakaoMaps("secret", transport=httpx.MockTransport(handler)) as maps:
        result = await maps.amenity(POINT, "마트", 800)
    assert len(result["places"]) == 1
    assert result["places"][0]["distance_basis"] == "직선거리"
    assert result["places"][0]["distance_m"] > 0


async def test_auth_rejection_keeps_kakao_reason_without_the_key():
    body = {"errorType": "AccessDeniedError", "message": "ip mismatched! callerIp=203.0.113.7 key=private-secret"}
    async with KakaoMaps("private-secret", transport=httpx.MockTransport(
        lambda _: httpx.Response(401, json=body)
    )) as maps:
        with pytest.raises(MapError) as error:
            await maps.search("강남역")
    detail = error.value.as_dict()
    assert detail["diagnostic"].startswith("kakao HTTP 401 AccessDeniedError ip mismatched! callerIp=203.0.113.7")
    assert "private-secret" not in json.dumps(detail)
    from homefit.report import render_error
    assert "진단 코드: kakao HTTP 401" in render_error(detail)


async def test_address_search_keeps_the_exact_match_among_same_lot_numbers():
    def handler(request):
        if "address.json" in request.url.path:
            return httpx.Response(200, json={"meta": {"total_count": 2}, "documents": [
                {"address_name": "경기 용인시 기흥구 지곡동 570", "x": "127.12", "y": "37.25"},
                {"address_name": "경기 용인시 기흥구 보라동 570", "x": "127.11", "y": "37.26"}]})
        return httpx.Response(200, json={"documents": []})
    async with KakaoMaps("secret", transport=httpx.MockTransport(handler)) as maps:
        point = await maps.resolve(Location(name="경기도 용인시 기흥구 보라동 570"))
    assert (point.longitude, point.latitude) == (127.11, 37.26)
    assert point.address == "경기 용인시 기흥구 보라동 570"


async def test_address_search_without_exact_match_still_falls_back_to_place_search():
    def handler(request):
        if "address.json" in request.url.path:
            return httpx.Response(200, json={"meta": {"total_count": 2}, "documents": [
                {"address_name": "경기 광주시 목현동 300", "x": "127.2", "y": "37.4"},
                {"address_name": "경기 광주시 회덕동 300", "x": "127.3", "y": "37.4"}]})
        return httpx.Response(200, json={"documents": []})
    async with KakaoMaps("secret", transport=httpx.MockTransport(handler)) as maps:
        with pytest.raises(MapError) as error:
            await maps.resolve(Location(name="경기도 광주시 탄벌동 300"))
    assert error.value.code == "LOCATION_NOT_FOUND"


async def test_keyword_near_returns_category_names_and_category_keeps_pageable_count():
    from homefit.local import KakaoLocal

    def handler(request):
        if request.url.path.endswith("keyword.json"):
            assert request.url.params["query"] == "공원" and request.url.params["size"] == "15"
            return httpx.Response(200, json={"meta": {"total_count": 40, "pageable_count": 40}, "documents": [
                {"place_name": "한신어린이공원", "category_name": "여행 > 공원 > 도시근린공원", "x": "127.001", "y": "37.5"},
                {"place_name": "공원부동산", "category_name": "서비스,산업 > 부동산", "x": "127.001", "y": "37.5"}]})
        return httpx.Response(200, json={"meta": {"total_count": 815, "pageable_count": 45}, "documents": []})
    async with KakaoLocal("secret", transport=httpx.MockTransport(handler)) as maps:
        found = await maps.keyword_near(POINT, "공원", 1000)
        assert found["count"] == 40 and found["places"][0]["category_name"].startswith("여행 > 공원")
        category = await maps.category(POINT, "FD6", 500)
        assert category["count"] == 815 and category["pageable_count"] == 45
