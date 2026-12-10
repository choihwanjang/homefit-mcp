"""지도 바로가기 주소를 만든다. 주소만 만들고 응답을 받지 않으므로 외부 API 호출이 아니다.

- 네이버 부동산 지도: 중심 좌표와 줌 뒤에, 사람이 실제 주소로 확인한 필터 파라미터만 붙인다(아래 코드표).
- 카카오맵 자동차 길찾기: 카카오맵 Web API 가이드 '지도 URL'의 /link/by/{이동수단}/출발/도착 꼴만 쓴다(이동수단 car).
"""
from __future__ import annotations

from urllib.parse import quote

NAVER_BASE = "https://fin.land.naver.com/map"
NAVER_ZOOM = 16

# 사람이 네이버 부동산 지도에서 필터를 고른 뒤 복사한 실제 주소로 확인한 것만 적는다(2026-12-06, 주소 3개).
#   tradeTypes: B1 전세, B2 월세
#   realEstateTypes(여러 개는 '-'로 잇는다): A01 아파트, A02 오피스텔,
#     빌라 = A05-A06-A07-C02(빌라 하나를 고르면 네 코드가 함께 붙는다), 원룸·단독/다가구 = C01·C03
#     (원룸과 단독/다가구를 함께 골라 둘 중 어느 것이 C01인지는 갈라 보지 못했다. 원룸은 대개 다가구라 둘 다 붙인다)
#   warrantyPrice=최소-최대(원), rentPrice=최소-최대(원, 월세), space=최소-최대(㎡) + exclusiveSpaceMode=true(전용면적 기준)
# 확인하지 못한 값은 None으로 두고, None이면 그 조건은 링크에 붙이지 않는다(채우면 바로 붙는다).
NAVER_TRADE_CODES: dict[str, str | None] = {"월세": "B2", "전세": "B1"}
NAVER_ESTATE_CODES: dict[str, str | None] = {"아파트": "A01", "오피스텔": "A02", "연립다세대": "A05-A06-A07-C02",
                                             "단독다가구": "C01-C03"}
HOUSE_TYPE_ORDER = ("아파트", "오피스텔", "연립다세대", "단독다가구")   # 유형을 말하지 않았을 때 링크에 거는 순서
NAVER_WON_PER_MAN = 10000   # 금액 파라미터는 원 단위, 우리 값은 만원 단위
# 보증금(전세금) 상한을 붙일 거래 종류
NAVER_WARRANTY_DEALS = ("월세", "전세")


def _won(man: float) -> int:
    return round(man * NAVER_WON_PER_MAN)


def _area(value: float) -> str:
    return f"{value:g}"


def naver_filter_pairs(conditions, *, with_deposit: bool = True, with_area: bool = True) -> list[tuple[str, str]]:
    """링크에 붙일 (파라미터, 값). 확인된 것만, 조건이 그 값을 정확히 정할 때만 붙인다."""
    if conditions is None:
        return []
    pairs: list[tuple[str, str]] = []
    trade = NAVER_TRADE_CODES.get(conditions.deal)
    if trade:
        pairs.append(("tradeTypes", trade))
    # 유형을 말하지 않았으면 확인된 주거 유형을 모두 건다. realEstateTypes를 빼면 네이버 지도가 자기 기본값
    # (아파트·재건축·아파트 분양권)을 걸어 버린다(2026-12-06 사람 확인).
    types = list(conditions.house_types or HOUSE_TYPE_ORDER)
    # 일부 코드를 모르면 realEstateTypes를 붙이지 않는다(아는 유형만 걸면 다른 유형이 빠진다)
    codes = [NAVER_ESTATE_CODES.get(t) for t in types]
    if types and all(codes):
        pairs.append(("realEstateTypes", "-".join(codes)))
    if with_deposit and conditions.deal in NAVER_WARRANTY_DEALS and conditions.deposit_max_man is not None:
        pairs.append(("warrantyPrice", f"0-{_won(conditions.deposit_max_man)}"))
    if conditions.deal == "월세" and getattr(conditions, "rent_max_man", None) is not None:
        pairs.append(("rentPrice", f"0-{_won(conditions.rent_max_man)}"))
    area = getattr(conditions, "area_m2", None) if with_area else None
    if area:
        pairs.append(("space", f"{_area(area[0])}-{_area(area[1])}"))
        pairs.append(("exclusiveSpaceMode", "true"))
    return pairs


def link_conditions(conditions, raw):
    """링크 필터에 쓸 조건: 사용자가 직접 준 주택 유형과 면적만 남긴다.
    서버가 가구별로 가정한 값(신혼·가족은 아파트, 가구별 면적)을 걸면 고객이 고르지 않은 매물 조건이 걸리므로 뺀다."""
    if raw is None:
        return conditions
    update = {}
    if getattr(raw, "house_types", None) is None:
        update["house_types"] = None
    if getattr(raw, "area_m2", None) is None and getattr(raw, "area_pyeong", None) is None:
        update["area_m2"] = None
    return conditions.model_copy(update=update) if update else conditions


def attach_naver_links(items, conditions) -> None:
    """동네마다 네이버 부동산 지도 주소(전체, 보증금 상한 뺀 것, 면적 뺀 짧은 것, 필터 없는 것)를 단다.
    conditions는 link_conditions()로 거른 조건이다."""
    enabled = filter_enabled(conditions)
    for item in items:
        point = item.get("coordinates") or {}
        lon, lat = point.get("longitude"), point.get("latitude")
        if lon is None or lat is None:
            continue
        links = item.setdefault("links", {})
        for key in ("naver_land_map_plain", "naver_land_map_no_deposit", "naver_land_map_short",
                    "naver_land_map_short_no_deposit"):
            links.pop(key, None)
        links["naver_land_map"] = naver_land_url(lon, lat, conditions)
        item["link_status"] = ("대표 단지 좌표 지도 링크·사용자가 준 조건의 필터만 포함·현재 매물 여부 미검증" if enabled
                               else "대표 단지 좌표 지도 링크·현재 매물 여부 미검증")
        if enabled:   # 글자가 모자라면 요약이 짧은 주소나 필터 없는 주소로 되돌린다
            links["naver_land_map_plain"] = naver_land_url(lon, lat, conditions, with_filter=False)
            links["naver_land_map_no_deposit"] = naver_land_url(lon, lat, conditions, with_deposit=False)
            links["naver_land_map_short"] = naver_land_url(lon, lat, conditions, with_area=False)
            links["naver_land_map_short_no_deposit"] = naver_land_url(lon, lat, conditions, with_deposit=False,
                                                                     with_area=False)


def filter_enabled(conditions=None) -> bool:
    """이 조건에서 링크에 필터가 하나라도 붙는가."""
    return bool(naver_filter_pairs(conditions))


def naver_land_url(longitude: float, latitude: float, conditions=None, *, with_filter: bool = True,
                   with_deposit: bool = True, with_area: bool = True) -> str:
    """네이버 부동산 지도 주소. 대표 단지 좌표와 줌 뒤에 확인된 필터만 붙인다(layer는 쓰지 않는다).
    with_deposit=False면 보증금 상한(warrantyPrice)만 뺀다: 보증금을 더 내야 맞는 동네는 상한 안 매물만 보이면 안 된다.
    with_area=False면 면적(space, exclusiveSpaceMode)을 뺀다: 2,000자 요약에서 링크 길이를 줄이려는 것이고, 면적은 요약의 '걸러 보세요' 줄에 남는다."""
    url = f"{NAVER_BASE}?center={longitude:.5f}-{latitude:.5f}&zoom={NAVER_ZOOM}"
    if not with_filter:
        return url
    return url + "".join(f"&{name}={value}" for name, value in naver_filter_pairs(conditions, with_deposit=with_deposit, with_area=with_area))


def kakao_car_url(origin_name: str, origin_lat: float, origin_lon: float,
                  dest_name: str, dest_lat: float, dest_lon: float) -> str:
    """카카오맵 길찾기(자동차) 바로가기. 이름의 쉼표·빗금은 빼고 주소 인코딩한다."""
    def part(name, lat, lon):
        clean = quote(str(name).replace(",", " ").replace("/", " ").strip() or "장소", safe="")
        return f"{clean},{lat:.6f},{lon:.6f}"
    return f"https://map.kakao.com/link/by/car/{part(origin_name, origin_lat, origin_lon)}/{part(dest_name, dest_lat, dest_lon)}"
