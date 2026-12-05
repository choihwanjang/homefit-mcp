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

    async def category(self, center, code, radius, query=None):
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
                             "contractType": "신규", "umdNm": f"{name[-1]}동", "jibun": "1", "buildYear": "2000"})
        return {"items": rows, "complete": True, "retrieved_at": NOW.isoformat()}

    async def stores(self, *args):
        self.calls += 1
        return {"items": [], "complete": True, "retrieved_at": NOW.isoformat()}

    async def hospitals(self, *args):
        self.calls += 1
        return {"items": [], "complete": True, "retrieved_at": NOW.isoformat()}


class FakeRoutes:
    calls = 0
    elements = 0

    async def matrix(self, origins, destinations, arrivals):
        self.calls += 1
        self.elements += len(origins) * len(destinations)
        data = {"A": (30, 35), "B": (35, 20), "C": (42, 25)}
        return [[{"minutes": mins, "duration_seconds": mins * 60, "arrival_time": arrivals[i]}
                 for i, mins in enumerate(data[letter(p)])] for p in origins]


def letter(point):
    """동네 중심 이름 '서울특별시 종로구 A동 중심'에서 A를 꺼낸다."""
    return [part for part in point.name.split() if part.endswith("동")][0][0]  # noqa: RUF015


def conditions(priority="both"):
    return HomeConditions(workplaces=[{"label": "남편", "query": "판교역", "max_min": 40},
                                      {"label": "아내", "query": "여의도역", "max_min": 40}],
        deposit_max_man=40000, region_queries=["서울 종로구"], priority=priority)


async def test_whole_pipeline_ranks_dongs_and_keeps_best_effort_misses():
    result = await search(conditions(), FakeMaps(), FakeRoutes(), FakePublic(), now=NOW)
    names = [r["name"] for r in result["results"]]
    # A·B는 모두 맞고(최장 35분 동률 → 주간 평균이 짧은 B 먼저), C는 예산·통근이 넘지만 최선 후보로 남는다.
    assert names == ["종로구 B동", "종로구 A동", "종로구 C동"]
    assert result["fits_count"] == 2
    c = result["results"][2]
    assert not c["fits"] and c["misses"] == ["남편 통근 2분 초과", "예산 안 계약이 적음(싼 쪽 1/4 시세가 예산보다 5% 높음)"]
    # 동네 3곳 × 장소 2곳. 동네마다 대표 단지가 1곳뿐이라 2단계에서 더 잴 단지가 없다.
    assert result["stats"]["google_elements"] == 6
    assert result["months"] == ["202609", "202610", "202611"]
    assert result["results"][0]["life"]["stores_500m"]["counts"]["빵"] == 0
    text = result["report_markdown"]
    title = [line for line in text.splitlines() if line.startswith("## 추천 동네")]
    assert title and "가장 가까운 1곳" in title[0], title
    assert "네이버 부동산 지도에서 이 동네 보기" in text


async def test_priority_changes_order_without_changing_verified_numbers():
    result = await search(conditions("favor:남편"), FakeMaps(), FakeRoutes(), FakePublic(), now=NOW)
    assert [r["name"] for r in result["results"]][:2] == ["종로구 A동", "종로구 B동"]
    assert result["results"][0]["commute"] == {"남편": 30, "아내": 35}


async def test_no_route_does_not_become_a_zero_minute_match():
    class MissingRoutes(FakeRoutes):
        async def matrix(self, origins, destinations, arrivals):
            return [[None, None] for _ in origins]
    result = await search(conditions(), FakeMaps(), MissingRoutes(), FakePublic(), now=NOW)
    assert not result["results"]
    assert len(result["unverified"]) == 3


async def test_route_cap_is_explicit():
    result = await search(conditions(), FakeMaps(), FakeRoutes(), FakePublic(), now=NOW, max_routed_dongs=1)
    assert result["coverage"]["bounded_search"]
    assert result["stats"]["routed"] == 1


async def test_rare_place_is_compared_but_never_rejects():
    """주 1회 가는 본가는 상한을 넘어도 '안 맞는 점'이 되지 않는다."""
    class ThreeRoutes(FakeRoutes):
        async def matrix(self, origins, destinations, arrivals):
            self.calls += 1
            self.elements += len(origins) * len(destinations)
            data = {"A": (30, 35, 90), "B": (35, 20, 95), "C": (42, 25, 70)}
            return [[{"minutes": m, "duration_seconds": m * 60, "arrival_time": arrivals[i]}
                     for i, m in enumerate(data[letter(p)])] for p in origins]
    cond = HomeConditions(workplaces=[{"label": "남편", "query": "판교역", "max_min": 40},
                                      {"label": "아내", "query": "여의도역", "max_min": 40},
                                      {"label": "본가", "query": "수원역", "kind": "기타", "days_per_week": 1}],
                          deposit_max_man=40000, region_queries=["서울 종로구"])
    result = await search(cond, FakeMaps(), ThreeRoutes(), FakePublic(), now=NOW)
    assert [r["name"] for r in result["results"]][:2] == ["종로구 B동", "종로구 A동"]
    assert all("본가" not in " ".join(r["misses"]) for r in result["results"])
    assert any("본가: 주 1회라 상한 없이" in a for a in result["assumptions"])
    assert "본가 이동(대중교통·주1회·참고)" in result["report_markdown"]


async def test_ambiguous_place_picks_the_candidate_near_the_other_place():
    from homefit.home_search import resolve_places
    from homefit.kakao import MapError
    from homefit.models import ResolvedLocation
    seoul = ResolvedLocation(name="건국대학교 서울캠퍼스", longitude=127.08, latitude=37.54, address="서울 광진구", resolution="카카오 장소 검색")
    chungju = ResolvedLocation(name="건국대학교 글로컬캠퍼스", longitude=127.93, latitude=36.97, address="충북 충주시", resolution="카카오 장소 검색")

    class Maps:
        async def resolve(self, location):
            if location.name == "건국대학교":
                raise MapError("AMBIGUOUS_LOCATION", "여러 지점",
                               details={"matches": [chungju.model_dump(), seoul.model_dump()]})
            return ResolvedLocation(name="논현역", longitude=127.02, latitude=37.51, resolution="카카오 장소 검색")

    conditions = HomeConditions(workplaces=[{"query": "건국대학교", "kind": "학교"}, {"query": "논현역"}])
    points, notes, _ = await resolve_places(conditions, Maps())
    assert points[0].name == "건국대학교 서울캠퍼스"
    assert "건국대학교 서울캠퍼스(서울 광진구)로 봤어요" in notes[0]
