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

    async def academy_count(self, longitude, latitude):
        self.academy_calls = getattr(self, "academy_calls", []) + [(longitude, latitude)]
        return {"count": 120, "complete": True, "retrieved_at": NOW.isoformat()}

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
    assert text.startswith("**계약이 적어 참고로 볼 2곳 · 조건을 조금 벗어난 대안 1곳**"), text[:80]
    assert "### 조건을 조금 벗어난 대안" in text and "[매물 지도](" in text
    assert "- 매물 확인: [네이버 부동산 지도](" in text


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
    assert "본가 95분(참고)" in result["report_markdown"]   # 상세의 통근 줄: 상한 없이 시간만 비교한 곳은 (참고)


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


# ---- v0.6.0: 같은 단지에서 통근과 예산을 함께 판단 (C2) ---------------------------------
class TwoComplexPublic(FakePublic):
    async def rents(self, kind, code, month):
        self.calls += 1
        rows = []
        if month == "202611":
            for name, jibun, deposits in (("싼단지", "1", ("35000", "36000")), ("비싼단지", "2", ("60000", "61000"))):
                for deposit in deposits:
                    rows.append({"aptNm": name, "deposit": deposit, "monthlyRent": "0", "excluUseAr": "59",
                                 "contractType": "신규", "umdNm": "가동", "jibun": jibun, "buildYear": "2000"})
        return {"items": rows, "complete": True, "retrieved_at": NOW.isoformat()}


class JibunMaps(FakeMaps):
    async def resolve(self, location):
        self.calls += 1
        jibun = location.name.strip().split()[-1].split("-")[0]
        longitude = 127 + 0.01 * int(jibun) if jibun.isdigit() else 127
        return ResolvedLocation(name=location.name, longitude=longitude, latitude=37.5, resolution="합성 테스트 좌표")


class LongitudeRoutes(FakeRoutes):
    async def matrix(self, origins, destinations, arrivals):
        self.calls += 1
        minutes = {1: 60, 2: 20}
        return [[{"minutes": minutes.get(round((p.longitude - 127) * 100), 30), "duration_seconds": 1200,
                  "arrival_time": arrivals[i]} for i in range(len(destinations))] for p in origins]


def one_place(**extra):
    return HomeConditions(workplaces=[{"label": "남편", "query": "판교역", "max_min": 40}], deal="전세",
                          deposit_max_man=40000, region_queries=["서울 종로구"], **extra)


async def test_commute_fit_needs_a_complex_with_in_budget_deals():
    result = await search(one_place(), JibunMaps(), LongitudeRoutes(), TwoComplexPublic(), now=NOW)
    item = result["results"][0]
    flags = {row["address"][-1]: row.get("commute_basis") for row in item["complexes"] if "commute" in row}
    assert not item["fits"] and any("통근" in miss for miss in item["misses"]), item["misses"]
    assert flags == {"1": True, "2": False}, flags


async def test_commute_basis_is_all_measured_when_no_budget():
    cond = HomeConditions(workplaces=[{"label": "남편", "query": "판교역", "max_min": 40}], deal="전세",
                          region_queries=["서울 종로구"])
    result = await search(cond, JibunMaps(), LongitudeRoutes(), TwoComplexPublic(), now=NOW)
    item = result["results"][0]
    assert all(row.get("commute_basis") for row in item["complexes"] if "commute" in row)
    assert item["fits"]


async def test_report_lists_searched_regions():
    result = await search(one_place(), JibunMaps(), LongitudeRoutes(), TwoComplexPublic(), now=NOW)
    assert "- 조사한 시군구: 종로구" in result["report_markdown"]


async def test_second_ring_opens_when_fits_are_short_even_if_budget_solid_is_full():
    """예산에 맞는 동네가 충분해도 통근까지 맞는 동네가 모자라면 2차로 넓힌다(예전에는 예산만 보고 닫았다)."""
    from homefit.regions import FIRST_RING

    class SlowRoutes(FakeRoutes):
        async def matrix(self, origins, destinations, arrivals):
            self.calls += 1
            return [[{"minutes": 90, "duration_seconds": 5400, "arrival_time": arrivals[i]}
                     for i in range(len(destinations))] for _ in origins]

    cond = HomeConditions(workplaces=[{"label": "남편", "query": "판교역", "max_min": 40}], deal="전세",
                          deposit_max_man=40000, top_k=1)
    result = await search(cond, FakeMaps(), SlowRoutes(), FakePublic(), now=NOW)
    assert result["fits_count"] == 0
    assert result["stats"]["regions"] > FIRST_RING
    assert any("탐색 지역을" in a for a in result["assumptions"])


# ---------------------------------------------------------------------------
# 학군 중시: 반경 1km 입시·교과학원 수 구간
# ---------------------------------------------------------------------------
LONGITUDE_OF = {"A": 127.01, "B": 127.02, "C": 127.03}


class DongMaps(FakeMaps):
    """동네마다 다른 좌표를 줘서 학원 수를 동네별로 다르게 돌려줄 수 있게 한다. 카카오 분류 코드도 적어 둔다."""

    def __init__(self):
        self.codes = []

    async def resolve(self, location):
        self.calls += 1
        name = location.name
        dong = [part for part in name.split() if part.endswith("동")]
        longitude = LONGITUDE_OF[dong[0][0]] if dong else 127.0
        return ResolvedLocation(name=name, longitude=longitude, latitude=37.5, resolution="합성 테스트 좌표")

    async def category(self, center, code, radius, query=None):
        self.codes.append(code)
        return await super().category(center, code, radius, query)


class AcademyPublic(FakePublic):
    def __init__(self, counts=None, failing=()):
        self.counts, self.failing, self.academy_calls = counts or {}, set(failing), []

    async def academy_count(self, longitude, latitude):
        from homefit.kakao import MapError
        self.academy_calls.append(round(longitude, 2))
        if round(longitude, 2) in self.failing:
            raise MapError("PUBLIC_UNAVAILABLE", "공공데이터 API에 연결할 수 없습니다.")
        return {"count": self.counts.get(round(longitude, 2), 120), "complete": True, "retrieved_at": NOW.isoformat()}


def focus_conditions(**extra):
    base = conditions()
    return HomeConditions(**{**base.model_dump(exclude_none=True), "school_focus": True, **extra})


async def test_academy_bands_reorder_fits_inside_the_same_group_and_never_cross_it():
    from homefit.home_search import ACADEMY_RANK_NOTE
    public = AcademyPublic({0.0: 0, 127.01: 250, 127.02: 50, 127.03: 900})
    result = await search(focus_conditions(), DongMaps(), FakeRoutes(), public, now=NOW)
    # 통근 순서는 B, A, C. A(250곳, 200곳 이상)가 B(50곳)보다 앞서고, 안 맞는 C는 900곳이어도 맨 뒤에 둔다.
    assert [r["name"] for r in result["results"]] == ["종로구 A동", "종로구 B동", "종로구 C동"]
    assert [r["fits"] for r in result["results"]] == [True, True, False]
    assert ACADEMY_RANK_NOTE in result["assumptions"]
    assert result["rules_version"] == 8
    life = result["results"][0]["life"]["academy_edu_1km"]
    assert life["count"] == 250 and life["radius_m"] == 1000 and life["status"] == "verified"
    assert "_academy" not in result["results"][0] and "_academy_band" not in result["results"][0]
    # 맞는 동네 둘은 순위를 정하며 셌고, 표시할 안 맞는 동네 하나만 더 센다(풀에서 센 값은 다시 부르지 않는다).
    assert sorted(public.academy_calls) == [127.01, 127.02, 127.03]


def test_academy_band_edges_and_sort_key_keep_tier_and_fit_first():
    from homefit.home_search import Searcher, academy_band
    assert [academy_band(n) for n in (0, 89, 90, 199, 200, 861)] == [2, 2, 1, 1, 0, 0]
    searcher = Searcher(conditions(), [], [], None, None, None, [], None)

    def item(key, fits, strict, band, minutes):
        return {"key": key, "fits": fits, "strict_solid": strict, "evidence": "충분", "miss_score": 0.0 if fits else 3.0,
                "commute": {"남편": minutes, "아내": minutes}, "price": {"median_man": 1000}}
    searcher.academy_bands = {"far": 0, "more": 0, "solid_low": 2, "solid_mid": 1, "solid_top": 0}
    items = [item("far", False, True, 0, 10), item("more", True, False, 0, 20), item("solid_low", True, True, 2, 30),
             item("solid_mid", True, True, 1, 35), item("solid_top", True, True, 0, 38)]
    searcher.sort_items(items)
    # 상한 그대로 맞는 동네(구간 순) → 보증금을 더 내야 맞는 동네 → 안 맞는 동네
    assert [d["key"] for d in items] == ["solid_top", "solid_mid", "solid_low", "more", "far"]


async def test_academy_failure_keeps_commute_order_and_says_so():
    from homefit.home_search import ACADEMY_RANK_NOTE, ACADEMY_SKIP_NOTE
    public = AcademyPublic({127.01: 250, 127.02: 50}, failing=[127.02])
    result = await search(focus_conditions(), DongMaps(), FakeRoutes(), public, now=NOW)
    assert [r["name"] for r in result["results"]] == ["종로구 B동", "종로구 A동", "종로구 C동"]
    assert ACADEMY_SKIP_NOTE in result["assumptions"] and ACADEMY_RANK_NOTE not in result["assumptions"]
    assert result["results"][0]["life"]["academy_edu_1km"]["status"] == "unverified"
    assert "학원 수 확인 못 함" in result["summary_markdown"]


async def test_academy_is_skipped_without_public_call_room():
    from homefit.home_search import ACADEMY_SKIP_NOTE
    public = AcademyPublic({127.01: 250, 127.02: 50})
    public.max_calls = 1   # 호출 한도에 여유가 없으면 풀의 학원 수를 세지 않고 재정렬도 하지 않는다
    result = await search(focus_conditions(), DongMaps(), FakeRoutes(), public, now=NOW)
    assert [r["name"] for r in result["results"]] == ["종로구 B동", "종로구 A동", "종로구 C동"]
    assert ACADEMY_SKIP_NOTE in result["assumptions"]


async def test_single_household_without_school_focus_never_calls_academy_count():
    public = AcademyPublic()
    cond = HomeConditions(workplaces=[{"label": "나", "query": "판교역", "max_min": 40}], deposit_max_man=40000,
                          region_queries=["서울 종로구"])
    maps = DongMaps()

    class OneRoutes(FakeRoutes):
        async def matrix(self, origins, destinations, arrivals):
            return [[{"minutes": 20, "duration_seconds": 1200, "arrival_time": arrivals[0]}] for _ in origins]
    result = await search(cond, maps, OneRoutes(), public, now=NOW)
    assert result["conditions"]["household"] == "1인" and result["results"]
    assert public.academy_calls == [] and all("academy_edu_1km" not in r["life"] for r in result["results"])
    assert "AC5" not in maps.codes


async def test_family_counts_only_the_shown_dongs_and_no_longer_asks_kakao_for_academies():
    from homefit.home_search import ACADEMY_RANK_NOTE
    public = AcademyPublic({127.01: 250, 127.02: 50})
    maps = DongMaps()
    cond = HomeConditions(**{**conditions().model_dump(exclude_none=True), "household": "가족", "area_m2": [59]})
    result = await search(cond, maps, FakeRoutes(), public, now=NOW)
    assert "AC5" not in maps.codes
    assert len(public.academy_calls) == len(result["results"])   # 순위에 쓰지 않으니 표시한 동네만 센다
    assert [r["name"] for r in result["results"]] == ["종로구 B동", "종로구 A동", "종로구 C동"]
    assert ACADEMY_RANK_NOTE not in result["assumptions"]
    assert "학원" not in result["summary_markdown"]   # 학군을 중시하지 않았으면 요약에는 학원 말이 없다(상세 생활 줄에는 있다)
    assert all(r["life"]["academy_edu_1km"]["count"] in (120, 250, 50) for r in result["results"])
    assert "확인 못 함" not in result["summary_markdown"]


def test_uncounted_fit_goes_after_every_counted_fit_when_bands_are_used():
    from homefit.home_search import Searcher
    searcher = Searcher(conditions(), [], [], None, None, None, [], None)

    def item(key, minutes):
        return {"key": key, "fits": True, "strict_solid": True, "evidence": "충분", "miss_score": 0.0,
                "commute": {"남편": minutes, "아내": minutes}, "price": {"median_man": 1000}}
    items = [item("near_uncounted", 5), item("low", 20), item("top", 30)]
    searcher.academy_bands = {"low": 2, "top": 0}
    searcher.sort_items(items)
    assert [d["key"] for d in items] == ["top", "low", "near_uncounted"]
    searcher.academy_bands = {}
    searcher.sort_items(items)
    assert [d["key"] for d in items] == ["near_uncounted", "low", "top"]
