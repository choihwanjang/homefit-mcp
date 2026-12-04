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
    return {"rank": rank, "name": name, "sigungu": "관악구", "commute": {"남편": 45.5, "아내": 23.2},
            "fits": not misses, "misses": list(misses),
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


def _result():
    return {"status": "ok", "assumptions": ["출근 날짜는 다음 평일입니다."],
            "conditions": {"workplaces": [{"label": "남편"}, {"label": "아내"}], "assets_man": None,
                           "arrival_date": "2026-12-07"},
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
    assert "## 추천 동네 (조건을 모두 맞춘 1곳 + 가장 가까운 1곳)" in text
    assert ("| 순위 | 동네 | 남편 통근 | 아내 통근 | 동네 시세 (최근 3개월 신규 계약) | 생활 (대표 단지 주변) | 안 맞는 점·주의 |"
            in text)
    assert "| 1 | 관악구 봉천동 | 46분 | 23분 | 전세 3억 5,000만 (3억 3,000만∼3억 8,000만 · 계약 5건, 예산 안 3건) |" in text
    assert ("봉천역 300m · 마트 1km 2곳·2km 6곳 · 소아과 1km 안 없음·가장 가까운 1.2km·2km 9곳(일요일 진료 확인 2곳)"
            " · 서울관악초등학교 약 7분 | - |") in text
    assert "| 남편 통근 2분 초과 |" in text
    assert "- 관악구 봉천동: 무학(1998년) 3억 5,000만·2건 · [네이버 부동산 지도에서 이 동네 보기](https://land.example/1)" in text
    assert "월 부담" not in text


def test_render_with_burden(monkeypatch):
    monkeypatch.setenv("HOMEFIT_BASE_RATE", "4.0")
    monkeypatch.setenv("HOMEFIT_BASE_RATE_SOURCE", "테스트 금리")
    result = _result()
    attach_burden(result, None)
    text = render(result)
    assert result["results"][0]["monthly_burden"]["monthly_man"] == 117  # 35000×4/1200 = 116.67
    assert "| 월 부담 |" in text and "| 117만 |" in text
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
