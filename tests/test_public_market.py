from urllib.parse import parse_qs

import httpx
import pytest

from homefit.cache import PublicCache
from homefit.conditions import HomeConditions
from homefit.kakao import MapError
from homefit.life import hours_summary
from homefit.market import clean_complexes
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
    conditions, _, _ = HomeConditions(workplaces=[{"query": "판교역"}], deposit_max_man=40000).normalized()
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
    assert not complexes


def test_near_budget_candidate_kept_but_not_marked_as_exact_match():
    conditions, _, _ = HomeConditions(workplaces=[{"query": "강남역"}], deposit_max_man=40000).normalized()
    complexes, _ = clean_complexes([row(deposit="42000")], conditions)
    assert len(complexes) == 1
    assert not complexes[0]["budget_match"]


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
