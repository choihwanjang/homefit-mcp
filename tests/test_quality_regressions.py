"""0.4.0 파이프라인 회귀: 합성 자료로 단지 기준 판정, 근거 단계, 제한 임대 제외, 색인, 되돌아오는 시각을 확인한다."""
import sys
from pathlib import Path

from homefit.conditions import HomeConditions, backfill_months
from homefit.home_search import search
from homefit.market import evidence_tier
from homefit.public_data import area_band

sys.path.insert(0, str(Path(__file__).parent))
from test_server_changes import EIGHT_REGIONS, NOW, FakeMaps, FakePublic, FakeRoutes, rent_row


def conditions(**extra):
    base = {"workplaces": [{"query": "강남역", "label": "나", "max_min": 40}], "deal": "전세",
            "deposit_max_man": 25000, "household": "1인", "region_queries": EIGHT_REGIONS[:1]}
    return HomeConditions.model_validate({**base, **extra})


async def run(rows, **extra):
    extra.setdefault("house_types", ["아파트"])
    return await search(conditions(**extra), FakeMaps(), FakeRoutes(), FakePublic(rows), now=NOW)


async def test_three_in_budget_deals_are_solid_and_one_is_reference():
    rows = [rent_row("가단지", n, deposit="20000") for n in range(3)] + [rent_row("나단지", 1, deposit="20000", dong="나동")]
    result = await run(rows)
    tiers = {r["name"].split()[-1]: r.get("evidence") for r in result["results"]}
    assert tiers.get("가동") == "충분" and tiers.get("나동") == "참고"
    assert result["solid_fits_count"] == 1 and result["fits_count"] >= 1
    assert evidence_tier(3) == "충분" and evidence_tier(2) == "참고"


async def test_restricted_rental_complexes_do_not_make_a_dong_fit():
    rows = [rent_row("행복주택 1단지", n, deposit="3000") for n in range(5)]
    result = await run(rows)
    assert result["solid_fits_count"] == 0 and not any(r["fits"] for r in result["results"])


async def test_restricted_deals_are_counted_apart_from_the_dong_price():
    rows = [rent_row("행복주택", n, deposit="3000") for n in range(4)] + [rent_row("래미안", n, deposit="20000") for n in range(3)]
    result = await run(rows)
    price = result["results"][0]["price"]
    assert price["restricted_deals"] == 4 and price["new_deals"] == 3 and price["median_man"] == 20000


async def test_result_has_new_fields_and_no_private_keys():
    result = await run([rent_row("가단지", n, deposit="20000") for n in range(3)])
    for key in ("solid_fits_count", "tradeoffs", "rules_version", "place_warnings"):
        assert key in result
    assert not [k for k in result if k.startswith("_")]
    assert all(not k.startswith("_") for r in result["results"] for k in r)


async def test_leave_time_changes_the_return_trip_request():
    seen = []

    class Routes(FakeRoutes):
        async def matrix(self, origins, destinations, arrivals, mode="arrival"):
            seen.append(mode)
            return await super().matrix(origins, destinations, arrivals)
    cond = conditions(workplaces=[{"query": "강남역", "label": "나", "max_min": 40, "leave_time": "22:00"}])
    await search(cond, FakeMaps(), Routes(), FakePublic([rent_row("가단지", n, deposit="20000") for n in range(3)]), now=NOW)
    assert "arrival" in seen and "departure" in seen


def test_area_bands_and_backfill_months():
    assert [area_band(a) for a in (30, 40, 59, 84, 120, None)] == ["≤40", "≤40", "40~60", "60~85", ">85", "none"]
    assert backfill_months(NOW) == ["202606", "202607", "202608"]


def test_price_index_orders_regions_and_reports_unknown_without_data(tmp_path):
    from homefit.cache import PublicCache
    from homefit.public_data import PublicData, index_rows
    cache = PublicCache(tmp_path / "cache.sqlite3")
    rows = [rent_row("가", n, deposit=str(10000 + n * 1000), area="50") for n in range(4)]
    cache.index_put("11110", "아파트", "202611", index_rows(rows))
    cache.index_put("11140", "아파트", "202611", index_rows([rent_row("나", 1, deposit="90000", area="50")]))
    api = PublicData("k", cache)
    status = api.region_status(["11110", "11140", "99999"], ["아파트"], "전세", (40.0, 60.0), 25000)
    assert status == {"11110": "ok", "11140": "over", "99999": "unknown"}
    assert api.region_status(["11110"], ["아파트"], "전세", (40.0, 60.0), None) == {"11110": "unknown"}
    assert cache.index_has("11110", "아파트", "202611") and not cache.index_has("11110", "아파트", "202610")
