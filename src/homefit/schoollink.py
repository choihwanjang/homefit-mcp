"""학구도의 학교와 학교알리미 학교(SCHUL_CODE)를 잇는다. 검색할 때, 그 시군구·학교급 목록 안에서 한다.

서버(schools.attach_facts)와 점검 도구(tools/data_check_schools.py --link)가 같은 규칙을 쓰도록 여기에 둔다.
규칙은 builder/school_runtime_fetch_design.md 4-1이다.

1. 코드가 같은 줄이 있으면 how="code"(지금 자료에서는 학구도 ID와 학교알리미 코드가 달라 일어나지 않는다)
2. 이름(정규화)이 같은 줄이 하나뿐이면 how="name". 교육청은 보지 않는다(국립 부설학교는 두 자료의 교육청 이름이 다르다).
   두 자료의 좌표가 3km 넘게 떨어져 있으면 own(그 목록이 학교 주소의 시군구 것)일 때만 잇는다.
3. 이름이 같은 줄이 여럿이면 차례로 좁힌다: 학생 수 공시가 있는 줄 하나(published) → 교육청이 다른 줄을 빼고 하나(office) →
   좌표가 300m 안이고 가장 가까운 줄이 둘째보다 50m 넘게 가까움(near). 그래도 못 고르면 잇지 않는다.
4. 이름이 같은 줄이 없으면 잇지 않는다(좌표만으로 잇지 않는다).
"""
from __future__ import annotations

import math
import re
import unicodedata

NEAR_M = 300
NEAR_MARGIN_M = 50
FAR_NAME_M = 3000
SHORT = (("초등학교", "초"), ("중학교", "중"), ("고등학교", "고"))


def normalize_name(name: str | None) -> str:
    text = unicodedata.normalize("NFC", str(name or ""))
    text = re.sub(r"\([^)]*\)", "", text)
    text = re.sub(r"[^0-9A-Za-z가-힣]", "", text)   # 공백·가운뎃점·물음표 같은 기호를 모두 지운다
    for full, short in SHORT:
        if text.endswith(full):
            text = text[:-len(full)] + short
    return text


def normalize_office(text: str | None) -> str:
    out = re.sub(r"\s+", "", unicodedata.normalize("NFC", str(text or "")))
    for word in ("특별자치시", "특별자치도", "특별시", "광역시", "교육지원청", "교육청"):
        out = out.replace(word, "")
    return out


def office_match(zone_office: str | None, payload: dict) -> bool | None:
    """True/False, 비교할 교육청이 없으면 None."""
    mine = normalize_office(zone_office)
    if mine.isdigit():   # 교육청 이름이 아니라 코드면 비교하지 않는다
        mine = ""
    theirs = [normalize_office(payload.get(k)) for k in ("office", "sido_office")]
    theirs = [t for t in theirs if t]
    if not mine or not theirs:
        return None
    return any(mine in t or t in mine for t in theirs)


def meters(lat1, lon1, lat2, lon2) -> float:
    rad = math.pi / 180
    a = (math.sin((lat2 - lat1) * rad / 2) ** 2
         + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin((lon2 - lon1) * rad / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(a))


def gap_m(school: dict, payload: dict) -> float | None:
    """두 자료의 좌표 사이 거리(m). 어느 한쪽에 좌표가 없으면 None."""
    try:
        lat, lon = float(payload.get("lat")), float(payload.get("lon"))
        mine_lat, mine_lon = float(school.get("lat")), float(school.get("lon"))
    except (TypeError, ValueError):
        return None
    return meters(mine_lat, mine_lon, lat, lon)


def match(school: dict, rows: dict[str, dict], own: bool) -> tuple[str, str] | None:
    """school: {id, name, office, lat, lon}  rows: {학교알리미 코드: payload}(그 시군구·학교급의 학교들)
    own: rows가 학교 주소의 시군구 것인지. 반환: (학교알리미 코드, how) 또는 잇지 못하면 None."""
    open_rows = {code: payload for code, payload in rows.items() if not payload.get("closed")}
    if school.get("id") in open_rows:
        return school["id"], "code"
    wanted = normalize_name(school.get("name"))
    if not wanted:
        return None
    same = [(code, payload) for code, payload in open_rows.items() if normalize_name(payload.get("name")) == wanted]
    if not same:
        return None
    if len(same) == 1:
        code, payload = same[0]
        far = gap_m(school, payload)
        if far is not None and far > FAR_NAME_M and not own:
            return None   # 이웃 시군구 목록에서 우연히 같은 이름을 잡은 것일 수 있다
        return code, "name"
    published = [(c, p) for c, p in same if p.get("students") is not None]
    if len(published) == 1:
        return published[0][0], "published"
    pool = published or same
    by_office = [(c, p) for c, p in pool if office_match(school.get("office"), p) is not False]
    if len(by_office) == 1:
        return by_office[0][0], "office"
    near = []
    for code, payload in by_office or pool:
        gap = gap_m(school, payload)
        if gap is not None and gap <= NEAR_M:
            near.append((gap, code))
    near.sort()
    if near and (len(near) == 1 or near[1][0] - near[0][0] > NEAR_MARGIN_M):
        return near[0][1], "near"
    return None
