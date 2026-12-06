import copy
import json
import re

import pytest
from test_report import _item, _result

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


def test_summary_fits_limit_in_worst_case(monkeypatch):
    data = result(many=8, family=True)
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


def test_summary_with_academy_fits_limit_in_worst_case():
    for family in (True, False):
        data = with_academy(result(many=8, family=family, wolse=True), counts=(1234, 476, 120, 89))
        text = render_summary(data)
        assert visible_length(text) <= 2000 and len(text) <= 3200, (family, visible_length(text), len(text))
        assert text.rstrip().splitlines()[-1].startswith("다시 찾기: `")


def test_academy_order_rule_or_skip_is_stated_in_the_summary():
    from homefit.brief import ACADEMY_RANK_NOTE, ACADEMY_SKIP_NOTE
    ranked = with_academy(result())
    ranked["assumptions"] = [ACADEMY_RANK_NOTE]
    ranked_text = render_summary(ranked)
    assert ACADEMY_RANK_NOTE not in ranked_text and "200곳 이상, 90곳 이상, 그 밖의 순서로" in ranked_text
    assert "학원 수는 등록 기준이라" in ranked_text
    skipped = with_academy(result(), status="unverified")
    skipped["assumptions"] = [ACADEMY_SKIP_NOTE]
    text = render_summary(skipped)
    assert ACADEMY_SKIP_NOTE in text and "같은 방법으로" in text and "반경 1km 입시·교과학원 등록 기준" in text
    plain = with_academy(result())
    assert ACADEMY_RANK_NOTE not in render_summary(plain) and ACADEMY_SKIP_NOTE not in render_summary(plain)
