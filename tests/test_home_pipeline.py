from datetime import datetime

from homefit.conditions import KST, HomeConditions
from homefit.home_search import search
from homefit.models import ResolvedLocation

NOW = datetime(2026, 12, 4, 22, tzinfo=KST)


class FakeMaps:
    calls = 0

    async def resolve(self, location):
        self.calls += 1
        return ResolvedLocation(name=location.name, longitude=127, latitude=37.5,
                                resolution="합성 테스트 좌표")

    async def region(self, point):
        self.calls += 1
        return {"code": "11110", "name": "서울특별시 종로구", "sido": "서울특별시", "sigungu": "종로구"}

    async def category(self, center, code, radius):
        self.calls += 1
        return {"status": "verified", "count": 0, "places": []}


class FakePublic:
    calls = 0
    cache_hits = 0

    async def rents(self, kind, code, month):
        self.calls += 1
        # Only one month has synthetic contracts; other months are legitimately empty.
        rows = []
        if month == "202611":
            for name, deposit in (("단지A", "35000"), ("단지B", "36000"), ("단지C", "42000")):
                rows.append({"aptNm": name, "deposit": deposit, "monthlyRent": "0", "excluUseAr": "59",
                             "contractType": "신규", "umdNm": "테스트동", "jibun": name[-1], "buildYear": "2000"})
        return {"items": rows, "complete": True, "retrieved_at": NOW.isoformat()}

    async def stores(self, *args):
        self.calls += 1
        return {"items": [], "complete": True, "retrieved_at": NOW.isoformat()}


class FakeRoutes:
    calls = 0
    elements = 0

    async def matrix(self, origins, destinations, arrivals):
        self.calls += 1
        self.elements += len(origins) * len(destinations)
        data = {"A": (30, 35), "B": (35, 20), "C": (42, 25)}
        # Origin display name is the geocoded address, which ends in synthetic A/B/C jibun.
        return [[{"minutes": mins, "duration_seconds": mins * 60, "arrival_time": arrivals[i]}
                 for i, mins in enumerate(data[p.name[-1]])] for p in origins]


def conditions(priority="both"):
    return HomeConditions(workplaces=[{"label": "남편", "query": "판교역", "max_min": 40},
                                      {"label": "아내", "query": "여의도역", "max_min": 40}],
        deposit_max_man=40000, region_queries=["서울 종로구"], priority=priority)


async def test_whole_pipeline_validates_prices_routes_and_near_miss():
    result = await search(conditions(), FakeMaps(), FakeRoutes(), FakePublic(), now=NOW)
    assert result["status"] == "ok"
    assert [r["name"] for r in result["results"]] == ["단지A", "단지B"]
    assert result["near_miss"][0]["name"] == "단지C"
    assert len(result["near_miss"][0]["why"]) == 2  # budget AND commute overage
    assert result["stats"]["google_elements"] == 6
    assert result["months"] == ["202609", "202610", "202611"]
    assert result["results"][0]["life"]["stores_500m"]["counts"]["빵"] == 0


async def test_priority_changes_order_without_changing_verified_numbers():
    result = await search(conditions("favor:아내"), FakeMaps(), FakeRoutes(), FakePublic(), now=NOW)
    assert [r["name"] for r in result["results"]] == ["단지B", "단지A"]
    assert result["results"][0]["commute"] == {"남편": 35, "아내": 20}


async def test_no_route_does_not_become_a_zero_minute_match():
    class MissingRoutes(FakeRoutes):
        async def matrix(self, origins, destinations, arrivals):
            return [[None, None] for _ in origins]
    result = await search(conditions(), FakeMaps(), MissingRoutes(), FakePublic(), now=NOW)
    assert not result["results"]
    assert not result["near_miss"]
    assert len(result["unverified"]) == 3


async def test_search_cap_is_explicit_and_never_claims_exhaustiveness():
    result = await search(conditions(), FakeMaps(), FakeRoutes(), FakePublic(), now=NOW, max_complexes=1)
    assert result["coverage"]["bounded_search"]
    assert result["stats"]["routed"] == 1
