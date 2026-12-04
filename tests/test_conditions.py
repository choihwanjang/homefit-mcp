from datetime import datetime

import pytest
from pydantic import ValidationError

from homefit.conditions import KST, HomeConditions, recent_months

NOW = datetime(2026, 12, 4, 22, tzinfo=KST)


def test_one_shot_defaults_are_visible_and_use_next_weekday():
    conditions = HomeConditions(workplaces=[{"query": "판교역"}])
    result, assumptions, arrivals = conditions.normalized(NOW)
    assert result.arrival_date.isoformat() == "2026-12-07"
    assert result.deposit_max_man == 40000
    assert result.area_m2 == (55, 62)
    assert arrivals == ["2026-12-07T08:30:00+09:00"]
    assert any("60분" in item for item in assumptions)
    assert any("공휴일" in item for item in assumptions)


def test_rental_officetel_has_different_area_and_budget_defaults():
    result, assumptions, _ = HomeConditions(workplaces=[{"query": "강남역"}], deal="월세",
                                           house_types=["오피스텔"]).normalized(NOW)
    assert result.area_m2 == (15, 35)
    assert result.deposit_max_man == 2000
    assert result.rent_max_man == 60
    assert any("관리비 미포함" in item for item in assumptions)


def test_explicit_values_are_not_reported_as_assumptions():
    result, assumptions, _ = HomeConditions(workplaces=[{"query": "강남역", "max_min": 40, "arrive_by": "09:00"}],
        area_m2=(20, 30), deposit_max_man=3000, arrival_date="2026-12-07").normalized(NOW)
    assert not assumptions
    assert result.workplaces[0].max_min == 40


@pytest.mark.parametrize("changes", [
    {"priority": "favor:모르는사람"}, {"area_m2": (62, 55)}, {"arrival_date": "2026-12-06"},
    {"house_types": ["아파트", "아파트"]},
])
def test_conditions_reject_invalid_options(changes):
    with pytest.raises(ValidationError):
        HomeConditions(workplaces=[{"query": "강남역"}], **changes)


def test_month_range_is_previous_three_complete_months_and_handles_year_boundary():
    assert recent_months(NOW) == ["202609", "202610", "202611"]
    assert recent_months(datetime(2027, 1, 5, tzinfo=KST)) == ["202610", "202611", "202612"]
