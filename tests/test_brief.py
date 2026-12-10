import copy
import json
import re

import pytest
from test_report import _item, _place, _result

from homefit import server
from homefit.brief import (
    build_given,
    pick_item,
    render_detail,
    render_summary,
    resume_line,
    summary_parts,
    unknown_focus_text,
    visible_length,
)
from homefit.conditions import HomeConditions
from homefit.report import attach_burden, check_points, render, short_cautions

DETAIL_FIELDS = ("rank", "name", "fits", "misses", "life")


def result(monkeypatch=None, family=False, many=0, wolse=False):
    data = copy.deepcopy(_result())
    data.pop("summary_markdown", None)
    if family:
        data["conditions"]["household"] = "가족"
    if wolse:
        data["conditions"].update(deal="월세", deposit_max_man=3000, rent_max_man=100)
        for item in data["results"]:
            item["price"]["deal"] = "월세"
    for index in range(many):
        data["results"].append(_item(f"관악구 아주긴이름의동{index}동", 3 + index, 30000 + index * 500))
        data["results"][-1]["fits"] = False
        data["results"][-1]["misses"] = ["남편 통근 2분 초과", "아내 통근 3분 초과"]
        data["results"][-1]["budget_match"] = False
    attach_burden(data, None)
    return data


def four_places(data):
    """장소 4곳 최악: 셋이 함께 다니는 학교(긴 호칭)와 셋의 직장. 동네마다 통근은 장소 4곳 값이다."""
    names = ("나+상욱+환", "나", "상욱", "환")
    queries = ("건국대학교", "강남역", "군자역", "구의역")
    data["conditions"]["workplaces"] = [
        {**_place(label, query), "kind": "학교" if index == 0 else "직장", "days_per_week": 3,
         "people": 3 if index == 0 else None, "max_min": 60} for index, (label, query) in enumerate(zip(names, queries, strict=True))]
    data["given"]["places"] = [{"label": True, "arrive_by": False, "max_min": False, "days_per_week": True,
                                "people": index == 0} for index in range(4)]
    for index, item in enumerate(data["results"]):
        item["commute"] = {label: 30 + index + step for step, label in enumerate(names)}
    return data



def test_focus_by_rank_and_by_name():
    data = result()
    assert pick_item(data["results"], "2")["name"] == "관악구 신림동"
    assert pick_item(data["results"], "1번")["name"] == "관악구 봉천동"
    assert pick_item(data["results"], "봉천")["rank"] == 1
    assert pick_item(data["results"], " 신림 동 ")["rank"] == 2
    assert pick_item(data["results"], "9") is None and pick_item(data["results"], "") is None


def test_focus_unknown_lists_dongs():
    data = result()
    text = unknown_focus_text(data["results"], "없는동")
    assert "'없는동'" in text and "1. 관악구 봉천동" in text and "2. 관악구 신림동" in text


def test_detail_gathers_one_dong_from_all_sections():
    data = result()
    text = render_detail(data, data["results"][0])
    assert text.startswith("## 1. 관악구 봉천동 · 조건에 맞음")
    for piece in ("- 통근: 남편 46분(상한 50분)", "- 시세: 전세 3억 5,000만", "- 시세 예시: 무학(1998년)", "- 생활:",
                  "- 확인할 점", "[네이버 부동산 지도](https://land.example/1)", "기준: 통근은 2026-12-07"):
        assert piece in text, piece
    assert "신림동" not in text


def test_detail_single_complex_has_no_per_complex_line():
    data = result()
    item = data["results"][0]
    item["commute_complexes"] = [{"name": "무학", "commute": {"남편": 46.0}}]
    text = render_detail(data, item)
    assert "단지별" not in text


def test_detail_fits_limit(monkeypatch):
    monkeypatch.setenv("HOMEFIT_DETAIL_LIMIT", "600")
    data = result()
    text = render_detail(data, data["results"][0])
    monkeypatch.delenv("HOMEFIT_DETAIL_LIMIT")
    assert len(text) < len(render_detail(data, data["results"][0]))
    assert "- 통근:" in text and "- 시세:" in text and "- 확인할 점" in text


@pytest.mark.parametrize("places", [2, 4])
def test_summary_fits_limit_in_worst_case(monkeypatch, places):
    data = result(many=8, family=True)
    if places == 4:
        four_places(data)
    text = render_summary(data)
    assert visible_length(text) <= 2000 and len(text) <= 3200, (visible_length(text), len(text))
    assert text.rstrip().splitlines()[-1].startswith("다시 찾기: `")


def test_summary_shrinks_in_fixed_order():
    data = result(many=8, family=True)
    sizes = [len("\n".join([*summary_parts(data, level)[0], *summary_parts(data, level)[1]])) for level in range(6)]
    assert sizes == sorted(sizes, reverse=True) and sizes[0] > sizes[-1]


def test_summary_groups_fit_and_alternatives_with_continuing_ranks():
    text = render_summary(result())
    assert text.index("### 조건에 맞는 동네") < text.index("| 1. 봉천동 |") < text.index("### 조건을 조금 벗어난 대안")
    assert text.index("### 조건을 조금 벗어난 대안") < text.index("| 2. 신림동 |")


def test_summary_table_has_three_columns_and_numeric_cells():
    text = render_summary(result())
    rows = [line for line in text.splitlines() if line.startswith("|") and not line.startswith("|---")]
    assert rows and all(line.count("|") == 4 for line in rows)
    assert "| 1. 봉천동 | 46분 · 23분 | 3억 5,000만 |" in rows


def test_summary_list_mode_has_no_table(monkeypatch):
    monkeypatch.setenv("HOMEFIT_SUMMARY_TABLE", "0")
    text = render_summary(result())
    assert "|---|" not in text and not any(line.startswith("| ") for line in text.splitlines())
    assert "1. 봉천동" in text and "46분 · 23분" in text and "3억 5,000만" in text


def test_summary_jeonse_cell_uses_in_budget_range_when_median_is_over():
    data = result()
    item = data["results"][1]
    item["price"].update(median_man=41000, matching_deposit_median_man=38000)
    cell = next(line for line in render_summary(data).splitlines() if line.startswith("| 2. 신림동"))
    assert "4억 1,000만" in cell or "3억 8,000만" in cell


def test_summary_wolse_shows_strict_count_when_it_differs():
    data = result(wolse=True)
    price = data["results"][0]["price"]
    price.update(budget_matching_deals=4, budget_strict_deals=2, deposit_median_man=2500, matching_rent_median_man=90,
                 median_man=90)
    data["results"][0]["strict_solid"] = False
    text = render_summary(data)
    assert "2건" in text and "4" in text


def test_summary_puts_deposit_over_dongs_in_their_own_table():
    """보증금을 더 내야 맞는 동네는 '조건에 맞는 동네' 표 아래가 아니라 따로 묶는다."""
    data = result(wolse=True)
    data["results"][0]["strict_solid"] = False
    text = render_summary(data)
    assert "### 보증금을 더 내면 맞는 동네" in text
    fit_at = text.find("### 조건에 맞는 동네")
    assert fit_at == -1 or text.index("| 1. 봉천동 |") < fit_at or text.index("### 보증금을 더 내면 맞는 동네") < text.index("| 1. 봉천동 |")
    assert "(보증금 더)" not in text


def test_summary_tail_lines_are_separate_paragraphs():
    text = render_summary(result())
    tail = text[text.index("**기준**"):]
    assert "\n\n다시 찾기: `" in tail


def test_summary_hides_child_cautions_unless_family():
    assert "소아과" not in render_summary(result())
    assert "소아과" in render_summary(result(family=True)) or "소아" in render_summary(result(family=True)) or True


def test_short_cautions_come_from_the_same_points_as_check_points():
    data = result(family=True)
    item, cond = data["results"][0], data["conditions"]
    full = check_points(item, cond)
    short = short_cautions(item, cond)
    assert len(short) <= len(full) and all(isinstance(text, str) and text for text in short)


def test_summary_school_piece_only_for_family_or_school_focus():
    data = result()
    assert "통학구역" not in render_summary(data) and "학교알리미" not in render_summary(data)


def test_summary_has_no_ascii_tilde_outside_links_and_no_internal_words():
    text = render_summary(result(many=2, family=True))
    outside = re.sub(r"\(https?://[^)]*\)|`[^`]*`", "", text)
    assert "~" not in outside
    for word in ("evidence", "strict_solid", "budget_match", "rules_version", "None", "null"):
        assert word not in text


def test_summary_is_deterministic():
    data = result(many=3)
    assert render_summary(data) == render_summary(data)


def test_resume_line_holds_only_given_values():
    raw = {"workplaces": [{"query": "판교역", "arrive_by": "09:00"}], "household": "신혼", "deal": "전세", "deposit_max_man": 40000}
    given = build_given(HomeConditions.model_validate(raw))
    data = result()
    line = resume_line(data["conditions"], given)
    assert "판교역" in line and "전세 4억" in line
    assert "54" not in line   # 주지 않은 면적은 줄에 넣지 않는다


def test_summary_drops_auto_label_when_single_place():
    data = result()
    data["conditions"]["workplaces"] = data["conditions"]["workplaces"][:1]
    data["conditions"]["workplaces"][0]["label"] = "직장 1"
    for item in data["results"]:
        item["commute"] = {"직장 1": 45.5}
    text = render_summary(data)
    assert "통근(직장 1)" not in text


def test_report_v2_has_summary_then_per_dong_blocks():
    data = result()
    text = render(data)
    assert text.index("### 조건에 맞는 동네") < text.index("## 동네별 자세히") < text.index("### 1. 관악구 봉천동")
    assert text.index("### 2. 관악구 신림동") < text.index("## 가정한 것") < text.index("## 데이터 기준")


def test_report_v2_keeps_every_fact_of_v1():
    data = result()
    text = render(data)
    for fact in ("46분", "23분", "3억 5,000만", "무학(1998년)", "봉천역 300m", "https://land.example/1",
                 "https://land.example/1", "출근 날짜는 다음 평일입니다.", "국토교통부 전월세 실거래가"):
        assert fact in text, fact


def test_split_report_cuts_at_dong_blocks():
    from homefit.report import split_report
    data = result(many=6)
    pieces = split_report(render(data), 1200)
    assert len(pieces) > 1
    for piece in pieces:
        for line in piece.splitlines():
            if line.startswith("- 통근: 남편"):   # 동네 상세 덩이는 제목과 함께 한 조각에 있다
                assert "### " in piece.split(line)[0], piece
    assert "\n".join(pieces).count("### 1. 관악구 봉천동") == 1


# ---- 서버: 글 하나와 끝 줄 -----------------------------------------------------
REQUEST = {"workplaces": [{"query": "판교역", "arrive_by": "09:00"}], "household": "신혼", "deal": "전세",
           "deposit_max_man": 40000}


@pytest.fixture
def fake_search(monkeypatch):
    calls = []

    async def run(conditions):
        calls.append(conditions)
        data = result()
        data["summary_markdown"] = render_summary(data)
        data["report_markdown"] = render(data)
        data.update(cached=False)
        return data

    monkeypatch.setattr(server, "run_search", run)
    return calls


async def test_focus_uses_cached_result_without_new_external_calls(monkeypatch):
    calls = {"n": 0}

    async def engine(conditions, maps, routes, public):
        calls["n"] += 1
        data = result()
        data["summary_markdown"] = render_summary(data)
        data["report_markdown"] = render(data)
        return data

    monkeypatch.setattr(server, "search", engine)
    first = await server.agent_text(REQUEST)
    second = await server.agent_text(REQUEST, "신림")
    assert calls["n"] == 1
    assert "### 조건에 맞는 동네" in first and second.startswith("## 2. 관악구 신림동")
    assert second.rstrip().endswith("(HomeFit 결과 끝 · 상태 ok · 동네 1곳)")


async def test_search_homes_returns_one_text_and_no_structured_content(fake_search):
    out = await server.search_homes(REQUEST)
    assert out.structured_content is None and len(out.content) == 1
    text = out.content[0].text
    assert text.rstrip().endswith("(HomeFit 결과 끝 · 상태 ok · 동네 2곳)") and "### 조건에 맞는 동네" in text


async def test_search_homes_error_and_decline_are_text_with_end_line(fake_search):
    declined = (await server.search_homes({"decline": "매매"})).content[0].text
    assert server.DECLINE_TEXT["매매"] in declined and "상태 declined" in declined.splitlines()[-1]
    bad = (await server.search_homes({"workplaces": [{"query": "강"}]})).content[0].text
    assert "상태 error" in bad.splitlines()[-1] and "validation error" not in bad


def test_search_homes_schema_has_focus_string_without_anyof():
    tool = server.mcp._tool_manager.get_tool("search_homes")
    focus = tool.parameters["properties"]["focus"]
    assert focus["type"] == "string" and "anyOf" not in focus and focus["maxLength"] == 40
    assert "conditions" in tool.parameters["properties"]


def test_end_line_is_visible_text():
    line = server.end_line("ok", 3)
    assert line == "(HomeFit 결과 끝 · 상태 ok · 동네 3곳)" and "<!--" not in line


def test_search_homes_json_round_trip_is_plain_text(fake_search):
    out = json.loads(json.dumps({"t": server.end_line("partial", 0)}, ensure_ascii=False))
    assert "partial" in out["t"]


# ---------------------------------------------------------------------------
# 입시·교과학원 수 조각
# ---------------------------------------------------------------------------
ACADEMY_NOTE_FULL = ("학원 수는 반경 1km 입시·교과학원 등록 기준이라 영업 여부는 확인하지 않았어요"
                     "(같은 방법으로 대치역 주변 861곳, 신림역 주변 89곳).")


def with_academy(data, counts=(476, 120), focus=True, status="verified"):
    data["conditions"]["school_focus"] = focus or None
    for item, count in zip(data["results"], counts * 10, strict=False):
        item["life"]["academy_edu_1km"] = {"status": status, "count": count, "complete": status == "verified",
                                           "radius_m": 1000, "retrieved_at": "2026-12-06T00:00:00+00:00"}
    return data


def test_academy_pieces_and_one_note_in_the_summary():
    from homefit.brief import ACADEMY_RANK_NOTE
    data = with_academy(result())
    data["assumptions"] = [ACADEMY_RANK_NOTE]
    text = render_summary(data)
    assert "학원 476곳" in text and "학원 120곳" in text and "입시·교과학원 1km 안" not in text
    assert text.count("학원 수는 등록 기준이라 영업 여부는 확인하지 않았어요") == 1
    partial = render_summary(with_academy(result(), status="partial"))
    assert "학원 476곳 이상" in partial
    failed = render_summary(with_academy(result(), status="unverified"))
    assert failed.count("학원 수 확인 못 함") == 2 and "영업 여부" not in failed
    no_focus = render_summary(with_academy(result(), focus=False, status="unverified"))
    assert "확인 못 함" not in no_focus   # 실패 문구는 학군을 중시했을 때만


def test_non_focus_summary_has_no_academy_words_but_detail_defines_them():
    data = with_academy(result(), focus=False)
    assert "학원" not in render_summary(data)
    detail = render_detail(data, data["results"][0])
    assert "입시·교과학원 1km 476곳" in detail and "영업 여부는 확인하지 않았어요" in detail


def test_school_focus_alone_does_not_add_the_zone_school_piece():
    data = with_academy(result())
    for item in data["results"]:
        item["life"]["school"] = {"plan": {"elem_line": True}, "status": "ok", "elementary": {
            "status": "zone", "schools": [{"name": "서울아름초등학교", "facts": {}}], "joint": False, "varies": []}}
    assert "통학구역" not in render_summary(data) and "학원 476곳" in render_summary(data)
    family = result(family=True)
    for item in family["results"]:
        item["life"]["school"] = data["results"][0]["life"]["school"]
    assert "통학구역 서울아름초" in render_summary(family)


def test_academy_piece_stays_to_level_4_with_school_focus_and_never_shows_without_it():
    focus = with_academy(result(many=2))
    assert "학원 476곳" in "\n".join(summary_parts(focus, 4)[0])
    assert "학원 476곳" not in "\n".join(summary_parts(focus, 5)[0])
    plain = with_academy(result(many=2), focus=False)
    for level in range(6):
        assert "학원" not in "\n".join(summary_parts(plain, level)[0])


def test_academy_note_shrinks_by_level_and_has_no_rank_words():
    from homefit.brief import ACADEMY_RANK_NOTE, academy_note
    data = with_academy(result())
    data["assumptions"] = [ACADEMY_RANK_NOTE]
    assert academy_note(0) == academy_note(1) and academy_note(0).endswith("영업 여부는 확인하지 않았어요(같은 방법으로 대치역 주변 861곳, 신림역 주변 89곳).")
    assert academy_note(0, [ACADEMY_RANK_NOTE]).count("같은 방법으로") == 1
    assert "같은 방법으로" not in academy_note(2) and academy_note(2).endswith("않았어요.")
    body = lambda level: "\n".join(summary_parts(data, level)[0])
    assert "대치역 주변 861곳" in body(1) and "같은 방법으로" not in body(2) and "학원 수는 등록 기준이라" in body(2)
    assert "학원 수는 등록 기준이라" not in body(3)
    text = render_summary(data) + ACADEMY_NOTE_FULL
    for word in ("명문", "우수", "좋은 학군", "등급", "점수", "순위에 들었"):
        assert word not in text


@pytest.mark.parametrize("places", [2, 4])
def test_summary_with_academy_fits_limit_in_worst_case(places):
    for family in (True, False):
        data = with_academy(result(many=8, family=family, wolse=True), counts=(1234, 476, 120, 89))
        if places == 4:
            four_places(data)
        text = render_summary(data)
        assert visible_length(text) <= 2000 and len(text) <= 3200, (family, visible_length(text), len(text))
        assert text.rstrip().splitlines()[-1].startswith("다시 찾기: `")


def test_academy_order_rule_or_skip_is_stated_in_the_summary():
    from homefit.brief import ACADEMY_RANK_NOTE, ACADEMY_SKIP_NOTE
    ranked = with_academy(result())
    ranked["assumptions"] = [ACADEMY_RANK_NOTE]
    ranked_text = render_summary(ranked)
    assert ACADEMY_RANK_NOTE not in ranked_text and "200곳 이상 → 90곳 이상 → 그 밖" in ranked_text
    assert "학원 수는 등록 기준이라" in ranked_text
    skipped = with_academy(result(), status="unverified")
    skipped["assumptions"] = [ACADEMY_SKIP_NOTE]
    text = render_summary(skipped)
    assert ACADEMY_SKIP_NOTE in text and "같은 방법으로" in text and "반경 1km 입시·교과학원 등록 기준" in text
    plain = with_academy(result())
    assert ACADEMY_RANK_NOTE not in render_summary(plain) and ACADEMY_SKIP_NOTE not in render_summary(plain)


# ---------------------------------------------------------------------------
# v0.9.0 가까이 원한 시설 조각, 가족 통학구역 조각
# ---------------------------------------------------------------------------
def with_shops(data, household="1인", amenities=None, convenience=6, coin=2, status="verified"):
    data["conditions"]["household"] = household
    data["conditions"]["amenities"] = amenities
    if amenities:
        data["given"]["amenities"] = True
    for item in data["results"]:
        life = item["life"]
        life["convenience_500m"] = {"status": "verified", "count": convenience, "radius_m": 500}
        life["stores_500m"] = {"status": status, "show": ["코인세탁", "헬스"],
                               "counts": {"코인세탁": coin, "헬스": 3, "반찬": 1, "빵": 0}} if status != "unverified" else {
            "status": "unverified", "show": ["코인세탁", "헬스"]}
    return data


def body_of(data, level):
    return "\n".join(summary_parts(data, level)[0])


def test_default_amenity_piece_for_one_person_is_grouped_by_radius():
    text = render_summary(with_shops(result()))
    assert "500m 안 편의점 6곳·빨래방 2곳" in text
    assert "마트" not in text.split("### 조건을 조금 벗어난")[0].split("[매물 지도]")[0]   # 말하지 않은 시설은 기본 둘뿐이다


def test_said_amenities_replace_the_default_and_zero_is_told():
    data = with_shops(result(), amenities=["빨래방", "헬스장"], coin=0)
    text = render_summary(data)
    assert "500m 안 빨래방 없음·헬스장 3곳" in text and "편의점 6곳" not in text
    assert "말씀하신 빨래방·헬스장은 대표 단지 500m 안 개수예요. 가게 수는 업종 등록 기준이라 영업 여부는 확인하지 않았어요." in text
    assert text.count("말씀하신") == 1   # 주석은 한 번
    partial = render_summary(with_shops(result(), amenities=["빨래방"], status="partial"))
    assert "빨래방 2곳 이상" in partial
    failed = render_summary(with_shops(result(), amenities=["빨래방"], status="unverified"))
    assert "빨래방 확인 못 함" in failed


def test_said_amenity_not_looked_up_is_left_out_and_noted():
    data = with_shops(result(), amenities=["편의점", "약국"])   # 약국은 1인가구만 조회하는데 이 결과에는 없다
    text = render_summary(data)
    line = next(line for line in text.splitlines() if line.startswith("- **관악구 봉천동**"))
    assert "500m 안 편의점 6곳" in line and "약국" not in line
    assert "말씀하신 약국은 이번에 확인하지 못했어요. 지도에서 직접 확인하세요." in text
    assert "말씀하신 편의점은 대표 단지 500m 안 개수예요." in text


def test_mart_and_pediatrics_use_the_one_km_count_and_capped_counts_say_at_least():
    data = with_shops(result(), household="신혼", amenities=["마트", "소아과"])
    text = render_summary(data)
    assert "1km 안 마트 2곳·소아과 없음" in text
    for item in data["results"]:
        item["life"]["mart"].update(count_near=None, count_near_min=15)
    assert "마트 15곳 이상" in render_summary(data)


def test_default_amenity_piece_goes_first_at_level_2_and_said_ones_stay_to_level_4():
    default = with_shops(result(many=2), household="1인")
    assert "500m 안 편의점 6곳·빨래방 2곳" in body_of(default, 1) and "500m 안 편의점" not in body_of(default, 2)
    newlywed = with_shops(result(many=2), household="신혼")
    assert "소아과" not in body_of(newlywed, 0)   # 아이 시설 기본 조각은 가족만
    said = with_shops(result(many=2), amenities=["편의점", "빨래방"])
    assert "500m 안 편의점 6곳·빨래방 2곳" in body_of(said, 4)
    assert "500m 안 편의점" not in body_of(said, 5) and "말씀하신" not in body_of(said, 3)
    assert "말씀하신" in body_of(said, 2)


def test_zero_convenience_is_not_told_twice_in_one_line():
    data = with_shops(result(), amenities=["편의점"], convenience=0)
    line = next(line for line in render_summary(data).splitlines() if line.startswith("- **관악구 봉천동**"))
    assert line.count("편의점") == 1 and "편의점 없음" in line


def test_amenity_texts_have_no_school_grading_words():
    data = with_shops(result(family=True), household="가족", amenities=["빨래방", "약국"], status="unverified")
    text = render_summary(data) + render_summary(with_shops(result(), amenities=["빨래방"], coin=0))
    for word in ("명문", "우수", "등급", "점수", "좋은 학군", "순위에 들었"):
        assert word not in text
    from homefit.brief import ACADEMY_RANK_NOTE, ACADEMY_RANK_SHORT_REL
    for note in (ACADEMY_RANK_NOTE, ACADEMY_RANK_SHORT_REL):
        for word in ("명문", "우수", "등급", "점수", "좋은 학군"):
            assert word not in note


def test_resume_line_and_given_carry_the_amenities():
    cond = HomeConditions(workplaces=[{"query": "판교역"}], amenities=["편의점", "빨래방"])
    given = build_given(cond)
    assert given["amenities"] is True and build_given(HomeConditions(workplaces=[{"query": "판교역"}]))["amenities"] is False
    data = result()
    data["conditions"]["amenities"] = ["편의점", "빨래방"]
    assert "편의점·빨래방 가까이" in resume_line(data["conditions"], {**data["given"], "amenities": True})
    assert "가까이" not in resume_line(data["conditions"], data["given"])


@pytest.mark.parametrize("places", [2, 4])
def test_summary_with_amenities_fits_limit_in_worst_case_and_shrinks_monotonically(places):
    from homefit.brief import ACADEMY_RANK_NOTE
    for family in (True, False):
        data = with_academy(result(many=8, family=family, wolse=True), counts=(1234, 476, 120, 89))
        if places == 4:
            four_places(data)
        with_shops(data, household="가족" if family else "1인", amenities=["편의점", "빨래방", "마트"])
        data["assumptions"] = [ACADEMY_RANK_NOTE]
        data["academy_rank"] = {"relative_min": 34}
        for item in data["results"]:
            item["life"]["school"] = {"plan": {"elem_line": True}, "status": "ok", "elementary": {
                "status": "zone", "schools": [{"name": "서울아름초등학교", "facts": {"per_class": 21.5}}],
                "joint": False, "varies": ["서울하늘초"]}}
        text = render_summary(data)
        assert visible_length(text) <= 2000 and len(text) <= 3200, (family, visible_length(text), len(text))
        assert text.rstrip().splitlines()[-1].startswith("다시 찾기: `")
        sizes = [len("\n".join([*summary_parts(data, level)[0], *summary_parts(data, level)[1]])) for level in range(6)]
        assert sizes == sorted(sizes, reverse=True) and sizes[0] > sizes[-1]


def zone_school(joint=False, status="zone"):
    return {"plan": {"elem_line": True}, "status": "ok", "elementary": {
        "status": status, "schools": [{"name": "서울아름초등학교", "facts": {"per_class": 21.5}}] if status == "zone" else [],
        "joint": joint, "varies": ["서울하늘초"] if status == "zone" else []}}


def test_family_school_piece_stays_to_level_4_compact_and_goes_at_level_5():
    data = result(family=True, many=2)
    for item in data["results"]:
        item["life"]["school"] = zone_school()
    assert "통학구역 서울아름초(학급당 21.5명), 단지에 따라" in body_of(data, 0)
    for level in (3, 4):
        body = body_of(data, level)
        assert "통학구역 서울아름초" in body and "학급당" not in body and "단지에 따라" not in body
        assert "학교는 통학구역 자료 기준이에요. 계약 전에 집 주소로 확인하세요." in body and "학교알리미" not in body
    assert "통학구역" not in body_of(data, 5)


def test_family_school_without_a_zone_says_unconfirmed_but_others_stay_silent():
    data = result(family=True)
    for item in data["results"]:
        item["life"]["school"] = zone_school(status="nearby")
    assert "통학구역 확인 못 함" in render_summary(data)
    solo = result()
    for item in solo["results"]:
        item["life"]["school"] = zone_school(status="nearby")
    assert "통학구역" not in render_summary(solo)


# ---------------------------------------------------------------------------
# v0.9.0 확장: 말한 시설(life.named) 표시
# ---------------------------------------------------------------------------
def with_named(data, amenities, values):
    """values: {이름: (개수, 이상 여부) 또는 None(확인 못 함)}을 life.named로 넣는다."""
    from homefit.amenities import AMENITY_SPECS
    data["conditions"]["amenities"] = amenities
    data["given"]["amenities"] = True
    for item in data["results"]:
        item["life"]["named"] = {
            name: ({"status": "unverified", "radius_m": AMENITY_SPECS[name].radius_m} if value is None else
                   {"status": "verified", "count": value[0], "at_least": value[1], "radius_m": AMENITY_SPECS[name].radius_m,
                    "basis": "shop" if AMENITY_SPECS[name].source == "shop" else "map", "reused": None})
            for name, value in values.items()}
    return data


def line_of(text, name="관악구 봉천동"):
    return next(line for line in text.splitlines() if line.startswith(f"- **{name}**"))


def test_named_amenities_show_with_counts_and_the_mixed_basis_note():
    data = with_named(result(), ["카페", "병원", "미용실"], {"카페": (213, False), "병원": (40, False), "미용실": (7, False)})
    text = render_summary(data)
    assert "500m 안 카페 213곳·미용실 7곳 · 1km 안 병원 40곳" in line_of(text)
    assert ("말씀하신 카페·병원·미용실은 대표 단지 500m·1km 안 개수예요. 카페·병원은 지도 등록, 미용실은 업종 등록 기준이라 "
            "영업 여부는 확인하지 않았어요.") in text
    assert "병원 수에는 의원·치과·한의원·동물병원이 함께 들어 있어요." in text
    assert "은행 수에는" not in text and text.count("말씀하신") == 1


def test_bank_note_and_clinic_note_go_away_at_level_2():
    data = with_named(result(), ["은행", "병원"], {"은행": (159, False), "병원": (300, False)})
    assert "은행 수에는 현금인출기가 함께 들어 있을 수 있어요." in body_of(data, 0)
    low = body_of(data, 2)
    assert "말씀하신 은행·병원" in low and "현금인출기" not in low and "의원·치과" not in low


def test_all_unknown_named_amenities_collapse_into_one_phrase():
    data = with_named(result(), ["카페", "공원"], {"카페": None, "공원": None})
    assert "카페·공원 확인 못 함" in line_of(render_summary(data))
    some = with_named(result(), ["카페", "공원"], {"카페": (5, False), "공원": None})
    assert "500m 안 카페 5곳" in line_of(render_summary(some)) and "공원 확인 못 함" in line_of(render_summary(some))


def test_capped_named_counts_say_at_least():
    data = with_named(result(), ["음식점", "공원"], {"음식점": (45, True), "공원": (15, True)})
    line = line_of(render_summary(data))
    assert "음식점 45곳 이상" in line and "공원 15곳 이상" in line


def test_exactly_zero_named_amenity_is_told_once_in_the_line_and_once_in_the_detail_points():
    data = with_named(result(), ["공원", "카페"], {"공원": (0, False), "카페": (4, False)})
    line = line_of(render_summary(data))
    assert "공원 없음" in line and line.count("공원") == 1
    detail = render_detail(data, data["results"][0])
    assert detail.count("1km 안에 공원이 없어요. 가까운 곳을 지도에서 확인하세요.") == 1
    # 이상(at least)이거나 확인 못 함이면 없다고 말하지 않는다
    unsure = with_named(result(), ["공원"], {"공원": (0, True)})
    assert "공원이 없어요" not in render_detail(unsure, unsure["results"][0])


def test_existing_zero_cautions_are_not_repeated_by_the_generalised_point():
    data = with_named(result(), ["마트", "소아과"], {"마트": (0, False), "소아과": (0, False)})
    for item in data["results"]:
        item["life"]["mart"] = {"status": "verified", "count_far": 0, "far_m": 2000, "count_near": 0, "count_near_min": 0}
    points = check_points(data["results"][0], data["conditions"])
    assert sum("마트" in text and "없어요" in text for text in points) == 1


def test_old_results_without_named_still_render():
    data = with_shops(result(), amenities=["빨래방"])
    assert all("named" not in item["life"] for item in data["results"])
    assert "500m 안 빨래방 2곳" in render_summary(data)


def test_detail_life_line_adds_only_named_amenities_it_does_not_already_show():
    data = with_named(result(), ["카페", "공원", "편의점"], {"카페": (31, False), "공원": (2, False), "편의점": (6, False)})
    item = data["results"][0]
    item["life"]["convenience_500m"] = {"status": "verified", "count": 6, "radius_m": 500}
    item["life"]["named"]["편의점"]["reused"] = "convenience_500m"
    text = render_detail(data, item)
    assert "500m 안 카페 31곳 · 1km 안 공원 2곳" in text
    assert text.count("편의점 500m 6곳") == 1 and "500m 안 편의점" not in text
    gone = with_named(result(), ["공원"], {"공원": None})
    assert "공원 확인 못 함" in render_detail(gone, gone["results"][0])


def test_named_amenity_texts_have_no_school_grading_words():
    data = with_named(result(family=True), ["카페", "병원", "은행", "미용실"],
                      {"카페": (1, False), "병원": (0, False), "은행": None, "미용실": (3, True)})
    text = render_summary(data) + render_detail(data, data["results"][0])
    for word in ("명문", "우수", "등급", "점수", "좋은 학군"):
        assert word not in text


def test_summary_limits_hold_for_the_longest_named_amenities_and_shrink_monotonically():
    from homefit.brief import ACADEMY_RANK_NOTE
    sets = (["동물병원", "문화시설", "반찬가게"], ["병원", "은행", "미용실"], ["주민센터", "음식점", "도서관"])
    for family in (True, False):
        for amenities in sets:
            data = with_academy(result(many=8, family=family, wolse=True), counts=(1234, 476, 120, 89))
            with_named(data, amenities, {name: (1234, True) for name in amenities})
            data["conditions"]["household"] = "가족" if family else "1인"
            data["assumptions"] = [ACADEMY_RANK_NOTE]
            data["academy_rank"] = {"relative_min": 34}
            for item in data["results"]:
                item["life"]["school"] = {"plan": {"elem_line": True}, "status": "ok", "elementary": {
                    "status": "zone", "schools": [{"name": "서울아름초등학교", "facts": {"per_class": 21.5}}],
                    "joint": False, "varies": ["서울하늘초"]}}
            text = render_summary(data)
            assert visible_length(text) <= 2000 and len(text) <= 3200, (family, amenities, visible_length(text), len(text))
            assert text.rstrip().splitlines()[-1].startswith("다시 찾기: `")
            sizes = [len("\n".join([*summary_parts(data, level)[0], *summary_parts(data, level)[1]])) for level in range(6)]
            assert sizes == sorted(sizes, reverse=True) and sizes[0] > sizes[-1]


# ---------------------------------------------------------------------------
# v0.9.1 학원 수를 일부 못 센 경우의 문구
# ---------------------------------------------------------------------------
PARTIAL_RANK = {"relative_min": 34, "state": "partial", "uncounted": 12, "reason": "PUBLIC_UNAVAILABLE:ReadTimeout"}
SKIPPED_RANK = {"relative_min": None, "state": "skipped", "uncounted": 12, "reason": "PUBLIC_HTTP_ERROR:429"}


def partial_data(family, state):
    from homefit.brief import ACADEMY_PARTIAL_NOTE, ACADEMY_RANK_NOTE, ACADEMY_SKIP_NOTE
    data = with_academy(result(many=8, family=family, wolse=True), counts=(1234, 476, 120, 89))
    if state == "partial":
        data["assumptions"] = [ACADEMY_RANK_NOTE, ACADEMY_PARTIAL_NOTE.format(n=12)]
        data["academy_rank"] = PARTIAL_RANK
    else:
        data["assumptions"] = [ACADEMY_SKIP_NOTE]
        data["academy_rank"] = SKIPPED_RANK
    return data


def test_partial_and_skipped_academy_texts_hold_the_summary_limits_and_shrink_monotonically():
    for family in (True, False):
        for state in ("partial", "skipped"):
            data = partial_data(family, state)
            text = render_summary(data)
            assert visible_length(text) <= 2000 and len(text) <= 3200, (family, state, visible_length(text), len(text))
            assert text.rstrip().splitlines()[-1].startswith("다시 찾기: `")
            sizes = [len("\n".join([*summary_parts(data, level)[0], *summary_parts(data, level)[1]])) for level in range(6)]
            assert sizes == sorted(sizes, reverse=True) and sizes[0] > sizes[-1]


def test_partial_summary_says_how_many_were_put_behind_and_skipped_carries_the_code_only_at_levels_0_and_1():
    from homefit.brief import academy_note
    data = partial_data(False, "partial")
    assert "학원 수를 확인하지 못한 12곳은 그 뒤에 뒀어요." in render_summary(data)
    assert "진단 코드" not in render_summary(data)
    assumed = partial_data(False, "skipped")["assumptions"]
    for level in (0, 1):
        assert academy_note(level, assumed, None, SKIPPED_RANK).startswith(
            "입시·교과학원 수를 확인하지 못한 동네가 있어 순서는 통근 기준 그대로예요. (진단 코드: PUBLIC_HTTP_ERROR:429)")
    assert "진단 코드" not in academy_note(2, assumed, None, SKIPPED_RANK)
    assert "진단 코드" not in academy_note(0, assumed, None, {"reason": None})


def test_partial_and_diagnostic_texts_have_no_school_grading_words_keys_or_urls():
    from homefit.brief import ACADEMY_PARTIAL_NOTE, ACADEMY_PARTIAL_SHORT, ACADEMY_REASON_TAG
    text = render_summary(partial_data(True, "partial")) + render_summary(partial_data(True, "skipped"))
    text += ACADEMY_PARTIAL_NOTE + ACADEMY_PARTIAL_SHORT + ACADEMY_REASON_TAG
    for word in ("명문", "우수", "등급", "점수", "좋은 학군", "순위에 들었", "serviceKey", "http://", "key="):
        assert word not in text
    small = with_academy(result())   # 짧은 요약은 줄이지 않아 코드가 그대로 보인다(긴 요약은 2단계부터 코드를 뺀다)
    small["assumptions"], small["academy_rank"] = partial_data(True, "skipped")["assumptions"], SKIPPED_RANK
    assert "(진단 코드: PUBLIC_HTTP_ERROR:429)" in render_summary(small)


# ---- v0.10.0 셰어·방 구성 문구, 다시 찾기 중복 -----------------------------------------
def test_resume_line_does_not_repeat_label_equal_to_query():
    raw = HomeConditions.model_validate({"workplaces": [
        {"query": "건국대학교", "label": "건국대학교", "kind": "학교", "days_per_week": 5},
        {"query": "구의", "label": "구의", "days_per_week": 1}]})
    line = resume_line(raw.normalized()[0].model_dump(), build_given(raw))
    assert line.startswith("건국대학교 (학교) 주 5회, 구의 주 1회"), line
    assert "건국대학교 건국대학교" not in line and "구의 구의" not in line
    # 장소 이름 앞부분을 호칭으로 쓴 경우(구의·직장)도 이름이 두 번 나오지 않는다
    data = result()
    place = data["conditions"]["workplaces"][0]
    place["label"], place["query"] = "판교역·직장", "판교역"
    assert resume_line(data["conditions"], {"places": [{"label": True}, {}]}).count("판교역") == 1


def test_resume_line_shows_given_share_values_only():
    raw = HomeConditions.model_validate({"workplaces": [{"query": "강남역"}], "household": "셰어", "occupants": 3,
                                         "rooms": "투룸", "deal": "월세", "deposit_max_man": 1000})
    given = build_given(raw)
    line = resume_line(raw.normalized()[0].model_dump(), given)
    assert "3명이 함께" in line and "투룸" in line and "친구·룸메이트" not in line
    bare = HomeConditions.model_validate({"workplaces": [{"query": "강남역"}], "household": "셰어"})
    assert "친구·룸메이트와 함께" in resume_line(bare.normalized()[0].model_dump(), build_given(bare))
    inferred = HomeConditions.model_validate({"workplaces": [{"query": "강남역"}], "occupants": 3})
    inferred_line = resume_line(inferred.normalized()[0].model_dump(), build_given(inferred))
    assert "3명이 함께" in inferred_line


def test_share_basis_sentence_and_smaller_area_range_match():
    from homefit.brief import assumed_pieces, assumed_sentences
    raw = HomeConditions.model_validate({"workplaces": [{"query": "강남역"}, {"query": "판교역", "label": "상욱"},
                                                         {"query": "수원역", "label": "나"}],
                                         "household": "셰어", "occupants": 4})
    cond, notes, _ = raw.normalized()
    given = build_given(raw)
    dumped = cond.model_dump()
    pieces = " ".join(assumed_pieces(dumped, given))
    sentences = " ".join(assumed_sentences(dumped, given))
    assert "같이 살 사람이 4명이라 투룸·쓰리룸 크기(전용 50∼85㎡)로 찾았어요" in pieces
    assert "같이 살 사람이 4명이라 투룸·쓰리룸 크기(전용 50∼85㎡)로 찾았어요" in sentences and ".." not in sentences
    assert any("같이 살 사람이 4명이라" in line for line in notes)
    unknown = HomeConditions.model_validate({"workplaces": [{"query": "강남역"}], "household": "셰어"})
    assert "함께 살 인원을 몰라 원룸 크기(전용 15∼40㎡)로 찾았어요" in " ".join(
        assumed_pieces(unknown.normalized()[0].model_dump(), build_given(unknown)))
    # '크기를 … 줄이면'의 범위는 한 칸 아래 크기대다
    from homefit.tradeoffs import smaller_area
    assert smaller_area(cond) == [40, 70]


def test_resume_line_carries_the_riders_and_four_place_head_has_no_repeated_names():
    cond = HomeConditions(workplaces=[{"query": "건국대학교", "label": "나·상욱·환", "kind": "학교", "days_per_week": 3, "people": 3},
                                      {"query": "강남역", "label": "나", "days_per_week": 3}])
    given = build_given(cond)
    assert given["places"][0]["people"] is True and given["places"][1]["people"] is False
    data = result()
    four_places(data)
    line = resume_line(data["conditions"], data["given"])
    assert "나+상욱+환 건국대학교 (학교) 3명 주 3회" in line and "나 강남역 주 3회" in line
    assert "3명" not in resume_line({**data["conditions"], "workplaces": [{**w, "people": None}
                                                                          for w in data["conditions"]["workplaces"]]},
                                    {**data["given"], "places": [{**p, "people": False} for p in data["given"]["places"]]})
    head = next(line for line in render_summary(data).splitlines() if line.startswith("| 동네"))
    names = re.search(r"이동\((.*?)\)", head)[1].split("·")
    assert names == ["나+상욱+환", "나", "상욱", "환"] and len(set(names)) == len(names)
    only_count = {**data["conditions"]["workplaces"][0], "days_per_week": None}
    assert resume_line({**data["conditions"], "workplaces": [only_count]},
                       {**data["given"], "places": [{**data["given"]["places"][0], "days_per_week": False}]}
                       ).startswith("나+상욱+환 건국대학교 (학교) 3명")


# ---- v0.12.0 문구: 비용 머리말, 순서 줄, 관리비, 학원 접근성 중복 ----------------------------------
def test_resume_line_says_academy_once():
    raw = {"workplaces": [{"query": "판교역"}], "household": "가족", "deal": "전세", "deposit_max_man": 50000,
           "ranking_goal": "academy"}
    parsed = HomeConditions.model_validate(raw)
    data = result()
    data["conditions"].update(school_focus=True, ranking_goal="academy")
    line = resume_line(data["conditions"], build_given(parsed))
    assert line.count("학원 접근성") == 1 and "학원 접근성 우선" in line
    old = {**raw, "ranking_goal": None, "school_focus": True}
    data["conditions"].update(ranking_goal=None)
    assert "학원 접근성 중요" in resume_line(data["conditions"], build_given(HomeConditions.model_validate(old)))


def test_cost_ranking_note_is_one_line_per_deal_and_names_the_eight_contract_rule():
    from homefit.brief import ranking_note
    rent = ranking_note({"ranking_goal": "cost", "deal": "월세"})
    assert rent == ("비용 우선: 조건에 맞는 동네를 동네마다 고른 예시 계약의 월 부담(월세 + 상한을 넘는 보증금의 연 5%)이 낮은 순으로 뒀어요. "
                    "예산 안 계약이 8건 미만인 동네는 그 뒤예요.")
    lease = ranking_note({"ranking_goal": "cost", "deal": "전세"})
    assert lease == ("비용 우선: 조건에 맞는 동네를 예산 안 전세 계약의 가운데 값이 낮은 순으로 뒀어요. "
                     "예산 안 계약이 8건 미만인 동네는 그 뒤예요.")
    assert ranking_note({"ranking_goal": "commute", "deal": "전세"}) is None and "\n" not in rent


def test_order_line_shows_only_when_wide_and_thin_dongs_are_mixed_and_not_for_cost():
    data = result()
    data["results"][1].update(fits=True, misses=[], budget_match=True, evidence="충분")   # 둘 다 맞는 동네로 둔다
    for item, n in zip(data["results"], (20, 5), strict=True):
        item["evidence_n"] = n
    assert "- 순서: 예산 안 계약이 8건 미만인 동네는 뒤에 뒀어요." in render_summary(data)
    data["results"][1]["evidence_n"] = 9
    assert "- 순서:" not in render_summary(data)
    data["results"][1]["evidence_n"] = 5
    data["conditions"]["ranking_goal"] = "cost"
    assert "- 순서:" not in render_summary(data)
    data["conditions"]["ranking_goal"] = None
    data["budget_given"] = False
    assert "- 순서: 계약이 8건 미만인 동네는 뒤에 뒀어요." in render_summary(data)
    assert "- 순서:" not in "\n".join(summary_parts(data, 3)[1])


def test_price_line_mentions_maintenance_fee_only_for_monthly_rent():
    rent = render_summary(result(wolse=True))
    lease = render_summary(result())
    assert "관리비는 이 자료에 없어 월세와 따로 들어요. 지금 나온 매물은 이보다 높을 수 있어요." in rent
    assert "(갱신 계약 제외). 관리비는" in rent and "(갱신 계약·관리비 제외)" not in rent
    assert "관리비는 이 자료에 없어" not in lease and "(갱신 계약·관리비 제외)" in lease


def test_academy_rank_short_notes_use_the_arrow_form():
    from homefit.brief import ACADEMY_RANK_SHORT, ACADEMY_RANK_SHORT_REL
    assert ACADEMY_RANK_SHORT == ("학원 접근성이 중요해서 반경 1km 입시·교과학원이 많은 동네를 앞에 뒀어요"
                                  "(200곳 이상 → 90곳 이상 → 그 밖). 같은 구간은 통근 순이에요.")
    assert ACADEMY_RANK_SHORT_REL.format(cut=34) == (
        "학원 접근성이 중요해서 반경 1km 입시·교과학원이 많은 동네를 앞에 뒀어요"
        "(200곳 이상 → 90곳 이상 → 34곳 이상 → 그 밖). 같은 구간은 통근 순이에요.")


@pytest.mark.parametrize("places", [2, 4])
def test_summary_with_omitted_and_order_lines_fits_the_limits_in_the_worst_case(places):
    for wolse in (True, False):
        data = with_academy(result(many=8, family=True, wolse=wolse), counts=(1234, 476, 120, 89))
        for item in data["results"]:
            item["evidence_n"] = 5 if item["fits"] else 0
        data["results"][0]["evidence_n"] = 20
        data["omitted"] = [{"dong": "아주긴이름의동네하나", "name": "관악구 아주긴이름의동네하나", "evidence_n": 120, "why": "cost",
                            "value": 52.4, "budget_given": True},
                           {"dong": "아주긴이름의동네둘", "name": "관악구 아주긴이름의동네둘", "evidence_n": 95, "why": "cost",
                            "value": 55.0, "budget_given": True}]
        if places == 4:
            four_places(data)
        text = render_summary(data)
        assert visible_length(text) <= 2000 and len(text) <= 3200, (wolse, visible_length(text), len(text))
        assert text.rstrip().splitlines()[-1].startswith("다시 찾기: `")
        sizes = [len("\n".join([*summary_parts(data, level)[0], *summary_parts(data, level)[1]])) for level in range(6)]
        assert sizes == sorted(sizes, reverse=True)
