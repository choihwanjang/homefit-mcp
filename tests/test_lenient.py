"""S1: LLM이 틀리기 쉬운 인자를 오류 대신 고쳐 읽고, 뜻을 바꿔 읽은 것은 가정에 적는다."""
from datetime import datetime

import pytest
from pydantic import ValidationError

from homefit.conditions import (
    KST,
    HomeConditions,
    explain_errors,
    parse_man,
    parse_minutes,
    parse_time,
    priority_alias,
)

NOW = datetime(2026, 12, 4, 22, tzinfo=KST)  # 금요일 밤


def cond(**kw):
    kw.setdefault("workplaces", [{"query": "강남역"}])
    return HomeConditions.model_validate(kw)


@pytest.mark.parametrize("given,expected", [
    ("9:00", "09:00"), ("09:00", "09:00"), ("9시", "09:00"), ("9시 30분", "09:30"), ("9시반", "09:30"),
    ("오후 2시", "14:00"), ("오전 12시", "00:00"), ("0930", "09:30"), (9, "09:00"), ("9:30 PM", "21:30"),
    ("09:00:00", "09:00"), ("25:00", None), ("출근 시간", None),
])
def test_arrival_time_is_read_in_common_forms(given, expected):
    assert parse_time(given) == expected


def test_single_digit_hour_no_longer_fails_and_unreadable_time_becomes_a_note():
    assert cond(workplaces=[{"query": "강남역", "arrive_by": "9:00"}]).workplaces[0].arrive_by == "09:00"
    _, assumptions, arrivals = cond(workplaces=[{"query": "강남역", "label": "나", "arrive_by": "아침"}]).normalized(NOW)
    assert "나: 도착 시각 '아침'을 읽지 못했어요." in assumptions
    assert "나: 08:30 도착을 가정했습니다." in assumptions
    assert arrivals == ["2026-12-07T08:30:00+09:00"]


def test_null_label_and_unknown_fields_are_accepted():
    c = cond(workplaces=[{"query": "강남역", "label": None, "memo": "아무 말"}], wishes="조용한 동네")
    assert c.workplaces[0].label == "직장1"


@pytest.mark.parametrize("given,expected", [
    ("신혼부부", "신혼"), ("예비부부", "신혼"), ("신혼·예비부부", "신혼"), ("1인가구", "1인"), ("1인 가구(학생)", "1인"),
    ("자녀 있는 가족", "가족"), ("가족(초등 자녀)", "가족"), ("", None), ("모름", None),
])
def test_household_aliases(given, expected):
    assert cond(household=given).household == expected


def test_same_label_twice_with_favor_picks_the_place_visited_more_often():
    """학생: '학교와 알바를 다니는데 학교 쪽 가깝게'. 호칭이 둘 다 '나'여도 오류가 아니다."""
    c = cond(workplaces=[{"query": "건국대학교", "label": "나", "kind": "학교", "days_per_week": 3},
                         {"query": "논현역", "label": "나", "kind": "직장", "days_per_week": 2}], priority="favor:나")
    assert [w.label for w in c.workplaces] == ["나·학교", "나·직장"]
    assert c.priority == "favor:나·학교"
    assert any("주 횟수가 많은 나·학교(건국대학교)" in note for note in c.normalized(NOW)[1])
    # 호칭 대신 종류나 장소 이름으로 가리켜도 잇는다
    places = [{"query": "건국대학교", "label": "나", "kind": "학교"}, {"query": "논현역", "label": "나", "kind": "직장"}]
    assert cond(workplaces=places, priority="favor:학교").priority == "favor:나·학교"
    assert cond(workplaces=places, priority="favor:논현역").priority == "favor:나·직장"
    assert cond(workplaces=places, priority="학교 쪽 가깝게").priority == "favor:나·학교"


def test_favor_without_matching_label_falls_back_to_both_with_a_note():
    c = cond(workplaces=[{"query": "판교역"}, {"query": "여의도역"}], priority="favor:남편")
    assert c.priority == "both"
    assert any("'남편'이 어느 곳인지 알 수 없어" in note for note in c.normalized(NOW)[1])
    assert cond(priority="").priority == "both" and cond(priority=None).priority == "both"
    assert priority_alias("서로 비슷하게") == "fair" and priority_alias("모두 상한 안") == "both"
    assert priority_alias("아내 쪽 가깝게") == "favor:아내"


def test_five_places_keep_the_four_visited_most_and_say_which_was_dropped():
    """가족: 부모 직장 2곳 + 학교 + 본가 + 학원. 5곳이 와도 오류가 아니다."""
    c = cond(workplaces=[{"query": "광화문역", "label": "아빠"}, {"query": "수원역", "label": "본가", "kind": "기타",
                                                                  "days_per_week": 1},
                         {"query": "강남역", "label": "엄마", "days_per_week": 3},
                         {"query": "서울대학교", "label": "첫째", "kind": "학교", "days_per_week": 5},
                         {"query": "대치동", "label": "학원", "kind": "기타", "days_per_week": 2}])
    assert [w.label for w in c.workplaces] == ["아빠", "엄마", "첫째", "학원"]
    assert any("뺀 장소: 수원역" in note for note in c.normalized(NOW)[1])


def test_blank_places_from_the_form_are_ignored():
    c = cond(workplaces=[{"query": "강남역"}, {"query": "", "label": ""}, {"query": None}])
    assert len(c.workplaces) == 1
    with pytest.raises(ValidationError):
        cond(workplaces=[{"query": ""}])


@pytest.mark.parametrize("given,reason", [("2026-12-06", "주말이라"), ("2026-12-01", "이미 지난 날짜라"),
                                           ("2026-12-21", "7일보다 먼 날짜라")])
def test_unusable_arrival_date_moves_to_next_weekday(given, reason):
    """에이전트는 오늘 날짜를 모른다. '다음 주 월요일부터 출근'을 틀린 날짜로 보내도 계산은 된다."""
    result, assumptions, arrivals = cond(arrival_date=given).normalized(NOW)
    assert result.arrival_date.isoformat() == "2026-12-07"
    assert arrivals == ["2026-12-07T08:30:00+09:00"]
    assert any(given in note and reason in note and "2026-12-07" in note for note in assumptions)


def test_unreadable_arrival_date_is_a_note_not_an_error():
    result, assumptions, _ = cond(arrival_date="다음 주 월요일").normalized(NOW)
    assert result.arrival_date.isoformat() == "2026-12-07"
    assert any("기준 날짜 '다음 주 월요일'을 읽지 못해" in note for note in assumptions)


@pytest.mark.parametrize("given,expected", [
    (40000, 40000), ("40000", 40000), ("4억", 40000), ("4억 5천", 45000), ("4억5000만", 45000), ("1,000만원", 1000),
    ("700만", 700), ("5천만", 5000), ("2천", 2000), ("1.5억", 15000), (40000.0, 40000), (None, None), ("없음", None),
])
def test_money_is_read_in_man_won(given, expected):
    assert parse_man(given) == expected


def test_money_in_won_is_converted_and_noted():
    c = cond(deal="월세", deposit_max_man=7000000, rent_max_man="60만")
    assert (c.deposit_max_man, c.rent_max_man) == (700, 60)
    assert any("원 단위로 보고 700만원" in note for note in c.normalized(NOW)[1])


def test_house_types_days_and_minutes_are_read_leniently():
    c = cond(house_types=["빌라", "원룸", "아파트", "아파트"],
             workplaces=[{"query": "강남역", "kind": "회사", "days_per_week": "주 3회", "max_min": "50분"},
                         {"query": "서울대학교", "kind": "대학원", "days_per_week": 0, "max_min": 0},
                         {"query": "수원역", "kind": "본가", "max_min": 400}])
    assert c.house_types == ["연립다세대", "오피스텔", "단독다가구", "아파트"]
    assert [(w.kind, w.days_per_week, w.max_min) for w in c.workplaces] == [
        ("직장", 3, 50), ("학교", None, None), ("기타", None, 180)]
    assert any("최대 통근 400분은 180분으로" in note for note in c.normalized(NOW)[1])
    assert parse_minutes("1시간 30분") == 90 and parse_minutes("없음") is None
    assert cond(area_m2="전용 24평").area_m2 == [74.0, 84.0] and cond(area_m2=[70, 50]).area_m2 == [50.0, 70.0]
    assert cond(top_k=99).top_k == 8 and cond(family={"stage": "초등학생"}).family.stage == "초등"


def test_sale_is_rejected_in_korean_and_errors_name_the_field():
    with pytest.raises(ValidationError) as sale:
        cond(deal="매매")
    assert "매매는 지원하지 않아요" in explain_errors(sale.value)[0]["message"]
    with pytest.raises(ValidationError) as wrong:
        cond(workplaces=[{"query": "강"}], deposit_max_man="많이")
    fields = {item["field"]: item for item in explain_errors(wrong.value)}
    assert fields["workplaces.0.query"]["name"] == "자주 가는 곳 1의 장소 이름"
    assert "2자 이상" in fields["workplaces.0.query"]["message"]
    assert fields["deposit_max_man"]["message"] == "숫자로 적어 주세요."
    assert fields["deposit_max_man"]["given"] == "많이"


def test_lenient_notes_survive_copies_and_do_not_appear_for_clean_input():
    c = cond(workplaces=[{"query": "판교역"}, {"query": "여의도역"}], priority="favor:남편")
    assert c.model_copy(update={"region_queries": ["서울 성동구"]}).normalized(NOW)[1] == c.normalized(NOW)[1]
    clean = cond(workplaces=[{"query": "강남역", "max_min": 40, "arrive_by": "09:00"}], area_m2=[20, 30],
                 deposit_max_man=3000, arrival_date="2026-12-07", household="1인", house_types=["아파트"])
    assert clean.normalized(NOW)[1] == []


@pytest.mark.parametrize("given,expected", [
    ("룸메이트 2명", "셰어"), ("친구 둘", "셰어"), ("친구와 같이 살아요", "셰어"), ("셰어하우스", "셰어"), ("부부", "신혼"),
    ("여자친구와 동거", "신혼"), ("셰어", "셰어"),
])
def test_household_alias_share(given, expected):
    assert cond(household=given).household == expected


@pytest.mark.parametrize("given,expected", [
    ("3명", 3), ("3인", 3), ("셋", 3), ("둘", 2), ("혼자", 1), (4, 4), (12, 8), ("많이", None), ("", None), (0, None),
])
def test_occupants_are_read_leniently(given, expected):
    assert cond(occupants=given).occupants == expected


@pytest.mark.parametrize("given,expected", [
    ("1룸", "원룸"), ("1.5룸", "원룸"), ("원룸", "원룸"), ("방2", "투룸"), ("2룸", "투룸"), ("투룸", "투룸"),
    ("방3", "쓰리룸"), ("3룸", "쓰리룸"), ("쓰리룸", "쓰리룸"), ("포룸", "쓰리룸"), ("넓은 집", None),
])
def test_rooms_are_read_leniently(given, expected):
    assert cond(rooms=given).rooms == expected


# ---- v0.12.0 평으로 말한 크기를 너그럽게 읽기 ---------------------------------------------------
@pytest.mark.parametrize("given,pyeong", [("24평", [24.0]), ("24평형", [24.0]), ("20~25평", [20.0, 25.0]),
                                          (["24평"], [24.0]), ("25평 ~ 20평", [20.0, 25.0])])
def test_pyeong_written_in_area_m2_moves_to_area_pyeong(given, pyeong):
    c = cond(area_m2=given)
    assert c.area_pyeong == pyeong and c.area_m2 is None


def test_exclusive_pyeong_and_plain_square_meters_are_unchanged():
    assert cond(area_m2="전용 24평").area_m2 == [74.0, 84.0] and cond(area_m2="전용 24평").area_pyeong is None
    assert cond(area_m2="전용 59").area_m2 == [54.0, 64.0]
    assert cond(area_m2="59㎡").area_m2 == [54.0, 64.0] and cond(area_m2="59㎡").area_pyeong is None


def test_pyeong_echo_is_recorded_beside_the_square_meters_and_ranges_are_not():
    assert cond(area_m2=[79]).area_pyeong == [24.0] and cond(area_m2=[79, 79]).area_pyeong == [24.0]
    assert cond(area_m2=[74, 84]).area_pyeong is None and cond(area_m2=[59]).area_pyeong is None
    assert cond(area_m2=[79], area_pyeong=[30]).area_pyeong == [30.0]       # 평을 따로 말했으면 그대로 둔다
    assert cond(area_pyeong="24평").area_pyeong == [24.0] and cond(area_pyeong=24).area_pyeong == [24.0]
    assert cond(area_pyeong="").area_pyeong is None
