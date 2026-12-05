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
