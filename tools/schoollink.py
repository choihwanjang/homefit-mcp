"""학구도의 학교와 학교알리미 학교(SCHUL_CODE)를 잇는다(설계 3-3).

1. 코드가 같으면 how="code"
2. 아니면 정규화한 이름이 같고 교육청이 맞는 학교가 하나뿐이면 how="name"
3. 이름이 같은 학교가 여럿이면 좌표가 300m 안인 하나 how="near"
4. 못 이으면 잇지 않는다(보고서는 그 학교의 이름과 구역만 보여 준다)

학교알리미 쪽 학교 목록은 tools\\warm_school_facts.py가 받아 둔 기본정보(school_facts 표)다.
"""
from __future__ import annotations

import math
import re
import unicodedata

NEAR_M = 300
MIN_LINK_RATE = 0.98
SHORT = (("초등학교", "초"), ("중학교", "중"), ("고등학교", "고"))


def normalize_name(name: str | None) -> str:
    text = unicodedata.normalize("NFC", str(name or ""))
    text = re.sub(r"\([^)]*\)", "", text)
    text = re.sub(r"\s+", "", text)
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


def link_schools(schools: list[dict], basics: dict[str, dict]) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """schools: [{id, name, level, office, lat, lon}]  basics: {학교알리미 코드: 기본정보 payload}.
    반환: ({학교 id: (코드, how)}, 못 이은 학교 설명 목록)."""
    by_name: dict[str, list[tuple[str, dict]]] = {}
    for code, payload in basics.items():
        by_name.setdefault(normalize_name(payload.get("name")), []).append((code, payload))
    links, failed = {}, []
    for school in schools:
        if school["id"] in basics:
            links[school["id"]] = (school["id"], "code")
            continue
        candidates = by_name.get(normalize_name(school["name"]), [])
        scored = [(c, p, office_match(school.get("office"), p)) for c, p in candidates]
        matching = [(c, p) for c, p, ok in scored if ok is not False]   # 교육청이 확실히 다른 학교는 뺀다
        if len(matching) == 1:
            links[school["id"]] = (matching[0][0], "name")
            continue
        near = []
        if school.get("lat") is not None and school.get("lon") is not None:
            for code, payload in matching:
                try:
                    lat, lon = float(payload.get("lat")), float(payload.get("lon"))
                except (TypeError, ValueError):
                    continue
                gap = meters(school["lat"], school["lon"], lat, lon)
                if gap <= NEAR_M:
                    near.append((gap, code))
        if near:
            near.sort()
            if len(near) == 1 or near[1][0] - near[0][0] > 50:   # 가장 가까운 하나가 분명할 때만
                links[school["id"]] = (near[0][1], "near")
                continue
        failed.append(f"{school['name']}({school['id']})")
    return links, failed
