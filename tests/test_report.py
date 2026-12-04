from decimal import Decimal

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


def _item(name, rank, deposit, deals=3):
    return {"rank": rank, "name": name, "address": f"서울특별시 관악구 봉천동 {rank}", "sigungu": "관악구",
            "build_year": 1998, "commute": {"남편": 45.5, "아내": 23.2},
            "price": {"deal": "전세", "matching_deposit_median_man": deposit, "matching_rent_median_man": 0,
                      "budget_matching_deals": deals, "new_deals": deals},
            "links": {"google_map": "https://maps.example/1", "naver_land_search": "https://land.example/1"},
            "life": {"nearest_station": {"nearest": {"name": "봉천역", "straight_distance_m": 300}},
                     "mart_1km": {"status": "verified", "count": 6},
                     "pediatrics": {"status": "verified", "count_1km": 7, "sun": 2},
                     "elementary": {"name": "서울관악초등학교", "walk_min_estimate": 6.5}}}


def _result():
    return {"status": "ok", "assumptions": ["출근 날짜는 다음 평일입니다."],
            "conditions": {"workplaces": [{"label": "남편"}, {"label": "아내"}], "assets_man": None,
                           "arrival_date": "2026-12-07"},
            "months": ["202609", "202610", "202611"],
            "results": [_item("무학", 1, 35000)],
            "near_miss": [{**_item("관악푸르지오", 0, 41000, 0), "why": ["남편 통근 52분 (상한 50분)"]}],
            "stats": {"regions": 8, "complexes_seen": 67, "routed": 40, "renewals_removed": 7702,
                      "outliers_removed": 4}, "unverified": []}


def test_render_is_deterministic_and_has_table(monkeypatch):
    monkeypatch.delenv("HOMEFIT_BASE_RATE", raising=False)
    result = _result()
    attach_burden(result, None)
    text = render(result)
    assert text == render(_result() | {"burden_basis": None})
    assert "| 순위 | 단지 (위치) | 남편 통근 | 아내 통근 | 최근 신규 계약 (중앙값) | 생활 |" in text
    assert "| 1 | 무학 (관악구 봉천동, 1998년) | 46분 | 23분 | 전세 3억 5,000만 (예산 안 3건 / 신규 3건) |" in text
    assert "봉천역 300m · 마트 6 · 소아과 7(일·공휴일 2) · 서울관악초등학교 약 7분" in text
    assert "월 부담" not in text
    assert "## 아깝게 놓친 후보" in text and "예산 +10% 이내만" in text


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
