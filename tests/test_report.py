from decimal import Decimal

from homefit.conditions import HomeConditions
from homefit.report import attach_burden, half_up, money, monthly_burden, render


def test_half_up_is_not_bankers_rounding():
    assert half_up(2.5) == 3
    assert half_up(3.5) == 4
    assert half_up(53.33) == 53


def test_money_format():
    assert money(25000) == "2억 5,000만"
    assert money(40000) == "4억"
    assert money(9500) == "9,500만"


def test_burden_wolse_without_assets_assumes_full_loan():
    b = monthly_burden(1000, 50, None, Decimal("4.0"))
    assert b["monthly_man"] == 53  # 50 + 1000×4/1200 = 53.33
    assert b["assets_assumed_zero"] is True


def test_burden_assets_reduce_loan():
    assert monthly_burden(5000, 30, 2000, Decimal("4.0"))["monthly_man"] == 40
    assert monthly_burden(12000, 0, 2000, Decimal("4.0"))["monthly_man"] == 33
    assert monthly_burden(1000, 10, 5000, Decimal("4.0"))["loan_man"] == 0


def _item(name, rank, deposit, deals=3, misses=()):
    return {"rank": rank, "name": name, "dong": name.split()[-1], "sigungu": "관악구",
            "commute": {"남편": 45.5, "아내": 23.2}, "evidence": "충분", "strict_solid": True,
            "fits": not misses, "misses": list(misses), "budget_match": not misses,
            "price": {"deal": "전세", "median_man": deposit, "low_man": deposit - 2000, "high_man": deposit + 3000,
                      "deposit_median_man": deposit, "matching_deposit_median_man": deposit,
                      "matching_rent_median_man": 0, "budget_matching_deals": deals, "new_deals": deals + 2},
            "complexes": [{"name": "무학", "build_year": 1998, "median_man": deposit, "deals": 2}],
            "links": {"google_map": "https://maps.example/1", "naver_land_map": "https://land.example/1"},
            "life": {"nearest_station": {"nearest": {"name": "봉천역", "straight_distance_m": 300}},
                     "mart": {"status": "verified", "count": 6, "count_far": 6, "count_near": 2,
                              "count_near_min": 2, "near_m": 1000, "far_m": 2000, "nearest_m": 350},
                     "pediatrics_map": {"status": "verified", "count": 9, "count_far": 9, "count_near": 0,
                                        "count_near_min": 0, "near_m": 1000, "far_m": 2000, "nearest_m": 1166},
                     "pediatrics": {"status": "verified", "count_2km_public": 7, "sun": 2},
                     "elementary": {"name": "서울관악초등학교", "walk_min_estimate": 6.5}}}


def _place(label, query):
    return {"label": label, "query": query, "kind": "직장", "arrive_by": "09:00", "max_min": 50,
            "days_per_week": None, "hard_limit": True}


def _result():
    return {"status": "ok", "assumptions": ["출근 날짜는 다음 평일입니다."],
            "conditions": {"workplaces": [_place("남편", "판교역"), _place("아내", "여의도역")], "assets_man": None,
                           "arrival_date": "2026-12-07", "deal": "전세", "deposit_max_man": 40000, "rent_max_man": None,
                           "household": "신혼", "house_types": ["아파트"], "area_m2": [54.0, 64.0], "priority": "both"},
            "given": {"household": True, "area_m2": False, "house_types": False, "places": [
                {"label": True, "arrive_by": True, "max_min": True, "days_per_week": False}] * 2},
            "budget_given": True, "notes": [], "regions": [{"sido": "서울특별시", "sigungu": "관악구"}],
            "months": ["202609", "202610", "202611"],
            "results": [_item("관악구 봉천동", 1, 35000),
                        _item("관악구 신림동", 2, 41000, 0, ["남편 통근 2분 초과"])],
            "stats": {"regions": 8, "dongs_seen": 67, "routed": 20, "renewals_removed": 7702,
                      "outliers_removed": 4}, "unverified": []}


def test_render_is_deterministic_and_has_table(monkeypatch):
    monkeypatch.delenv("HOMEFIT_BASE_RATE", raising=False)
    result = _result()
    attach_burden(result, None)
    text = render(result)
    assert text == render(result)
    assert text.startswith("**조건에 맞는 동네 1곳 · 조건을 조금 벗어난 대안 1곳**")
    assert "| 동네 | 통근(남편·아내) | 전세 |" in text and "| 2. 신림동 | 46분 · 23분 | 4억 1,000만 |" in text
    assert "| 1. 봉천동 | 46분 · 23분 | 3억 5,000만 |" in text
    assert "- **관악구 봉천동**: 최근 계약 5건 중 3건이 예산 안 · 봉천역 300m · 예산 안 계약 3건뿐 · [매물 지도](https://land.example/1)" in text
    assert "- **관악구 신림동**: 남편 통근 2분 초과 · 최근 계약 2건 중 0건이 예산 안 · 봉천역 300m" in text
    # 표는 3열이고, 한 동네의 사실은 '동네별 자세히'의 한 덩이에 모인다
    block = text.split("### 1. 관악구 봉천동 · 조건에 맞음\n")[1].split("\n\n")[0]
    assert "- 시세: 전세 3억 5,000만 (3억 3,000만∼3억 8,000만 · 계약 5건, 예산 안 3건)" in block
    assert "- 시세 예시: 무학(1998년) 3억 5,000만·2건" in block
    assert ("- 생활: 봉천역 300m · 마트 1km 2곳·2km 6곳 · 소아과 1km 안 없음·가장 가까운 1.2km·2km 9곳(일요일 진료 확인 2곳)") in block
    assert "서울관악초등학교" not in block   # 직선거리로 가까운 학교는 더 이상 생활 칸에 쓰지 않는다
    assert "### 2. 관악구 신림동 · 조건을 벗어남: 남편 통근 2분 초과" in text
    assert "## 가정한 것\n- 출근 날짜는 다음 평일입니다." in text
    assert "월 부담" not in text


def test_render_with_burden(monkeypatch):
    monkeypatch.setenv("HOMEFIT_BASE_RATE", "4.0")
    monkeypatch.setenv("HOMEFIT_BASE_RATE_SOURCE", "테스트 금리")
    result = _result()
    attach_burden(result, None)
    text = render(result)
    assert result["results"][0]["monthly_burden"]["monthly_man"] == 117  # 35000×4/1200 = 116.67
    assert "- 월 부담: 117만" in text
    assert "보증금 전액을 대출로 보고" in text
    assert "연 4.0%" in text and "테스트 금리" in text


def test_render_error():
    text = render({"status": "error", "error": {"message": "직장 위치를 찾지 못했습니다."}})
    assert text.startswith("## 결과를 만들지 못했어요")


def test_single_area_is_widened():
    from homefit.conditions import HomeConditions
    base = {"workplaces": [{"query": "판교역"}]}
    assert HomeConditions(**base, area_m2=59).area_m2 == [54.0, 64.0]
    assert HomeConditions(**base, area_m2=[59, 59]).area_m2 == [54.0, 64.0]
    assert HomeConditions(**base, area_m2=[50, 70]).area_m2 == [50.0, 70.0]


def test_compact_puts_report_first():
    from homefit.server import compact
    out = compact({"status": "ok", "report_markdown": "## 표", "results": [1, 2], "near_miss": [], "extra": "x" * 9999})
    assert list(out)[:2] == ["status", "report_markdown"]
    assert out["result_count"] == 2 and "extra" not in out


def test_household_decides_education_infra():
    from homefit.conditions import HomeConditions
    one = HomeConditions(workplaces=[{"query": "강남역"}]).normalized()
    two = HomeConditions(workplaces=[{"query": "판교역"}, {"query": "여의도역"}]).normalized()
    forced = HomeConditions(workplaces=[{"query": "강남역"}], household="신혼").normalized()
    assert one[0].household == "1인" and any("1인가구" in a for a in one[1])
    assert two[0].household == "신혼" and any("교육 인프라" in a for a in two[1])
    assert forced[0].household == "신혼" and not any("가구로 보고" in a for a in forced[1])


def test_family_stage_picks_only_needed_education():
    from homefit.life import education_plan
    def plan(**kw):
        return education_plan(HomeConditions(workplaces=[{"query": "강남역"}], **kw).normalized()[0])
    assert plan() == set()
    assert plan(household="신혼") == {"daycare", "academy", "elementary", "pediatrics"}
    assert plan(household="가족", family={"stage": "영유아"}) == {"daycare", "pediatrics", "elementary"}
    assert plan(household="가족", family={"stage": "중고등"}) == {"middle", "academy"}
    inferred = HomeConditions(workplaces=[{"query": "강남역"}], family={"stage": "초등"}).normalized()
    assert inferred[0].household == "가족" and education_plan(inferred[0]) == {"elementary", "academy", "pediatrics"}


def test_places_accept_school_and_three_destinations():
    cond = HomeConditions(workplaces=[{"query": "강남역"}, {"query": "서울대학교", "kind": "학교", "days_per_week": 3},
                                      {"query": "수원역", "kind": "기타", "days_per_week": 2, "max_min": 80}])
    assert [w.label for w in cond.workplaces] == ["직장1", "학교1", "기타1"]
    assert [w.hard_limit for w in cond.workplaces] == [True, True, True]  # 기타1은 상한을 직접 줬다
    assert not HomeConditions(workplaces=[{"query": "수원역", "days_per_week": 1}]).workplaces[0].hard_limit


def test_builder_style_nulls_mean_not_given():
    """빌더는 빈 칸을 null로 채워 보낸다. null은 '말하지 않음'이라 기본값과 가정 문구가 붙고, 주 1회 곳은 상한이 없다."""
    cond, assumptions, _ = HomeConditions(workplaces=[
        {"query": "강남역", "label": "나", "arrive_by": None, "max_min": None, "days_per_week": None},
        {"query": "수원역", "label": "본가", "kind": "기타", "arrive_by": None, "max_min": None, "days_per_week": 1},
    ]).normalized()
    me, home = cond.workplaces
    assert (me.arrive_by, me.max_min, me.hard_limit) == ("08:30", 60, True)
    assert (home.max_min, home.hard_limit) == (None, False)
    assert "나: 편도 상한 60분을 가정했습니다." in assumptions
    assert "본가: 주 1회라 상한 없이 통근 시간만 비교했습니다." in assumptions


def test_two_distinct_nearest_stations():
    from homefit.report import life_text
    life = {"nearest_station": {"places": [
        {"name": "노량진역 1호선", "straight_distance_m": 812}, {"name": "노량진역 9호선", "straight_distance_m": 823},
        {"name": "여의나루역 5호선", "straight_distance_m": 855}]}}
    assert life_text(life) == "노량진역 1호선 812m·여의나루역 5호선 855m"


def test_commute_range_shown_when_complexes_differ():
    from homefit.report import commute_text
    item = {"commute": {"남편": 47.2}, "commute_range": {"남편": [44.6, 52.4]}}
    assert commute_text(item, "남편") == "45∼52분"
    assert commute_text({"commute": {"남편": 47.2}}, "남편") == "47분"
    assert commute_text({"commute": {"남편": 47}, "commute_range": {"남편": [47.2, 46.8]}}, "남편") == "47분"


def test_facility_zero_inside_1km_still_shows_the_nearest_one():
    from homefit.report import around_text
    base = {"status": "verified", "near_m": 1000, "far_m": 2000}
    assert around_text("소아과", {**base, "count_far": 9, "count_near": 0, "count_near_min": 0, "nearest_m": 1166})         == "소아과 1km 안 없음·가장 가까운 1.2km·2km 9곳"
    assert around_text("마트", {**base, "count_far": 6, "count_near": 2, "count_near_min": 2, "nearest_m": 350})         == "마트 1km 2곳·2km 6곳"
    assert around_text("마트", {**base, "count_far": 40, "count_near": None, "count_near_min": 15, "nearest_m": 90})         == "마트 1km 15곳 이상·2km 40곳"
    assert around_text("마트", {**base, "count_far": 0, "count_near": 0, "count_near_min": 0, "nearest_m": None})         == "마트 2km 안 없음"


def test_what_if_and_copyable_form():
    from homefit.report import input_form, what_if_lines
    lines = what_if_lines([
        {"kind": "commute", "label": "남편", "from": 50, "to": 60, "gained": ["송정동", "여의도동"],
         "fits_before": 1, "fits_after": 3, "surveyed": 20},
        {"kind": "budget", "pct": 10, "deal": "전세", "deposit_from": 50000, "rent_from": None,
         "gained": ["태평동"], "fits_before": 1, "fits_after": 2, "surveyed": 20}])
    assert lines[0] == "- 남편 최대 통근을 50분 → 60분으로 늘리면: 조건을 모두 맞춘 동네 1곳 → 3곳 (+ 송정동, 여의도동)"
    assert lines[1] == "- 예산을 10% 올려 전세 5억 5,000만까지 보면: 조건을 모두 맞춘 동네 1곳 → 2곳 (+ 태평동)"
    form = input_form({"household": "가족", "family": {"stage": "초등"}, "priority": "favor:남편", "deal": "전세",
                       "deposit_max_man": None, "rent_max_man": None, "area_m2": [79, 89], "house_types": ["아파트"],
                       "workplaces": [{"query": "판교역", "kind": "직장", "days_per_week": None, "arrive_by": "08:30",
                                       "max_min": 60, "label": "남편"},
                                      {"query": "수원역", "kind": "기타", "days_per_week": 1, "arrive_by": "08:30",
                                       "max_min": None, "hard_limit": False, "label": "본가"}]})
    assert form.splitlines() == [
        "가구: 자녀 있는 가족", "아이 시기: 초등",
        "", "자주 가는 곳 1: 판교역", "  누가: 남편", "  종류: 직장", "  주 몇 회: 5", "  도착 시각: 08:30", "  끝나는 시각: ○ (선택, 예: 22:00)",
        "  최대 통근: 60분",
        "", "자주 가는 곳 2: 수원역", "  누가: 본가", "  종류: 기타", "  주 몇 회: 1", "  도착 시각: 08:30", "  끝나는 시각: ○ (선택, 예: 22:00)",
        "  최대 통근: 없음 (참고로만 비교)",
        "", "통근 기준: 남편 쪽 가깝게", "거래: 전세", "예산: ○ (예: 4억)", "크기: 전용 79~89㎡",
        "주택 유형: 아파트", "중요한 것: ○"]
    auto = input_form({"household": "1인", "priority": "both", "deal": "월세", "deposit_max_man": 1000,
                       "rent_max_man": None, "workplaces": [{"query": "강남역", "kind": "직장", "label": "직장1",
                                                            "max_min": 60, "hard_limit": True}]})
    assert "  누가: ○ (예: 남편, 아내, 나)" in auto.splitlines()
    assert "보증금: 1,000만" in auto and "월세: ○ (예: 50만)" in auto


# ---------------------------------------------------------------------------
# v0.5.1 작은 결함 3건 (builder/small_fixes_design.md)
# ---------------------------------------------------------------------------
def _commute_item(minutes, ok_names=..., best="가단지", ok_n=None):
    """단지 3곳(가·나·다)의 '엄마' 통근 분으로 만든 동네 항목. ok_names=...이면 필드 없는 옛 결과."""
    names = ["가단지", "나단지", "다단지"]
    limit = 40
    ok = [n for n, m in zip(names, minutes, strict=True) if m <= limit]
    item = {"name": "용인시 기흥구 중동", "commute": {"엄마": minutes[0]}, "commute_measured_complexes": 3,
            "commute_ok_complexes": len(ok) if ok_n is None else ok_n, "best_complex": best, "budget_match": True,
            "complexes": [{"name": n, "commute": {"엄마": m}} for n, m in zip(names, minutes, strict=True)],
            "price": {}, "life": {}}
    if ok_names is not ...:
        item["commute_ok_names"] = ok_names
    return item


COND = {"household": "가족", "deal": "전세", "deposit_max_man": 40000,
        "workplaces": [{"label": "엄마", "kind": "직장", "max_min": 40, "hard_limit": True, "days_per_week": 5}]}


def _commute_points(item):
    from homefit.report import check_points
    return [p for p in check_points(item, COND, limit=10) if "분 안이에요" in p]


def test_commute_sentence_two_ok_names_and_one_named_over():
    item = _commute_item([30, 38, 51], ok_names=["가단지", "나단지"])
    assert _commute_points(item) == ["통근을 잰 단지 3곳 가운데 2곳(가단지, 나단지)이 40분 안이에요. 다단지는 엄마 통근이 51분 걸려요."]


def test_commute_sentence_one_ok_name_and_two_over_uses_until():
    item = _commute_item([30, 45, 51], ok_names=["가단지"])
    assert _commute_points(item) == ["통근을 잰 단지 3곳 가운데 1곳(가단지)이 40분 안이에요. 다른 단지는 엄마 통근이 51분까지 걸려요."]


def test_commute_sentence_drops_parentheses_when_ok_names_repeat():
    item = _commute_item([30, 38, 51], ok_names=["트윈타워", "트윈타워"])
    assert _commute_points(item) == ["통근을 잰 단지 3곳 가운데 2곳이 40분 안이에요. 다단지는 엄마 통근이 51분 걸려요."]


def test_commute_sentence_over_complex_sharing_an_ok_name_is_not_named():
    item = _commute_item([30, 38, 51], ok_names=["가단지", "다단지"])
    item["complexes"][2]["name"] = "가단지"
    assert _commute_points(item) == ["통근을 잰 단지 3곳 가운데 2곳(가단지, 다단지)이 40분 안이에요. 다른 단지는 엄마 통근이 51분 걸려요."]


def test_commute_sentence_for_old_cached_results_without_names():
    two = _commute_points(_commute_item([30, 38, 51]))                  # 옛 결과: 2곳 → 괄호 없음, 오류 없음
    assert two == ["통근을 잰 단지 3곳 가운데 2곳이 40분 안이에요. 다단지는 엄마 통근이 51분 걸려요."]
    one = _commute_points(_commute_item([30, 45, 51]))                  # 옛 결과: 1곳 → 기준 단지 이름
    assert one == ["통근을 잰 단지 3곳 가운데 1곳(가단지)이 40분 안이에요. 다른 단지는 엄마 통근이 51분까지 걸려요."]


def test_general_points_walk_caution_follows_the_value_not_the_household():
    from homefit.report import general_points
    caution = "학교까지 걷는 시간은 직선거리 어림값이라"
    with_walk = [{"life": {"elementary": {"name": "가초", "walk_min_estimate": 6.5}}}]
    no_walk = [{"life": {"elementary": {"name": "가초", "walk_min_estimate": None}}}, {"life": {}}]
    for household in ("신혼", "가족", "1인"):                            # 가구가 아니라 값이 기준
        assert caution in general_points({"household": household}, False, with_walk)
        assert caution not in general_points({"household": household}, False, no_walk)
    assert caution not in general_points({"household": "가족"}, False, [])
    assert caution not in general_points({"household": "신혼"}, True, with_walk)   # 통학구역 자료가 있는 결과


def test_render_shows_walk_caution_for_newlywed_without_zone_data_only(monkeypatch):
    monkeypatch.delenv("HOMEFIT_BASE_RATE", raising=False)
    caution = "학교까지 걷는 시간은 직선거리 어림값이라"
    result = _result()                       # 첫 동네에 elementary 걷는 시간이 있다
    result["conditions"]["household"] = "신혼"
    assert caution in render(result)
    assert "서울관악초등학교" not in render(result)
    for item in result["results"]:
        item["life"].pop("elementary")
    assert caution not in render(result)
    zoned = _result()
    zoned["conditions"]["household"] = "신혼"
    zoned["results"][0]["life"]["school"] = {"plan": {"elem_line": True}, "elementary": []}
    assert caution not in render(zoned)


def test_example_text_wolse_four_phrasings_and_jeonse_and_old_results():
    from homefit.report import example_text
    base = {"name": "가단지", "build_year": 2001, "median_man": 55, "deals": 3, "budget_deals": 1,
            "budget_median_man": 55, "example_deposit_man": 1000, "example_rent_man": 55, "example_burden_man": 55}
    assert example_text(base, "월세", True, 1000) == "가단지(2001년) 보증금 1,000만 / 월 55만·예산 안 1건"
    over = {**base, "name": "자양오피스텔", "build_year": 2003, "example_deposit_man": 2000, "example_rent_man": 50,
            "example_burden_man": 50 + 1000 * 0.05 / 12, "budget_deals": 2}
    assert example_text(over, "월세", True, 1000) == "자양오피스텔(2003년) 보증금 2,000만 / 월 50만(보증금 1,000만이면 월 54만쯤)·예산 안 2건"
    out = {**base, "budget_deals": 0, "budget_median_man": None, "example_deposit_man": 5000, "example_rent_man": 80}
    assert example_text(out, "월세", True, 1000) == "가단지(2001년) 보증금 5,000만 / 월 80만·3건(예산 밖)"
    assert example_text(base, "월세", False) == "가단지(2001년) 보증금 1,000만 / 월 55만·3건"
    jeonse = {"name": "건영1", "build_year": 1984, "median_man": 30000, "deals": 5, "budget_deals": 3, "budget_median_man": 30000}
    assert example_text(jeonse, "전세", True) == "건영1(1984년) 3억·예산 안 3건"
    old = {"name": "가단지", "build_year": 2001, "median_man": 55, "deals": 3, "budget_deals": 1, "budget_median_man": 5}
    assert example_text(old, "월세", True, 1000) == "가단지(2001년) 5만·예산 안 1건"   # 새 필드 없는 옛 결과


def _wolse_result():
    result = _result()
    result["conditions"] = {**result["conditions"], "deal": "월세", "deposit_max_man": 1000, "rent_max_man": 60}
    for item in result["results"]:
        item["price"].update({"deal": "월세", "median_man": 55, "low_man": 45, "high_man": 65, "deposit_median_man": 1000,
                              "deposit_capped_deals": 4})
        item["complexes"] = [{"name": "가단지", "build_year": 2001, "median_man": 55, "deals": 3, "budget_deals": 1,
                              "budget_median_man": 55, "example_deposit_man": 1000, "example_rent_man": 55,
                              "example_burden_man": 55}]
    result["stats"]["deposit_capped_deals"] = 8
    return result


def test_wolse_report_example_line_has_deposit_and_rent_together_and_new_sentences(monkeypatch):
    monkeypatch.delenv("HOMEFIT_BASE_RATE", raising=False)
    text = render(_wolse_result())
    examples = [line for line in text.splitlines() if line.startswith("- 시세 예시")]
    assert examples and all("보증금 1,000만 / 월 55만" in line for line in examples)
    assert "월세는 낮지만 보증금이 예산의 2배(2,000만)를 넘는 계약 4건은 예산 안으로 세지 않았어요. 보증금을 더 낼 수 있으면 보증금 예산을 올려 다시 찾아보세요." in text
    assert ("- 월세 예산 비교: 보증금이 예산을 넘은 만큼은 연 5%로 월세에 더해 봤어요(300만 초과 ≈ 월 1.25만). "
            "보증금이 예산의 2배(적어도 500만 더한 값)를 넘는 계약은 예산 밖으로 봤어요. "
            "말한 상한 그대로 맞는 계약은 따로 세어 함께 적었어요. 이번 조사에서는 8건이 여기에 해당했어요.") in text
    assert "~" not in text and "∼" in text   # 범위는 ∼(U+223C)


def test_wolse_report_without_capped_deals_has_no_capped_sentences(monkeypatch):
    monkeypatch.delenv("HOMEFIT_BASE_RATE", raising=False)
    result = _wolse_result()
    for item in result["results"]:
        item["price"]["deposit_capped_deals"] = 0
    result["stats"]["deposit_capped_deals"] = 0
    text = render(result)
    assert "예산 안으로 세지 않았어요" not in text and "이번 조사에서는" not in text
    assert "예산의 2배(적어도 500만 더한 값)를 넘는 계약은 예산 밖으로 봤어요." in text


def test_example_text_shows_strict_count_when_smaller():
    from homefit.report import example_text
    base = {"name": "가단지", "build_year": 2001, "median_man": 55, "deals": 3, "budget_deals": 3, "budget_strict_deals": 1,
            "budget_median_man": 55, "example_deposit_man": 1000, "example_rent_man": 55, "example_burden_man": 55}
    assert example_text(base, "월세", True, 1000) == "가단지(2001년) 보증금 1,000만 / 월 55만·예산 안 3건(보증금 1,000만 이하 1건)"
    same = {**base, "budget_strict_deals": 3}
    assert example_text(same, "월세", True, 1000) == "가단지(2001년) 보증금 1,000만 / 월 55만·예산 안 3건"


# ---- v0.10.0 셰어 ----------------------------------------------------------------
def test_share_household_has_no_education_and_shows_one_person_shops():
    from homefit.life import education_plan, shown_shops
    share = HomeConditions(workplaces=[{"query": "강남역"}], household="셰어", occupants=3).normalized()[0]
    assert education_plan(share) == set()
    assert shown_shops(share) == ["코인세탁", "헬스"]


def test_smaller_area_ladder():
    from homefit.tradeoffs import smaller_area

    def step(household, **kw):
        cond = HomeConditions(workplaces=[{"query": "강남역"}], household=household, **kw).normalized()[0]
        return smaller_area(cond)
    assert step("가족") == [54.0, 64.0] and step("신혼") == [39.0, 49.0]
    assert step("1인") is None and step("셰어") is None             # 셰어 기본([15, 40])은 가장 작은 크기대
    assert step("셰어", occupants=4) == [40, 70]
    assert step("셰어", occupants=3) == [30, 50]
    assert step("셰어", occupants=2) == [15, 40]


def test_input_form_asks_share_occupants_and_lists_share_in_household_choices():
    from homefit.report import input_form
    base = {"priority": "both", "deal": "월세", "deposit_max_man": 1000, "workplaces": [{"query": "강남역", "label": "직장1"}]}
    blank = input_form({**base})
    assert "친구·룸메이트" in blank.splitlines()[0]
    share = input_form({**base, "household": "셰어", "occupants": 3})
    assert "함께 살 인원: 3" in share and "가구: 친구·룸메이트와 함께" in share
    assert "함께 살 인원: ○" in input_form({**base, "household": "셰어"})


def test_input_form_lists_riders_only_for_shared_places_and_main_place_follows_trips():
    from homefit.report import input_form, main_place
    shared = {"query": "건국대학교", "label": "나+상욱+환", "kind": "학교", "days_per_week": 3, "people": 3}
    solo = {"query": "강남역", "label": "나", "days_per_week": 5}
    form = input_form({"priority": "both", "deal": "월세", "deposit_max_man": 1000, "workplaces": [shared, solo]})
    assert "  함께 가는 인원: 3" in form and form.count("함께 가는 인원") == 1
    assert main_place({"workplaces": [shared, solo]})["query"] == "건국대학교"        # 3명 × 3 = 9 > 5
    assert main_place({"workplaces": [{**shared, "people": None}, solo]})["query"] == "강남역"

