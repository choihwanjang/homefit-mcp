"""v0.7.0 고객 만족 개선(builder/customer_fit_design.md): 왜 이 동네인가, 빠진 지역, 결함 고치기, 지도 링크, 계약 값 문단, 캐시, 단계별 시간."""
import copy
import importlib.util
import json
import re
import time
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from test_brief import REQUEST
from test_brief import result as base_result
from test_home_pipeline import FakeMaps, FakePublic, FakeRoutes, conditions
from test_quality_regressions import run_complexes
from test_report import _item, _place

from homefit import links, server
from homefit.brief import (
    absent_line,
    deal_basis_line,
    exchange_line,
    filter_text,
    listing_line,
    render_detail,
    render_summary,
    summary_parts,
    visible_length,
)
from homefit.cache import PublicCache
from homefit.conditions import KST, HomeConditions
from homefit.home_search import absent_regions, search, station_lines_near
from homefit.kakao import MapError
from homefit.market import clean_complexes, group_dongs
from homefit.public_data import PublicData, rent_ttl
from homefit.report import (
    DEAL_ENDED_NOTE,
    JEONSE_GUARD,
    SAFETY_NOTE,
    tradeoff_lines,
)


def bullet(text, name):
    return next(line for line in text.splitlines() if line.startswith(f"- **{name}**"))


def single_result(*, commutes=(40, 40), prices=(35000, 36000), line="경강선", lines=None, names=None):
    """장소 1곳(서버가 붙인 이름 '직장1')과 맞는 동네 둘."""
    data = copy.deepcopy(base_result())
    data["conditions"]["workplaces"] = [_place("직장1", "판교역")]
    data["given"]["places"] = data["given"]["places"][:1]
    data["results"] = [_item(name, rank, price, 3) for rank, (name, price) in
                       enumerate(zip(names or ["광주시 곤지암읍 곤지암리", "광주시 송정동"], prices, strict=True), 1)]
    for item, minutes in zip(data["results"], commutes, strict=True):
        item["commute"] = {"직장1": minutes}
        item["life"]["nearest_station"] = {"places": [{"name": f"곤지암역 {line}", "straight_distance_m": 313}]}
        item["distance_km"] = {"직장1": 4.2}
    data["places"] = [{"label": "직장1", "name": "판교역", "longitude": 127.1, "latitude": 37.39, "sido": "경기",
                       "sigungu": "성남시 분당구", "station_lines": lines if lines is not None else {"경강선": "판교역"}}]
    return data


# ---- P1: 왜 이 동네인가 ---------------------------------------------------------------
def test_reason_same_line():
    text = render_summary(single_result(names=["광주시 곤지암리", "광주시 송정동"]))
    line = bullet(text, "광주시 곤지암리")
    assert "곤지암역(313m)과 판교역이 같은 경강선" in line and "곤지암역 경강선 313m" not in line


def test_reason_same_line_skips_branched():
    data = single_result(line="1호선", lines={"1호선": "판교역"})
    assert "같은 1호선" not in render_summary(data)


def test_reason_same_station_skipped():
    data = single_result(lines={"경강선": "곤지암역"})
    assert "같은 경강선" not in render_summary(data)


def test_reason_same_line_with_several_places_names_the_person():
    data = single_result()
    data["conditions"]["workplaces"] = [_place("엄마", "판교역"), _place("아빠", "수원역")]
    data["given"]["places"] = data["given"]["places"] * 2
    for item in data["results"]:
        item["commute"] = {"엄마": 40, "아빠": 40}
    data["places"].append({**data["places"][0], "label": "아빠", "name": "수원역", "station_lines": {"경강선": "수원역"}})
    data["places"][0]["label"] = "엄마"
    data["places"][0]["station_lines"] = {}
    assert "아빠 수원역과 같은 경강선(곤지암역 313m)" in render_summary(data)


def test_reason_unique_only():
    def reasons(commutes):
        data = single_result(commutes=commutes, lines={}, line="경강선", names=["광주시 곤지암리", "광주시 송정동"])
        return render_summary(data)
    assert "이 중 통근이 가장 짧아요" not in reasons((40, 40))
    assert "이 중 통근이 가장 짧아요" not in reasons((38, 40))   # 2분 차이
    text = reasons((37, 40))                                    # 3분 차이
    assert "이 중 통근이 가장 짧아요" in bullet(text, "광주시 곤지암리")
    assert "이 중 통근이 가장 짧아요" not in bullet(text, "광주시 송정동")


def test_reason_cheapest_needs_five_percent_gap():
    near = render_summary(single_result(prices=(35000, 36000), names=["광주시 곤지암리", "광주시 송정동"]))   # 약 2.8% 차이
    far = render_summary(single_result(prices=(30000, 36000), lines={}, names=["광주시 곤지암리", "광주시 송정동"]))
    assert "이 중 전세가 가장 낮아요" not in near
    assert "이 중 전세가 가장 낮아요" in bullet(far, "광주시 곤지암리")


def test_reason_never_uses_school():
    data = single_result(commutes=(37, 40), prices=(30000, 36000))
    data["conditions"]["household"] = "가족"
    for item in data["results"]:
        item["life"]["school"] = {"status": "verified", "plan": {}, "elementary": {
            "status": "zone", "varies": [], "schools": [{"name": "산양초등학교", "distance_m": 300}]}}
    text = render_summary(data)
    for item in data["results"]:
        line = bullet(text, item["name"])
        lead = line.split("최근 계약")[0]
        assert "학급" not in lead and "학생" not in lead


def test_lead_is_at_most_one_and_follows_priority():
    # 같은 노선 + 가장 짧음 + 가장 쌈이 한꺼번에 해당해도 장점은 하나(같은 노선)
    data = single_result(commutes=(37, 40), prices=(30000, 36000), names=["광주시 곤지암리", "광주시 송정동"])
    line = bullet(render_summary(data), "광주시 곤지암리")
    assert "같은 경강선" in line and "이 중" not in line
    # 같은 노선이 없고 가장 싼과 가장 짧음이 함께 해당하면 가장 싼이 이긴다
    data = single_result(commutes=(37, 40), prices=(30000, 36000), lines={}, names=["광주시 곤지암리", "광주시 송정동"])
    line = bullet(render_summary(data), "광주시 곤지암리")
    assert "이 중 전세가 가장 낮아요" in line and "가장 짧아요" not in line
    # 읍·면은 같은 노선보다 먼저, 한 문장으로
    data = single_result(commutes=(37, 40), prices=(30000, 36000))
    data["results"][0]["distance_km"] = {"직장1": 21.3}
    line = bullet(render_summary(data), "광주시 곤지암읍 곤지암리")
    assert "같은 경강선" not in line and "이 중" not in line and "읍 지역이지만" in line


def test_most_deals_reason_is_gone():
    data = single_result(names=["광주시 곤지암리", "광주시 송정동"])
    data["results"][0]["price"]["budget_matching_deals"] = 20
    data["results"][0]["price"]["new_deals"] = 30
    assert "가장 많았" not in render_summary(data)


def test_reason_deterministic():
    data = single_result(commutes=(37, 40), prices=(30000, 36000))
    assert render_summary(data) == render_summary(copy.deepcopy(data))


def test_reasons_are_not_used_for_alternatives():
    data = single_result(commutes=(37, 40), prices=(30000, 36000))
    for item in data["results"]:
        item.update(fits=False, misses=["통근 2분 초과"])
    text = render_summary(data)
    assert "이 중" not in text and "같은 경강선" not in text


def test_surprise_eup():
    data = single_result(lines={})
    data["results"][0]["distance_km"] = {"직장1": 21.3}
    line = bullet(render_summary(data), "광주시 곤지암읍 곤지암리")
    assert line.startswith("- **광주시 곤지암읍 곤지암리**: 판교역에서 직선 21km인 읍 지역")
    assert "대중교통" in line and "순위에 들었어요" in line   # 통근 쪽 이유가 없으면 통근 시간으로 말한다
    assert "읍 지역" not in bullet(render_summary(data), "광주시 송정동")


def test_surprise_keeps_rank_and_adds_region_guide():
    data = single_result(lines={})
    data["results"][0]["distance_km"] = {"직장1": 21.3}
    text = render_summary(data)
    assert text.index("| 1. 곤지암리 |") < text.index("| 2. 송정동 |")
    assert [item["rank"] for item in data["results"]] == [1, 2]
    assert '멀게 느껴지는 곳이 있으면 "' in text and '안에서만"처럼 지역을 말해 주세요.' in text
    data["given"]["region_queries"] = True
    assert "멀게 느껴지는" not in render_summary(data)


def test_surprise_adds_a_check_point_in_detail():
    data = single_result(lines={})
    data["results"][0]["distance_km"] = {"직장1": 21.3}
    assert "외곽 노선은 열차·버스 간격이 길 수 있어요" in render_detail(data, data["results"][0])
    assert "외곽 노선" not in render_detail(data, data["results"][1])


class SilentMaps:
    async def category(self, point, code, radius, query=None):
        raise MapError("MAP_UNAVAILABLE", "연결할 수 없음")


async def test_places_station_lookup_failure_is_silent():
    assert await station_lines_near(object(), SilentMaps()) == {}

    class Maps(FakeMaps):
        async def category(self, center, code, radius, query=None):
            if code == "SW8" and radius == 500:
                raise MapError("MAP_UNAVAILABLE", "연결할 수 없음")
            return await super().category(center, code, radius, query)

    result = await search(conditions(), Maps(), FakeRoutes(), FakePublic(), now=datetime(2026, 12, 4, 22, tzinfo=KST))
    assert result["status"] != "error" and not [u for u in result["unverified"] if "station" in json.dumps(u)]
    assert all(place["station_lines"] == {} for place in result["places"])


async def test_station_lines_are_read_from_kakao_names():
    class Maps:
        async def category(self, point, code, radius, query=None):
            return {"places": [{"name": "판교역 신분당선", "straight_distance_m": 90},
                               {"name": "판교역 경강선", "straight_distance_m": 120},
                               {"name": "서울역", "straight_distance_m": 300}]}
    assert await station_lines_near(object(), Maps()) == {"신분당선": "판교역", "경강선": "판교역"}


# ---- P2: 빠진 지역 -------------------------------------------------------------------
def cond_obj():
    return HomeConditions(workplaces=[{"query": "판교역", "max_min": 40}], deposit_max_man=40000).normalized()[0]


def absent_inputs(over=32.4, measured_minutes=35, shown_region="강남구"):
    cond = cond_obj()
    label = cond.workplaces[0].label
    place = {"label": label, "name": "판교역", "sido": "경기", "sigungu": "성남시 분당구", "station_lines": {}}
    pool = [{"sido": "경기도", "sigungu": "성남시 분당구", "key": "a", "dong": "삼평동", "_measured": [{label: measured_minutes}],
             "budget_over_pct": over, "budget_match": over == 0, "evidence": "충분" if over == 0 else None}]
    results = [{"sido": "서울특별시", "sigungu": shown_region}]
    return results, [*results, *pool], [place], cond


def test_absent_budget_line():
    results, measured, places, cond = absent_inputs()
    absent = absent_regions(results, measured, places, cond)
    line = absent_line({"absent": absent})
    assert "성남시 분당구" in line and "32%" in line and line.startswith("판교역이 있는 성남시 분당구는")


def test_absent_skipped_when_present():
    results, measured, places, cond = absent_inputs(shown_region="성남시 분당구")
    results[0]["sido"] = "경기도"
    assert absent_regions(results, measured, places, cond) == []


def test_absent_skipped_when_pool_empty():
    results, _, places, cond = absent_inputs()
    assert absent_regions(results, results, places, cond) == []


def test_absent_one_line_only():
    cond = HomeConditions(workplaces=[{"query": "판교역", "max_min": 40}, {"query": "수원역", "max_min": 40}],
                          deposit_max_man=40000).normalized()[0]
    labels = [w.label for w in cond.workplaces]
    places = [{"label": labels[0], "name": "판교역", "sido": "경기", "sigungu": "성남시 분당구"},
              {"label": labels[1], "name": "수원역", "sido": "경기", "sigungu": "수원시 팔달구"}]
    measured = [{"sido": "경기도", "sigungu": p["sigungu"], "key": p["sigungu"], "dong": "가동", "budget_over_pct": 20,
                 "_measured": [{labels[0]: 30, labels[1]: 30}], "budget_match": False, "evidence": None} for p in places]
    out = absent_regions([{"sido": "서울특별시", "sigungu": "강남구"}], measured, places, cond)
    assert len(out) == 1


def test_absent_commute_when_nothing_reaches():
    results, measured, places, cond = absent_inputs(measured_minutes=70)
    line = absent_line({"absent": absent_regions(results, measured, places, cond)})
    assert "40분을 넘었어요" in line and "상한" not in line


def test_absent_line_sits_between_groups_and_tradeoffs_and_is_dropped_at_level_two():
    data = single_result()
    data["absent"] = [{"kind": "budget", "region": "성남시 분당구", "place": "판교역", "measured": 9, "name": "삼평동",
                       "over_pct": 32.4}]
    data["tradeoffs"] = []
    body, _ = summary_parts(data, 0)
    assert any("32% 높아 빠졌어요" in line for line in body)
    assert not any("32%" in line for line in summary_parts(data, 2)[0])


# ---- P3: 결함 ------------------------------------------------------------------------
COMMUTE_TRADEOFF = {"kind": "commute", "label": "직장1", "move": "통근", "from": 40, "to": 60, "fits_before": 2,
                    "fits_after": 4, "gained": ["가동", "나동"], "top_k": 5, "top_k_at": None}


def test_tradeoff_hides_auto_label():
    cond = {"workplaces": [{"label": "직장1", "kind": "직장"}]}
    assert "직장1" not in tradeoff_lines([COMMUTE_TRADEOFF], cond)[0]
    both = {"workplaces": [{"label": "엄마", "kind": "직장"}, {"label": "아빠", "kind": "직장"}]}
    assert tradeoff_lines([{**COMMUTE_TRADEOFF, "label": "엄마"}], both)[0].startswith("- 엄마 통근을 60분까지")


def test_tradeoff_has_no_before_count():
    line = tradeoff_lines([COMMUTE_TRADEOFF])[0]
    assert "곳 →" not in line and "가동, 나동도 맞아요" in line
    bare = tradeoff_lines([{**COMMUTE_TRADEOFF, "gained": []}])[0]
    assert "맞는 동네가 2곳 더 있어요" in bare


def test_tradeoff_budget_over_30_dropped():
    budget = {"kind": "budget", "pct": 30, "deal": "월세", "deposit_from": 3000, "rent_from": 100, "deposit_to": 3900,
              "rent_to": 130, "fits_before": 2, "fits_after": 4, "top_k": 5, "gained": ["가동"], "top_k_at_pct": 75}
    line = tradeoff_lines([budget])[0]
    assert "보증금 3,900만·월 130만으로 올리면 가동도 맞아요" in line and "%" not in line
    assert tradeoff_lines([{**budget, "pct": 75}]) == []


async def test_fit_table_uses_ok_range():
    result = await run_complexes(["가단지", "나단지", "다단지"], {"1": 30, "2": 38, "3": 51})
    item = result["results"][0]
    assert item["commute_range_ok"] == {"엄마": [30, 38]} or list(item["commute_range_ok"].values()) == [[30, 38]]
    text = render_summary(result)
    row = next(line for line in text.splitlines() if line.startswith("| 1."))
    assert "30∼38분" in row and "51" not in row
    assert "단지 3곳 중 1곳은" in text and "51분" in text


def test_summary_has_no_dev_words():
    for data in (base_result(), base_result(many=3, family=True), base_result(wolse=True)):
        text = render_summary(data)
        for word in ("중앙값", "상한 안", "잰 단지", "연 5%", "신규 ", "직장1"):
            assert word not in text, word
        assert not re.search(r"\d+/\d+건", text)


def test_exchange_line_amount():
    cond = {"deal": "월세", "deposit_max_man": 3000}
    assert "월세 약 4.2만을 더한 값으로 예산과 견줬어요" in exchange_line(cond)
    assert "3,000만보다 높은 집은 더 내는 보증금 1,000만마다" in exchange_line(cond)


def test_contract_piece_and_heads_use_customer_words():
    data = base_result(wolse=True)
    price = data["results"][0]["price"]
    price.update(budget_matching_deals=5, new_deals=5, budget_strict_deals=4)
    text = render_summary(data)
    assert "최근 계약 5건 모두 예산 안" in text and "보증금 3,000만 이하)" not in text   # 맞는 묶음에서는 괄호가 없다
    from homefit.brief import contract_piece
    assert contract_piece(data["results"][0], data["conditions"], True, "more") == \
        "최근 계약 5건 모두 예산 안(4건만 보증금 3,000만 이하)"
    assert "가운데 값(보증금 / 월세)" in text
    assert "(계약 적음)" not in text
    jeonse = render_summary(base_result())
    assert "| 전세 |" in jeonse and "통근(남편·아내)" in jeonse


def test_commute_head_marks_ranges():
    data = single_result()
    data["results"][0]["commute_range"] = {"직장1": [30, 40]}
    assert "| 동네 | 통근(단지에 따라) |" in render_summary(data)
    assert "| 동네 | 통근 |" in render_summary(single_result())


def test_basis_block_is_one_bulleted_block():
    data = single_result()
    tail = summary_parts(data)[1]
    block = tail[0]
    assert block.startswith("**기준**\n- 가격: 2026.09∼11에 실제 계약된 값이에요(갱신 계약·관리비 제외). ")
    assert "지금 나온 매물은 이보다 높을 수 있어요." in block
    lines = block.splitlines()
    assert all(line.startswith("- ") for line in lines[1:]) and lines[2].startswith("- 통근: 2026-12-07(월) 대중교통 예상 시간이에요.")
    assert "자동차" not in block and "신규" not in block and "(현재 매물 아님)" not in block
    assert sum(1 for t in tail if t.startswith("**기준**")) == 1 and tail[-1].startswith("다시 찾기: `")
    assert tail[-2].startswith("동네 이름을 말하면 더 자세히 보여 드려요. 조건은 바꿀 것만")


# ---- P4: 매물 지도 ---------------------------------------------------------------------
def cond_of(**extra):
    return HomeConditions(workplaces=[{"query": "판교역"}], **extra).normalized()[0].model_dump(mode="json")


def test_filter_text_rent():
    cond = cond_of(deal="월세", deposit_max_man=3000, rent_max_man=100, house_types=["아파트"], area_m2=[54, 64])
    assert filter_text(cond) == "월세 · 아파트 · 보증금 3,000만 이하 · 월 100만 이하 · 전용 54∼64㎡"


def test_filter_text_jeonse():
    cond = cond_of(deal="전세", deposit_max_man=50000, house_types=["아파트"], area_m2=[79, 89])
    assert filter_text(cond) == "전세 · 아파트 · 5억 이하 · 전용 79∼89㎡"


def test_filter_text_no_budget():
    cond = cond_of(deal="전세", house_types=["아파트"], area_m2=[79, 89])
    assert "이하" not in filter_text(cond) and filter_text(cond).startswith("전세 · 아파트")


def test_filter_text_room_types():
    cond = cond_of(deal="월세", house_types=["오피스텔", "연립다세대", "단독다가구"])
    assert "오피스텔/빌라/단독·다가구" in filter_text(cond) and "연립" not in filter_text(cond)


def test_naver_url_default_unchanged():
    plain = "https://fin.land.naver.com/map?center=127.10840-37.28682&zoom=16"
    assert links.naver_land_url(127.1084, 37.28682) == plain


def test_naver_url_adds_confirmed_filters():
    rent = HomeConditions(workplaces=[{"query": "판교역"}], deal="월세", deposit_max_man=3000, rent_max_man=100,
                          house_types=["아파트"], area_m2=[54, 64])
    url = links.naver_land_url(127.1084, 37.28682, rent)
    assert url == ("https://fin.land.naver.com/map?center=127.10840-37.28682&zoom=16"
                   "&tradeTypes=B2&realEstateTypes=A01&warrantyPrice=0-30000000&rentPrice=0-1000000"
                   "&space=54-64&exclusiveSpaceMode=true")
    assert "layer" not in url
    nobudget = HomeConditions(workplaces=[{"query": "판교역"}], deal="월세", house_types=["아파트"])
    url = links.naver_land_url(127.1084, 37.28682, nobudget)
    assert "warrantyPrice" not in url and "rentPrice" not in url
    assert links.naver_land_url(127.1084, 37.28682, rent, with_filter=False).endswith("zoom=16")


def test_naver_url_single_house_types_and_jeonse():
    """사람이 복사한 주소의 코드: 오피스텔 A02, 빌라 A05-A06-A07-C02, 원룸·단독/다가구 C01-C03, 전세 B1."""
    single = HomeConditions(workplaces=[{"query": "강남역"}], deal="월세", deposit_max_man=1000, rent_max_man=60,
                            house_types=["오피스텔", "연립다세대", "단독다가구"], area_m2=[15, 40])
    url = links.naver_land_url(127.0, 37.5, single)
    assert "&realEstateTypes=A02-A05-A06-A07-C02-C01-C03&" in url
    assert "rentPrice=0-600000" in url and "space=15-40&exclusiveSpaceMode=true" in url
    jeonse = HomeConditions(workplaces=[{"query": "판교역"}], deal="전세", deposit_max_man=50000, house_types=["아파트"])
    url = links.naver_land_url(127.0, 37.5, jeonse)
    assert "tradeTypes=B1&realEstateTypes=A01&warrantyPrice=0-500000000" in url and "rentPrice" not in url


def test_naver_unknown_code_drops_estate_filter(monkeypatch):
    monkeypatch.setitem(links.NAVER_ESTATE_CODES, "오피스텔", None)
    mixed = HomeConditions(workplaces=[{"query": "판교역"}], deal="전세", house_types=["아파트", "오피스텔"])
    url = links.naver_land_url(127.1084, 37.28682, mixed)
    assert "tradeTypes=B1" in url and "realEstateTypes" not in url


def test_filtered_link_is_replaced_by_plain_link_only_at_level_four():
    data = single_result()
    for item in data["results"]:
        item["links"]["naver_land_map"] = "https://fin.land.naver.com/map?center=1-2&zoom=16&tradeTypes=B2"
        item["links"]["naver_land_map_plain"] = "https://fin.land.naver.com/map?center=1-2&zoom=16"
    assert "tradeTypes=B2" in render_summary(data)
    assert "tradeTypes" in "\n".join(summary_parts(data, 3)[0])
    body, _ = summary_parts(data, 4)
    assert "tradeTypes" not in "\n".join(body)


def test_listing_line_in_summary_and_detail():
    data = single_result()
    cond = data["conditions"]
    given = data.get("given")
    assert filter_text(cond, given=given) in listing_line(cond, given)
    assert filter_text(cond, given=given) in render_summary(data)
    detail = render_detail(data, data["results"][0])
    assert f"- 매물 확인: [네이버 부동산 지도](https://land.example/1) — `{filter_text(cond, given=given)}` 조건으로 열려요" in detail
    assert "추천" not in detail.split("- 매물 확인")[1]


# ---- P5: 계약 값 ---------------------------------------------------------------------
def test_deal_basis_months():
    def line(months):
        return deal_basis_line({"months": months, "conditions": cond_of(deal="전세")}, with_filter=False)
    assert line(["202609", "202610", "202611"]).startswith("값은 2026.09∼11에 실제 계약된 금액이에요.")
    assert line(["202611"]).startswith("값은 2026.11에 실제")
    assert "2025.12∼2026.02에" in line(["202512", "202601", "202602"])


def test_summary_keeps_deal_basis_at_level5():
    data = base_result(many=8, family=True)
    for level in range(6):
        block = summary_parts(data, level)[1][0]
        assert block.startswith("**기준**\n- 가격: ") and "이보다 높을 수 있어요" in block
    assert "걸러 주세요" in summary_parts(data, 4)[1][0] and "걸러" not in summary_parts(data, 5)[1][0]
    assert "로 열려요" in summary_parts(data, 3)[1][0] and "로 열려요" not in summary_parts(data, 4)[1][0]


def rows(month, day, deposit, n=1, name="가단지"):
    return [{"aptNm": name, "deposit": str(deposit), "monthlyRent": "0", "excluUseAr": "59", "contractType": "신규",
             "umdNm": "가동", "jibun": str(i + 1), "buildYear": "2000", "dealYear": month[:4], "dealMonth": month[4:],
             "dealDay": str(day), "floor": str(i), "_region_code": "11110", "_region_name": "서울특별시 종로구",
             "_sido": "서울특별시", "_sigungu": "종로구", "_house_type": "아파트", "_month": month,
             "_retrieved_at": "2026-12-06T00:00:00+00:00"} for i in range(n)]


def test_price_has_latest_deal_and_monthly_medians():
    cond = HomeConditions(workplaces=[{"query": "판교역"}], deal="전세", deposit_max_man=50000,
                          house_types=["아파트"], area_m2=[54, 64]).normalized()[0]
    raw = rows("202609", 3, 45000, 5) + rows("202610", 20, 46000, 2) + rows("202611", 28, 46000, 6)
    dongs = group_dongs(clean_complexes(raw, cond)[0], cond)
    price = dongs[0]["price"]
    assert price["latest_deal"] == "2026-11-28"
    assert [m["month"] for m in price["monthly"]] == ["2026-09", "2026-10", "2026-11"]
    assert price["monthly"][0] == {"month": "2026-09", "n": 5, "median_man": 45000}


def test_detail_shows_latest_deal_and_monthly_only_with_enough_deals():
    data = base_result()
    item = data["results"][0]
    item["price"].update(latest_deal="2026-11-28", monthly=[{"month": "2026-09", "n": 7, "median_man": 45000},
                                                          {"month": "2026-11", "n": 6, "median_man": 46000}])
    text = render_detail(data, item)
    assert "가장 최근 계약 11월 28일" in text
    assert "  - 달마다: 9월 가운데 값 4억 5,000만(7건) → 11월 4억 6,000만(6건)" in text
    item["price"]["monthly"][1]["n"] = 4
    assert "달마다" not in render_detail(data, item)
    assert DEAL_ENDED_NOTE in text


# ---- P8: 가족·1인 공백 --------------------------------------------------------------------
def test_detail_has_car_links():
    data = single_result()
    item = data["results"][0]
    item["links"]["car"] = [{"label": "직장1", "name": "판교역", "url": "https://map.kakao.com/link/by/car/a/b"}]
    text = render_detail(data, item)
    assert "- 자동차 길: [판교역까지](https://map.kakao.com/link/by/car/a/b)" in text and "자동차 시간은 재지 않았어요" in text


async def test_car_links_use_the_documented_kakao_form():
    result = await search(conditions(), FakeMaps(), FakeRoutes(), FakePublic(), now=datetime(2026, 12, 4, 22, tzinfo=KST))
    cars = result["results"][0]["links"]["car"]
    assert len(cars) == 2
    assert all(c["url"].startswith("https://map.kakao.com/link/by/car/") and c["url"].count(",") == 4 for c in cars)
    assert "," not in cars[0]["url"].split("/car/")[1].split("/")[0].split(",")[0]


def test_detail_safety_line_has_no_grade():
    data = single_result()
    text = render_detail(data, data["results"][0])
    assert SAFETY_NOTE in text
    for word in ("안전한", "위험", "등급", "점수"):
        assert word not in SAFETY_NOTE


def test_jeonse_guard_line_rules():
    apt = base_result()
    assert JEONSE_GUARD not in render_summary(apt) and "등기부등본" not in render_summary(apt)   # 아파트 전세: 요약에는 없다
    assert JEONSE_GUARD in render_detail(apt, apt["results"][0])      # 상세에는 있다
    villa = base_result()
    villa["conditions"]["house_types"] = ["연립다세대"]
    from homefit.brief import JEONSE_GUARD_BULLET
    assert f"- {JEONSE_GUARD_BULLET}" in render_summary(villa)
    assert JEONSE_GUARD_BULLET not in summary_parts(villa, 3)[1][0]   # 3단계부터 뺀다
    wolse = base_result(wolse=True)
    wolse["conditions"]["deposit_max_man"] = 5000
    assert JEONSE_GUARD_BULLET not in render_summary(wolse)
    assert JEONSE_GUARD in render_detail(wolse, wolse["results"][0])
    small = base_result(wolse=True)
    assert JEONSE_GUARD not in render_detail(small, small["results"][0])


def test_detail_location_line():
    data = single_result()
    assert "- 위치: 판교역에서 직선 4.2km" in render_detail(data, data["results"][0])
    data["conditions"]["workplaces"] = [_place("엄마", "판교역"), _place("아빠", "수원역")]
    data["places"] = [{**data["places"][0], "label": "엄마"}, {**data["places"][0], "label": "아빠", "name": "수원역"}]
    data["results"][0]["distance_km"] = {"엄마": 9.8, "아빠": 7.1}
    data["results"][0]["commute"] = {"엄마": 30, "아빠": 30}
    assert "- 위치: 엄마 판교역 직선 9.8km · 아빠 수원역 직선 7.1km" in render_detail(data, data["results"][0])


# ---- 길이 ---------------------------------------------------------------------------------
@pytest.mark.parametrize("places", [3, 4])
def test_summary_under_limit_worst_case(places):
    data = base_result(many=8, family=True)
    data["conditions"]["workplaces"] = [_place("엄마", "판교역"), _place("아빠", "수원역"), _place("할머니", "동탄역")]
    if places == 4:   # 셋이 함께 다니는 학교(긴 호칭, 3명 주 5회)
        data["conditions"]["workplaces"].append({**_place("엄마+아빠+할머니", "아주긴이름의대학교"), "kind": "학교", "people": 3})
    data["given"]["places"] = [{**data["given"]["places"][0], "people": index == 3} for index in range(places)]
    data["conditions"]["house_types"] = ["오피스텔", "연립다세대"]
    data["places"] = [{"label": w["label"], "name": w["query"], "sido": "경기", "sigungu": "성남시 분당구",
                       "station_lines": {"경강선": w["query"]}} for w in data["conditions"]["workplaces"]]
    long_link = "https://fin.land.naver.com/map?center=127.10840-37.28682&zoom=16&tradeTypes=B2&realEstateTypes=A01&warrantyPrice=0-30000000"
    for index, item in enumerate(data["results"]):
        item["commute"] = {"엄마": 30 + index, "아빠": 31, "할머니": 32}
        item["distance_km"] = {"엄마": 25.0, "아빠": 21.0, "할머니": 22.0}
        if places == 4:
            item["commute"]["엄마+아빠+할머니"], item["distance_km"]["엄마+아빠+할머니"] = 33, 23.0
        item["name"] = f"경기도 아주긴이름의시 아주긴이름의면 아주긴이름의리{index}"
        item["links"]["naver_land_map"] = long_link
        item["life"]["nearest_station"] = {"places": [{"name": "아주긴이름의역 경강선", "straight_distance_m": 300}]}
    data["absent"] = [{"kind": "budget", "region": "성남시 분당구", "place": "판교역", "measured": 9, "name": "삼평동",
                       "over_pct": 32.4}]
    text = render_summary(data)
    assert visible_length(text) <= 2000 and len(text) <= 3200, (visible_length(text), len(text))
    lines = text.rstrip().splitlines()
    assert lines[-1].startswith("다시 찾기: `") and "**기준**" in text


def test_summary_end_lines_unchanged():
    text = render_summary(base_result())
    assert "\n\n다시 찾기: `" in text and text.rstrip().splitlines()[-1].startswith("다시 찾기: `")
    assert server.end_line("ok", 5) == "(HomeFit 결과 끝 · 상태 ok · 동네 5곳)"
    assert "### 조건에 맞는 동네" in text and "\n\n동네 이름을 말하면 더 자세히 보여 드려요." in text


def test_more_group_has_its_note_between_title_and_table():
    data = base_result(wolse=True)
    data["results"][0]["strict_solid"] = False
    text = render_summary(data)
    assert ("### 보증금을 더 내면 맞는 동네\n월세는 예산보다 낮지만 보증금이 3,000만을 넘는 계약이 많은 곳이에요.\n\n| 동네 |"
            in text)


# ---- P6: 같은 날 같은 조건 같은 결과 --------------------------------------------------------
def month_ago(n):
    today = datetime.now(KST)
    index = today.year * 12 + today.month - 1 - n
    return f"{index // 12}{index % 12 + 1:02d}"


def make_public(tmp_path, state):
    body = {"response": {"header": {"resultCode": "000"},
                         "body": {"items": {"item": [{"aptNm": "가", "dealYear": "2026"}]}, "totalCount": 1}}}

    def handler(request):
        state["n"] += 1
        return httpx.Response(state.get("status", 200), json=body)

    public = PublicData("key", PublicCache(tmp_path / "c.sqlite3"), transport=httpx.MockTransport(handler))
    public.retry_wait = 0
    return public


async def test_recent_month_cache_is_one_day(tmp_path, monkeypatch):
    state = {"n": 0}
    base = time.time()
    async with make_public(tmp_path, state) as public:
        await public.rents("아파트", "11110", month_ago(1))
        await public.rents("아파트", "11110", month_ago(1))
        assert state["n"] == 1
        monkeypatch.setattr(time, "time", lambda: base + 25 * 3600)
        await public.rents("아파트", "11110", month_ago(1))
        assert state["n"] == 2


async def test_old_month_cache_is_thirty_days(tmp_path, monkeypatch):
    state = {"n": 0}
    base = time.time()
    async with make_public(tmp_path, state) as public:
        await public.rents("아파트", "11110", month_ago(6))
        monkeypatch.setattr(time, "time", lambda: base + 25 * 3600)
        await public.rents("아파트", "11110", month_ago(6))
        assert state["n"] == 1
        monkeypatch.setattr(time, "time", lambda: base + 31 * 86400)
        await public.rents("아파트", "11110", month_ago(6))
        assert state["n"] == 2


async def test_stale_used_when_refetch_fails(tmp_path, monkeypatch):
    state = {"n": 0}
    base = time.time()
    async with make_public(tmp_path, state) as public:
        first = await public.rents("아파트", "11110", month_ago(0))
        state["status"] = 500
        monkeypatch.setattr(time, "time", lambda: base + 3 * 86400)
        again = await public.rents("아파트", "11110", month_ago(0))
        assert again["items"] == first["items"] and again.get("stale") and public.stale_used == 1


async def test_cache_written_with_the_old_thirty_day_rule_is_refreshed(tmp_path, monkeypatch):
    """배포 전에 30일로 보관한 최근 달 응답도 하루가 지나면 다시 받는다."""
    state = {"n": 0}
    async with make_public(tmp_path, state) as public:
        month = month_ago(1)
        old = {"items": [], "total_count": 0, "complete": True, "from_cache": False,
               "retrieved_at": datetime.fromtimestamp(time.time() - 3 * 86400, KST).isoformat()}
        public.cache.put("/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent", {"LAWD_CD": "11110", "DEAL_YMD": month},
                         old, 30 * 86400)
        await public.rents("아파트", "11110", month)
        assert state["n"] == 1


def test_cache_retention_is_set_by_environment(monkeypatch):
    month = month_ago(0)
    assert rent_ttl(month) == (86400, True)
    monkeypatch.setenv("HOMEFIT_RECENT_RENT_CACHE_SECONDS", "600")
    monkeypatch.setenv("HOMEFIT_OLD_RENT_CACHE_SECONDS", "7200")
    assert rent_ttl(month) == (600, True) and rent_ttl(month_ago(8)) == (7200, False)


# ---- P7: 단계별 시간, 결과 캐시 ------------------------------------------------------------
async def test_stats_has_stage_ms():
    result = await search(conditions(), FakeMaps(), FakeRoutes(), FakePublic(), now=datetime(2026, 12, 4, 22, tzinfo=KST))
    ms = result["stats"]["ms"]
    for name in ("places", "regions", "rents", "stage1", "stage2", "life", "return_trips", "tradeoffs", "render", "total"):
        assert name in ms and ms[name] >= 0, name
    assert "ms" not in result["summary_markdown"] and "stage" not in result["summary_markdown"]


async def test_tail_stages_run_together():
    """끝 단계 네 가지를 함께 돌려도 같은 조건이면 결과가 같다(조회 못 한 항목은 정해진 순서로 합친다)."""
    now = datetime(2026, 12, 4, 22, tzinfo=KST)
    first = await search(conditions(), FakeMaps(), FakeRoutes(), FakePublic(), now=now)
    second = await search(conditions(), FakeMaps(), FakeRoutes(), FakePublic(), now=now)
    for result in (first, second):
        result.pop("generated_at")
        result["stats"].pop("ms")
    assert first == second
    assert first["results"][0]["life"] and first["tradeoffs"] is not None and first["places"]


@pytest.fixture
def disk_result_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RESULT_DISK_CACHE", True)
    monkeypatch.setenv("HOMEFIT_CACHE_PATH", str(tmp_path / "result.sqlite3"))
    calls = {"n": 0}

    async def engine(conditions, maps, routes, public):
        calls["n"] += 1
        data = base_result()
        data["summary_markdown"] = render_summary(data)
        data["report_markdown"] = "보고서"
        data["stats"]["ms"] = {"total": 5}
        return data

    monkeypatch.setattr(server, "search", engine)
    return calls


async def test_result_cache_survives_restart(disk_result_cache):
    await server.agent_text(REQUEST)
    server.RESULT_CACHE.clear()          # 서버가 다시 뜬 것과 같다
    text = await server.agent_text(REQUEST)
    assert disk_result_cache["n"] == 1 and "### 조건에 맞는 동네" in text
    assert (await server.run_search(HomeConditions.model_validate(REQUEST)))["cached"] is True


async def test_focus_after_restart_makes_no_calls(disk_result_cache):
    await server.agent_text(REQUEST)
    server.RESULT_CACHE.clear()
    text = await server.agent_text(REQUEST, "신림")
    assert disk_result_cache["n"] == 1 and text.startswith("## 2. 관악구 신림동")


async def test_result_disk_cache_is_off_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RESULT_DISK_CACHE", False)
    monkeypatch.setenv("HOMEFIT_CACHE_PATH", str(tmp_path / "off.sqlite3"))
    server.disk_result_put("k", {"a": 1}, 60)
    assert server.disk_result_get("k") is None and not (tmp_path / "off.sqlite3").exists()


async def test_server_info_shows_last_search_ms(disk_result_cache):
    await server.agent_text(REQUEST)
    assert server.get_server_info()["last_search_ms"] == {"total": 5}


def load_warm_tool():
    path = Path(__file__).parents[1] / "tools" / "warm_rents.py"
    spec = importlib.util.spec_from_file_location("warm_rents_tool", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_warm_rents_dry_run_counts_the_calls(capsys, monkeypatch):
    from homefit.market import sido_short
    from homefit.regions import load_table
    tool = load_warm_tool()
    rows = [r for r in load_table() if sido_short(r["sido"]) in tool.METRO | tool.CITIES]
    assert len(tool.plan_calls("all")) == len(rows) * 4 * 3 and rows
    assert len(tool.plan_calls("수도권", ["아파트"])) < len(tool.plan_calls("all"))
    monkeypatch.setattr("sys.argv", ["warm_rents.py", "--dry-run"])
    import asyncio
    asyncio.run(tool.main())
    assert f"{len(rows) * 12}건" in capsys.readouterr().out


# ---- 실측 뒤 고친 것(v0.7.0 검증) -------------------------------------------------------
def two_place_result():
    data = single_result()
    data["conditions"]["workplaces"] = [_place("직장1", "광화문역"), _place("직장2", "강남역")]
    data["given"]["places"] = data["given"]["places"] * 2
    for item in data["results"]:
        item["commute"] = {"직장1": 31, "직장2": 31}
        item["commute_range"] = {"직장1": [30, 40], "직장2": [30, 40]}
        item["distance_km"] = {"직장1": 4.2, "직장2": 5.0}
    data["places"] = [{**data["places"][0], "label": "직장1", "name": "광화문역", "station_lines": {}},
                      {**data["places"][0], "label": "직장2", "name": "강남역", "station_lines": {}}]
    data["tradeoffs"] = [{**COMMUTE_TRADEOFF, "label": "직장1"}]
    return data


def test_auto_labels_become_place_names_when_several_places():
    data = two_place_result()
    text = render_summary(data)
    assert "직장1" not in text.split("다시 찾기:")[0] and "직장2" not in text.split("다시 찾기:")[0]
    assert "통근(광화문역·강남역, 단지에 따라)" in text
    assert "광화문역 통근을 60분까지" in text
    detail = render_detail(data, data["results"][0])
    assert "직장1" not in detail and "광화문역" in detail
    one = render_summary(single_result())
    assert "직장1" not in one.split("다시 찾기:")[0]


def test_user_given_labels_are_kept():
    data = two_place_result()
    data["conditions"]["workplaces"] = [_place("엄마", "광화문역"), _place("아빠", "강남역")]
    for item in data["results"]:
        item["commute"] = {"엄마": 31, "아빠": 31}
        item["commute_range"] = {"엄마": [30, 40], "아빠": [30, 40]}
        item["distance_km"] = {"엄마": 4.2, "아빠": 5.0}
    data["places"][0]["label"], data["places"][1]["label"] = "엄마", "아빠"
    data["tradeoffs"] = [{**COMMUTE_TRADEOFF, "label": "엄마"}]
    assert "통근(엄마·아빠, 단지에 따라)" in render_summary(data)


def mixed_result():
    data = base_result(many=3)
    keys = [("fit", "충분", True), ("fit", "충분", True), ("more", "충분", False), ("thin", "참고", True), ("thin", "참고", False)]
    for item, (_, evidence, strict) in zip(data["results"], keys, strict=True):
        item.update(evidence=evidence, strict_solid=strict, fits=True)
    return data


def test_thin_items_have_their_own_group_in_rank_order():
    data = mixed_result()
    text = render_summary(data)
    titles = [line for line in text.splitlines() if line.startswith("### ")]
    assert titles[:3] == ["### 조건에 맞는 동네", "### 보증금을 더 내면 맞는 동네", "### 계약이 적어 참고로 볼 동네"]
    rows = re.findall(r"^\| (\d+)\. ", text, flags=re.MULTILINE)
    assert rows == ["1", "2", "3", "4", "5"] and "(계약 적음)" not in text
    assert text.index("**조건에 맞는 동네 2곳 · 보증금을 더 내면 맞는 1곳 · 계약이 적어 참고로 볼 2곳**") == 0


def test_rank_order_matches_group_order():
    from homefit.home_search import tier_of
    fit6 = {"evidence": "충분(6개월)", "strict_solid": True}
    more = {"evidence": "충분", "strict_solid": False}
    thin = {"evidence": "참고", "strict_solid": True}
    assert tier_of(fit6) < tier_of(more) < tier_of(thin)


def test_focus_number_matches_displayed_number():
    from homefit.brief import pick_item
    data = mixed_result()
    assert pick_item(data["results"], "3")["name"] == data["results"][2]["name"]


def test_contract_piece_single_deal_and_zero_strict():
    from homefit.brief import contract_piece
    cond = {"deposit_max_man": 5000}
    one = {"price": {"new_deals": 1, "budget_matching_deals": 1, "deal": "월세", "budget_strict_deals": 0}}
    assert contract_piece(one, cond, True, "thin") == "최근 계약 1건이 예산 안(모두 보증금 5,000만 초과)"
    assert contract_piece(one, cond, True) == "최근 계약 1건이 예산 안"
    some = {"price": {"new_deals": 5, "budget_matching_deals": 3, "deal": "월세", "budget_strict_deals": 2}}
    assert contract_piece(some, cond, True, "more") == "최근 계약 5건 중 3건이 예산 안(2건만 보증금 5,000만 이하)"
    all_ = {"price": {"new_deals": 5, "budget_matching_deals": 5, "deal": "월세", "budget_strict_deals": 5}}
    assert contract_piece(all_, cond, True) == "최근 계약 5건 모두 예산 안"


def test_counts_have_thousands_separator():
    from homefit.brief import contract_piece
    big = {"price": {"new_deals": 1402, "budget_matching_deals": 1200, "deal": "전세"}}
    assert contract_piece(big, {}, True).startswith("최근 계약 1,402건 중 1,200건이 예산 안")
    assert "1,402건" in contract_piece(big, {}, False)


def test_capped_text_says_why():
    from homefit.report import collect_points
    def capped_text(budget, strict=False):
        data = base_result(wolse=True)
        item = data["results"][0]
        item["price"].update(deposit_capped_deals=34)
        cond = {**data["conditions"], "deposit_max_man": budget, "deposit_strict": strict}
        return " ".join(text for _, _, text, *_ in [(p[0], p[1], p[2]) for p in collect_points(item, cond)])
    assert "보증금이 예산의 2배(2,000만)를 넘는 계약 34건" in capped_text(1000)
    assert "보증금이 예산보다 500만 넘게 높은(3,500만 초과) 계약 34건" in capped_text(3000) or         "보증금이 예산의 2배(6,000만)를 넘는 계약 34건" in capped_text(3000)
    assert "보증금이 1,000만을 넘는 계약 34건" in capped_text(1000, True)


def test_map_link_filters_follow_the_group():
    data = mixed_result()
    for item in data["results"]:
        item["links"].update(naver_land_map="https://n/?zoom=16&tradeTypes=B2&realEstateTypes=A01&warrantyPrice=0-1",
                             naver_land_map_no_deposit="https://n/?zoom=16&tradeTypes=B2&realEstateTypes=A01",
                             naver_land_map_plain="https://n/?zoom=16")
    text = render_summary(data)
    fit_line = bullet(text, data["results"][0]["name"])
    more_line = bullet(text, data["results"][2]["name"])
    assert "warrantyPrice=0-1" in fit_line
    assert "realEstateTypes=A01" in more_line and "warrantyPrice" not in more_line
    assert "tradeTypes" in "\n".join(summary_parts(data, 3)[0])
    assert "tradeTypes" not in "\n".join(summary_parts(data, 4)[0])


def test_naver_url_without_deposit_keeps_other_filters():
    rent = HomeConditions(workplaces=[{"query": "판교역"}], deal="월세", deposit_max_man=3000, house_types=["아파트"])
    url = links.naver_land_url(127.1084, 37.28682, rent, with_deposit=False)
    assert url.endswith("&tradeTypes=B2&realEstateTypes=A01") and "warrantyPrice" not in url


def test_jeonse_head_is_plain_and_detail_price_wording():
    data = base_result(many=1)
    price = data["results"][0]["price"]
    price.update(median_over_budget=True, budget_matching_deals=15, matching_low_man=37295, matching_high_man=49000,
                 median_man=54000, new_deals=32, low_man=45375, high_man=75000)
    text = render_detail(data, data["results"][0])
    from homefit.report import collect_points
    wide = " ".join(p[2] for p in collect_points(data["results"][0], data["conditions"]))
    assert "동네 전체 계약의 가운데 절반이 4억 5,375만∼7억 5,000만에 걸쳐 있을 만큼 값 차이가 커요" in wide
    assert "- 시세: 예산 안 15건은 전세 3억 7,295만∼4억 9,000만 · 동네 전체 32건의 가운데 값 5억 4,000만" in text
    assert "중앙값" not in text


def test_absent_budget_line_says_what_nearest_means():
    line = absent_line({"absent": [{"kind": "budget", "region": "성남시 분당구", "place": "판교역", "name": "서현동",
                                    "over_pct": 32.4}]})
    assert "(통근이 맞는 동네 중 예산에 가장 가까운 서현동 기준)" in line and "가장 가까운 곳" not in line



def test_summary_limit_counts_visible_text_not_link_targets():
    from homefit.brief import visible_length
    assert visible_length("[매물 지도](https://fin.land.naver.com/map?center=1-2&zoom=16&tradeTypes=B2)") == len("[매물 지도]")
    assert visible_length("가 · [지도](http://a.b/c) · 나") == len("가 · [지도] · 나")


def test_filter_text_without_deposit_for_more_group():
    cond = {"deal": "월세", "house_types": ["아파트"], "deposit_max_man": 3000, "rent_max_man": 100, "area_m2": [54, 64]}
    assert "보증금" in filter_text(cond) and "보증금" not in filter_text(cond, with_deposit=False)
    assert "월 100만 이하" in filter_text(cond, with_deposit=False)



def test_map_link_skips_assumed_house_type_and_area():
    """주택 유형·면적을 말하지 않았으면 서버가 가정한 아파트·면적을 링크 필터에 걸지 않는다."""
    from homefit.links import link_conditions
    raw = HomeConditions(workplaces=[{"query": "판교역"}], household="신혼", deal="월세", deposit_max_man=3000,
                         rent_max_man=100)
    used = raw.model_copy(update={"house_types": ["아파트"], "area_m2": [54, 64]})
    url = links.naver_land_url(127.0, 37.5, link_conditions(used, raw))
    assert "tradeTypes=B2" in url and "warrantyPrice=0-30000000" in url and "rentPrice=0-1000000" in url
    assert "realEstateTypes=A01-A02-A05-A06-A07-C02-C01-C03" in url and "space=" not in url
    asked = raw.model_copy(update={"house_types": ["아파트"], "area_m2": [59, 84]})
    url = links.naver_land_url(127.0, 37.5, link_conditions(asked, asked))
    assert "realEstateTypes=A01" in url and "space=59-84" in url
    cond = {"deal": "월세", "house_types": ["아파트"], "deposit_max_man": 3000, "rent_max_man": 100, "area_m2": [54, 64]}
    text = filter_text(cond, given={"house_types": False, "area_m2": False})
    assert "아파트" not in text and "㎡" not in text and "월 100만 이하" in text and "주택 유형 전체" in text



def test_rank_tie_on_nearest_complex_prefers_shorter_range():
    """가장 가까운 단지가 둘 다 30분이면 30∼33분 동네가 30∼40분 동네보다 앞선다(월세가 더 싸도)."""
    from types import SimpleNamespace

    from homefit.home_search import rank_key
    place = SimpleNamespace(label="직장1", hard_limit=True, max_min=40, days_per_week=5, weight=1.0, riders=1, trips=1.0)
    cond = SimpleNamespace(workplaces=[place], priority="both")
    wide = {"commute": {"직장1": 30}, "commute_range_ok": {"직장1": [30, 40]}, "price": {"median_man": 80}, "key": "a"}
    tight = {"commute": {"직장1": 30}, "commute_range_ok": {"직장1": [30, 33]}, "price": {"median_man": 85}, "key": "b"}
    assert rank_key(tight, cond) < rank_key(wide, cond)



def test_newlywed_and_family_default_types_include_villa_and_officetel():
    """유형을 말하지 않은 신혼·가족은 아파트·오피스텔·연립다세대를 본다(단독다가구는 면적이 없어 뺀다)."""
    for household in ("신혼", "가족"):
        raw = HomeConditions(workplaces=[{"query": "판교역"}], household=household, deal="월세", deposit_max_man=3000)
        used = raw.normalized()[0] if hasattr(raw, "normalized") else None
        if used is None:
            continue
        assert used.house_types == ["아파트", "오피스텔", "연립다세대"]


# ---- v0.8.1: 채팅 요약 간결화(builder/summary_cleanup_design.md) --------------------------------------
def bullets_of(text):
    return [line for line in text.splitlines() if line.startswith("- **")]


def basis_of(text):
    start = text.index("**기준**")
    return text[start:text.index("\n\n", start)]


def wolse_data():
    data = base_result(wolse=True)
    for item in data["results"]:
        item["price"].update(budget_strict_deals=item["price"]["budget_matching_deals"], deposit_capped_deals=0)
    return data


def test_bullets_drop_rule_and_median_sentences():
    data = wolse_data()
    for item in data["results"]:
        item["price"].update(deposit_capped_deals=4, median_over_budget=True, new_deals=30, budget_matching_deals=20)
    text = render_summary(data)
    for line in bullets_of(text):
        assert "뺐어요" not in line and "가운데 값" not in line and "가장 많았" not in line
        assert len(line.split(" · ")) <= 8
    assert "뺐어요" not in text.split("**기준**")[0]


def test_exchange_bullet_only_when_deal_is_mixed_or_more_group():
    data = wolse_data()
    assert "1,000만마다" not in render_summary(data)                       # 모두 상한 안이면 환산 글머리가 없다
    data["results"][0]["price"].update(budget_matching_deals=5, budget_strict_deals=3, deposit_capped_deals=2)
    block = basis_of(render_summary(data))
    assert "- 보증금이 3,000만을 넘는 계약은 넘는 1,000만마다 월세 약 4.2만을 더해 예산과 견줬어요(6,000만 초과는 제외)." in block
    data["results"][0]["price"]["deposit_capped_deals"] = 0
    block = basis_of(render_summary(data))
    assert "1,000만마다" in block and "초과는 제외" not in block
    more = wolse_data()
    more["results"][0]["strict_solid"] = False
    assert "1,000만마다" in basis_of(render_summary(more))                 # 보증금 더 묶음이 있어도 낸다
    jeonse = base_result()
    assert "1,000만마다" not in render_summary(jeonse)


def test_strict_variant_bullet():
    data = wolse_data()
    data["conditions"]["deposit_strict"] = True
    assert "세지 않았어요" not in render_summary(data)
    data["results"][0]["price"]["deposit_capped_deals"] = 2
    block = basis_of(render_summary(data))
    assert "- 보증금이 3,000만을 넘는 계약은 세지 않았어요." in block and "1,000만마다" not in block


def test_map_bullet_names_the_dongs_whose_link_has_no_deposit_filter():
    data = mixed_result()
    data["conditions"].update(deal="월세", deposit_max_man=3000, rent_max_man=100)
    for item in data["results"]:
        item["price"].update(deal="월세", budget_strict_deals=item["price"]["budget_matching_deals"])
        item["links"]["naver_land_map_no_deposit"] = item["links"]["naver_land_map"] + "&nodeposit"
    data["results"][4]["price"]["budget_strict_deals"] = 0          # 참고 묶음 + 상한 이하 0건
    names = {"more": data["results"][2], "thin": data["results"][4]}
    block = basis_of(render_summary(data))
    listed = re.search(r"\((.+?)는 보증금 조건 없이\)", block) or re.search(r"\((.+?)은 보증금 조건 없이\)", block)
    assert listed
    text = render_summary(data)
    for item in data["results"]:
        has_nodeposit_link = bullet(text, item["name"]).endswith("nodeposit)")
        assert has_nodeposit_link == (item["dong"] in listed[1]), item["name"]
    assert {i["name"] for i in names.values()} and "·" in listed[1]
    assert "- 매물 지도는 `월세" in block and "풀려 있으면 이 값으로 걸러 주세요." in block


def test_map_bullet_has_no_parenthesis_without_no_deposit_dongs():
    block = basis_of(render_summary(wolse_data()))
    assert "보증금 조건 없이" not in block


def test_range_sentence_iff_the_table_uses_the_in_budget_range():
    data = base_result()
    assert "표의 범위는" not in render_summary(data)
    data["results"][0]["price"].update(median_over_budget=True, matching_low_man=30000, matching_high_man=38000)
    assert "- 가격: " in basis_of(render_summary(data)) and "표의 범위는 예산 안 계약만 본 값이에요." in basis_of(render_summary(data))
    data["results"][0]["price"]["budget_matching_deals"] = 0
    assert "표의 범위는" not in render_summary(data)


def test_basis_block_has_assumed_bullet_only_when_something_was_assumed():
    data = base_result()
    assert "- 말씀 안 하신 조건: 아파트, 전용 54∼64㎡로 봤어요(말하면 바꿔요)." in basis_of(render_summary(data))
    data["given"].update(house_types=True, area_m2=True)
    assert "말씀 안 하신 조건" not in basis_of(render_summary(data))
    data["conditions"]["workplaces"][0]["arrive_by"] = "09:00"
    data["given"]["places"][0]["arrive_by"] = False
    assert "도착로" not in render_summary(data) and "09:00 도착 기준으로 봤어요(말하면 바꿔요)." in basis_of(render_summary(data))


def test_thin_group_line_has_no_duplicate_thin_caution():
    data = mixed_result()
    text = render_summary(data)
    for item in data["results"][3:5]:
        line = bullet(text, item["name"])
        assert "건뿐" not in line


def test_summary_tradeoff_drops_second_sentence_but_report_keeps_it():
    tradeoff = {**COMMUTE_TRADEOFF, "top_k_at": 70}
    assert "되려면" in tradeoff_lines([tradeoff])[0] and "되려면" not in tradeoff_lines([tradeoff], brief=True)[0]
    data = single_result()
    data["tradeoffs"] = [tradeoff]
    assert "### 조건을 바꾸면" in render_summary(data) and "되려면" not in render_summary(data)


def test_summary_is_deterministic_and_has_no_ascii_tilde_and_one_basis_block():
    data = mixed_result()
    data["conditions"].update(deal="월세", deposit_max_man=3000, rent_max_man=100)
    text = render_summary(data)
    assert text == render_summary(copy.deepcopy(data))
    assert "~" not in re.sub(r"\(https?://[^)]*\)|`[^`]*`", "", text)
    assert text.count("**기준**") == 1
    start = text.index("**기준**")
    block = text[start:text.index("\n\n", start)].splitlines()
    assert all(line.startswith("- ") for line in block[1:])
    tail = text[start:].split("\n\n")
    assert tail[-1].startswith("다시 찾기: `") and tail[-2].startswith("동네 이름을 말하면")
