from datetime import datetime

import pytest
from pydantic import ValidationError

from homefit.conditions import KST, HomeConditions, recent_months

NOW = datetime(2026, 12, 4, 22, tzinfo=KST)


def test_one_shot_defaults_are_visible_and_use_next_weekday():
    conditions = HomeConditions(workplaces=[{"query": "판교역"}])
    result, assumptions, arrivals = conditions.normalized(NOW)
    assert result.arrival_date.isoformat() == "2026-12-07"
    assert result.deposit_max_man is None and not result.budget_given  # 예산은 지어내지 않는다
    assert any("예산을 적지 않아" in item for item in assumptions)
    assert result.area_m2 == [15, 40]  # 1곳·가구 미입력 → 1인 → 소형
    assert result.house_types == ["오피스텔", "연립다세대", "단독다가구"]  # 1인 원룸은 다가구가 가장 많다
    assert arrivals == ["2026-12-07T08:30:00+09:00"]
    assert any("60분" in item for item in assumptions)
    assert any("공휴일" in item for item in assumptions)


def test_rental_officetel_without_rent_cap_filters_by_deposit_only():
    result, assumptions, _ = HomeConditions(workplaces=[{"query": "강남역"}], deal="월세", deposit_max_man=1000,
                                           house_types=["오피스텔"]).normalized(NOW)
    assert result.area_m2 == [15, 40]
    assert result.deposit_max_man == 1000 and result.rent_max_man is None
    assert any("보증금으로만" in item for item in assumptions)


def test_explicit_values_are_not_reported_as_assumptions():
    result, assumptions, _ = HomeConditions(workplaces=[{"query": "강남역", "max_min": 40, "arrive_by": "09:00"}],
        area_m2=(20, 30), deposit_max_man=3000, arrival_date="2026-12-07", household="1인",
        house_types=["아파트"]).normalized(NOW)
    assert not assumptions
    assert result.workplaces[0].max_min == 40


@pytest.mark.parametrize("changes", [
    {"area_m2": (0, 2000)}, {"deposit_max_man": -1}, {"workplaces": []}, {"workplaces": [{"query": "강"}]},
    {"deal": "매매"}, {"rent_max_man": "많이"},
])
def test_conditions_reject_values_with_no_clear_meaning(changes):
    """뜻이 분명한 실수(주말 날짜, 뒤집힌 면적, 겹친 유형, 모르는 호칭)는 test_lenient.py처럼 고쳐 읽는다.
    뜻을 알 수 없는 값만 오류로 남긴다."""
    with pytest.raises(ValidationError):
        HomeConditions(**{"workplaces": [{"query": "강남역"}], **changes})


def test_month_range_is_previous_three_complete_months_and_handles_year_boundary():
    assert recent_months(NOW) == ["202609", "202610", "202611"]
    assert recent_months(datetime(2027, 1, 5, tzinfo=KST)) == ["202610", "202611", "202612"]


def test_area_follows_household_when_not_given():
    def area(**kw):
        return HomeConditions(workplaces=[{"query": "판교역"}], **kw).normalized(NOW)[0].area_m2
    assert area(household="신혼") == [54, 64]
    assert area(household="가족") == [79, 89]
    assert area(household="가족", area_m2=[59]) == [54, 64]  # 말하면 그 값


def test_same_label_for_two_places_is_split_by_kind():
    c = HomeConditions(workplaces=[{"query": "건국대학교", "label": "본인", "kind": "학교"},
                                   {"query": "논현역", "label": "본인", "kind": "직장"}])
    assert [w.label for w in c.workplaces] == ["본인·학교", "본인·직장"]


# ---------------------------------------------------------------------------
# v0.9.0 가까이 원한 시설(amenities): 표시 전용
# ---------------------------------------------------------------------------
def test_amenities_aliases_and_string_are_read_leniently():
    cond = HomeConditions(workplaces=[{"query": "판교역"}], amenities="코인세탁, 헬스, 대형마트, 편의점")
    assert cond.amenities == ["빨래방", "헬스장", "마트"]   # 3개까지만 쓰고 나머지는 알린다
    assert any("3개까지" in note for note in cond._notes)
    cond = HomeConditions(workplaces=[{"query": "판교역"}], amenities=["셀프빨래방", "빨래방", "피트니스"])
    assert cond.amenities == ["빨래방", "헬스장"]


def test_amenities_unknown_value_is_dropped_and_told():
    cond = HomeConditions(workplaces=[{"query": "판교역"}], amenities=["편의점", "스타벅스"])
    assert cond.amenities == ["편의점"]
    assert any("'스타벅스'는 확인하는 시설이 아니라 반영하지 못했어요." in note for note in cond._notes)
    blank = HomeConditions(workplaces=[{"query": "판교역"}], amenities=["없음"])
    assert blank.amenities is None


def test_amenities_omitted_changes_nothing_else():
    cond = HomeConditions(workplaces=[{"query": "판교역"}])
    assert cond.amenities is None and cond._notes == []
    dump = cond.model_dump(mode="json")
    assert dump["amenities"] is None
    result, assumptions, _ = cond.normalized(NOW)
    assert not any("시설" in text for text in assumptions)
    assert result.amenities is None


# ---------------------------------------------------------------------------
# v0.9.0 확장: 어휘 확장(별칭·안내 문구)
# ---------------------------------------------------------------------------
def test_amenity_vocabulary_aliases_and_schema_enum_follow_the_one_table():
    from homefit.amenities import AMENITIES
    cond = HomeConditions(workplaces=[{"query": "판교역"}], amenities="커피숍, 의원, 수의원")
    assert cond.amenities == ["카페", "병원", "동물병원"]
    for given, expected in (("맛집", "음식점"), ("근린공원", "공원"), ("동사무소", "주민센터"), ("헤어샵", "미용실"),
                            ("영화관", "문화시설"), ("ATM", "은행"), ("식당", "음식점"), ("행정복지센터", "주민센터")):
        assert HomeConditions(workplaces=[{"query": "판교역"}], amenities=[given]).amenities == [expected]
    items = HomeConditions.model_json_schema()["properties"]["amenities"]["anyOf"][0]["items"]
    assert tuple(items["enum"]) == AMENITIES


def test_redirected_words_get_their_own_notice_and_brands_keep_the_old_one():
    cond = HomeConditions(workplaces=[{"query": "판교역"}], amenities=["역세권", "초등학교", "학원", "스타벅스", "카페"])
    assert cond.amenities == ["카페"]
    notes = "\n".join(cond._notes)
    assert "지하철역은 동네 줄에 늘 표시해서 따로 세지 않아요." in notes
    assert "학교는 통학구역 자료로 따로 보여 줘서 가까이 원한 시설로는 세지 않아요." in notes
    assert "학원은 입시·교과학원 접근성 조건으로 따로 봐요." in notes
    assert "'스타벅스'는 확인하는 시설이 아니라 반영하지 못했어요." in notes


def test_more_than_three_amenities_keep_the_first_three_in_the_new_vocabulary():
    cond = HomeConditions(workplaces=[{"query": "판교역"}], amenities=["카페", "공원", "도서관", "병원"])
    assert cond.amenities == ["카페", "공원", "도서관"]
    assert any("3개까지" in note for note in cond._notes)
