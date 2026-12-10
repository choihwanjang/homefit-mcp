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
    assert result["rules_version"] == 16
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
    assert "200곳 이상 → 90곳 이상 → 34곳 이상 → 그 밖" in result["summary_markdown"]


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


# ---- v0.10.0 역 이름 먼저 찾기 -----------------------------------------------------
def station_doc(name, lon, lat):
    return ResolvedLocation(name=name, longitude=lon, latitude=lat, address="서울", resolution="카카오 장소 검색")


class StationMaps:
    def __init__(self, stations=None):
        self.stations = stations or {}
        self.station_calls, self.resolve_calls = [], []

    async def station(self, name):
        self.station_calls.append(name)
        return self.stations.get(name, [])

    async def resolve(self, location):
        self.resolve_calls.append(location.name)
        return ResolvedLocation(name=location.name, longitude=127.0, latitude=37.5, resolution="카카오 장소 검색")


async def test_bare_name_resolves_to_the_station_first():
    from homefit.home_search import resolve_places
    maps = StationMaps({"군자": [station_doc("군자역", 127.0795, 37.5571), station_doc("군자역", 127.0797, 37.5572)]})
    cond = HomeConditions(workplaces=[{"query": "군자", "label": "상욱"}, {"query": "강남역"}])
    points, notes, _ = await resolve_places(cond, maps)
    assert points[0].name == "군자역" and maps.station_calls == ["군자"]   # '강남역'은 역으로 끝나 부르지 않는다
    assert maps.resolve_calls == ["강남역"]
    assert "'군자'는 군자역으로 봤어요. 다른 곳이면 건물 이름이나 주소를 적어 주세요." in notes


async def test_station_lookup_is_skipped_for_schools_and_falls_back_when_empty():
    from homefit.home_search import resolve_places
    maps = StationMaps({"건국대학교": [station_doc("건국대학교역", 127.0, 37.5)]})
    cond = HomeConditions(workplaces=[{"query": "건국대학교", "kind": "학교"}, {"query": "판교"}, {"query": "서울 강남"}])
    _points, notes, _ = await resolve_places(cond, maps)
    assert maps.station_calls == ["판교"]                 # 학교와 띄어쓴 이름은 부르지 않는다
    assert maps.resolve_calls == ["건국대학교", "판교", "서울 강남"]
    assert not any("역으로 봤어요" in note for note in notes)


async def test_same_named_stations_far_apart_use_the_candidate_near_the_other_place():
    from homefit.home_search import resolve_places
    near, far = station_doc("신촌역", 127.0, 37.5), station_doc("신촌역", 128.5, 35.9)
    maps = StationMaps({"신촌": [far, near]})
    cond = HomeConditions(workplaces=[{"query": "신촌"}, {"query": "강남역"}])
    points, notes, _ = await resolve_places(cond, maps)
    assert points[0].longitude == 127.0
    assert "'신촌'은 여러 곳이 있어" in notes[0]


async def test_maps_without_station_keep_the_old_flow():
    from homefit.home_search import resolve_places
    cond = HomeConditions(workplaces=[{"query": "군자"}])
    points, notes, _ = await resolve_places(cond, FakeMaps())
    assert points[0].name == "군자" and not notes


# ---- v0.10.1 통근 순위값: 최장과 주 횟수 평균을 반씩, 2단계 여유 -----------------------------------
def _cond(spec, priority="both", ranking_goal=None):
    """spec: [(라벨, 주 횟수, 상한 있음)]. 순위 함수만 쓰는 가벼운 조건."""
    from types import SimpleNamespace
    places = [SimpleNamespace(label=label, hard_limit=hard, max_min=60 if hard else None, days_per_week=days, weight=days,
                         people=None, riders=1, trips=days)
              for label, days, hard in spec]
    return SimpleNamespace(workplaces=places, priority=priority, ranking_goal=ranking_goal)


def _dong(key, minutes, **extra):
    item = {"key": key, "commute": minutes, "price": {"median_man": 80}, "fits": True, "miss_score": 0.0,
            "evidence": "충분", "strict_solid": True}
    item.update(extra)
    return item


TWELVE = {"논현": (24, 20, 18), "잠실": (29, 18, 26), "반포": (30, 15, 24), "신당": (30, 28, 17),
          "행당": (18, 31, 15), "송정": (17, 31, 17), "송파": (29, 31, 23), "석촌": (30, 31, 25),
          "화양": (12, 32, 7), "자양": (21, 32, 17), "대치": (33, 19, 28), "군자": (19, 34, 6)}


def _twelve():
    cond = _cond([("학교", 3, True), ("나", 3, True), ("상욱", 3, True)])
    items = [_dong(k, dict(zip(("학교", "나", "상욱"), v, strict=True))) for k, v in TWELVE.items()]
    return cond, items


def test_both_priority_blends_longest_and_weekly_average():
    from homefit.home_search import rank_key, rank_main
    cond, items = _twelve()
    items.sort(key=lambda d: rank_key(d, cond))
    assert [d["key"] for d in items] == ["논현", "화양", "행당", "송정", "반포", "잠실", "군자", "신당", "자양", "송파",
                                         "대치", "석촌"]
    scores = {d["key"]: rank_main(d["commute"], cond) for d in items}
    assert scores["논현"] == 22.33 and scores["화양"] == 24.5 and scores["군자"] == 26.83 and scores["석촌"] == 29.83
    assert {"화양", "군자"} <= {d["key"] for d in items[:8]}


def test_single_place_rank_is_plain_minutes_with_range_end_tie_break():
    from homefit.home_search import rank_key, rank_main
    cond = _cond([("직장", 5, True)])
    assert rank_main({"직장": 31}, cond) == 31
    wide = _dong("a", {"직장": 30}, commute_range_ok={"직장": [30, 40]})
    tight = _dong("b", {"직장": 30}, commute_range_ok={"직장": [30, 33]})
    assert rank_key(tight, cond) < rank_key(wide, cond)


def test_two_place_blend_and_weekly_weights():
    from homefit.home_search import rank_main
    cond = _cond([("가", 5, True), ("나", 5, True)])
    assert rank_main({"가": 41, "나": 36}, cond) < rank_main({"가": 40, "나": 40}, cond)   # 40.25 < 40
    assert rank_main({"가": 40, "나": 40}, cond) == 40
    assert rank_main({"가": 41, "나": 38}, cond) > rank_main({"가": 40, "나": 40}, cond)
    weighted = _cond([("가", 5, True), ("나", 1, True)])
    assert rank_main({"가": 30, "나": 40}, weighted) == round(0.5 * 40 + 0.5 * (30 * 5 + 40) / 6, 2)


def test_soft_place_is_not_in_the_score_and_other_priorities_are_unchanged():
    from homefit.home_search import rank_main
    cond = _cond([("가", 5, True), ("나", 5, True), ("가끔", 1, False)])
    assert rank_main({"가": 30, "나": 30, "가끔": 90}, cond) == 30
    assert rank_main({"가": 30, "나": 40, "가끔": 90}, _cond([("가", 5, True), ("나", 5, True)], "fair")) == 10
    assert rank_main({"가": 30, "나": 40}, _cond([("가", 5, True), ("나", 5, True)], "favor:나")) == 40


def test_cost_goal_still_ranks_by_cost_first():
    from homefit.home_search import rank_key
    cond = _cond([("가", 5, True), ("나", 5, True)], ranking_goal="cost")
    cheap = _dong("a", {"가": 40, "나": 40}, price={"median_man": 50, "matching_median_man": 50})
    near = _dong("b", {"가": 20, "나": 20}, price={"median_man": 90, "matching_median_man": 90})
    cond.deal = "전세"
    assert rank_key(cheap, cond) < rank_key(near, cond)


def test_stage2_margin_adds_close_dongs_up_to_three():
    from homefit.home_search import margin_dongs, rank_key
    cond, items = _twelve()
    items.sort(key=lambda d: rank_key(d, cond))
    extra = margin_dongs(items, 8, cond, lambda d: 0, 10**9, 3)
    assert [d["key"] for d in extra] == ["자양", "송파"]          # 신당 27.5 뒤, 한도 29.5 이하. 대치·석촌은 넘는다
    many = [_dong(f"d{i}", {"학교": 20, "나": 20, "상욱": 20}) for i in range(10)]
    assert len(margin_dongs(many, 4, cond, lambda d: 0, 10**9, 3)) == 3


def test_stage2_margin_needs_same_head_and_element_room():
    from homefit.home_search import margin_dongs, rank_key
    cond, items = _twelve()
    items.sort(key=lambda d: rank_key(d, cond))
    items[8]["miss_score"] = 3.0                                   # 자양은 앞머리가 달라 빠진다
    assert [d["key"] for d in margin_dongs(items, 8, cond, lambda d: 0, 10**9, 3)] == ["송파"]
    items[8]["miss_score"] = 0.0
    assert len(margin_dongs(items, 8, cond, lambda d: 0, (8 + 1) * 2 * 3, 3)) == 1    # 자리 모자라면 줄인다
    assert margin_dongs(items, 8, cond, lambda d: 0, 8 * 2 * 3, 3) == []


def test_representative_complex_uses_the_blended_score():
    from homefit.home_search import Searcher
    cond = conditions()
    s = Searcher(cond, [], [], None, None, None, set(), NOW)
    dong = {"key": "k", "sido": "서울특별시", "sigungu": "종로구", "dong": "가동",
            "complexes": [{"name": "A단지", "budget_deals": 1}, {"name": "B단지", "budget_deals": 1}],
            "price": {"median_man": 50000, "budget_match": True}, "budget_match": True, "budget_over_pct": 0, "evidence": "충분"}
    from types import SimpleNamespace
    point = SimpleNamespace(longitude=127.0, latitude=37.5, name="p")
    s.state["k"] = {"points": {}, "first": None, "failed": False, "measures": {
        0: {"minutes": {"남편": 30, "아내": 30}, "cells": {}, "point": point},
        1: {"minutes": {"남편": 31, "아내": 20}, "cells": {}, "point": point}}}
    item = s.evaluate(dong)
    assert item["best_complex"] == "B단지" and item["commute"] == {"남편": 31, "아내": 20}


def test_priority_note_explains_blend_only_for_two_or_more_hard_places():
    from homefit.home_search import priority_note
    two = HomeConditions(workplaces=[{"label": "가", "query": "판교역", "max_min": 40},
                                     {"label": "나", "query": "여의도역", "max_min": 40}], deposit_max_man=40000).normalized()[0]
    assert "반씩 본 값" in priority_note(two)
    one = HomeConditions(workplaces=[{"label": "가", "query": "판교역", "max_min": 40}], deposit_max_man=40000).normalized()[0]
    assert priority_note(one) is None


# ---- v0.11.0 함께 가는 사람: 사람별 최장 + 이동 가중 평균 -------------------------------------
def _shared(spec):
    """spec: [(라벨, 주 횟수, 함께 가는 인원)]. 사람 배정과 이동 가중이 있는 순위 함수용 조건."""
    from types import SimpleNamespace
    places = [SimpleNamespace(label=label, hard_limit=True, max_min=60, days_per_week=days, weight=days, people=people,
                              riders=people or 1, trips=days * (people or 1)) for label, days, people in spec]
    return SimpleNamespace(workplaces=places, priority="both", ranking_goal=None, occupants=None)


FOUR = {"화양": (12, 32, 7, 10), "논현": (24, 20, 18, 25)}   # 건대(셋이 함께), 강남역(나), 군자(상욱), 구의(환)


def test_shared_place_ranks_by_the_longest_person_and_all_trips():
    from homefit.home_search import rank_main
    cond = _shared([("나+상욱+환", 3, 3), ("나", 3, None), ("상욱", 3, None), ("환", 3, None)])
    minutes = {d: dict(zip(("나+상욱+환", "나", "상욱", "환"), v, strict=True)) for d, v in FOUR.items()}
    assert rank_main(minutes["화양"], cond) == 18.08 and rank_main(minutes["논현"], cond) == 23.5
    # 사람 배정 없이 곳별 최장만 보면 화양이 더 멀어 보인다(v0.10.1 가중 3·3·3·3이면 23.62 대 23.38)
    old = _shared([("건대", 3, None), ("나", 3, None), ("상욱", 3, None), ("환", 3, None)])
    assert rank_main(dict(zip(("건대", "나", "상욱", "환"), FOUR["화양"], strict=True)), old) == 23.62
    assert rank_main(dict(zip(("건대", "나", "상욱", "환"), FOUR["논현"], strict=True)), old) == 23.38


def test_shared_place_without_names_falls_back_to_the_longest_place():
    from homefit.home_search import person_trips, rank_main
    cond = _shared([("건대", 3, 3), ("강남", 3, 2), ("군자", 3, None), ("구의", 3, None)])   # 일부만 함께 가는데 이름이 없다
    assert person_trips(cond.workplaces, None) is None
    assert rank_main(dict(zip(("건대", "강남", "군자", "구의"), FOUR["화양"], strict=True)), cond) == round(
        0.5 * 32 + 0.5 * (12 * 9 + 32 * 6 + 7 * 3 + 10 * 3) / 21, 2)
    unnamed = _shared([("학교1", 3, 3), ("나", 3, None), ("상욱", 3, None), ("환", 3, None)])
    unnamed.occupants = 4   # 넷이 사는데 셋이 다니는 학교는 누가 가는지 알 수 없다
    labels = ("학교1", "나", "상욱", "환")
    assert rank_main(dict(zip(labels, FOUR["화양"], strict=True)), unnamed) == 23.08
    assert rank_main(dict(zip(labels, FOUR["논현"], strict=True)), unnamed) == 23.75
    even = _shared([("학교1", 3, 3), ("직장1", 3, None), ("직장2", 3, None), ("직장3", 3, None)])   # 이름 없는 1인 곳은 남는 자리에 차례로
    groups = person_trips(even.workplaces, None)
    assert groups is not None and [len(g) for g in groups] == [2, 2, 2]
    more = _shared([("학교1", 3, 3), ("직장1", 3, None), ("직장2", 3, None), ("직장3", 3, None), ("직장4", 3, None)])
    assert [len(g) for g in person_trips(more.workplaces, None)] == [2, 2, 2, 1]   # 자리가 모자라면 따로 한 사람


def test_person_assignment_follows_names_occupants_and_spare_seats():
    from homefit.home_search import person_trips
    cond = _shared([("나+상욱+환", 3, 3), ("나", 3, None), ("상욱", 3, None), ("환", 3, None)])
    groups = person_trips(cond.workplaces, None)
    assert [[w.label for w, _ in g] for g in groups] == [["나+상욱+환", "나"], ["나+상욱+환", "상욱"], ["나+상욱+환", "환"]]
    named_two = _shared([("학교", 3, 3), ("나", 3, None), ("상욱", 3, None)])   # 이름은 둘, 셋이 함께: 이름 없는 한 사람
    assert [len(g) for g in person_trips(named_two.workplaces, None)] == [2, 2, 1]
    assert person_trips(named_two.workplaces, 4) is None   # 함께 살 인원이 넷이면 셋만 다니는 학교는 일부만 함께 가는데 이름이 없다


def test_twelve_dongs_with_three_people_at_school_put_hwayang_first_and_nonhyeon_fifth():
    from homefit.home_search import rank_key, rank_main
    cond = _shared([("학교", 3, 3), ("나", 3, None), ("상욱", 3, None)])
    items = [_dong(k, dict(zip(("학교", "나", "상욱"), v, strict=True))) for k, v in TWELVE.items()]
    items.sort(key=lambda d: rank_key(d, cond))
    keys = [d["key"] for d in items]
    assert keys[0] == "화양" and keys[4] == "논현"
    scores = {d["key"]: rank_main(d["commute"], cond) for d in items}
    assert (scores["화양"], scores["송정"], scores["행당"], scores["군자"], scores["논현"], scores["자양"]) == (
        18.5, 21.9, 22.25, 22.95, 23.0, 24.45)


def test_without_people_the_v0101_scores_are_unchanged_and_hard_limit_uses_days_only():
    from homefit.home_search import rank_main
    cond = _shared([("학교", 3, None), ("나", 3, None), ("상욱", 3, None)])
    assert rank_main(dict(zip(("학교", "나", "상욱"), TWELVE["논현"], strict=True)), cond) == 22.33
    assert rank_main(dict(zip(("학교", "나", "상욱"), TWELVE["화양"], strict=True)), cond) == 24.5
    soft = HomeConditions(workplaces=[{"query": "판교역"}, {"query": "건국대학교", "days_per_week": 1, "people": 3}])
    assert soft.workplaces[1].hard_limit is False and soft.workplaces[1].weight == 1


def test_priority_note_names_the_longest_person_only_when_someone_shares():
    from homefit.home_search import priority_note
    shared = HomeConditions(workplaces=[{"query": "건국대학교", "label": "나+상욱", "people": 2, "max_min": 40},
                                        {"query": "강남역", "label": "나", "max_min": 40}], deposit_max_man=40000).normalized()[0]
    assert priority_note(shared) == "순서는 통근이 가장 긴 사람의 평균과 모든 이동(인원 × 주 횟수)의 평균을 반씩 본 값이 짧은 동네부터예요."
    plain = HomeConditions(workplaces=[{"query": "건국대학교", "label": "나", "max_min": 40},
                                       {"query": "강남역", "label": "상욱", "max_min": 40}], deposit_max_man=40000).normalized()[0]
    assert "가장 오래 걸리는 분의 통근" in priority_note(plain)


def test_route_budget_grows_only_for_four_places():
    from homefit import server
    from homefit.google_routes import route_budget
    assert [route_budget(n) for n in (1, 2, 3)] == [200, 200, 200] and route_budget(4) == 260
    assert server.route_budget is route_budget


async def test_four_place_pipeline_stays_inside_the_260_element_budget():
    from homefit.google_routes import route_budget
    from homefit.kakao import MapError

    class BudgetRoutes(FakeRoutes):
        max_elements = route_budget(4)

        async def matrix(self, origins, destinations, arrivals):
            if self.elements + len(origins) * len(destinations) > self.max_elements:
                raise MapError("GOOGLE_ELEMENT_BUDGET", "초과", fatal=True)
            self.calls += 1
            self.elements += len(origins) * len(destinations)
            data = {"A": (30, 35, 20, 22), "B": (35, 20, 25, 30), "C": (42, 25, 30, 28)}
            return [[{"minutes": m, "duration_seconds": m * 60, "arrival_time": arrivals[i]}
                     for i, m in enumerate(data[letter(p)])] for p in origins]
    cond = HomeConditions(workplaces=[{"query": "건국대학교", "label": "나+상욱+환", "kind": "학교", "people": 3, "max_min": 60},
                                      {"query": "강남역", "label": "나", "max_min": 60},
                                      {"query": "군자", "label": "상욱", "max_min": 60},
                                      {"query": "구의", "label": "환", "max_min": 60}],
                          deposit_max_man=40000, region_queries=["서울 종로구"])
    routes = BudgetRoutes()
    result = await search(cond, FakeMaps(), routes, FakePublic(), now=NOW)
    assert result["status"] != "error" and result["results"]
    assert 0 < routes.elements <= 260 and result["stats"]["google_elements"] == routes.elements
    assert not any(item.get("error", {}).get("code") == "GOOGLE_ELEMENT_BUDGET" for item in result["unverified"])
    assert any("3명이 주 5회 가는 곳이라 주 15회만큼 비중을 뒀어요" in line for line in result["assumptions"])


# ---- v0.12.0 얇은 근거: 예산 안 계약 8건 미만은 같은 묶음 안에서 뒤 ---------------------------------
class CountPublic(ManyPublic):
    """동네 X<번호>동마다 계약 수와 전세 보증금 기준값을 정해 준다(계약마다 보증금이 50만 원씩 다르다)."""

    def __init__(self, counts, bases=None):
        super().__init__(len(counts))
        self.counts, self.bases = counts, bases or {}

    async def rents(self, kind, code, month):
        self.calls += 1
        rows = []
        if month == "202611":
            for n, count in self.counts.items():
                for k in range(count):
                    rows.append({"aptNm": f"단지{n}-{k}", "deposit": str(self.bases.get(n, 30000) + k * 50),
                                 "monthlyRent": "0", "excluUseAr": "59", "contractType": "신규",
                                 "umdNm": f"X{n:02d}동", "jibun": str(k + 1), "buildYear": "2000"})
        return {"items": rows, "complete": True, "retrieved_at": NOW.isoformat()}


async def run_counts(counts, bases=None, geocode=80, routed=80, **extra):
    cond = HomeConditions(workplaces=[{"label": "남편", "query": "판교역", "max_min": 45},
                                      {"label": "아내", "query": "여의도역", "max_min": 45}],
                          deposit_max_man=40000, region_queries=["서울 종로구"], **extra)
    return await search(cond, ManyMaps(), ManyRoutes(), CountPublic(counts, bases), now=NOW,
                        max_geocode_dongs=geocode, max_routed_dongs=routed)


def test_evidence_band_edges_and_the_sort_key_put_it_after_tier_and_before_everything_else():
    from homefit.home_search import Searcher, evidence_band
    from homefit.market import EVIDENCE_WIDE
    assert EVIDENCE_WIDE == 8
    assert evidence_band({"evidence_n": 8}) == 0 and evidence_band({"evidence_n": 7}) == 1
    assert evidence_band({"evidence_n": 2, "evidence": "충분(6개월)"}) == 1          # 6개월 보강은 늘 1
    s = Searcher(_cond([("가", 5, True), ("나", 5, True)]), [], [], None, None, None, [], NOW)
    near_thin = _dong("a", {"가": 10, "나": 10}, evidence_n=5)
    far_wide = _dong("b", {"가": 40, "나": 40}, evidence_n=12)
    miss = _dong("c", {"가": 5, "나": 5}, evidence_n=1, fits=False, miss_score=3.0)
    items = [near_thin, miss, far_wide]
    s.c.deal = "전세"
    s.sort_items(items)
    assert [d["key"] for d in items] == ["b", "a", "c"]       # 맞는 동네는 계약 많은 쪽 먼저, 안 맞는 동네는 맨 뒤


async def test_four_contract_dong_with_short_commute_goes_after_twenty_contract_dongs():
    result = await run_counts({1: 4, 2: 4, 3: 20, 4: 4, 5: 20, 6: 20}, top_k=5)
    assert order_of(result) == [3, 5, 6, 1, 2]
    assert result["rules_version"] == 16 and not result["omitted"]
    assert "- 순서: 예산 안 계약이 8건 미만인 동네는 뒤에 뒀어요." in result["summary_markdown"]


async def test_cost_goal_also_puts_thin_dongs_after_wide_ones():
    counts = {1: 4, 2: 4, 3: 20, 4: 20, 5: 4}
    bases = {1: 30000, 2: 31000, 3: 36000, 4: 35000, 5: 30500}      # 싼 동네일수록 번호가 작은 쪽에 몰려 있다
    result = await run_counts(counts, bases, top_k=5, ranking_goal="cost")
    assert order_of(result) == [4, 3, 1, 5, 2]                          # 계약 많은 둘은 값 순, 그 뒤 얇은 셋도 값 순
    text = result["summary_markdown"]
    assert "예산 안 계약이 8건 미만인 동네는 그 뒤예요." in text and "- 순서:" not in text


async def test_when_every_dong_has_fewer_than_eight_contracts_the_v0110_order_holds():
    counts = {1: 4, 2: 7, 3: 5, 4: 6, 5: 3}
    assert order_of(await run_counts(counts, top_k=5)) == [1, 2, 3, 4, 5]                   # 통근 순
    bases = {n: 36000 - n * 500 for n in counts}
    assert order_of(await run_counts(counts, bases, top_k=5, ranking_goal="cost")) == [5, 4, 3, 2, 1]   # 값 순
    assert "- 순서:" not in (await run_counts(counts, top_k=5))["summary_markdown"]


async def test_cost_goal_keeps_route_slots_for_the_biggest_markets_the_cheap_ones_would_crowd_out():
    counts = {n: 4 for n in range(1, 11)} | {n: 20 for n in range(11, 21)} | {21: 40, 22: 40}
    bases = {n: 30000 + n * 10 for n in range(1, 11)} | {n: 37000 + n * 10 for n in range(11, 23)}
    result = await run_counts(counts, bases, geocode=12, routed=8, top_k=8, ranking_goal="cost")
    shown = order_of(result)
    assert {21, 22} <= set(shown) and shown[:4] == [11, 12, 13, 14]     # 값이 가장 높아도 계약이 가장 많은 둘이 경로를 받는다
    assert result["stats"]["dongs_located"] == 12 and result["stats"]["routed"] <= 8


async def test_omitted_dongs_are_named_with_their_contract_counts_and_the_reason():
    counts = {1: 4, 2: 20, 3: 20, 4: 20, 5: 9, 6: 20}
    result = await run_counts(counts, top_k=2)
    assert order_of(result) == [2, 3]
    assert [(o["dong"], o["evidence_n"], o["why"]) for o in result["omitted"]] == [
        ("X04동", 20, "commute"), ("X06동", 20, "commute")]                 # 많은 순, 같으면 이름 순. 최대 둘
    line = "X04동·X06동도 조건에 맞고 계약이 많지만(예산 안 20건·20건) 통근이 15분·17분으로 더 길어 이번 2곳에는 들지 않았어요."
    assert line in result["summary_markdown"] and line in result["report_markdown"]
    assert all("omitted" not in item for item in result["results"])


async def test_omitted_line_for_cost_goal_and_academy_goal_and_none_when_all_shown():
    counts = {1: 20, 2: 20, 3: 20}
    bases = {1: 30000, 2: 33000, 3: 36000}
    cost = await run_counts(counts, bases, top_k=1, ranking_goal="cost")
    assert [(o["dong"], o["why"]) for o in cost["omitted"]] == [("X02동", "cost"), ("X03동", "cost")]
    assert "예산 안 전세 계약의 가운데 값이 " in cost["summary_markdown"] and "으로 더 높아 이번 1곳에는" in cost["summary_markdown"]
    academy = await run_counts(counts, top_k=1, ranking_goal="academy")
    assert {o["why"] for o in academy["omitted"]} == {"order"}
    assert "순서에서 뒤라 이번 1곳에는 들지 않았어요." in academy["summary_markdown"]
    assert not (await run_counts(counts, top_k=3))["omitted"]


def test_omitted_line_text_for_monthly_rent_and_a_single_dong_and_the_absent_rank_line():
    from test_brief import result as brief_result

    from homefit.brief import omitted_line, summary_parts
    data = brief_result(wolse=True)
    cost = [{"dong": "봉천동", "name": "관악구 봉천동", "evidence_n": 120, "why": "cost", "value": 52.4, "budget_given": True},
            {"dong": "신림동", "name": "관악구 신림동", "evidence_n": 95, "why": "cost", "value": 55.0, "budget_given": True}]
    data["omitted"] = cost
    assert omitted_line(data) == ("관악구 봉천동·신림동도 조건에 맞고 계약이 많지만(예산 안 120건·95건) 예시 계약의 월 부담이 "
                                  "월 52만∼55만으로 더 높아 이번 2곳에는 들지 않았어요.")
    data["omitted"] = [{**cost[0], "why": "order", "budget_given": False}]
    assert omitted_line(data) == "관악구 봉천동도 조건에 맞고 계약이 많지만(120건) 순서에서 뒤라 이번 2곳에는 들지 않았어요."
    data["omitted"] = cost
    data["absent"] = [{"kind": "rank", "region": "관악구", "place": "서울대", "name": "봉천동", "over_pct": 0}]
    body = "\n".join(summary_parts(data, 0)[0])
    assert "순위에서 밀렸어요" not in body and "관악구 봉천동·신림동도 조건에 맞고" in body       # 같은 동네를 두 번 말하지 않는다
    assert "봉천동·신림동도" not in "\n".join(summary_parts(data, 2)[0])                      # 길이가 넘치면 먼저 빠진다

    # 시·구가 다르면 각각 적는다(수원·성남 정자동처럼 같은 이름이 있다). 학원 우선이면 학원 수가 이유다.
    data["absent"] = []
    data["omitted"] = [{"dong": "정자동", "name": "수원시 장안구 정자동", "evidence_n": 65, "why": "academy", "value": 60,
                        "budget_given": True},
                       {"dong": "신갈동", "name": "용인시 기흥구 신갈동", "evidence_n": 24, "why": "academy", "value": 86,
                        "budget_given": True}]
    assert omitted_line(data) == ("수원시 장안구 정자동·용인시 기흥구 신갈동도 조건에 맞고 계약이 많지만(예산 안 65건·24건) "
                                  "반경 1km 학원이 60곳·86곳으로 표의 동네보다 적어 이번 2곳에는 들지 않았어요.")

def test_pricier_dongs_pick_busy_slightly_over_budget_dongs_in_regions_that_fit():
    from types import SimpleNamespace

    from homefit.home_search import pricier_dongs

    def dong(key, region, ok, over, deals, median):
        return {"key": key, "name": f"성남시 분당구 {key}", "dong": key, "region_code": region, "budget_match": ok,
                "budget_over_pct": over, "_deals": [{}] * deals, "price": {"median_man": median}}
    dongs = [dong("정자동", "A", True, 0, 17, 49000), dong("서현동", "A", False, 1.0, 10, 52750),
             dong("야탑동", "A", False, 13.0, 14, 58000), dong("이매동", "A", False, 14.0, 11, 62000),
             dong("삼평동", "A", False, 40.0, 30, 75000),     # 훨씬 비싸면 말하지 않는다
             dong("수내동", "A", False, 10.0, 5, 56000),      # 계약이 적으면 말하지 않는다
             dong("먼동", "B", False, 1.0, 50, 51000)]        # 맞는 동네가 없는 시군구는 통근 범위를 모른다
    results = [{"key": "정자동"}]
    measured = [{"region_code": "A", "fits": True}, {"region_code": "B", "fits": False}]
    cond = SimpleNamespace(budget_given=True)
    picked = pricier_dongs(dongs, results, measured, cond)
    assert [p["dong"] for p in picked] == ["서현동", "야탑동"]          # 예산에 가까운 순, 최대 2곳
    assert not pricier_dongs(dongs, results, measured, SimpleNamespace(budget_given=False))
    assert not pricier_dongs(dongs, [], measured, cond)


def test_pricier_line_text_and_it_is_the_first_to_go_when_the_summary_is_long():
    from test_brief import result as brief_result

    from homefit.brief import pricier_line, render_summary
    data = brief_result()
    data["pricier"] = [{"key": "a", "name": "성남시 분당구 서현동", "dong": "서현동", "deals": 10, "median_man": 52750},
                       {"key": "b", "name": "성남시 분당구 야탑동", "dong": "야탑동", "deals": 14, "median_man": 58000}]
    line = pricier_line(data)
    assert line.startswith("성남시 분당구 서현동·야탑동은 같은 크기 계약 가운데 예산 안이 드물어(")
    assert line.endswith(") 이번 비교에서 뺐어요. 통근은 재지 않았어요.")
    assert line in render_summary(data)
    import os
    os.environ["HOMEFIT_SUMMARY_LIMIT"] = str(len(render_summary({**data, "pricier": []})))
    try:
        assert line not in render_summary(data)                 # 넘치면 이 줄만 빠지고 나머지는 그대로
        assert render_summary(data) == render_summary({**data, "pricier": []})
    finally:
        del os.environ["HOMEFIT_SUMMARY_LIMIT"]
