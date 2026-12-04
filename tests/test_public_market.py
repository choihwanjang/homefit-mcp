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
    assert dong["budget_over_pct"] == 4.2  # 둘째 계약: 보증금 3,000만 초과 → 월 12.5만 꼴, (50+12.5)/60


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
