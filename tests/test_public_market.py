import json
from urllib.parse import parse_qs

import httpx
import pytest

from homefit.cache import PublicCache
from homefit.conditions import HomeConditions
from homefit.kakao import MapError
from homefit.life import hours_summary
from homefit.market import clean_complexes, group_dongs
from homefit.public_data import PublicData


def xml_response(items, total=None, code="000"):
    rows = "".join("<item>" + "".join(f"<{k}>{v}</{k}>" for k, v in row.items()) + "</item>" for row in items)
    total = len(items) if total is None else total
    return f"<response><header><resultCode>{code}</resultCode></header><body><items>{rows}</items><totalCount>{total}</totalCount></body></response>".encode()


async def test_encoded_key_is_decoded_once_then_correctly_url_encoded():
    def handler(request):
        assert parse_qs(request.url.query.decode())["serviceKey"] == ["abc+/="]
        return httpx.Response(200, content=xml_response([]))
    async with PublicData("abc%2B%2F%3D", transport=httpx.MockTransport(handler)) as api:
        result = await api.rents("아파트", "11110", "202611")
    assert result["complete"]


async def test_pagination_and_public_cache_do_not_silently_drop_records(tmp_path):
    calls = []
    def handler(request):
        calls.append(request.url.params["pageNo"])
        return httpx.Response(200, content=xml_response([{"aptNm": f"단지{len(calls)}"}], total=2))
    async with PublicData("secret", PublicCache(tmp_path / "cache.sqlite3"), transport=httpx.MockTransport(handler)) as api:
        first = await api.rents("아파트", "11110", "202611")
        second = await api.rents("아파트", "11110", "202611")
        assert len(first["items"]) == 2
        assert second["from_cache"]
        assert api.cache_hits == 1
        assert calls == ["1", "2"]


@pytest.mark.parametrize("content", [b"not XML", b"{}", b"<response/>",
    b'<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///secret">]><response>&xxe;</response>'])
def test_invalid_responses_never_become_empty_verified_data(content):
    with pytest.raises(MapError):
        PublicData.parse_response(content)


def test_public_auth_error_is_fatal_and_redacted():
    with pytest.raises(MapError) as error:
        PublicData.parse_response(xml_response([], code="30"))
    assert error.value.fatal


def row(name="테스트단지", deposit="40,000", rent="0", contract="신규", area="59", **extra):
    return {"aptNm": name, "deposit": deposit, "monthlyRent": rent, "contractType": contract,
        "excluUseAr": area, "umdNm": "테스트동", "jibun": "1-1", "buildYear": "2000",
        "_house_type": "아파트", "_region_code": "11110", "_region_name": "서울특별시 종로구",
        "_sido": "서울특별시", "_sigungu": "종로구", "_month": "202611", "_retrieved_at": "2026-12-04", **extra}


def test_renewal_unknown_and_outliers_do_not_create_artificially_cheap_candidates():
    conditions, _, _ = HomeConditions(workplaces=[{"query": "판교역"}], deposit_max_man=40000,
                                      area_m2=[55, 62]).normalized()
    raw = [row(deposit="35000"), row(deposit="36000"), row(deposit="5000"),
           row(deposit="1000", contract="갱신"), row(deposit="1000", contract=""),
           row(name="넓은 집", deposit="1000", area="100")]
    complexes, stats = clean_complexes(raw, conditions)
    assert len(complexes) == 1
    assert complexes[0]["price"]["median_man"] == 35500
    assert complexes[0]["price"]["new_deals"] == 2
    assert stats["renewals_removed"] == 1
    assert stats["unknown_contract_removed"] == 1
    assert stats["outliers_removed"] == 1


def test_monthly_budget_cannot_mix_deposit_and_rent_from_different_contracts():
    conditions, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], deal="월세", deposit_max_man=2000,
        rent_max_man=60, house_types=["아파트"], area_m2=(55, 62)).normalized()
    complexes, _ = clean_complexes([row(deposit="1000", rent="100"), row(deposit="5000", rent="50")], conditions)
    dong = group_dongs(complexes, conditions)[0]
    # 보증금은 첫 계약, 월세는 둘째 계약에서 맞지만 한 계약이 둘 다 맞지는 않는다.
    assert not dong["budget_match"] and dong["price"]["budget_matching_deals"] == 0
    # 둘째 계약: 보증금 5,000만은 상한(예산 2,000만의 2배 = 4,000만)을 넘으므로 5,000÷4,000 = 1.25(규칙 4판).
    assert dong["budget_over_pct"] == 25.0


def test_over_budget_dong_is_kept_with_its_gap():
    conditions, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], deposit_max_man=40000,
                                      area_m2=[55, 62]).normalized()
    complexes, _ = clean_complexes([row(deposit="42000")], conditions)
    dongs = group_dongs(complexes, conditions)
    assert len(dongs) == 1 and not dongs[0]["budget_match"]
    assert dongs[0]["budget_over_pct"] == 5.0


def test_dong_price_pools_complexes_and_lists_examples():
    conditions, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], deposit_max_man=40000,
                                      area_m2=[55, 62]).normalized()
    raw = [row(name="가단지", deposit="30000"), row(name="가단지", deposit="32000"),
           row(name="나단지", deposit="38000", jibun="2"), row(name="다단지", deposit="45000", jibun="3")]
    dong = group_dongs(clean_complexes(raw, conditions)[0], conditions)[0]
    assert dong["name"] == "종로구 테스트동"
    assert dong["price"]["median_man"] == 35000 and dong["price"]["new_deals"] == 4
    assert dong["price"]["budget_matching_deals"] == 3
    assert dong["complexes"][0]["name"] == "가단지"  # 계약이 많은 단지가 대표


def test_unknown_hospital_hours_are_distinct_from_closed():
    summary = hours_summary([{}, {"dutyTime1c": "2030", "dutyTime6s": "0900", "dutyTime6c": "1300"},
                             {"dutyTime7s": "1000", "dutyTime7c": "1400"}])
    assert summary["hours_unknown"] == 1
    assert summary["late_weekday"] == 1
    assert summary["sat"] == 1
    assert summary["sun"] == 1


def test_all_missing_hospital_hours_are_null_not_zero():
    summary = hours_summary([{}, {}])
    assert summary["late_weekday"] is None
    assert summary["sat"] is None
    assert summary["hours_unknown"] == 2


def test_one_cheap_contract_does_not_make_an_expensive_dong_fit():
    conditions, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], deposit_max_man=50000,
                                      area_m2=[55, 62]).normalized()
    raw = [row(name=f"단지{i}", jibun=str(i), deposit=str(v))
           for i, v in enumerate([50000, 90000, 95000, 100000, 105000, 110000, 120000, 125000])]
    dong = group_dongs(clean_complexes(raw, conditions)[0], conditions)[0]
    assert dong["price"]["budget_matching_deals"] == 1
    assert not dong["budget_match"] and dong["budget_over_pct"] > 80


def test_identical_source_rows_are_counted_once():
    """국토부 응답에 같은 계약이 여러 번 들어오는 경우가 있다(2026-12 응봉동 대림2차 11/12 5억 12층 ×4)."""
    conditions, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], deposit_max_man=60000,
                                      area_m2=[55, 62]).normalized()
    raw = ([row(deposit="50000", floor="12", contractTerm="26.12~28.12")] * 3
           + [row(deposit="50000", floor="12", contractTerm="27.01~29.01"),
              row(deposit="58000", floor="8"), row(deposit="67000", floor="6")])
    complexes, stats = clean_complexes(raw, conditions)
    assert stats["duplicates_removed"] == 3
    assert complexes[0]["price"]["new_deals"] == 3 and complexes[0]["price"]["median_man"] == 58000


def test_missing_budget_never_rejects_a_contract():
    from homefit.market import budget_ratio
    conditions, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], area_m2=[55, 62]).normalized()
    assert budget_ratio(900000, 0, conditions) == 0
    rent_only, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], deal="월세", rent_max_man=50,
                                     area_m2=[55, 62]).normalized()
    assert budget_ratio(50000, 60, rent_only) == 1.2


def test_detached_rentals_are_pooled_by_dong_without_area():
    conditions, _, _ = HomeConditions(workplaces=[{"query": "건대입구역"}], deal="월세", deposit_max_man=700,
                                      house_types=["단독다가구"], area_m2=[17]).normalized()
    raw = [{"_region_code": "11215", "_region_name": "서울특별시 광진구", "_sido": "서울특별시", "_sigungu": "광진구",
            "_house_type": "단독다가구", "_month": "202611", "_retrieved_at": "2026-12-05T00:00:00Z",
            "umdNm": "화양동", "deposit": str(dep), "monthlyRent": str(rent), "contractType": "신규", "buildYear": "1995",
            "totalFloorAr": "120", "dealYear": "2026", "dealMonth": "11", "dealDay": str(day)}
           for day, (dep, rent) in enumerate([(500, 45), (500, 50), (1000, 40), (300, 55)], 1)]
    complexes, stats = clean_complexes(raw, conditions)
    assert stats["area_or_deal_removed"] == 0 and len(complexes) == 1
    dong = group_dongs(complexes, conditions)[0]
    assert dong["name"] == "광진구 화양동" and dong["complexes"][0]["name"] == "단독·다가구"
    assert dong["budget_match"] and dong["price"]["new_deals"] == 4


def test_small_deposit_gap_in_monthly_rent_is_a_small_miss():
    from homefit.market import budget_ratio
    conditions, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], deal="월세", deposit_max_man=700,
                                      area_m2=[17]).normalized()
    assert round(budget_ratio(1000, 50, conditions), 3) == 1.025  # 300만 초과 = 월 1.25만 꼴


# ---------------------------------------------------------------------------
# v0.5.1 보증금 상한과 대표 계약 (builder/small_fixes_design.md 3장)
# ---------------------------------------------------------------------------
def wolse(deposit_max=1000, rent_max=60, **extra):
    return HomeConditions(workplaces=[{"query": "강남역"}], deal="월세", deposit_max_man=deposit_max,
                          rent_max_man=rent_max, house_types=["아파트"], area_m2=(55, 62), **extra).normalized()[0]


def test_budget_ratio_caps_huge_deposits():
    from homefit.market import budget_ratio
    cond = wolse()
    assert budget_ratio(13000, 5, cond) > 1                       # 1억 3,000만 / 월 5만은 예산 밖
    assert budget_ratio(2000, 50, cond) <= 1                      # 54.2 / 60
    assert round(budget_ratio(2000, 50, cond), 3) == round((50 + 1000 * 0.05 / 12) / 60, 3)
    assert budget_ratio(1000, 50, wolse(700, 60)) == pytest.approx((50 + 300 * 0.05 / 12) / 60)  # 화양동 사례 그대로


def test_deposit_cap_is_the_larger_of_double_and_plus_500():
    from homefit.market import budget_ratio, deposit_cap
    assert deposit_cap(wolse(300)) == 800 and deposit_cap(wolse(1000)) == 2000 and deposit_cap(wolse(3000)) == 6000
    assert budget_ratio(800, 1, wolse(300)) <= 1 < budget_ratio(801, 1, wolse(300))
    assert deposit_cap(wolse(deposit_max=None)) is None
    assert budget_ratio(99999, 5, wolse(deposit_max=None)) <= 1   # 보증금 예산이 없으면 상한도 없다
    jeonse = HomeConditions(workplaces=[{"query": "강남역"}], deal="전세", deposit_max_man=1000,
                            house_types=["아파트"]).normalized()[0]
    assert deposit_cap(jeonse) is None and budget_ratio(1500, 0, jeonse) == 1.5


def test_budget_ratio_grows_with_deposit_past_the_cap():
    from homefit.market import budget_ratio
    cond = wolse()
    values = [budget_ratio(d, 5, cond) for d in (2500, 4000, 8000, 13000)]
    assert values == sorted(values) and len(set(values)) == 4 and values[0] > 1


def test_group_dongs_counts_capped_deals_apart_from_budget_matching():
    cond = wolse()
    complexes, _ = clean_complexes([row(name="가단지", deposit="1000", rent="50"), row(name="가단지", deposit="1000", rent="52"),
                                    row(name="나단지", deposit="13000", rent="5"), row(name="나단지", deposit="8000", rent="8")], cond)
    dong = group_dongs(complexes, cond)[0]
    assert dong["price"]["budget_matching_deals"] == 2 and dong["price"]["deposit_capped_deals"] == 2
    assert dong["price"]["new_deals"] == 4


def test_cheap_quarter_capped_flag_and_deposit():
    cond = wolse()
    complexes, _ = clean_complexes([row(deposit="13000", rent="5")], cond)
    dong = group_dongs(complexes, cond)[0]
    assert not dong["budget_match"] and dong["cheap_quarter_capped"] and dong["cheap_quarter_deposit_man"] == 13000
    complexes, _ = clean_complexes([row(deposit="1000", rent="100")], cond)
    dong = group_dongs(complexes, cond)[0]
    assert not dong["budget_match"] and not dong["cheap_quarter_capped"] and dong["cheap_quarter_deposit_man"] is None


def deals_complex(deals):
    return {"name": "단지", "address": "주소", "build_year": 2000, "house_type": "아파트",
            "price": {"median_man": 50, "new_deals": len(deals)},
            "_deals": [{"deposit": d, "rent": r, "month": "202611", "retrieved_at": "x"} for d, r in deals]}


def test_complex_row_picks_one_real_contract_among_in_budget_deposits():
    from homefit.market import complex_row
    cond = wolse()
    # (500, 55), (1000, 50), (2000, 45): 보증금 예산(1,000만) 이하 두 건 중 하나, 보증금과 월세는 같은 계약의 값
    row_ = complex_row(deals_complex([(500, 55), (1000, 50), (2000, 45)]), cond)
    assert (row_["example_deposit_man"], row_["example_rent_man"]) in {(500, 55), (1000, 50)}
    assert (row_["example_deposit_man"], row_["example_rent_man"]) == (1000, 50)   # 환산 월 부담 순 (50 < 55)의 아래쪽 가운데
    assert row_["example_burden_man"] == 50


def test_complex_row_falls_back_to_over_deposit_contracts_when_all_exceed_deposit_budget():
    from homefit.market import complex_row
    cond = wolse()
    row_ = complex_row(deals_complex([(1500, 50), (2000, 45)]), cond)
    assert (row_["example_deposit_man"], row_["example_rent_man"]) in {(1500, 50), (2000, 45)}
    assert row_["example_deposit_man"] > 1000
    assert row_["example_burden_man"] == pytest.approx(row_["example_rent_man"] + (row_["example_deposit_man"] - 1000) * 0.05 / 12)


def test_complex_row_without_in_budget_uses_middle_of_all_by_rent_and_skips_deposit_filter():
    from homefit.market import complex_row
    cond = wolse()
    row_ = complex_row(deals_complex([(5000, 80), (9000, 70), (13000, 5)]), cond)  # 모두 예산 밖
    assert row_["budget_deals"] == 0
    # 월세 순 (5, 70, 80)의 가운데
    assert (row_["example_deposit_man"], row_["example_rent_man"]) == (9000, 70)


def test_complex_row_without_deposit_budget_skips_the_filter_and_jeonse_has_no_example_fields():
    from homefit.market import complex_row
    cond = wolse(deposit_max=None)
    row_ = complex_row(deals_complex([(500, 55), (1000, 50), (2000, 45)]), cond)
    assert (row_["example_deposit_man"], row_["example_rent_man"]) in {(500, 55), (1000, 50), (2000, 45)}
    jeonse = HomeConditions(workplaces=[{"query": "강남역"}], deal="전세", deposit_max_man=1000,
                            house_types=["아파트"]).normalized()[0]
    assert "example_deposit_man" not in complex_row(deals_complex([(500, 0)]), jeonse)


def test_misses_wording_when_the_cheap_quarter_is_held_back_by_the_deposit_cap():
    from homefit.home_search import misses
    cond = wolse()
    capped = {"budget_match": False, "budget_over_pct": 30.0, "cheap_quarter_capped": True,
              "cheap_quarter_deposit_man": 13000, "commute": {cond.workplaces[0].label: 10}, "complexes": [],
              "_measured": [{cond.workplaces[0].label: 10}]}
    plain = {**capped, "cheap_quarter_capped": False, "cheap_quarter_deposit_man": None}
    assert misses(capped, cond)[0] == ["보증금이 예산보다 많이 높음(싼 쪽 1/4 계약의 보증금 1억 3,000만)"]
    assert misses(plain, cond)[0] == ["예산 조금 넘음(싼 쪽 1/4 계약도 월 부담이 30% 높음)"]


# v0.6.0 보증금 상한 말한 그대로(엄격)와 환산, 동네 대표 계약
# ---------------------------------------------------------------------------
def three_deals(cond):
    return clean_complexes([row(name="가단지", deposit="900", rent="50"), row(name="가단지", deposit="1000", rent="55"),
                            row(name="가단지", deposit="1800", rent="45"), row(name="나단지", deposit="1900", rent="40")], cond)[0]


def test_strict_count_separates_deals_within_both_caps():
    cond = wolse()
    price = group_dongs(three_deals(cond), cond)[0]["price"]
    assert price["budget_matching_deals"] == 4 and price["budget_strict_deals"] == 2


def test_strict_solid_dong_ranks_above_converted_fit():
    from homefit.home_search import tier_of
    solid = {"evidence": "충분", "strict_solid": True}
    converted = {"evidence": "충분", "strict_solid": False}
    six = {"evidence": "충분(6개월)"}
    thin = {"evidence": "참고"}
    assert [tier_of(x) for x in (solid, converted, six, thin)] == [0, 1, 0, 2]


def test_deposit_strict_true_makes_over_deposit_deals_out_of_budget():
    from homefit.market import deposit_cap
    cond = wolse(deposit_strict=True)
    assert deposit_cap(cond) == 1000
    price = group_dongs(three_deals(cond), cond)[0]["price"]
    assert price["budget_matching_deals"] == 2
    assert any("보증금이 상한 이하" in text for text in cond.normalized()[1]) or "보증금이 상한 이하" in " ".join(
        HomeConditions(workplaces=[{"query": "강남역"}], deal="월세", deposit_max_man=1000, rent_max_man=60,
                       deposit_strict=True).normalized()[1])


def test_dong_example_deal_is_one_real_contract():
    cond = wolse()
    price = group_dongs(three_deals(cond), cond)[0]["price"]
    deals = {(900, 50), (1000, 55), (1800, 45), (1900, 40)}
    assert (price["example_deposit_man"], price["example_rent_man"]) in deals


def test_jeonse_strict_equals_matching():
    cond = HomeConditions(workplaces=[{"query": "강남역"}], deal="전세", deposit_max_man=40000, house_types=["아파트"],
                          area_m2=(55, 62)).normalized()[0]
    complexes, _ = clean_complexes([row(deposit="30,000"), row(deposit="35,000"), row(deposit="45,000")], cond)
    price = group_dongs(complexes, cond)[0]["price"]
    assert price["budget_strict_deals"] == price["budget_matching_deals"] == 2


def test_first_ring_is_the_same_with_and_without_region_index():
    from types import SimpleNamespace

    from homefit.regions import FIRST_RING, order_candidates

    class Index:
        def region_status(self, codes, *args):
            return {code: ("over" if int(code) % 2 else "ok") for code in codes}

    conditions = HomeConditions(workplaces=[{"query": "강남역"}], deal="전세", deposit_max_man=40000, house_types=["아파트"])
    place = SimpleNamespace(label="직장 1")
    places = [(place, SimpleNamespace(latitude=37.50, longitude=127.03), 60)]
    candidates = [{"code": f"{n:05d}", "lat": 37.50 + n * 0.02, "lon": 127.03, "radius_km": 3} for n in range(FIRST_RING + 4)]
    plain, plain_reserve, _ = order_candidates(candidates, conditions, places, object())
    indexed, indexed_reserve, used = order_candidates(candidates, conditions, places, Index())
    assert used and [r["code"] for r in plain] == [r["code"] for r in indexed] == [f"{n:05d}" for n in range(FIRST_RING)]
    assert {r["code"] for r in plain_reserve} == {r["code"] for r in indexed_reserve}


# ---------------------------------------------------------------------------
# 반경 1km 입시·교과학원 수 (소분류 코드 필터 + totalCount)
# ---------------------------------------------------------------------------
def academy_json(total, code="P10501"):
    body = {"response": {"header": {"resultCode": "00"},
                         "body": {"items": [{"indsSclsCd": code, "indsSclsNm": "입시·교과학원"}] if total else [],
                                  "totalCount": total}}}
    return json.dumps(body).encode()


async def test_academy_count_filters_by_small_class_code_and_reads_total_count_only(tmp_path):
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, content=academy_json(601))
    async with PublicData("k", PublicCache(tmp_path / "c.sqlite3"), transport=httpx.MockTransport(handler)) as api:
        data = await api.academy_count(127.04951, 37.49462)
    assert data["count"] == 601 and data["complete"] and not data["from_cache"]
    assert len(seen) == 1
    params = seen[0]
    assert params["indsSclsCd"] == "P10501" and params["numOfRows"] == "1" and params["radius"] == "1000"
    assert "indsLclsCd" not in params and params["type"] == "json"
    assert (params["cx"], params["cy"]) == ("127.05", "37.495")   # 소수 3자리로 맞춘 좌표


async def test_academy_count_rejects_an_answer_that_ignored_the_filter(tmp_path):
    def handler(request):
        return httpx.Response(200, content=academy_json(1140, code="P10603"))   # 다른 소분류가 섞여 옴
    async with PublicData("k", PublicCache(tmp_path / "c.sqlite3"), transport=httpx.MockTransport(handler)) as api:
        with pytest.raises(MapError) as error:
            await api.academy_count(127.0, 37.5)
    assert not error.value.fatal


async def test_academy_count_caches_only_the_derived_value_and_shares_rounded_points(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, content=academy_json(476))
    cache = PublicCache(tmp_path / "c.sqlite3")
    async with PublicData("k", cache, transport=httpx.MockTransport(handler)) as api:
        first = await api.academy_count(127.0001, 37.5004)
        second = await api.academy_count(127.0003, 37.4996)   # 같은 3자리 점
        assert second["from_cache"] and second["count"] == 476 and len(calls) == 1 and api.cache_hits == 1
        await api.academy_count(127.002, 37.5)
        assert len(calls) == 2
    with cache.connect() as db:
        payloads = [json.loads(row[0]) for row in db.execute("SELECT payload FROM responses")]
    assert payloads and all(set(p) == {"count", "complete", "retrieved_at"} for p in payloads)   # 행(items)은 저장하지 않는다
    assert first["retrieved_at"] == payloads[0]["retrieved_at"]


async def test_academy_count_uses_the_stale_value_when_the_fresh_call_fails(tmp_path):
    from homefit.public_data import ACADEMY_CODE, ACADEMY_NAMESPACE
    cache = PublicCache(tmp_path / "c.sqlite3")
    params = {"cx": 127.0, "cy": 37.5, "radius": 1000, "indsSclsCd": ACADEMY_CODE, "type": "json"}
    cache.put(ACADEMY_NAMESPACE, params, {"count": 90, "complete": True, "retrieved_at": "2026-10-01T00:00:00+00:00"}, -1)

    def down(request):
        return httpx.Response(400)
    async with PublicData("k", cache, transport=httpx.MockTransport(down)) as api:
        data = await api.academy_count(127.0, 37.5)
        assert data["count"] == 90 and data["stale"] and data["retrieved_at"].startswith("2026-10-01")
        assert api.stale_used == 1
    async with PublicData("k", PublicCache(tmp_path / "other.sqlite3"), transport=httpx.MockTransport(down)) as api:
        with pytest.raises(MapError):
            await api.academy_count(127.0, 37.5)   # 낡은 값도 없으면 그대로 실패


async def test_stores_rate_limit_is_retried_with_growing_wait_and_gated(tmp_path):
    import asyncio

    import httpx

    from homefit import public_data
    from homefit.cache import PublicCache
    from homefit.public_data import STORES_PATH, PublicData
    calls, active, peak = [], [0], [0]

    async def handler(request):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        await asyncio.sleep(0.01)
        active[0] -= 1
        calls.append(request.url.params.get("cx"))
        if calls.count(request.url.params.get("cx")) <= 2:
            return httpx.Response(429, text="too many")
        return httpx.Response(200, json={"header": {"resultCode": "00"}, "body": {"items": [], "totalCount": 0}})
    public = PublicData("key", PublicCache(tmp_path / "c.sqlite3"), transport=httpx.MockTransport(handler))
    public.retry_wait = 0
    await asyncio.gather(*[public.get_page(STORES_PATH, {"cx": i}) for i in range(4)])
    assert len(calls) == 12 and peak[0] <= public_data.STORES_PARALLEL
    calls.clear()
    with pytest.raises(Exception, match="429"):
        always = PublicData("key", None, transport=httpx.MockTransport(lambda r: httpx.Response(429)))
        always.retry_wait = 0
        await always.get_page(STORES_PATH, {"cx": 1})


# ---------------------------------------------------------------------------
# v0.9.1 견고성: 상가정보 429는 네 번까지, 진단 정보, 캐시만 보는 조회
# ---------------------------------------------------------------------------
async def test_stores_rate_limit_waits_up_to_four_retries_but_other_paths_only_two():
    from homefit.public_data import HOSPITAL_PATH, STORES_PATH, PublicData
    seen = []

    def stores_handler(request):
        seen.append(1)
        if len(seen) <= 4:
            return httpx.Response(429)
        return httpx.Response(200, json={"header": {"resultCode": "00"}, "body": {"items": [], "totalCount": 0}})
    public = PublicData("key", None, transport=httpx.MockTransport(stores_handler))
    public.retry_wait = 0
    await public.get_page(STORES_PATH, {"cx": 1})
    assert len(seen) == 5   # 429를 네 번 맞고 다섯 번째에 성공

    other = []

    def other_handler(request):
        other.append(1)
        return httpx.Response(429)
    public = PublicData("key", None, transport=httpx.MockTransport(other_handler))
    public.retry_wait = 0
    with pytest.raises(MapError) as caught:
        await public.get_page(HOSPITAL_PATH, {"Q0": "서울"})
    assert len(other) == 3 and caught.value.details == {"http_status": 429}   # 다른 경로는 처음 1회 + 다시 2회


async def test_stores_retry_waits_grow_and_are_jittered(monkeypatch):
    from homefit import public_data
    from homefit.public_data import STORES_PATH, PublicData
    waits = []

    async def record(seconds):
        waits.append(seconds)
    monkeypatch.setattr(public_data.asyncio, "sleep", record)
    public = PublicData("key", None, transport=httpx.MockTransport(lambda r: httpx.Response(429)))
    with pytest.raises(MapError):
        await public.get_page(STORES_PATH, {"cx": 1})
    assert len(waits) == 4
    for wait, base in zip(waits, (0.5, 1, 2, 4), strict=True):
        assert base * 0.8 <= wait <= base * 1.3


async def test_map_error_details_carry_http_status_or_exception_class_only():
    from homefit.public_data import PublicData

    def boom(request):
        raise httpx.ReadTimeout("secret serviceKey=ABC", request=request)
    public = PublicData("key", None, transport=httpx.MockTransport(boom))
    public.retry_wait = 0
    with pytest.raises(MapError) as caught:
        await public.get_page("/x", {})
    assert caught.value.as_dict() == {"code": "PUBLIC_UNAVAILABLE", "message": "공공데이터 API에 연결할 수 없습니다.",
                                      "error_class": "ReadTimeout"}
    public = PublicData("key", None, transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    public.retry_wait = 0
    with pytest.raises(MapError) as caught:
        await public.get_page("/x", {})
    assert caught.value.details == {"http_status": 503}


async def test_academy_fetch_uses_a_shorter_timeout_than_the_default(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, content=academy_json(5))
    async with PublicData("k", PublicCache(tmp_path / "c.sqlite3"), transport=httpx.MockTransport(handler)) as api:
        await api.academy_count(127.0, 37.5)
    assert seen[0]["read"] == 8 and seen[0]["connect"] == 8


async def test_academy_cached_reads_the_disk_cache_without_any_call(tmp_path):
    seen = []

    def handler(request):
        seen.append(1)
        return httpx.Response(200, content=academy_json(476))
    async with PublicData("k", PublicCache(tmp_path / "c.sqlite3"), transport=httpx.MockTransport(handler)) as api:
        assert api.academy_cached(127.0, 37.5) is None and seen == []
        await api.academy_count(127.0, 37.5)
        calls = api.calls
        found = api.academy_cached(127.0004, 37.4996)   # 같은 3자리 점
        assert found["count"] == 476 and api.calls == calls and seen == [1]
        assert api.academy_cached(127.2, 37.5) is None


async def test_stores_calls_are_paced_and_a_429_blocks_the_rest(monkeypatch):
    """상가정보는 순간 호출이 몰리면 429 뒤 약 1분 동안 막힌다(2026-12-08 실측). 간격을 두고, 429면 다시 해 보지 않고 바로 막는다."""
    import time as _time

    import httpx

    from homefit import public_data
    from homefit.kakao import MapError
    monkeypatch.setattr(public_data, "STORES_MIN_INTERVAL", 0.05)
    statuses = iter([200, 200, 429])
    seen = []

    def handler(request):
        seen.append(_time.monotonic())
        status = next(statuses)
        body = {"header": {"resultCode": "00"}, "body": {"items": [], "totalCount": 0}} if status == 200 else {}
        return httpx.Response(status, json=body)

    public = public_data.PublicData("k", transport=httpx.MockTransport(handler))
    for _ in range(2):
        await public.get_page(public_data.STORES_PATH, {})
    assert seen[1] - seen[0] >= 0.045
    try:
        await public.get_page(public_data.STORES_PATH, {})
        raise AssertionError("429 should fail")
    except MapError as error:
        assert error.details.get("http_status") == 429
    assert len(seen) == 3   # 429는 다시 해 보지 않는다
    try:
        await public.get_page(public_data.STORES_PATH, {})
        raise AssertionError("blocked")
    except MapError as error:
        assert error.details.get("http_status") == 429
    assert len(seen) == 3   # 막힌 동안은 보내지도 않는다


# ---- v0.10.0 카카오 역 검색 ------------------------------------------------------------
async def test_kakao_station_strips_line_tail_and_keeps_exact_station_names_only():
    from homefit.kakao import KakaoMaps
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        docs = [{"place_name": "군자역 5호선", "x": "127.0795", "y": "37.5571", "address_name": "서울 광진구"},
                {"place_name": "군자역 7호선", "x": "127.0797", "y": "37.5572", "address_name": "서울 광진구"},
                {"place_name": "군자역 신분당선", "x": "127.08", "y": "37.557", "address_name": "서울 광진구"},
                {"place_name": "군자역 1번 출구", "x": "127.0", "y": "37.5", "address_name": "서울"},
                {"place_name": "군자역사거리", "x": "127.0", "y": "37.5", "address_name": "서울"}]
        return httpx.Response(200, json={"documents": docs})

    async with KakaoMaps("k", transport=httpx.MockTransport(handler)) as maps:
        found = await maps.station("군자")
        again = await maps.station("군자")
    assert [p.name for p in found] == ["군자역", "군자역", "군자역"] and again == found
    assert seen == [{"query": "군자역", "category_group_code": "SW8", "size": "5"}]   # 두 번째는 캐시
