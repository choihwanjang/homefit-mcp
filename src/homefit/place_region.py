"""장소 이름 앞의 지역 낱말('대전 정부청사역')을 읽고, 카카오 후보의 주소가 그 지역인지 가린다."""
from __future__ import annotations

import re

from .market import SIDO_SHORT, sido_short

# 입력 낱말 -> 그 낱말이 가리킬 수 있는 시도 줄임말들(광주는 광주광역시와 통합특별시 둘로 적힐 수 있다)
SIDO_WORDS: dict[str, set[str]] = {}
for _full, _short in SIDO_SHORT.items():
    SIDO_WORDS.setdefault(_full, set()).add(_short)
    SIDO_WORDS.setdefault(_short, set()).add(_short)
SIDO_WORDS["광주"] = {"광주", "전남광주"}
SIDO_WORDS["광주광역시"] = {"광주", "전남광주"}

SIDO_CENTER = {
    "서울": (37.5665, 126.9780), "부산": (35.1796, 129.0756), "대구": (35.8714, 128.6014), "인천": (37.4563, 126.7052),
    "광주": (35.1595, 126.8526), "전남광주": (35.1595, 126.8526), "대전": (36.3504, 127.3845),
    "울산": (35.5384, 129.3114), "세종": (36.4800, 127.2890), "경기": (37.2750, 127.0094),
    "강원": (37.8813, 127.7298), "충북": (36.6357, 127.4917), "충남": (36.6588, 126.6728),
    "전북": (35.8203, 127.1088), "전남": (34.8161, 126.4629), "경북": (36.5760, 128.5056),
    "경남": (35.2383, 128.6925), "제주": (33.4996, 126.5312),
}
RADIUS_M = 20000


def sigungu_rows() -> list[dict]:
    from .regions import load_table
    return load_table()


def _bare(name: str) -> str:
    """'성남시'->'성남', '분당구'->'분당'. 한 글자만 남으면 그대로 둔다."""
    stripped = re.sub(r"(시|군|구)$", "", name)
    return stripped if len(stripped) >= 2 else name


def sigungu_words() -> dict[str, list[tuple[str, str]]]:
    """낱말 -> [(시도 줄임말, 시군구 전체 이름)]. 한 글자 낱말(중, 동, 서, 남, 북)은 넣지 않는다."""
    words: dict[str, list[tuple[str, str]]] = {}
    for row in sigungu_rows():
        short, full = sido_short(row["sido"]), (row["sigungu"] or "").strip()
        if not full:
            continue
        for token in {full, *full.split(), *(_bare(t) for t in full.split()), _bare(full.split()[0])}:
            if len(token) >= 2:
                words.setdefault(token, [])
                if (short, full) not in words[token]:
                    words[token].append((short, full))
    return words


def region_hint(query: str) -> tuple[dict | None, str]:
    """'대전 정부청사역' -> ({'label': '대전', 'areas': [...]}, '정부청사역'). 지역 낱말이 없으면 (None, query).
    areas: [(시도 줄임말 집합, 시군구 전체 이름 또는 None)]. 나머지가 2자 미만이면 지역 낱말로 보지 않는다."""
    query = " ".join((query or "").split())
    words = query.split(" ")
    if words and words[0] and " ".join(words[1:]) == "":
        # 띄어 쓰지 않은 '대전정부청사역': 앞머리가 시도 줄임말이고 나머지가 2자 이상
        head = max((w for w in SIDO_WORDS if len(w) == 2 and words[0].startswith(w) and len(words[0]) >= len(w) + 2),
                   key=len, default=None)
        if head:
            return {"label": head, "areas": [(SIDO_WORDS[head], None)]}, words[0][len(head):]
        return None, query
    table = sigungu_words()
    areas: list[tuple[set[str], str | None]] = []
    label: list[str] = []
    used = 0
    for index, word in enumerate(words):
        rest = " ".join(words[index + 1:])
        if len(rest.replace(" ", "")) < 2:
            break
        if word in SIDO_WORDS and not areas:
            areas = [(SIDO_WORDS[word], None)]
            if word == "광주":
                areas += [({"경기"}, "광주시")]
        elif word in table:
            found = table[word]
            if areas and areas[0][1] is None:   # '경기 성남 …': 앞서 읽은 시도 안의 시군구만
                inside = [(s, f) for s, f in found if s in areas[0][0]]
                if not inside:
                    break
                areas = [({s}, f) for s, f in inside]
            else:
                areas = [({s}, f) for s, f in found]
        else:
            break
        label.append(word)
        used = index + 1
    if not areas:
        return None, query
    return {"label": " ".join(label), "areas": areas}, " ".join(words[used:])


def address_in_region(address: str, hint: dict) -> bool:
    """카카오 주소('경기 과천시 중앙동')가 지역 낱말이 가리키는 곳 안인지."""
    parts = (address or "").split()
    if not parts:
        return False
    short = sido_short(parts[0]) if parts[0] in SIDO_SHORT else parts[0][:2]
    for shorts, sigungu in hint["areas"]:
        if short not in shorts and not (short == "전남광주" and "광주" in shorts):
            continue
        if sigungu is None or all(token in parts for token in sigungu.split()):
            return True
    return False


def region_center(hint: dict) -> tuple[float, float] | None:
    """(위도, 경도). 시군구가 있으면 그 중심, 시도면 시청·도청 좌표. 여럿이면 첫째."""
    shorts, sigungu = hint["areas"][0]
    if sigungu:
        for row in sigungu_rows():
            if row["sigungu"] == sigungu and sido_short(row["sido"]) in shorts:
                return row["lat"], row["lon"]
    for short in shorts:
        if short in SIDO_CENTER:
            return SIDO_CENTER[short]
    return None


NEAR_M = 6000


def place_in_region(place, hint: dict) -> bool:
    """주소가 그 지역이거나, 시군구 낱말이면 그 시군구 중심에서 6km 안('강남 교보타워'의 서초구처럼 말로 부르는 동네)."""
    if address_in_region(place.address, hint):
        return True
    from .models import haversine_m
    for shorts, sigungu in hint["areas"]:
        if not sigungu:
            continue
        for row in sigungu_rows():
            if row["sigungu"] == sigungu and sido_short(row["sido"]) in shorts:
                center = type("P", (), {"latitude": row["lat"], "longitude": row["lon"]})
                if haversine_m(place, center) <= NEAR_M:
                    return True
    return False
