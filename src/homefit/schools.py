"""통학구역(학구도) 자료로 '이 주소의 학교'를 찾는다. 통학구역·학교 찾기에는 외부 호출이 없다.
학교알리미 공시 값은 schoolinfo.py가 시군구 목록을 받아 오고, 학구도 학교와 잇는 일은 attach_facts가 그 자리에서 한다.

자료는 tools/build_school_zones.py가 한국교육시설안전원 학구도 파일을 가공해 만든 sqlite 한 개다(읽기 전용으로 연다).
파일이 없으면 get_zone_db()가 None을 돌려주고, 호출한 쪽은 예전 방식(카카오로 가까운 학교 찾기)으로 돈다.

여기서 하지 않는 것: 학교 순위·점수·등급. 학교 값은 동네 순위에도 쓰지 않는다(report.py도 같은 원칙).
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sqlite3
import zlib
from datetime import date
from pathlib import Path

from .regions import code_from_address
from .schoollink import match
from .units import half_up

log = logging.getLogger("homefit")

PACKAGE_DATA = Path(__file__).resolve().parent / "data" / "school_zones.sqlite3"
ZONE_KINDS = ("초등통학구역", "중학교군", "고교학교군", "고교비평준화")
WALK_M_PER_MIN = 67          # 걷는 시간 어림식(직선거리 ÷ 67m/분). 지금까지의 식을 그대로 쓴다.
NEAREST_RADIUS_M = 1500
NEAR_DIFF_M = 300            # 통학구역 학교가 가장 가까운 학교와 이만큼 다르면 알린다
FAR_WALK_MIN = 15
OVERCROWDED_PER_CLASS = 28   # 교육부 과밀학급 기준(학급당 28명 이상)
SMALL_SCHOOL_STUDENTS = 60   # 전교생 60명 이하
STALE_MONTHS = 13
MIDDLE_SHOWN = 3

SCHEMA = (
    ("CREATE TABLE zone (id TEXT PRIMARY KEY, kind TEXT, name TEXT, office TEXT, minx REAL, miny REAL, maxx REAL,"
     " maxy REAL, geom BLOB)"),
    "CREATE TABLE zone_school (zone_id TEXT, school_id TEXT)",
    ("CREATE TABLE school (id TEXT PRIMARY KEY, name TEXT, level TEXT, founding TEXT, school_type TEXT, branch TEXT,"
     " status TEXT, open INTEGER, lat REAL, lon REAL, office TEXT, address TEXT)"),
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)",
    "CREATE INDEX zone_school_zone ON zone_school (zone_id)",
)


# ---------------------------------------------------------------------------
# 도형: 점이 다각형 안에 있는지
# ---------------------------------------------------------------------------
def ring_contains(ring, x: float, y: float) -> bool:
    """반직선 교차 수로 점이 고리 안에 있는지 센다(순수 계산)."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def polygon_contains(polygon, x: float, y: float) -> bool:
    """polygon = [바깥 고리, 구멍 고리, ...]. 고리마다 뒤집어 세므로 구멍 안의 점은 밖이다."""
    inside = False
    for ring in polygon:
        if ring_contains(ring, x, y):
            inside = not inside
    return inside


def geom_contains(polygons, x: float, y: float) -> bool:
    return any(polygon_contains(polygon, x, y) for polygon in polygons)


def encode_geom(polygons) -> bytes:
    rounded = [[[[round(px, 6), round(py, 6)] for px, py in ring] for ring in polygon] for polygon in polygons]
    return zlib.compress(json.dumps(rounded, separators=(",", ":")).encode(), 9)


def decode_geom(blob: bytes):
    return json.loads(zlib.decompress(blob).decode())


# ---------------------------------------------------------------------------
# 자료 열기
# ---------------------------------------------------------------------------
class ZoneDB:
    def __init__(self, path: Path):
        self.path = path
        self.db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
        self.meta = dict(self.db.execute("SELECT key, value FROM meta").fetchall())
        self.zones = [dict(zip(("id", "kind", "name", "office", "minx", "miny", "maxx", "maxy"), row, strict=True))
                      for row in self.db.execute("SELECT id, kind, name, office, minx, miny, maxx, maxy FROM zone"
                                                 " ORDER BY id")]
        self.kinds = {zone["kind"] for zone in self.zones}
        self.schools = {row[0]: dict(zip(("id", "name", "level", "founding", "school_type", "status", "open", "lat",
                                          "lon", "office", "address"), row, strict=True))
                        for row in self.db.execute("SELECT id, name, level, founding, school_type, status, open,"
                                                   " lat, lon, office, address FROM school")}
        self.members: dict[str, list[str]] = {}
        for zone_id, school_id in self.db.execute("SELECT zone_id, school_id FROM zone_school"):
            self.members.setdefault(zone_id, []).append(school_id)
        self.geoms: dict[str, list] = {}

    def geometry(self, zone_id: str):
        found = self.geoms.get(zone_id)
        if found is None:
            row = self.db.execute("SELECT geom FROM zone WHERE id=?", (zone_id,)).fetchone()
            found = decode_geom(row[0]) if row and row[0] else []
            if len(self.geoms) >= 256:
                self.geoms.pop(next(iter(self.geoms)))
            self.geoms[zone_id] = found
        return found

    def zones_at(self, longitude: float, latitude: float) -> dict[str, dict]:
        """종류별로 점이 든 구역. 경계 위나 겹침으로 둘 이상이면 id가 작은 쪽(늘 같은 답)."""
        out: dict[str, dict] = {}
        for zone in self.zones:   # id 순서
            if zone["kind"] in out:
                continue
            if not (zone["minx"] <= longitude <= zone["maxx"] and zone["miny"] <= latitude <= zone["maxy"]):
                continue
            if geom_contains(self.geometry(zone["id"]), longitude, latitude):
                out[zone["kind"]] = zone
        return out

    def zone_schools(self, zone_id: str, level: str | None = None) -> list[dict]:
        found = [self.schools[s] for s in self.members.get(zone_id, []) if s in self.schools and self.schools[s]["open"]]
        return [s for s in found if level is None or s["level"] == level]

    def nearest(self, level: str, longitude: float, latitude: float, radius_m: int = NEAREST_RADIUS_M):
        best = None
        for school in self.schools.values():
            if school["level"] != level or not school["open"] or school["lat"] is None or school["lon"] is None:
                continue
            if abs(school["lat"] - latitude) > radius_m / 100_000 or abs(school["lon"] - longitude) > radius_m / 80_000:
                continue
            meters = distance_m(longitude, latitude, school["lon"], school["lat"])
            if meters <= radius_m and (best is None or (meters, school["id"]) < (best[0], best[1]["id"])):
                best = (meters, school)
        return None if best is None else {**best[1], "distance_m": best[0]}

    def has_zone(self, kind: str) -> bool:
        return kind in self.kinds


def distance_m(lon1, lat1, lon2, lat2) -> int:
    rad = math.pi / 180
    a = (math.sin((lat2 - lat1) * rad / 2) ** 2
         + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin((lon2 - lon1) * rad / 2) ** 2)
    return round(12742000 * math.asin(math.sqrt(a)))


_OPEN: dict[str, tuple[float, ZoneDB | None]] = {}
_WARNED: set[str] = set()


def zones_path() -> Path:
    return Path(os.getenv("HOMEFIT_SCHOOL_ZONES_PATH") or PACKAGE_DATA)


def data_age_months(meta_date: str | None, today: date | None = None) -> int | None:
    try:
        year, month = int(str(meta_date)[:4]), int(str(meta_date)[5:7])
    except (TypeError, ValueError):
        return None
    today = today or date.today()
    return (today.year - year) * 12 + today.month - month


def get_zone_db() -> ZoneDB | None:
    """통학구역 자료. 없거나 열 수 없으면 None(서버는 예전 방식으로 돈다). 프로세스에 하나만 열어 둔다."""
    path = zones_path()
    key = str(path)
    stamp = path.stat().st_mtime if path.exists() else -1.0
    cached = _OPEN.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    db = None
    if stamp >= 0:
        try:
            db = ZoneDB(path)
        except (sqlite3.Error, OSError, ValueError):
            if key not in _WARNED:
                log.warning("통학구역 자료(%s)를 열 수 없어 가까운 학교 방식으로 동작합니다.", path)
                _WARNED.add(key)
    elif key not in _WARNED:
        log.warning("통학구역 자료(%s)가 없어 가까운 학교 방식으로 동작합니다(tools/build_school_zones.py로 만듭니다).", path)
        _WARNED.add(key)
    if db is not None:
        age = data_age_months(db.meta.get("source_date"))
        if age is not None and age > STALE_MONTHS:
            log.warning("통학구역 자료 기준일(%s)이 %d개월 전입니다. 새 학구도 파일로 다시 만드세요.",
                        db.meta.get("source_date"), age)
    _OPEN[key] = (stamp, db)
    return db


def reset_for_tests():
    _OPEN.clear()
    _WARNED.clear()


# ---------------------------------------------------------------------------
# 무엇을 찾아 보여 줄지(가구·아이 시기)
# ---------------------------------------------------------------------------
def school_focus(conditions) -> bool:
    """사용자가 학군·교육·학교를 중요하다고 직접 말했는지(school_focus). 졸업생 진로 줄을 낼지에만 쓴다."""
    return bool(getattr(conditions, "school_focus", None))


def school_plan(conditions, education: set) -> dict:
    """education_plan이 빈 집합(1인가구)이면 빈 dict다. 이때는 이 모듈을 부르지 않는다."""
    if not education:
        return {}
    family = conditions.family
    stage = family.stage if family else None
    kids = bool(family and (family.kids or stage))
    if getattr(conditions, "household", None) == "신혼" and not kids:
        return {"elem_line": True}   # 아이 정보 없는 신혼: 통학구역 초등학교 한 줄만
    plan = {"elem_line": False, "elem_facts": False, "care": False, "middle_line": False, "middle_brief": False,
            "middle_facts": False, "grad": False, "high": False}
    if stage in ("영유아", "초등"):
        plan.update(elem_line=True, elem_facts=True, care=True, middle_brief=stage == "초등")
    elif stage == "중고등":
        plan.update(middle_line=True, middle_facts=True, grad=True, high=True)
    else:
        plan.update(elem_line=True, elem_facts=True, middle_brief=True)
    if school_focus(conditions) and (plan["elem_facts"] or plan["middle_brief"] or plan["middle_facts"]):
        plan["grad"] = True
    return {key: value for key, value in plan.items() if value}


def has_section(plan: dict) -> bool:
    return any(plan.get(key) for key in ("elem_facts", "middle_brief", "middle_facts", "grad", "high", "care"))


# ---------------------------------------------------------------------------
# 찾기
# ---------------------------------------------------------------------------
def entry(school: dict, longitude: float, latitude: float) -> dict:
    meters = None
    if school.get("lat") is not None and school.get("lon") is not None:
        meters = distance_m(longitude, latitude, school["lon"], school["lat"])
    return {"id": school["id"], "name": school["name"], "founding": school.get("founding") or None,
            "distance_m": meters, "walk_min": None if meters is None else half_up(meters / WALK_M_PER_MIN)}


def by_distance(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda s: (s["distance_m"] is None, s["distance_m"] or 0, s["name"]))


def elementary_block(db: ZoneDB, points: list[dict], zones: list[dict]) -> dict:
    here = points[0]
    nearest = db.nearest("초", here["longitude"], here["latitude"])
    near_entry = None if nearest is None else entry(nearest, here["longitude"], here["latitude"])
    zone = zones[0].get("초등통학구역") if db.has_zone("초등통학구역") else None
    schools = db.zone_schools(zone["id"], "초") if zone else []
    if not schools:
        return {"status": "unknown", "nearest": near_entry}
    listed = by_distance([entry(s, here["longitude"], here["latitude"]) for s in schools])
    primary_ids = {s["id"] for s in listed}
    varies = []
    for other, found in zip(points[1:], zones[1:], strict=True):
        other_zone = found.get("초등통학구역")
        if not other_zone:
            continue
        for school in db.zone_schools(other_zone["id"], "초"):
            if school["id"] not in primary_ids and school["name"] not in varies:
                varies.append(school["name"])
    block = {"status": "zone", "zone_name": zone["name"], "joint": len(listed) > 1, "schools": listed,
             "varies": varies, "nearest": None}
    if near_entry and near_entry["id"] not in primary_ids:
        distances = [s["distance_m"] for s in listed if s["distance_m"] is not None]
        if distances and min(distances) - near_entry["distance_m"] >= NEAR_DIFF_M:
            block["nearest"] = near_entry
            block["zone_m"] = min(distances)
    return block


def middle_block(db: ZoneDB, points: list[dict], zones: list[dict]) -> dict:
    here = points[0]
    zone = zones[0].get("중학교군") if db.has_zone("중학교군") else None
    schools = db.zone_schools(zone["id"], "중") if zone else []
    if not schools:
        nearest = db.nearest("중", here["longitude"], here["latitude"])
        return {"status": "unknown", "nearest": None if nearest is None else entry(nearest, here["longitude"], here["latitude"])}
    listed = by_distance([entry(s, here["longitude"], here["latitude"]) for s in schools])
    return {"status": "zone", "zone_name": zone["name"], "count": len(listed), "schools": listed[:MIDDLE_SHOWN],
            "rest": max(0, len(listed) - MIDDLE_SHOWN)}


def high_block(db: ZoneDB, zones: list[dict]) -> dict:
    found = zones[0]
    if "고교비평준화" in found:
        return {"status": "non_equalized", "zone_name": found["고교비평준화"]["name"]}
    zone = found.get("고교학교군")
    if zone:
        highs = db.zone_schools(zone["id"], "고")
        general = [s for s in highs if "일반" in (s.get("school_type") or "")]
        return {"status": "equalized", "zone_name": zone["name"], "count": len(highs),
                "general": len(general) if general or any(s.get("school_type") for s in highs) else None}
    return {"status": "unknown"}


def locate(db: ZoneDB, points: list[dict], plan: dict) -> dict:
    """points: [{name, longitude, latitude}] 대표 단지(첫째가 '기준' 단지). 순수 계산이라 외부 호출이 없다."""
    zones = [db.zones_at(p["longitude"], p["latitude"]) for p in points]
    out: dict = {"basis_complex": points[0].get("name")}
    if plan.get("elem_line") or plan.get("elem_facts"):
        out["elementary"] = elementary_block(db, points, zones)
    if plan.get("middle_line") or plan.get("middle_brief") or plan.get("middle_facts") or plan.get("grad"):
        out["middle"] = middle_block(db, points, zones)
    if plan.get("high"):
        out["high"] = high_block(db, zones)
    return out


FACT_KEYS = ("students", "classes", "per_class", "care", "graduates", "coedu", "founding", "year")


async def attach_facts(block: dict, level: str, region_code: str | None, info, db: ZoneDB, wanted: list[dict]):
    """학교알리미 공시 값을 wanted(학교 entry 목록)에 붙인다. 검색할 때 그 시군구 목록을 받아 그 안에서 학교를 찾는다.

    볼 시군구: 첫째 동네의 시군구 코드, 둘째 학교 주소에서 읽은 시군구(첫째와 다르고 첫째에서 못 찾았을 때만).
    못 이은 학교에는 이유를 facts_gap에 남긴다: unlinked(목록에서 찾지 못함) · failed(받지 못함). 다른 학교의 값은 붙이지 않는다.
    block['facts_state']: failed(받지 못한 학교가 있음) · ok · none(키도 캐시도 없어 값 자체가 없음)."""
    block["facts_state"] = "none"
    if info is None or not wanted:
        return
    fetched: dict[str, tuple[dict, str]] = {}
    seen_states: list[str] = []
    gaps = 0
    for school in wanted:
        detail = db.schools.get(school["id"]) or {"id": school["id"], "name": school["name"]}
        own = code_from_address(detail.get("address"))
        order = list(dict.fromkeys(region for region in (region_code, own) if region))
        states, found = [], None
        for region in order:
            if region not in fetched:
                fetched[region] = await info.region_rows(region, level)
            rows, state = fetched[region]
            states.append(state)
            linked = match(detail, rows, own=region == own) if rows else None
            if linked:
                found = rows[linked[0]]
                break
        seen_states += states
        if found is not None:
            school["facts"] = {key: found[key] for key in FACT_KEYS if key in found}
        elif "failed" in states:
            school["facts_gap"] = "failed"
            gaps += 1
        elif "ok" in states:
            school["facts_gap"] = "unlinked"
    if gaps:
        block["facts_state"] = "failed"
    elif "ok" in seen_states:
        block["facts_state"] = "ok"


async def school_summary(db: ZoneDB, points: list[dict], plan: dict, region_code: str | None, info) -> dict:
    out = locate(db, points, plan)
    out["plan"] = plan
    out["zone_data_date"] = db.meta.get("source_date")
    elementary, middle = out.get("elementary"), out.get("middle")
    jobs = []
    if elementary and elementary["status"] == "zone" and plan.get("elem_facts"):
        jobs.append(attach_facts(elementary, "초", region_code, info, db, elementary["schools"]))
    if middle and middle["status"] == "zone":   # 남녀공학 여부(기본정보)도 이 값에서 오므로 중학교는 늘 붙인다
        jobs.append(attach_facts(middle, "중", region_code, info, db, middle["schools"]))
    await asyncio.gather(*jobs)
    return out
