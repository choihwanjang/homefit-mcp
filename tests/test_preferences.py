"""자연어 요구를 분리한 입력의 순위·후보 선정·미확인 안내 회귀 테스트."""
import copy

import pytest
from test_brief import result as brief_result
from test_home_pipeline import NOW, DongMaps, FakePublic, FakeRoutes, conditions

from homefit.brief import build_given, notes_lines, render_summary, resume_line
from homefit.conditions import HomeConditions
from homefit.home_search import Searcher, cost_rank, search
from homefit.market import clean_complexes, group_dongs


def with_conditions(**extra):
    return HomeConditions(**{**conditions().model_dump(exclude_none=True), **extra})


def test_legacy_academy_stays_but_school_distance_is_separate():
    assert with_conditions(school_focus=True).academy_ranking
    distance = with_conditions(school_focus=True, preferences=["school_distance"])
    assert not distance.academy_ranking and distance.school_focus is None
    explicit = with_conditions(ranking_goal="academy", preferences=["school_distance"])
    assert explicit.academy_ranking and explicit.school_focus
    assert not with_conditions(ranking_goal="cost", school_focus=True).academy_ranking
    combined = with_conditions(ranking_goal="cost", school_focus=True, preferences=["school_distance", "safety"])
    assert combined.school_focus and not combined.academy_ranking
    assert combined.preferences == ["school_distance", "safety"]


async def test_cost_changes_actual_pipeline_order_but_keeps_numbers_and_limits():
    old = await search(conditions(), DongMaps(), FakeRoutes(), FakePublic(), now=NOW)
    new = await search(with_conditions(ranking_goal="cost"), DongMaps(), FakeRoutes(), FakePublic(), now=NOW)
    assert [d["dong"] for d in old["results"]] == ["B동", "A동", "C동"]
    assert [d["dong"] for d in new["results"]] == ["A동", "B동", "C동"]
    before = {d["key"]: d for d in old["results"]}
    for dong in new["results"]:
        assert dong["commute"] == before[dong["key"]]["commute"]
        assert dong["price"] == before[dong["key"]]["price"]
        assert dong["fits"] == before[dong["key"]]["fits"]
    assert "비용 우선" in new["summary_markdown"] and "비용 우선" in new["resume_line"]


async def test_cost_is_used_before_geocode_and_route_slot_limits():
    c, _, arrivals = with_conditions(ranking_goal="cost").normalized(NOW)
    from homefit.home_search import load_rows

    class CheapPublic(FakePublic):
        async def rents(self, kind, code, month):
            data = await super().rents(kind, code, month)
            for row in data["items"]:
                if row["umdNm"] == "B동":
                    row["deposit"] = "10000"
            return data

    rows, _ = await load_rows([{"code": "11110", "name": "서울특별시 종로구", "sido": "서울특별시", "sigungu": "종로구"}],
                              ["아파트"], ["202611"], CheapPublic(), [])
    dongs = group_dongs(clean_complexes(rows, c)[0], c)
    points = [await DongMaps().resolve(type("Place", (), {"name": w.query})()) for w in c.workplaces]
    searcher = Searcher(c, points, arrivals, DongMaps(), FakeRoutes(), CheapPublic(), [], None)
    chosen = await searcher.stage1(dongs, geocode_cap=1, slots=1)
    assert [d["dong"] for d in chosen] == ["B동"]


def test_monthly_cost_uses_a_real_pair_and_accounts_for_extra_deposit():
    c = with_conditions(deal="월세", deposit_max_man=1000, rent_max_man=100, ranking_goal="cost")
    cheap_rent = {"price": {"median_man": 20, "example_deposit_man": 4000, "example_rent_man": 20}}
    cheap_total = {"price": {"median_man": 30, "example_deposit_man": 1000, "example_rent_man": 30}}
    assert cost_rank(cheap_rent, c) == pytest.approx(32.5)
    assert cost_rank(cheap_total, c) == 30
    assert cost_rank({"price": {"median_man": 1, "deposit_median_man": 1}}, c) == float("inf")


async def test_school_distance_and_safety_do_not_change_commute_ranking_to_academies():
    c = with_conditions(preferences=["school_distance", "safety"], school_focus=True)
    data = await search(c, DongMaps(), FakeRoutes(), FakePublic(), now=NOW)
    assert [d["dong"] for d in data["results"]] == ["B동", "A동", "C동"]
    assert "학교까지의 거리" in data["summary_markdown"] and "밤길 안전" in data["summary_markdown"]
    assert "학교 가까움" in data["resume_line"] and "밤길 안전" in data["resume_line"]
    assert "학원 접근성 중요" not in data["resume_line"]


async def test_cost_primary_is_not_overridden_by_secondary_academy_preference():
    from test_home_pipeline import AcademyPublic
    public = AcademyPublic({127.01: 50, 127.02: 900})
    data = await search(with_conditions(ranking_goal="cost", school_focus=True),
                        DongMaps(), FakeRoutes(), public, now=NOW)
    assert [d["dong"] for d in data["results"]] == ["A동", "B동", "C동"]
    assert "학원 접근성이 중요해서" not in data["summary_markdown"]


def test_required_preference_caveats_survive_summary_shortening(monkeypatch):
    data = copy.deepcopy(brief_result())
    data["conditions"].update(ranking_goal="cost", preferences=["school_distance", "safety", "school_quality"])
    data["notes"] = ["기존 알림"] * 5
    data["place_warnings"] = ["요청한 장소와 해석된 장소가 다릅니다."]
    monkeypatch.setenv("HOMEFIT_SUMMARY_LIMIT", "900")
    text = render_summary(data)
    assert all(s in text for s in ("비용 우선", "학교까지의 거리", "밤길 안전", "학교 수준"))
    assert any("해석된 장소가 다릅니다" in line for line in notes_lines(data))


def test_resume_preserves_explicit_goals_and_unverified_preferences():
    c = with_conditions(ranking_goal="cost", preferences=["safety", "safety"])
    assert c.preferences == ["safety"]
    assert "비용 우선 / 밤길 안전" in resume_line(c.model_dump(), build_given(c))
