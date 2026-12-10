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


# ---- v0.10.0 사는 인원 기반 크기·가구 추정 ---------------------------------------
ROOM_TYPES_LIST = ["오피스텔", "연립다세대", "단독다가구"]


def place(query, label="", kind="직장", days=None):
    return {"query": query, "label": label, "kind": kind, **({"days_per_week": days} if days else {})}


def test_case_a_roommates_are_not_newlyweds():
    raw = HomeConditions(
        workplaces=[place("건국대학교", "건국대학교", "학교"), place("강남역", "나", days=3), place("군자", "상욱", days=3),
                    place("구의", "환", days=3)],
        deal="월세", deposit_max_man=1000, rent_max_man=80, house_types=ROOM_TYPES_LIST)
    result, assumptions, _ = raw.normalized(NOW)
    assert result.household == "셰어" and result.occupants is None
    assert result.area_m2 == [15, 40] and result.house_types == ROOM_TYPES_LIST
    text = "\n".join(assumptions)
    assert "함께 사는 집" in text and "집 전체 금액" in text and "신혼" not in text
    assert len(result.workplaces) == 4 and "3곳까지" not in text   # 4곳을 모두 쓴다
    assert "건국대학교: 한 사람이 다니는 곳으로 봤어요" in text      # 몇 명이 다니는지 말하지 않은 학교


def test_case_b_student_with_part_time_job_is_single():
    raw = HomeConditions(
        workplaces=[place("건국대학교", "건국대학교", "학교", 5), place("구의", "구의", "직장", 1)],
        deal="월세", deposit_max_man=1500, rent_max_man=60, deposit_strict=True)
    result, assumptions, _ = raw.normalized(NOW)
    assert result.household == "1인" and result.area_m2 == [15, 40] and result.house_types == ROOM_TYPES_LIST
    assert any("1인가구" in line for line in assumptions)


def test_occupants_decide_default_area():
    def area(**kw):
        return HomeConditions(workplaces=[{"query": "판교역"}], household="셰어", **kw).normalized(NOW)[0]
    assert area().area_m2 == [15, 40] and area().occupants == 2   # 명시 셰어인데 인원이 비면 2명 이상
    assert area(occupants=2).area_m2 == [30, 50]
    assert area(occupants=3).area_m2 == [40, 70]
    assert area(occupants=4).area_m2 == [50, 85]
    assert area(occupants=3, rooms="원룸").area_m2 == [15, 40]
    assert area(occupants=3, area_m2=[59]).area_m2 == [54, 64]
    reason = HomeConditions(workplaces=[{"query": "판교역"}], household="셰어", occupants=3,
                            rooms="원룸").normalized(NOW)[1]
    assert any("원룸이라고 하셔서" in line and "3명이 살 투룸·쓰리룸도" in line for line in reason)


def test_couple_labels_stay_newlywed():
    result, _, _ = HomeConditions(workplaces=[place("강남역", "남편", days=3), place("판교역", "아내", days=3)]).normalized(NOW)
    assert result.household == "신혼" and result.area_m2 == [54, 64]


def test_two_full_time_jobs_without_labels_stay_newlywed():
    result, assumptions, _ = HomeConditions(workplaces=[place("강남역", days=5), place("판교역", days=5)],
                                            deal="전세").normalized(NOW)
    assert result.household == "신혼" and any("맞벌이 2인 가구" in line for line in assumptions)
    part, _, _ = HomeConditions(workplaces=[place("강남역", days=5), place("판교역", days=2)]).normalized(NOW)
    assert part.household == "1인"


def test_two_named_people_are_share():
    result, assumptions, _ = HomeConditions(workplaces=[place("강남역", "나"), place("판교역", "상욱")]).normalized(NOW)
    assert result.household == "셰어" and result.area_m2 == [15, 40]
    assert any("호칭이 여러 사람(나, 상욱)" in line for line in assumptions)
    same, _, _ = HomeConditions(workplaces=[place("강남역", "나"), place("판교역", "본인")]).normalized(NOW)
    assert same.household == "신혼"   # 한 사람이 다니는 두 직장


def test_occupants_one_or_many_without_household():
    assert HomeConditions(workplaces=[place("강남역"), place("판교역")], occupants=1).normalized(NOW)[0].household == "1인"
    many = HomeConditions(workplaces=[{"query": "강남역"}], occupants=3).normalized(NOW)[0]
    assert many.household == "셰어" and many.occupants == 3 and many.area_m2 == [40, 70]
    conflict, notes, _ = HomeConditions(workplaces=[{"query": "강남역"}], household="1인", occupants=2).normalized(NOW)
    assert conflict.household == "셰어" and any("함께 살 인원이 2명" in line for line in notes)


def test_kids_still_family():
    result, _, _ = HomeConditions(workplaces=[place("강남역", "남편"), place("판교역", "아내")],
                                  family={"stage": "초등"}, occupants=3).normalized(NOW)
    assert result.household == "가족" and result.area_m2 == [79, 89]


def test_share_excludes_detached_only_for_bigger_sizes():
    from homefit.market import excludes_detached
    def made(household, **kw):
        return HomeConditions(workplaces=[{"query": "판교역"}], household=household, **kw).normalized(NOW)[0]
    assert not excludes_detached(made("셰어")) and excludes_detached(made("셰어", occupants=3))
    assert not excludes_detached(made("1인")) and excludes_detached(made("신혼"))
    bigger = HomeConditions(workplaces=[{"query": "판교역"}], household="셰어", occupants=3).normalized(NOW)[1]
    assert any("투룸·쓰리룸인지 알 수 없으므로" in line for line in bigger)


def test_label_equal_to_query_is_dropped():
    c = HomeConditions(workplaces=[{"query": "구의", "label": "구의"}, {"query": "강남 역", "label": "강남역"}])
    assert [w.label for w in c.workplaces] == ["직장1", "직장2"]


def test_house_types_room_word_sets_rooms():
    assert HomeConditions(workplaces=[{"query": "강남역"}], house_types=["투룸"]).rooms == "투룸"
    c = HomeConditions(workplaces=[{"query": "강남역"}], house_types="원룸, 빌라")
    assert c.rooms == "원룸" and c.house_types == ROOM_TYPES_LIST
    assert HomeConditions(workplaces=[{"query": "강남역"}], house_types=["빌라"]).rooms is None
    given = HomeConditions(workplaces=[{"query": "강남역"}], house_types=["원룸"], rooms="쓰리룸")
    assert given.rooms == "쓰리룸"


def test_cache_key_includes_occupants_and_rooms():
    base = HomeConditions(workplaces=[{"query": "강남역"}], household="셰어")
    more = HomeConditions(workplaces=[{"query": "강남역"}], household="셰어", occupants=3, rooms="투룸")
    assert base.model_dump(mode="json") != more.model_dump(mode="json")
    assert "occupants" in more.model_dump() and "rooms" in more.model_dump()


# ---- v0.11.0 함께 다니는 곳(people)과 장소 4곳 ------------------------------------------
def case_a4(people=3, label="나+상욱+환", **extra):
    """4곳: 건국대학교(학교, 셋이 함께) + 셋의 직장."""
    school = {"query": "건국대학교", "label": label, "kind": "학교", "days_per_week": 3}
    if people is not None:
        school["people"] = people
    return HomeConditions(
        workplaces=[school, place("강남역", "나", days=3), place("군자", "상욱", days=3), place("구의", "환", days=3)],
        deal="월세", deposit_max_man=1000, rent_max_man=80, house_types=ROOM_TYPES_LIST, **extra)


def test_four_places_all_stay_and_a_shared_place_weighs_by_riders():
    raw = case_a4()
    assert [w.query for w in raw.workplaces] == ["건국대학교", "강남역", "군자", "구의"]
    school = raw.workplaces[0]
    assert school.riders == 3 and school.trips == 9 and raw.workplaces[1].trips == 3 and raw.workplaces[1].riders == 1
    result, assumptions, _ = raw.normalized(NOW)
    text = "\n".join(assumptions)
    assert result.household == "셰어" and result.occupants is None   # 추정한 셰어는 인원을 채우지 않는다
    assert "같은 곳에 3명이 함께 다녀 함께 사는 집으로 봤어요. 교육 시설은 빼고 편의 시설을 확인했어요." in text
    assert "나+상욱+환: 3명이 주 3회 가는 곳이라 주 9회만큼 비중을 뒀어요." in text
    assert "뺀 장소" not in text and "한 사람이 다니는 곳" not in text


def test_without_people_the_weights_stay_and_a_one_line_hint_is_added():
    raw = case_a4(people=None, label="건국대학교")
    school = raw.workplaces[0]
    assert school.riders == 1 and school.trips == 3 and school.label == "학교1"
    result, assumptions, _ = raw.normalized(NOW)
    assert result.household == "셰어"
    assert "건국대학교: 한 사람이 다니는 곳으로 봤어요. 함께 다니면 몇 명인지 알려 주세요." in assumptions
    assert not any("비중을 뒀어요" in line for line in assumptions)
    _, notes, _ = case_a4(people=2, label="건국대학교").normalized(NOW)   # 인원을 말했으면 되묻지 않는다
    assert not any("한 사람이 다니는 곳" in line for line in notes)


@pytest.mark.parametrize("given,expected", [(3, 3), ("3명", 3), ("3인", 3), ("셋", 3), ("셋 다", 3), ("둘 다", 2), (20, 8),
                                            (["나", "상욱", "환"], 3), ("모두", 3), ("전부", 3), ("전원", 3), ("다 같이", 3)])
def test_people_are_read_leniently(given, expected):
    c = HomeConditions(workplaces=[{"query": "건국대학교", "kind": "학교", "people": given}, place("강남역", "나"),
                                   place("군자", "상욱"), place("구의", "환")])
    assert c.workplaces[0].people == expected


def test_collective_word_uses_occupants_or_the_names_and_is_at_least_two():
    with_occupants = HomeConditions(workplaces=[{"query": "건국대학교", "people": "모두"}, place("강남역", "나")], occupants=4)
    assert with_occupants.workplaces[0].people == 4
    lone = HomeConditions(workplaces=[{"query": "건국대학교", "people": "모두"}])
    assert lone.workplaces[0].people == 2
    by_label = HomeConditions(workplaces=[place("건국대학교", "모두", "학교"), place("강남역", "나"), place("군자", "상욱")])
    assert by_label.workplaces[0].people == 2 and by_label.workplaces[0].label == "학교1"   # 모두는 이름이 아니다
    said = HomeConditions(workplaces=[place("건국대학교", "셋 다", "학교")])
    assert said.workplaces[0].people == 3 and said.workplaces[0].label == "학교1"


def test_many_names_in_one_label_become_a_plus_joined_label_and_set_people():
    for given in ("나·상욱·환", "나, 상욱, 환", "나/상욱/환", "나&상욱&환", "나+상욱+환"):
        c = HomeConditions(workplaces=[place("건국대학교", given, "학교")])
        assert c.workplaces[0].label == "나+상욱+환" and c.workplaces[0].people == 3, given
    bigger = HomeConditions(workplaces=[{"query": "건국대학교", "label": "나·상욱·환", "people": 2}])
    assert bigger.workplaces[0].people == 3
    kind_word = HomeConditions(workplaces=[place("건국대학교", "나·학교", "학교")])
    assert kind_word.workplaces[0].label == "나·학교" and kind_word.workplaces[0].people is None
    assert HomeConditions(workplaces=[{"query": "건국대학교", "people": ["나", "상욱"]}]).workplaces[0].label == "나+상욱"


def test_people_above_occupants_are_reduced_and_noted_and_unreadable_ones_fall_back_to_one():
    c = HomeConditions(workplaces=[{"query": "건국대학교", "people": 5}, place("강남역", "나")], occupants=3)
    assert c.workplaces[0].people == 3
    assert any("5명이 함께 살 인원 3명보다 많아 3명으로" in note for note in c._notes)
    unread = HomeConditions(workplaces=[{"query": "건국대학교", "people": "여럿"}])
    assert unread.workplaces[0].people is None and unread.workplaces[0].riders == 1
    assert any("건국대학교: 함께 가는 인원 '여럿'을 읽지 못해 1명으로 봤어요" in note for note in unread._notes)


def test_five_places_drop_the_lowest_trips_and_keep_the_shared_place():
    c = HomeConditions(workplaces=[
        {"query": "건국대학교", "kind": "학교", "days_per_week": 2, "people": 3, "label": "나+상욱+환"},   # 6
        {"query": "강남역", "label": "나", "days_per_week": 3}, {"query": "군자", "label": "상욱", "days_per_week": 3},
        {"query": "구의", "label": "환", "days_per_week": 3}, {"query": "수원역", "kind": "기타", "days_per_week": 1}])
    assert [w.query for w in c.workplaces] == ["건국대학교", "강남역", "군자", "구의"]
    assert any("4곳까지 비교해요. 가는 횟수(인원 × 주 횟수)가 많은 4곳만 쓰고 뺀 장소: 수원역" in n for n in c._notes)
    tie = HomeConditions(workplaces=[{"query": f"곳{i}", "days_per_week": 3} for i in range(5)] + [
        {"query": "많이", "days_per_week": 1, "people": 4}])   # trips 4가 3보다 커서 같은 횟수의 뒤쪽 하나가 빠진다
    assert len(tie.workplaces) == 4 and "많이" in [w.query for w in tie.workplaces]


def test_hard_limit_ignores_people_and_favor_picks_by_trips():
    one_day = HomeConditions(workplaces=[{"query": "건국대학교", "days_per_week": 1, "people": 3}])
    assert one_day.workplaces[0].hard_limit is False and one_day.workplaces[0].trips == 3
    c = HomeConditions(workplaces=[{"query": "건국대학교", "label": "나+상욱+환", "kind": "학교", "days_per_week": 3},
                                   place("군자", "상욱·환", days=4)], priority="favor:상욱")
    assert c.priority == "favor:나+상욱+환"   # 상욱이 든 곳이 둘이면 가는 횟수(3명 × 3 = 9 대 2명 × 4 = 8)가 많은 곳을 따른다
    assert any("여러 곳이라 주 횟수가 많은 나+상욱+환(건국대학교)" in note for note in c._notes)


def test_explicit_share_fills_occupants_from_the_biggest_group():
    c = HomeConditions(workplaces=[{"query": "건국대학교", "people": 3}, place("강남역", "나")], household="셰어")
    assert c.normalized(NOW)[0].occupants == 3
    said = HomeConditions(workplaces=[{"query": "건국대학교", "people": 3}], household="셰어", occupants=4)
    assert said.normalized(NOW)[0].occupants == 4


def test_couple_labels_still_win_over_a_shared_place():
    c = HomeConditions(workplaces=[{"query": "판교역", "label": "남편+아내", "days_per_week": 5}])
    assert c.workplaces[0].people == 2 and c.normalized(NOW)[0].household == "신혼"


def test_people_schema_is_a_single_integer_with_a_plain_description():
    from homefit.conditions import MAX_PLACES
    props = HomeConditions.model_json_schema()["$defs"]["HomeWorkplace"]["properties"]
    assert MAX_PLACES == 4
    assert {"type": "integer", "minimum": 1, "maximum": 8} in props["people"]["anyOf"]
    assert "함께 가는 사람 수" in props["people"]["description"]
    for word in ("명문", "우수", "등급", "점수", "좋은 학군", "순위"):
        assert word not in props["people"]["description"]


# ---- v0.12.0 평 해석: 아파트 평형(공급면적)과 전용면적 ----------------------------------------
def pyeong_area(household="가족", **kw):
    c = HomeConditions(workplaces=[{"query": "판교역"}], household=household, **kw)
    result, assumptions, _ = c.normalized(NOW)
    return result, assumptions


def test_pyeong_type_table_follows_the_supply_area_rule():
    from homefit.conditions import pyeong_to_m2, pyeong_type_m2
    table = {18: 45, 20: 50, 21: 53, 22: 55, 24: 59, 25: 59, 28: 70, 30: 75, 33: 84, 38: 95, 40: 100, 45: 113}
    assert {p: pyeong_type_m2(p) for p in table} == table
    assert pyeong_to_m2(24) == 79 and pyeong_to_m2(5) == 17   # 3.3 규칙은 그대로


def test_family_apartment_pyeong_is_read_as_the_supply_type_and_says_so():
    result, assumptions = pyeong_area(area_pyeong=[24])
    assert result.area_m2 == [54, 64] and result.area_pyeong is None
    line = next(a for a in assumptions if "평형은 보통 전용" in a)
    assert line == ("아파트 24평형은 보통 전용 59㎡라 전용 54∼64㎡로 찾았어요. "
                    "전용면적이 79㎡쯤이어야 하면 '전용 74∼84㎡'처럼 범위로 말해 주세요.")
    assert pyeong_area(area_pyeong=[20, 25])[0].area_m2 == [45, 64]   # 범위는 양 끝을 각각 바꿔 ±5
    assert pyeong_area("신혼", area_pyeong=[33])[0].area_m2 == [79, 89]


def test_small_or_non_apartment_pyeong_keeps_the_times_3_3_rule_without_widening_the_range():
    # 1인 기본 유형(오피스텔·빌라·다가구)이라 아파트 없음: 값 하나는 지금처럼 ±5㎡, 범위는 넓히지 않는다
    one, lines = pyeong_area("1인", area_pyeong=[7])
    assert one.area_m2 == [18, 28] and not any("평형" in a for a in lines)   # 7평 = 23㎡
    assert pyeong_area("1인", area_pyeong=[6, 8])[0].area_m2 == [20, 26]
    assert pyeong_area(area_pyeong=[12])[0].area_m2 == [35, 45]                  # 15평 이하는 아파트도 ×3.3 (12평 = 40㎡)
    assert pyeong_area(area_pyeong=[24], house_types=["오피스텔"])[0].area_m2 == [74, 84]
    assert pyeong_area(area_pyeong=[24], house_types=["아파트", "오피스텔"])[0].area_m2 == [54, 64]
    assert pyeong_area(area_pyeong=[24], rooms="투룸")[0].area_m2 == [74, 84]


def test_old_style_echo_of_pyeong_times_3_3_is_read_back_only_where_the_supply_type_applies():
    assert pyeong_area(area_m2=[79])[0].area_m2 == [54, 64]                      # 24평 × 3.3 = 79
    assert pyeong_area(area_m2=[74, 84])[0].area_m2 == [74, 84]                  # 범위는 그대로
    assert pyeong_area("1인", area_m2=[79])[0].area_m2 == [74, 84]               # 아파트를 찾지 않으면 그대로
    assert pyeong_area(area_m2=[59])[0].area_m2 == [54, 64]
    assert pyeong_area(area_m2=[79], house_types=["오피스텔"])[0].area_m2 == [74, 84]


def test_when_both_sizes_come_the_square_meters_win_unless_they_say_the_same_thing():
    assert pyeong_area(area_m2=[59], area_pyeong=[40])[0].area_m2 == [54, 64]
    assert pyeong_area(area_m2=[79], area_pyeong=[24])[0].area_m2 == [54, 64]


def test_pyeong_reaches_the_map_filter_and_the_given_flag():
    from homefit.brief import build_given
    from homefit.links import link_conditions, naver_land_url
    raw = HomeConditions(workplaces=[{"query": "판교역"}], household="가족", area_pyeong=[24])
    result, _, _ = raw.normalized(NOW)
    assert build_given(raw)["area_m2"] is True
    assert "space=54-64" in naver_land_url(127.0, 37.4, link_conditions(result, raw))
    plain = HomeConditions(workplaces=[{"query": "판교역"}], household="가족")
    assert "space=" not in naver_land_url(127.0, 37.4, link_conditions(plain.normalized(NOW)[0], plain))


def test_area_pyeong_schema_is_descriptive_and_bounded():
    from homefit.conditions import HomeConditions as H
    props = H.model_json_schema()["properties"]
    assert props["area_pyeong"]["anyOf"][0]["maxItems"] == 2 and "area_pyeong" in props["area_m2"]["description"]
    assert "3.3을 곱한 값(24평 = 79)" not in props["area_m2"]["description"]
    with pytest.raises(ValidationError):
        HomeConditions(workplaces=[{"query": "판교역"}], area_pyeong=[0])
    with pytest.raises(ValidationError):
        HomeConditions(workplaces=[{"query": "판교역"}], area_pyeong=[201])
