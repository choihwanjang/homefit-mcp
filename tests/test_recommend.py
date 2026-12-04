import pytest
from pydantic import ValidationError

from homefit.kakao import MapError
from homefit.models import Location, RecommendationRequest, ResolvedLocation
from homefit.recommend import recommend


def request(**changes):
    values = {"household_type": "신혼부부", "workplaces": [
        {"location": {"name": "직장1"}, "max_commute_minutes": 40},
        {"location": {"name": "직장2"}, "max_commute_minutes": 40},
    ], "candidates": [{"name": name} for name in ("후보A", "후보B", "후보C")], "amenities": ["마트"]}
    return RecommendationRequest.model_validate({**values, **changes})


class SyntheticMaps:
    """Deliberately synthetic; no provider data or network use in these tests."""

    def __init__(self, routes=None, failures=None):
        self.calls = 0
        self.routes = routes or {"후보A": [1500, 2100], "후보B": [1200, 3000], "후보C": [1800, 2100]}
        self.failures = failures or {}

    async def resolve(self, location):
        self.calls += 1
        names = ["직장1", "직장2", "후보A", "후보B", "후보C"]
        return ResolvedLocation(name=location.name, longitude=127 + names.index(location.name) * 0.01,
                                latitude=37.5, resolution="합성 테스트 좌표")

    async def transit(self, origin, destination):
        self.calls += 1
        if origin.name in self.failures:
            raise self.failures[origin.name]
        seconds = self.routes[origin.name][0 if destination.name == "직장1" else 1]
        return {"duration_seconds": seconds, "duration_minutes": round(seconds / 60, 2), "transfers": 0}

    async def amenity(self, center, kind, radius):
        self.calls += 1
        if self.failures.get("amenity"):
            raise self.failures["amenity"]
        return {"kind": kind, "status": "verified", "places": [{"distance_m": 200}]}


async def test_both_commutes_are_hard_limits_and_rank_is_repeatable():
    first = await recommend(request(), SyntheticMaps())
    second = await recommend(request(), SyntheticMaps())
    assert [c["name"] for c in first["recommendations"]] == ["후보A", "후보C"]
    assert [c["score"] for c in first["recommendations"]] == [c["score"] for c in second["recommendations"]]
    assert first["excluded_candidates"][0]["name"] == "후보B"
    assert first["recommendations"][0]["budget_status"] == "not_evaluated"
    assert first["evaluation_complete"]


async def test_over_limit_by_one_second_is_not_rounded_into_eligibility():
    result = await recommend(request(candidates=[{"name": "후보A"}]), SyntheticMaps(routes={"후보A": [2401, 1000]}))
    assert not result["recommendations"]
    assert len(result["excluded_candidates"]) == 1


async def test_route_failure_is_unverified_not_excluded():
    result = await recommend(request(), SyntheticMaps(failures={"후보A": MapError("NO_ROUTE", "조회 실패")}))
    assert result["status"] == "partial"
    assert result["unverified_candidates"][0]["name"] == "후보A"
    assert all(c["name"] != "후보A" for c in result["excluded_candidates"])


async def test_quota_error_does_not_keep_calling_other_candidates():
    maps = SyntheticMaps(failures={"후보A": MapError("MAP_QUOTA_EXCEEDED", "한도 초과", fatal=True)})
    result = await recommend(request(), maps)
    assert result["aborted"]
    assert result["evaluated_count"] == 1
    assert len(result["unverified_candidates"]) == 3
    assert maps.calls == 4


async def test_failed_amenity_is_not_scored_as_zero():
    result = await recommend(request(), SyntheticMaps(failures={"amenity": MapError("NETWORK", "조회 실패")}))
    assert not result["recommendations"]
    assert len(result["unverified_candidates"]) == 2


async def test_empty_amenity_preference_uses_only_commute_score():
    result = await recommend(request(amenities=[], commute_weight=0), SyntheticMaps())
    first = result["recommendations"][0]
    assert first["score"]["total"] == first["score"]["commute"]


@pytest.mark.parametrize("changes", [
    {"workplaces": [{"location": {"name": "직장1"}}]},
    {"amenities": ["마트", "마트"]}, {"radius_m": 100000}, {"commute_weight": float("nan")},
    {"candidates": [{"name": "같은 후보"}, {"name": "같은 후보"}]},
])
def test_invalid_inputs_are_rejected(changes):
    with pytest.raises(ValidationError):
        request(**changes)


def test_partial_coordinates_are_rejected():
    with pytest.raises(ValidationError):
        Location(name="직장1", longitude=127)
