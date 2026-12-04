import json

import httpx
import pytest

from homefit.google_routes import GoogleRoutes
from homefit.kakao import MapError
from homefit.models import ResolvedLocation


def points(n):
    return [ResolvedLocation(name=f"합성지점{i}", longitude=127 + i / 10000, latitude=37.5,
                             resolution="합성 테스트 좌표") for i in range(n)]


async def test_transit_matrix_chunks_at_100_elements_and_uses_arrival_time():
    counts = []
    def handler(request):
        body = json.loads(request.content)
        assert body["travelMode"] == "TRANSIT"
        assert "arrivalTime" in body and "departureTime" not in body
        assert "routingPreference" not in body
        count = len(body["origins"]) * len(body["destinations"])
        assert count <= 100
        counts.append(count)
        # Shuffled response order must be mapped by indices.
        return httpx.Response(200, json=list(reversed([
            {"originIndex": i, "destinationIndex": j, "status": {}, "condition": "ROUTE_EXISTS", "duration": "2100s"}
            for i in range(len(body["origins"])) for j in range(len(body["destinations"]))])))
    async with GoogleRoutes("secret", transport=httpx.MockTransport(handler)) as routes:
        result = await routes.matrix(points(51), points(2), ["2026-12-07T08:30:00+09:00"] * 2)
    assert counts == [100, 2]
    assert len(result) == 51
    assert result[50][1]["minutes"] == 35


async def test_different_arrival_times_are_not_merged_into_one_global_matrix():
    arrivals = []
    def handler(request):
        body = json.loads(request.content)
        arrivals.append(body["arrivalTime"])
        return httpx.Response(200, json=[{"condition": "ROUTE_EXISTS", "duration": "1800s"}])
    async with GoogleRoutes("secret", transport=httpx.MockTransport(handler)) as routes:
        result = await routes.matrix(points(1), points(2), ["2026-12-07T08:30:00+09:00", "2026-12-07T09:00:00+09:00"])
    assert len(arrivals) == 2
    assert all(result[0])


async def test_individual_route_failure_and_missing_elements_remain_unknown():
    def handler(_):
        return httpx.Response(200, json=[{"originIndex": 0, "destinationIndex": 0,
            "condition": "ROUTE_EXISTS", "duration": "0s", "status": {"code": 5}}])
    async with GoogleRoutes("secret", transport=httpx.MockTransport(handler)) as routes:
        result = await routes.matrix(points(2), points(1), ["2026-12-07T08:30:00+09:00"])
    assert result == [[None], [None]]


async def test_element_budget_stops_before_network_request():
    async with GoogleRoutes("secret", max_elements=1,
                            transport=httpx.MockTransport(lambda _: pytest.fail("Network must not be called"))) as routes:
        with pytest.raises(MapError) as error:
            await routes.matrix(points(2), points(1), ["2026-12-07T08:30:00+09:00"])
        assert error.value.code == "GOOGLE_ELEMENT_BUDGET"
