"""말한 시설 개수(life.named_amenities·collect_life): 가게형 낱말, 상한 표현, 실패 처리."""
from datetime import datetime

from homefit.amenities import AMENITIES, AMENITY_SPECS, REDIRECTS
from homefit.conditions import KST, HomeConditions
from homefit.kakao import MapError
from homefit.life import collect_life, named_amenities
from homefit.models import ResolvedLocation

NOW = datetime(2026, 12, 4, 22, tzinfo=KST)
CENTER = ResolvedLocation(name="중심", longitude=127.0123456, latitude=37.5123456, resolution="합성 테스트 좌표")


class Maps:
    def __init__(self, counts=None, pageable=45, fail=None):
        self.log, self.counts, self.pageable, self.fail = [], counts or {}, pageable, fail

    async def category(self, point, code, radius, query=None):
        self.log.append((code, query, round(point.longitude, 6)))
        if self.fail:
            raise self.fail
        return {"status": "verified", "count": self.counts.get(code, 0), "places": [], "radius_m": radius,
                "pageable_count": self.pageable, "retrieved_at": NOW.isoformat()}

    async def keyword_near(self, point, query, radius):
        self.log.append(("KW", query, round(point.longitude, 6)))
        return {"status": "verified", "count": 40, "radius_m": radius, "retrieved_at": NOW.isoformat(),
                "places": [{"name": "한신어린이공원", "category_name": "여행 > 공원 > 도시근린공원"},
                           {"name": "공원부동산", "category_name": "서비스,산업 > 부동산"}]}


class Public:
    def __init__(self, rows, complete=True):
        self.rows, self.complete = rows, complete

    async def stores(self, *args):
        return {"items": self.rows, "complete": self.complete, "retrieved_at": NOW.isoformat()}

    async def hospitals(self, *args):
        return {"items": [], "complete": True, "retrieved_at": NOW.isoformat()}

    async def academy_count(self, *args):
        return {"count": 1, "complete": True, "retrieved_at": NOW.isoformat()}


def cond(amenities):
    return HomeConditions(workplaces=[{"query": "판교역"}], household="1인", amenities=amenities)


def row(name, kind):
    return {"bizesId": name, "bizesNm": name, "indsSclsNm": kind}


REGION = {"sido": "서울특별시", "sigungu": "종로구", "code": "11110"}


def test_vocabulary_specs_are_complete_and_redirects_are_not_vocabulary():
    assert len(AMENITIES) == len(set(AMENITIES)) == 23
    assert not set(REDIRECTS) & set(AMENITIES)
    assert all(spec.radius_m in (500, 1000) for spec in AMENITY_SPECS.values())
    assert {AMENITY_SPECS[n].source for n in AMENITIES} == {"cat", "catq", "kw", "shop"}


async def test_beauty_shop_words_exclude_pet_grooming_and_other_beauty_categories():
    rows = [row("가", "미용실"), row("나", "미용실"), row("다", "애견 미용실"), row("라", "네일숍"), row("마", "피부 관리실"),
            row("바", "반려동물 미용"), row("사", "셀프 빨래방")]
    life = await collect_life(CENTER, REGION, cond(["미용실", "빨래방", "세탁소"]), Maps(), Public(rows))
    named = life["named"]
    assert named["미용실"] == {**named["미용실"], "count": 2, "status": "verified", "basis": "shop", "reused": None}
    assert named["빨래방"]["count"] == 1 and named["세탁소"]["count"] == 0
    assert life["stores_500m"]["counts"]["미용실"] == 2


async def test_shop_counts_follow_store_status_and_shop_lookups_cost_no_call():
    maps = Maps()
    life = await collect_life(CENTER, REGION, cond(["미용실"]), maps, Public([row("가", "미용실")], complete=False))
    assert life["named"]["미용실"]["status"] == "partial" and life["named"]["미용실"]["at_least"] is True
    assert not any(code in ("KW",) or code == "BK9" for code, *_ in maps.log)

    class Down(Public):
        async def stores(self, *args):
            raise MapError("PUBLIC_UNAVAILABLE", "연결할 수 없습니다.")
    down = await collect_life(CENTER, REGION, cond(["미용실"]), Maps(), Down([]))
    assert down["named"]["미용실"]["status"] == "unverified"


async def test_category_names_use_four_decimal_points_and_total_count_is_not_capped():
    maps = Maps({"FD6": 815, "BK9": 159, "HP8": 45}, pageable=45)
    named = await named_amenities(CENTER, ["음식점", "은행", "치과"], {}, maps)
    assert named["음식점"]["count"] == 815 and named["음식점"]["at_least"] is False   # 카테고리 검색은 총 개수를 그대로 쓴다
    assert named["은행"]["count"] == 159
    assert named["치과"]["count"] == 45 and named["치과"]["at_least"] is True   # 질의 검색이 45에서 막힌 값은 이상으로
    assert {point for *_, point in maps.log} == {127.0123}
    assert ("HP8", "치과", 127.0123) in maps.log


async def test_keyword_amenity_filters_by_category_name_and_marks_more_than_fifteen():
    named = await named_amenities(CENTER, ["공원"], {}, Maps())
    assert named["공원"]["count"] == 1 and named["공원"]["at_least"] is True and named["공원"]["radius_m"] == 1000


async def test_reuse_copies_existing_values_and_unknown_stays_unknown():
    result = {"convenience_500m": {"status": "verified", "count": 6},
              "mart": {"status": "verified", "count_near": None, "count_near_min": 15},
              "pharmacy_1km": {"status": "unverified"}}
    maps = Maps()
    named = await named_amenities(CENTER, ["편의점", "마트", "약국"], result, maps)
    assert maps.log == []
    assert named["편의점"]["count"] == 6 and named["편의점"]["reused"] == "convenience_500m"
    assert named["마트"]["count"] == 15 and named["마트"]["at_least"] is True
    assert named["약국"]["status"] == "unverified"


async def test_fatal_error_is_swallowed_per_function_and_later_names_are_skipped():
    maps = Maps(fail=MapError("MAP_QUOTA_EXCEEDED", "한도", fatal=True))
    named = await named_amenities(CENTER, ["카페", "병원", "공원"], {}, maps)
    assert all(value["status"] == "unverified" for value in named.values())
    assert len(maps.log) == 1   # 첫 치명적 오류 뒤 나머지는 부르지 않는다
    soft = Maps(fail=MapError("MAP_HTTP_ERROR", "오류"))
    named = await named_amenities(CENTER, ["카페", "병원"], {}, soft)
    assert len(soft.log) == 2 and all(value["status"] == "unverified" for value in named.values())
