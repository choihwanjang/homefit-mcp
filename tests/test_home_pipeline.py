import re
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
    assert result["rules_version"] == 12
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


# ---------------------------------------------------------------------------
# v0.9.0 학원 상대 구간: 90곳 미만 동네끼리 가장 많은 곳의 절반으로 나눈다
# ---------------------------------------------------------------------------
def test_academy_bands_for_splits_the_low_group_by_half_of_the_top():
    from homefit.home_search import ACADEMY_UNCOUNTED, academy_bands_for
    counts = {"a": 67, "b": 9, "c": 60, "d": 31, "e": 67}
    bands, cut = academy_bands_for(counts)
    assert [bands[k] for k in "abcde"] == [2, 3, 2, 3, 2] and cut == 34
    bands, cut = academy_bands_for({"a": 19, "b": 5})
    assert bands == {"a": 2, "b": 2} and cut is None   # 가장 많은 곳이 20곳 미만이면 나누지 않는다
    bands, cut = academy_bands_for({"a": 861, "b": 67, "c": 9})
    assert [bands[k] for k in "abc"] == [0, 2, 3] and cut == 34   # 절대 구간이 항상 먼저
    bands, cut = academy_bands_for({"a": 40, "b": 40})
    assert bands == {"a": 2, "b": 2} and cut == 20   # 동률은 모두 앞쪽
    bands, cut = academy_bands_for({"a": 67})
    assert bands == {"a": 2} and cut is None   # 한 곳뿐이면 나누지 않는다
    assert academy_bands_for({}) == ({}, None) and ACADEMY_UNCOUNTED == 4


def test_uncounted_goes_after_the_relative_low_band_and_cost_goal_ignores_bands():
    from homefit.home_search import Searcher, academy_bands_for
    searcher = Searcher(conditions(), [], [], None, None, None, [], None)

    def item(key, minutes):
        return {"key": key, "fits": True, "strict_solid": True, "evidence": "충분", "miss_score": 0.0,
                "commute": {"남편": minutes, "아내": minutes}, "price": {"median_man": 1000}}
    # 통근이 짧은 순서: 수원(67)·판교(9)·성남(60)·용인(31)·미집계. 판교의 9곳은 같은 구간(90곳 미만)이라도 뒤로 간다.
    items = [item("suwon", 10), item("pangyo", 15), item("seongnam", 20), item("yongin", 25), item("none", 30)]
    searcher.academy_bands, searcher.academy_cut = academy_bands_for({"suwon": 67, "pangyo": 9, "seongnam": 60, "yongin": 31})
    searcher.sort_items(items)
    assert [d["key"] for d in items] == ["suwon", "seongnam", "pangyo", "yongin", "none"]
    cost = Searcher(HomeConditions(**{**conditions().model_dump(exclude_none=True), "school_focus": True,
                                      "ranking_goal": "cost"}), [], [], None, None, None, [], None)
    cost.academy_bands = searcher.academy_bands
    before = sorted(items, key=lambda d: d["commute"]["남편"])
    cost.sort_items(before)
    assert [d["key"] for d in before] == ["suwon", "pangyo", "seongnam", "yongin", "none"]   # 비용 우선은 구간을 쓰지 않는다


async def test_relative_band_reorders_low_dongs_and_is_reported():
    from homefit.brief import ACADEMY_RANK_SHORT_REL
    from homefit.home_search import ACADEMY_RANK_NOTE
    # 통근 순서는 B, A. 둘 다 90곳 미만이고 가장 많은 곳이 67곳이라 절반(34곳) 미만인 B(20곳)가 A(67곳)보다 뒤로 간다.
    public = AcademyPublic({127.01: 67, 127.02: 20})
    result = await search(focus_conditions(), DongMaps(), FakeRoutes(), public, now=NOW)
    assert [r["name"] for r in result["results"]][:2] == ["종로구 A동", "종로구 B동"]
    assert ACADEMY_RANK_NOTE in result["assumptions"]
    assert result["academy_rank"]["relative_min"] == 34 and result["academy_rank"]["state"] == "ranked"
    assert ACADEMY_RANK_SHORT_REL.format(cut=34) in result["summary_markdown"]
    assert "절반(34곳) 이상" in result["summary_markdown"]


async def test_academy_rank_has_no_relative_min_without_split_or_focus():
    public = AcademyPublic({127.01: 19, 127.02: 5})
    result = await search(focus_conditions(), DongMaps(), FakeRoutes(), public, now=NOW)
    assert result["academy_rank"]["relative_min"] is None and result["academy_rank"]["uncounted"] == 0
    plain = await search(conditions(), DongMaps(), FakeRoutes(), AcademyPublic(), now=NOW)
    assert plain["academy_rank"] == {"relative_min": None}
    cost = await search(focus_conditions(ranking_goal="cost"), DongMaps(), FakeRoutes(), AcademyPublic({127.01: 67, 127.02: 20}),
                        now=NOW)
    base = await search(focus_conditions(ranking_goal="cost", school_focus=None), DongMaps(), FakeRoutes(), AcademyPublic(), now=NOW)
    assert [r["name"] for r in cost["results"]] == [r["name"] for r in base["results"]]   # 비용 우선이면 순서가 같다


# ---------------------------------------------------------------------------
# v0.9.0 확장: 말한 시설을 가구와 무관하게 센다(표시 전용)
# ---------------------------------------------------------------------------
class AmenityMaps(FakeMaps):
    """카카오 분류 호출을 (코드, 검색어)로 적고, 코드별 개수·치명적 오류를 정할 수 있다."""

    def __init__(self, counts=None, fatal_codes=()):
        self.log, self.counts, self.fatal_codes = [], counts or {}, set(fatal_codes)

    async def category(self, center, code, radius, query=None):
        from homefit.kakao import MapError
        self.log.append((code, query))
        if code in self.fatal_codes:
            raise MapError("MAP_QUOTA_EXCEEDED", "카카오 API 호출 한도에 도달했습니다.", fatal=True)
        return {"status": "verified", "count": self.counts.get(code, 0), "places": [], "radius_m": radius,
                "pageable_count": 45, "retrieved_at": NOW.isoformat()}

    async def keyword_near(self, point, query, radius):
        self.log.append(("KW", query))
        return {"status": "verified", "count": 3, "radius_m": radius, "retrieved_at": NOW.isoformat(),
                "places": [{"name": "가", "category_name": "여행 > 공원"}, {"name": "공원부동산", "category_name": "부동산"},
                           {"name": "나", "category_name": "여행 > 공원 > 도시근린공원"}]}


def solo(amenities=None):
    """1인가구: 편의점·약국을 기본으로 조회하는 조건."""
    base = conditions().model_dump(exclude_none=True)
    return HomeConditions(**{**base, "household": "1인", **({"amenities": amenities} if amenities else {})})


def with_amenities(amenities, household=None):
    base = conditions().model_dump(exclude_none=True)
    return HomeConditions(**{**base, "amenities": amenities, **({"household": household} if household else {})})


async def test_family_named_amenities_add_two_kakao_calls_per_shown_dong_and_never_change_the_order():
    plain_maps, named_maps = AmenityMaps(), AmenityMaps({"PM9": 4, "CS2": 9})
    family = {"household": "가족"}
    plain = await search(HomeConditions(**{**conditions().model_dump(exclude_none=True), **family}), plain_maps,
                         FakeRoutes(), FakePublic(), now=NOW)
    named = await search(with_amenities(["약국", "편의점"], "가족"), named_maps, FakeRoutes(), FakePublic(), now=NOW)
    assert [r["name"] for r in named["results"]] == [r["name"] for r in plain["results"]]
    shown = len(named["results"])
    assert len(named_maps.log) - len(plain_maps.log) == 2 * shown
    for item in named["results"]:
        got = item["life"]["named"]
        assert got["약국"]["count"] == 4 and got["약국"]["radius_m"] == 1000 and got["약국"]["basis"] == "map"
        assert got["편의점"]["count"] == 9 and got["편의점"]["at_least"] is False and got["편의점"]["reused"] is None
    assert all("named" not in item["life"] for item in plain["results"])


async def test_one_person_named_amenity_reuses_the_default_lookup_and_shops_cost_no_call():
    base_maps = AmenityMaps({"CS2": 6})
    await search(solo(), base_maps, FakeRoutes(), FakePublic(), now=NOW)
    maps, public = AmenityMaps({"CS2": 6}), FakePublic()
    result = await search(solo(["편의점", "빨래방", "미용실"]), maps, FakeRoutes(), public, now=NOW)
    assert maps.log == base_maps.log   # 편의점은 옮겨 쓰고 가게형(빨래방·미용실)은 이미 받은 상가 행에서 센다
    named = result["results"][0]["life"]["named"]
    assert named["편의점"]["count"] == 6 and named["편의점"]["reused"] == "convenience_500m"
    assert named["빨래방"]["basis"] == "shop" and named["빨래방"]["count"] == 0 and named["미용실"]["count"] == 0
    assert named["빨래방"]["radius_m"] == 500


async def test_kw_amenity_counts_only_matching_category_names_and_says_at_least_when_more_exist():
    maps = AmenityMaps()
    result = await search(with_amenities(["공원"]), maps, FakeRoutes(), FakePublic(), now=NOW)
    park = result["results"][0]["life"]["named"]["공원"]
    assert park["count"] == 2 and park["at_least"] is False and park["radius_m"] == 1000   # 공원부동산은 센 곳에서 빠진다
    assert ("KW", "공원") in maps.log


async def test_fatal_error_inside_named_lookup_keeps_the_search_and_skips_the_rest():
    maps = AmenityMaps(fatal_codes={"CE7"})
    result = await search(solo(["카페", "병원"]), maps, FakeRoutes(), FakePublic(), now=NOW)
    assert result["status"] in ("ok", "partial") and result["results"]
    for item in result["results"]:
        named = item["life"]["named"]
        assert named["카페"]["status"] == "unverified" and named["병원"]["status"] == "unverified"
    assert not any(code == "HP8" for code, _ in maps.log)   # 첫 치명적 오류 뒤 남은 말한 시설 호출은 건너뛴다


# ---------------------------------------------------------------------------
# v0.9.1 학원 수 견고성: 일부 실패(partial), 다시 세기, 호출 상한, 시간 상한, 대치동 회귀
# ---------------------------------------------------------------------------
def dong_no(text):
    return int(re.search(r"X(\d\d)동", text).group(1))


class ManyMaps(DongMaps):
    """동네 X01동, X02동 ...마다 좌표(경도 127.00 + 0.01 x 번호)를 다르게 준다."""

    async def resolve(self, location):
        self.calls += 1
        found = re.search(r"X(\d\d)동", location.name)
        longitude = round(127 + 0.01 * int(found.group(1)), 2) if found else 127.0
        return ResolvedLocation(name=location.name, longitude=longitude, latitude=37.5, resolution="합성 테스트 좌표")


class ManyRoutes(FakeRoutes):
    """번호가 클수록 통근이 길다(10분 + 번호 / 11분 + 번호). 모든 동네가 45분 상한 안이다."""

    async def matrix(self, origins, destinations, arrivals):
        self.calls += 1
        self.elements += len(origins) * len(destinations)
        return [[{"minutes": base + dong_no(p.name), "duration_seconds": (base + dong_no(p.name)) * 60,
                  "arrival_time": arrivals[i]} for i, base in enumerate((10, 11))] for p in origins]


class ManyPublic(AcademyPublic):
    def __init__(self, dongs, counts=None, failing=(), cached=()):
        super().__init__(counts, failing)
        self.dongs, self.cached, self.first_calls = dongs, set(cached), None

    async def rents(self, kind, code, month):
        self.calls += 1
        rows = []
        if month == "202611":
            for n in range(1, self.dongs + 1):
                for k in range(3):
                    rows.append({"aptNm": f"단지{n}-{k}", "deposit": str(30000 + k * 500), "monthlyRent": "0",
                                 "excluUseAr": "59", "contractType": "신규", "umdNm": f"X{n:02d}동",
                                 "jibun": str(k + 1), "buildYear": "2000"})
        return {"items": rows, "complete": True, "retrieved_at": NOW.isoformat()}

    def academy_cached(self, longitude, latitude):
        return {"count": 1} if round(longitude, 2) in self.cached else None

    async def academy_count(self, longitude, latitude):
        if self.first_calls is None:
            self.first_calls = self.calls
        self.calls += 1
        return await super().academy_count(longitude, latitude)


def many_conditions(**extra):
    return HomeConditions(workplaces=[{"label": "남편", "query": "판교역", "max_min": 45},
                                      {"label": "아내", "query": "여의도역", "max_min": 45}],
                          deposit_max_man=40000, region_queries=["서울 종로구"], school_focus=True, **extra)


async def run_many(public, **extra):
    return await search(many_conditions(**extra), ManyMaps(), ManyRoutes(), public, now=NOW,
                        max_geocode_dongs=80, max_routed_dongs=80)


def order_of(result):
    return [dong_no(r["name"]) for r in result["results"]]


def lon(n):
    return round(127 + 0.01 * n, 2)


async def test_one_failure_in_a_pool_of_six_ranks_the_rest_and_puts_the_failed_one_last():
    from homefit.brief import ACADEMY_PARTIAL_NOTE
    from homefit.home_search import ACADEMY_RANK_NOTE
    public = ManyPublic(6, failing=[lon(1)])   # 통근이 가장 짧은 X01동만 계속 실패한다
    result = await run_many(public, top_k=6)
    assert order_of(result) == [2, 3, 4, 5, 6, 1]
    rank = result["academy_rank"]
    assert rank["state"] == "partial" and rank["uncounted"] == 1 and rank["reason"] == "PUBLIC_UNAVAILABLE"
    assert result["degraded"] == [{"part": "academy", "code": "PUBLIC_UNAVAILABLE", "count": 1}]
    assert ACADEMY_RANK_NOTE in result["assumptions"] and ACADEMY_PARTIAL_NOTE.format(n=1) in result["assumptions"]
    assert "학원 수를 확인하지 못한 1곳은 그 뒤에 뒀어요." in result["summary_markdown"]
    assert public.academy_calls.count(lon(1)) == 2   # 묶음 1회 + 다시 세기 1회, 그 뒤 단계에서는 다시 부르지 않는다


async def test_a_failure_that_succeeds_on_the_retry_is_ranked_without_degraded():
    from homefit.kakao import MapError

    class FlakyOnce(ManyPublic):
        async def academy_count(self, longitude, latitude):
            if round(longitude, 2) == lon(1) and self.academy_calls.count(lon(1)) == 0:
                self.academy_calls.append(lon(1))
                raise MapError("PUBLIC_HTTP_ERROR", "x", details={"http_status": 429})
            return await super().academy_count(longitude, latitude)
    public = FlakyOnce(6, counts={lon(1): 500})
    result = await run_many(public, top_k=6)
    assert result["academy_rank"]["state"] == "ranked" and result["academy_rank"]["uncounted"] == 0
    assert result["degraded"] == [] and order_of(result)[0] == 1   # 500곳이라 맨 앞


async def test_a_dong_that_comes_17th_by_commute_with_250_academies_is_kept_and_first():
    counts = {lon(n): 50 for n in range(1, 21)}
    counts[lon(17)] = 250
    result = await run_many(ManyPublic(20, counts=counts), top_k=5)
    assert result["academy_rank"]["state"] == "ranked"
    assert order_of(result)[0] == 17 and result["results"][0]["life"]["academy_edu_1km"]["count"] == 250


async def test_cached_dongs_do_not_count_toward_the_24_new_call_cap():
    from homefit.home_search import ACADEMY_NEW_CALLS_MAX
    assert ACADEMY_NEW_CALLS_MAX == 24
    bare = ManyPublic(30)
    await run_many(bare, top_k=5)
    assert len(set(bare.academy_calls)) == 24   # 새 호출은 통근 순 24곳까지
    cached = ManyPublic(30, cached={lon(n) for n in range(1, 7)})
    await run_many(cached, top_k=5)
    assert len(set(cached.academy_calls)) == 30   # 캐시에 있는 6곳은 상한 밖이라 모두 들었다


async def test_stage_time_limit_stops_calls_and_says_why(monkeypatch):
    from homefit import home_search
    monkeypatch.setattr(home_search, "ACADEMY_STAGE_SECONDS", -1)
    public = ManyPublic(6)
    result = await run_many(public, top_k=6)
    assert public.academy_calls == [] and order_of(result) == [1, 2, 3, 4, 5, 6]
    assert result["academy_rank"]["state"] == "skipped" and result["academy_rank"]["reason"] == "ACADEMY_DEADLINE"
    assert result["degraded"][0]["code"] == "ACADEMY_DEADLINE" and result["degraded"][0]["count"] == 6


async def test_no_room_counts_as_many_dongs_as_fit_and_puts_the_rest_last():
    probe = ManyPublic(6)
    await run_many(probe, top_k=6)
    public = ManyPublic(6)
    public.max_calls = probe.first_calls + 40 + 5.25   # 예비 40회를 남기면 4곳만 더 센다(호출마다 1.3회분 여유를 둔다)
    result = await run_many(public, top_k=6)
    assert len(public.academy_calls) == 4
    assert result["academy_rank"]["state"] == "partial" and result["academy_rank"]["reason"] == "NO_ROOM"
    assert order_of(result)[-2:] == [5, 6] and result["academy_rank"]["uncounted"] == 2
    assert result["degraded"] == [{"part": "academy", "code": "NO_ROOM", "count": 2}]


async def test_too_many_failures_keep_commute_order_with_a_diagnostic_reason():
    ranked = await run_many(ManyPublic(6, failing=[lon(1), lon(2)]), top_k=6)   # 2곳 x 3 = 6 <= 6이라 순위는 매긴다
    assert ranked["academy_rank"]["state"] == "partial"
    result = await run_many(ManyPublic(6, failing=[lon(1), lon(2), lon(3)]), top_k=6)   # 3곳 x 3 > 6이면 통근 순 그대로
    assert result["academy_rank"]["state"] == "skipped" and order_of(result) == [1, 2, 3, 4, 5, 6]
    assert "진단 코드: PUBLIC_UNAVAILABLE)" in result["summary_markdown"]
    for code in (result["academy_rank"]["reason"], result["degraded"][0]["code"]):
        assert re.fullmatch(r"[A-Za-z0-9_:]+", code)


def test_academy_reason_codes_carry_only_status_or_class_name():
    from homefit.home_search import academy_reason
    secret = {"code": "PUBLIC_HTTP_ERROR", "message": "m http://x?serviceKey=SECRET", "http_status": 429}
    assert academy_reason({"error": secret}) == "PUBLIC_HTTP_ERROR:429"
    assert academy_reason({"error": {"code": "PUBLIC_UNAVAILABLE", "error_class": "ReadTimeout"}}) == "PUBLIC_UNAVAILABLE:ReadTimeout"
    assert academy_reason({"error": {"code": "PUBLIC_CALL_BUDGET"}}) == "PUBLIC_CALL_BUDGET"
    assert academy_reason({}) == "UNKNOWN"


def test_degraded_parts_use_the_last_stage_then_fall_back_to_the_first_stage():
    from homefit.home_search import degraded_parts
    first = {"state": "skipped", "uncounted": 12, "reason": "ACADEMY_DEADLINE"}
    last = {"state": "ranked", "uncounted": 0, "reason": None}
    assert degraded_parts(last, first) == [{"part": "academy", "code": "ACADEMY_DEADLINE", "count": 12}]
    assert degraded_parts({"state": "partial", "uncounted": 1, "reason": "NO_ROOM"}, first)[0]["code"] == "NO_ROOM"
    assert degraded_parts(last, {"state": "ranked", "uncounted": 0, "reason": None}) == [] and degraded_parts(None) == []
