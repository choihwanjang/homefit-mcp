"""사용자가 가까이 있기를 바란다고 말한 시설의 어휘와 값 읽기(표시 전용, 순서에는 쓰지 않는다). 순수 자료와 함수만 둔다."""
from __future__ import annotations

from typing import NamedTuple


class Spec(NamedTuple):
    source: str                 # cat: 카카오 카테고리 개수 / catq: 카테고리+질의 / kw: 키워드+분류 낱말 거르기 / shop: 상가 소분류
    radius_m: int
    arg: str | None = None      # cat·catq: 카테고리 코드, shop: stores_500m.counts의 키
    reuse_key: str | None = None   # 생활 조회가 이미 낸 값이 있으면 옮겨 쓴다(life 결과의 키)
    query: str | None = None    # catq·kw의 검색어
    words: tuple[str, ...] = ()    # kw: category_name에 들어 있어야 하는 낱말


AMENITY_SPECS: dict[str, Spec] = {
    "편의점": Spec("cat", 500, "CS2", "convenience_500m"),
    "빨래방": Spec("shop", 500, "코인세탁", "stores_500m"),
    "헬스장": Spec("shop", 500, "헬스", "stores_500m"),
    "마트": Spec("cat", 1000, "MT1", "mart"),
    "약국": Spec("cat", 1000, "PM9", "pharmacy_1km"),
    "어린이집": Spec("cat", 500, "PS3", "daycare_500m"),
    "소아과": Spec("catq", 1000, "HP8", "pediatrics_map", "소아청소년과"),
    "반찬가게": Spec("shop", 500, "반찬", "stores_500m"),
    "빵집": Spec("shop", 500, "빵", "stores_500m"),
    "카페": Spec("cat", 500, "CE7"),
    "음식점": Spec("cat", 500, "FD6"),
    "병원": Spec("cat", 1000, "HP8"),
    "은행": Spec("cat", 1000, "BK9"),
    "주차장": Spec("cat", 500, "PK6"),
    "문화시설": Spec("cat", 1000, "CT1"),
    "치과": Spec("catq", 1000, "HP8", None, "치과"),
    "주민센터": Spec("catq", 1000, "PO3", None, "행정복지센터"),
    "공원": Spec("kw", 1000, None, None, "공원", ("공원",)),
    "도서관": Spec("kw", 1000, None, None, "도서관", ("도서관",)),
    "동물병원": Spec("kw", 1000, None, None, "동물병원", ("동물병원",)),
    "세탁소": Spec("shop", 500, "세탁", "stores_500m"),
    "정육점": Spec("shop", 500, "정육", "stores_500m"),
    "미용실": Spec("shop", 500, "미용실", "stores_500m"),
}
AMENITIES = tuple(AMENITY_SPECS)
MAX_AMENITIES = 3

# 상가정보 소분류 이름에 들어 있어야 하는 낱말(띄어쓰기를 뺀 이름 기준)과 뺄 낱말. life.collect_life가 개수를 센다.
# 미용실은 2026-12 응답에서 소분류 이름이 '미용실'로 확인됐다('네일숍'·'피부 관리실'은 따로 있어 섞이지 않는다).
SHOP_WORDS = {"코인세탁": ["빨래방", "셀프세탁", "코인세탁"], "헬스": ["헬스", "체력", "피트니스"], "반찬": ["반찬"],
              "빵": ["빵", "제과"], "세탁": ["세탁소"], "정육": ["정육", "육류"], "미용실": ["미용실"]}
SHOP_EXCLUDE = {"미용실": ["애견", "반려"]}

ALIASES = {"코인세탁": "빨래방", "셀프빨래방": "빨래방", "셀프세탁": "빨래방", "코인빨래방": "빨래방",
           "헬스": "헬스장", "피트니스": "헬스장", "대형마트": "마트", "슈퍼": "마트",
           "소아청소년과": "소아과", "반찬": "반찬가게", "베이커리": "빵집", "빵": "빵집",
           "의원": "병원", "병의원": "병원", "커피": "카페", "커피숍": "카페", "식당": "음식점", "맛집": "음식점",
           "근린공원": "공원", "행정복지센터": "주민센터", "동사무소": "주민센터", "미용": "미용실", "헤어샵": "미용실",
           "수의원": "동물병원", "영화관": "문화시설", "공연장": "문화시설", "ATM": "은행"}
SUBWAY_REDIRECT = "지하철역은 동네 줄에 늘 표시해서 따로 세지 않아요."
SCHOOL_REDIRECT = "학교는 통학구역 자료로 따로 보여 줘서 가까이 원한 시설로는 세지 않아요."
ACADEMY_REDIRECT = "학원은 입시·교과학원 접근성 조건으로 따로 봐요."
REDIRECTS = {"지하철": SUBWAY_REDIRECT, "지하철역": SUBWAY_REDIRECT, "역": SUBWAY_REDIRECT, "역세권": SUBWAY_REDIRECT,
             "학교": SCHOOL_REDIRECT, "초등학교": SCHOOL_REDIRECT, "중학교": SCHOOL_REDIRECT,
             "학원": ACADEMY_REDIRECT}

UNKNOWN = "unknown"
CATEGORY_CAP = 45   # 카카오 검색이 한 번에 돌려주는 최대 개수(pageable_count)


def radius_text(name: str) -> str:
    meters = AMENITY_SPECS[name].radius_m
    return f"{meters}m" if meters < 1000 else f"{meters // 1000}km"


def radius_value(text: str) -> int:
    """'500m'·'1km' → 미터(반경 묶음 순서용)."""
    return int(text[:-2]) * 1000 if text.endswith("km") else int(text[:-1])


def from_life(life: dict, name: str):
    """이미 있는 생활 값에서 읽은 (개수, 이상 여부) / 조회가 실패했으면 UNKNOWN / 그 값이 없으면 None."""
    spec = AMENITY_SPECS[name]
    found = life.get(spec.reuse_key) if spec.reuse_key else None
    if found is None:
        return None
    status = found.get("status")
    if spec.source == "shop":
        count = (found.get("counts") or {}).get(spec.arg)
        if status not in ("verified", "partial") or count is None:
            return UNKNOWN
        return count, status == "partial"
    if status != "verified":
        return UNKNOWN
    if name in ("마트", "소아과"):
        if "count_near_min" not in found:
            return UNKNOWN
        near = found.get("count_near")
        return (near, False) if near is not None else (found["count_near_min"], True)
    if found.get("count") is None:
        return UNKNOWN
    return found["count"], False


def count_of(life: dict, name: str):
    """서버가 말한 시설로 센 값(life.named)을 먼저 읽고, 없으면 기존 생활 값에서 읽는다(옛 결과·기본 조각 호환)."""
    named = (life.get("named") or {}).get(name)
    if named is not None:
        if named.get("status") == "unverified" or named.get("count") is None:
            return UNKNOWN
        return named["count"], bool(named.get("at_least"))
    return from_life(life, name)


def phrase(name: str, value) -> str:
    if value == UNKNOWN:
        return f"{name} 확인 못 함"
    count, at_least = value
    if count == 0 and not at_least:
        return f"{name} 없음"
    return f"{name} {count:,}곳" + (" 이상" if at_least else "")


def named_text(life: dict) -> str | None:
    """상세 생활 줄 끝에 붙일 말한 시설: '500m 안 카페 31곳 · 1km 안 공원 2곳'. 생활 줄이 이미 보여 주는 것은 건너뛴다."""
    named = life.get("named") or {}
    shown = set((life.get("stores_500m") or {}).get("show") or [])
    groups: dict[str, list[str]] = {}
    unknown: list[str] = []
    for name in named:
        spec = AMENITY_SPECS.get(name)
        if spec is None or named[name].get("reused") or (spec.source == "shop" and spec.arg in shown):
            continue
        value = count_of(life, name)
        if value is None:
            continue
        if value == UNKNOWN:
            unknown.append(name)
        else:
            groups.setdefault(radius_text(name), []).append(phrase(name, value))
    pieces = [f"{radius} 안 " + "·".join(phrases) for radius, phrases in sorted(groups.items(), key=lambda g: radius_value(g[0]))]
    if unknown:
        pieces.append("·".join(unknown) + " 확인 못 함")
    return " · ".join(pieces) or None
