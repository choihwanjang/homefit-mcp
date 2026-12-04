"""학구도 원본 파일을 서버가 읽는 작은 sqlite(src/homefit/data/school_zones.sqlite3)로 가공한다. 인터넷에 접속하지 않는다.

    .venv\\Scripts\\python tools\\build_school_zones.py
    .venv\\Scripts\\python tools\\build_school_zones.py --raw data\\raw\\school_zones --epsg 5186

원본은 한국교육시설안전원이 공공데이터포털에 올린 학구도 파일이다(압축을 풀지 않아도 된다). 파일 이름에 아래 낱말이 있으면 알아본다.
    초등학교통학구역(SHP) · 중학교학교군(SHP) · 고등학교학교군(SHP) · 고등학교비평준화지역(SHP)
    초중등학교위치(CSV) · 학교학구도연계정보(CSV) · 교육행정구역(SHP, 쓰지 않음)

확인되지 않은 형식(설계 0-2)은 이렇게 다룬다.
- 좌표계: 각 SHP의 .prj를 읽어 WGS84로 바꾼다. .prj가 없거나 모르는 좌표계면 --epsg로 알려 주어야 한다. 바꾼 뒤 한국 범위(경도 123.5~132.5, 위도 32.5~39.5)를 벗어나면 멈춘다.
- 글자 부호: DBF·CSV는 cp949를 먼저 읽고 안 되면 utf-8(둘 다 되면 한글이 더 많이 나오는 쪽).
- 열 이름: 알려진 이름 후보에서 찾고, 못 찾으면 있는 열을 보여 주며 멈춘다(--id-field, --name-field로 지정).
- 학교 ID: 학구도의 학교ID가 학교알리미 코드와 같으면 그대로, 아니면 이름·교육청·좌표로 잇는다(학교알리미 기본정보를 미리 받아 둔 경우).

끝에 검사를 하고 하나라도 어긋나면 기존 파일을 바꾸지 않고 멈춘다: 구역·학교 수가 지난번의 ±5% 안인지, 모든 초등 통학구역에 학교가
이어졌는지, 학교알리미와 이어진 비율이 98% 이상인지, 표본 좌표(tests/fixtures/school_zone_samples.json)가 기대와 같은지.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import schoolgeo as geo
from schoolgeo import DataError
from schoollink import MIN_LINK_RATE, link_schools

from homefit.schools import SCHEMA, ZoneDB, encode_geom

DEFAULT_RAW = PROJECT_DIR / "data" / "raw" / "school_zones"
DEFAULT_OUT = PROJECT_DIR / "src" / "homefit" / "data" / "school_zones.sqlite3"
DEFAULT_CACHE = PROJECT_DIR / ".cache" / "public.sqlite3"
DEFAULT_SAMPLES = PROJECT_DIR / "tests" / "fixtures" / "school_zone_samples.json"
SIMPLIFY_M = 5.0
COUNT_TOLERANCE = 0.05

KIND_KEYWORDS = {
    "초등통학구역": ("초등학교통학구역", "초등통학구역", "초등학교학구도", "초등학교통학"),
    "중학교군": ("중학교학교군", "중학교군", "중학구"),
    "고교학교군": ("고등학교학교군", "고교학교군"),
    "고교비평준화": ("비평준화",),
}
SCHOOL_CSV_KEYWORDS = ("초중등학교위치", "학교위치")
LINK_CSV_KEYWORDS = ("학교학구도연계", "학구도연계")

F = {
    "zone_id": ["학구ID", "학구도ID", "학교군ID", "통학구역ID", "학구번호", "학구코드", "HAKGUDO_ID", "ZONE_ID", "ID"],
    "zone_name": ["학구명", "학교군명", "통학구역명", "학구도명", "HAKGUDO_NM", "학구", "학교군", "통학구역", "NAME"],
    "zone_office": ["교육지원청", "교육청", "관할교육청", "교육청명", "OFFICE"],
    "zone_school": ["학교ID", "학교코드", "SCHUL_ID", "SCHOOL_ID"],
    "link_zone": ["학구ID", "학구도ID", "학교군ID", "통학구역ID", "학구번호", "학구코드", "ZONE_ID"],
    "link_school": ["학교ID", "학교코드", "SCHUL_ID", "SCHOOL_ID"],
    "school_id": ["학교ID", "학교코드", "SCHUL_ID", "SCHOOL_ID", "표준학교코드"],
    "school_name": ["학교명", "학교이름", "SCHUL_NM", "SCHOOL_NAME"],
    "school_level": ["학교급", "학교급구분", "학교급코드", "학교종류", "SCHUL_CRSE"],
    "school_founding": ["설립구분", "설립유형", "설립구분명", "설립"],
    "school_type": ["고등학교구분", "고교구분", "학교종류명", "학교분류", "학교구분"],
    "school_branch": ["본분교", "본분교구분"],
    "school_status": ["운영상태", "학교상태", "운영여부", "폐교여부", "상태"],
    "school_lat": ["위도", "LAT", "LATITUDE", "Y좌표", "Y"],
    "school_lon": ["경도", "LON", "LNG", "LONGITUDE", "X좌표", "X"],
    "school_office": ["교육지원청", "교육청", "시도교육청", "교육청명"],
    "school_address": ["도로명주소", "주소", "소재지", "학교주소"],
}
CLOSED_WORDS = ("폐교", "휴교", "폐지", "폐")


class BuildError(Exception):
    pass


def level_of(text: str | None, name: str = "") -> str | None:
    value = str(text or "")
    for mark, level in (("초", "초"), ("중", "중"), ("고", "고")):
        if value.startswith(mark) or mark + "등" in value or mark + "학교" in value:
            return level
    for suffix, level in (("초등학교", "초"), ("중학교", "중"), ("고등학교", "고")):
        if name.endswith(suffix):
            return level
    return None


def is_open(status: str | None) -> bool:
    return not any(word in str(status or "") for word in CLOSED_WORDS)


def need(fields, key, where, override=None):
    found = geo.pick_field(fields, F[key], override)
    if found is None:
        raise DataError(f"{where}에서 '{key}' 열을 찾지 못했습니다. 있는 열: {', '.join(fields)}")
    return found


def find_one(raw: Path, keywords, label, overrides: dict, required=True):
    forced = overrides.get(label)
    if forced:
        return Path(forced)
    found = geo.find_files(raw, keywords)
    if not found:
        if required:
            raise DataError(f"{raw} 에서 {label} 파일을 찾지 못했습니다(파일 이름에 {' · '.join(keywords)} 중 하나가 있어야 합니다).")
        return None
    return found[0]


def load_schools(path: Path, log) -> list[dict]:
    rows = geo.read_csv_rows(path)
    if not rows:
        raise DataError(f"{path.name}에 행이 없습니다.")
    fields = list(rows[0])
    col = {k: geo.pick_field(fields, F[f"school_{k}"]) for k in
           ("id", "name", "level", "founding", "type", "branch", "status", "lat", "lon", "office", "address")}
    for key in ("id", "name"):
        if col[key] is None:
            raise DataError(f"{path.name}에서 학교 {key} 열을 찾지 못했습니다. 있는 열: {', '.join(fields)}")
    out, bad_coords, statuses = [], 0, {}
    for row in rows:
        name = row.get(col["name"], "")
        level = level_of(row.get(col["level"]) if col["level"] else None, name)
        if level is None:
            continue   # 특수학교·유치원 등은 쓰지 않는다
        lat = lon = None
        if col["lat"] and col["lon"]:
            try:
                lat, lon = float(row[col["lat"]]), float(row[col["lon"]])
                if not geo.in_korea(lon, lat):
                    lat = lon = None
                    bad_coords += 1
            except ValueError:
                lat = lon = None
        status = row.get(col["status"], "") if col["status"] else ""
        statuses[status] = statuses.get(status, 0) + 1
        out.append({"id": row[col["id"]], "name": name, "level": level,
                    "founding": row.get(col["founding"], "") if col["founding"] else "",
                    "school_type": row.get(col["type"], "") if col["type"] else "",
                    "branch": row.get(col["branch"], "") if col["branch"] else "",
                    "status": status, "open": 1 if is_open(status) else 0, "lat": lat, "lon": lon,
                    "office": row.get(col["office"], "") if col["office"] else "",
                    "address": row.get(col["address"], "") if col["address"] else ""})
    if not out:
        raise DataError(f"{path.name}에서 초·중·고 학교를 하나도 읽지 못했습니다(학교급 열 확인).")
    if bad_coords > len(out) / 2:
        raise DataError(f"{path.name}의 좌표 대부분이 경위도가 아닙니다(경도 {col['lon']}, 위도 {col['lat']}). 열을 확인하세요.")
    if col["status"]:
        log(f"  운영 상태 값 분포(폐교·휴교 글자가 든 것은 제외): {dict(sorted(statuses.items(), key=lambda kv: -kv[1])[:8])}")
    else:
        log("  학교 위치 파일에 운영 상태 열이 없어 모든 학교를 운영 중으로 봅니다.")
    return out


def load_zone_files(raw: Path, args, log):
    """종류별 구역 목록. 각 구역: {kind, raw_id, name, office, polygons, schools(DBF에 학교 ID가 있으면)}."""
    zones, missing = [], []
    for kind, keywords in KIND_KEYWORDS.items():
        forced = (args.files or {}).get(kind)
        paths = [Path(forced)] if forced else geo.find_files(raw, keywords, (".zip", ".shp"))
        if not paths:
            missing.append(kind)
            continue
        for path in paths:
            for part in geo.shape_sets(path):
                projection = geo.projection_from_prj(part["prj"].decode("ascii", "ignore") if part["prj"] else None,
                                                     args.epsg)
                records = geo.read_shp(part["shp"])
                if part["dbf"] is None:
                    raise DataError(f"{path.name}({part['name']})에 .dbf가 없어 구역 이름·ID를 읽을 수 없습니다.")
                hint = part["cpg"].decode("ascii", "ignore") if part["cpg"] else None
                fields, rows = geo.read_dbf(part["dbf"], hint)
                if len(rows) != len(records):
                    raise DataError(f"{part['name']}: 도형 {len(records)}개와 속성 {len(rows)}행이 맞지 않습니다.")
                id_col = geo.pick_field(fields, F["zone_id"], args.id_field)
                name_col = geo.pick_field(fields, F["zone_name"], args.name_field)
                if id_col is None and name_col is None:
                    raise DataError(f"{part['name']}에서 학구 ID·이름 열을 찾지 못했습니다. 있는 열: {', '.join(fields)}"
                                    " (--id-field, --name-field로 지정)")
                office_col = geo.pick_field(fields, F["zone_office"])
                school_col = geo.pick_field(fields, F["zone_school"])
                log(f"  {kind}: {part['name']} 도형 {len(records)}개, 좌표계 {projection.label}, "
                    f"ID열 {id_col}, 이름열 {name_col}")
                for index, (polygons, row) in enumerate(zip(records, rows, strict=True)):
                    if not polygons:
                        continue
                    converted = []
                    for polygon in polygons:
                        rings = []
                        for ring in polygon:
                            pts = [projection.to_wgs84(x, y) for x, y in ring]
                            rings.append(geo.simplify_ring(pts, SIMPLIFY_M))
                        converted.append(rings)
                    xs = [x for poly in converted for ring in poly for x, _ in ring]
                    ys = [y for poly in converted for ring in poly for _, y in ring]
                    if not (geo.in_korea(min(xs), min(ys)) and geo.in_korea(max(xs), max(ys))):
                        raise DataError(f"{part['name']}: 좌표를 WGS84로 바꾼 값이 한국 범위 밖입니다"
                                        f"(경도 {min(xs):.3f}~{max(xs):.3f}, 위도 {min(ys):.3f}~{max(ys):.3f}). "
                                        f"좌표계 {projection.label}가 맞는지 확인하고 --epsg로 지정해 보세요.")
                    raw_id = row.get(id_col, "") if id_col else ""
                    zones.append({"kind": kind, "raw_id": raw_id or row.get(name_col, "") or f"{part['name']}#{index}",
                                  "name": row.get(name_col, "") if name_col else raw_id,
                                  "office": row.get(office_col, "") if office_col else "", "polygons": converted,
                                  "box": (min(xs), min(ys), max(xs), max(ys)),
                                  "school": row.get(school_col, "") if school_col else ""})
    if len(missing) == len(KIND_KEYWORDS):
        raise DataError(f"{raw} 에서 구역(SHP) 파일을 하나도 찾지 못했습니다.")
    for kind in missing:
        log(f"  주의: {kind} 파일이 없습니다."
            + (" 초등학교는 '가까운 학교'로 보여 주고 통학구역이라고 말하지 않습니다(설계 0-2 대체 경로)." if kind == "초등통학구역" else ""))
    return zones, missing


KIND_OF_LEVEL = {"초": ("초등통학구역",), "중": ("중학교군",), "고": ("고교학교군", "고교비평준화")}


def assemble(raw: Path, args, log):
    """원본 → (zone 행, zone_school 행, school 행, 메모)."""
    overrides = args.files or {}
    schools = load_schools(find_one(raw, SCHOOL_CSV_KEYWORDS, "초중등학교위치(CSV)", overrides), log)
    by_id = {s["id"]: s for s in schools}
    zones, missing = load_zone_files(raw, args, log)
    id_of = {}
    zone_rows = []
    for zone in zones:
        zone["id"] = f"{zone['kind']}:{zone['raw_id']}"
        id_of.setdefault(zone["raw_id"], []).append(zone)
        zone_rows.append(zone)
    link_path = find_one(raw, LINK_CSV_KEYWORDS, "학교학구도연계정보(CSV)", overrides, required=False)
    members, unknown_zone = set(), 0
    if link_path:
        link_rows = geo.read_csv_rows(link_path)
        fields = list(link_rows[0]) if link_rows else []
        zcol, scol = need(fields, "link_zone", link_path.name), need(fields, "link_school", link_path.name)
        for row in link_rows:
            candidates = id_of.get(row[zcol], [])
            school = by_id.get(row[scol])
            if not candidates:
                unknown_zone += 1
                continue
            if school:
                allowed = KIND_OF_LEVEL[school["level"]]
                candidates = [z for z in candidates if z["kind"] in allowed] or []
            for zone in candidates[:2]:
                members.add((zone["id"], row[scol]))
    else:
        log("  주의: 학교학구도연계정보 CSV가 없습니다. SHP 속성의 학교 ID 열만 씁니다.")
    for zone in zone_rows:   # SHP 속성에 학교 ID가 있으면 더한다
        if zone["school"]:
            members.add((zone["id"], zone["school"]))
    if unknown_zone:
        log(f"  연계정보 중 구역을 찾지 못한 행 {unknown_zone}개(구역 ID가 SHP와 다름)")
    members = {(z, s) for z, s in members if s in by_id}
    if not members:
        raise DataError("학교와 구역을 잇는 행이 하나도 없습니다. 학교학구도연계정보 CSV의 학구ID와 SHP의 학구 ID 열이 같은 값인지 확인하세요"
                        "(--id-field로 SHP 열 지정).")
    return zone_rows, sorted(members), schools, missing


def read_basics(cache_path: Path) -> dict[str, dict]:
    """미리 받아 둔 학교알리미 기본정보({코드: payload}). 없으면 빈 dict."""
    if not cache_path.exists():
        return {}
    db = sqlite3.connect(cache_path)
    try:
        rows = db.execute("SELECT school_code, payload_json FROM school_facts").fetchall()
    except sqlite3.Error:
        return {}
    finally:
        db.close()
    return {code: json.loads(payload) for code, payload in rows if json.loads(payload).get("name")}


def write_db(path: Path, zones, members, schools, links, meta):
    db = sqlite3.connect(path)
    for statement in SCHEMA:
        db.execute(statement)
    db.executemany("INSERT INTO zone VALUES (?,?,?,?,?,?,?,?,?)",
                   [(z["id"], z["kind"], z["name"], z["office"], *z["box"], encode_geom(z["polygons"])) for z in zones])
    db.executemany("INSERT INTO zone_school VALUES (?,?)", members)
    db.executemany("INSERT INTO school VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   [(s["id"], s["name"], s["level"], s["founding"], s["school_type"], s["branch"], s["status"], s["open"],
                     s["lat"], s["lon"], s["office"], s["address"]) for s in schools])
    db.executemany("INSERT INTO school_link VALUES (?,?,?)", [(sid, code, how) for sid, (code, how) in links.items()])
    db.executemany("INSERT INTO meta VALUES (?,?)", [(k, str(v)) for k, v in meta.items()])
    db.commit()
    db.close()


def check_samples(db_path: Path, samples_path: Path, log) -> list[str]:
    problems = []
    if not samples_path.exists():
        log(f"  표본 파일({samples_path.name})이 없어 표본 좌표 검사를 건너뜁니다.")
        return problems
    samples = json.loads(samples_path.read_text(encoding="utf-8")).get("samples", [])
    if not samples:
        log("  표본 좌표가 0개라 표본 검사를 하지 않았습니다(tests/fixtures/school_zone_samples.json에 채우면 검사합니다).")
    db = ZoneDB(db_path)
    for sample in samples:
        found = db.zones_at(sample["lon"], sample["lat"])
        if "elementary" in sample:
            zone = found.get("초등통학구역")
            names = sorted(s["name"] for s in db.zone_schools(zone["id"], "초")) if zone else []
            if names != sorted(sample["elementary"]):
                problems.append(f"표본 {sample['name']}: 초등 기대 {sample['elementary']} / 실제 {names}")
        if "middle_count" in sample:
            zone = found.get("중학교군")
            count = len(db.zone_schools(zone["id"], "중")) if zone else 0
            if count != sample["middle_count"]:
                problems.append(f"표본 {sample['name']}: 중학교군 학교 수 기대 {sample['middle_count']} / 실제 {count}")
        if "high" in sample:
            actual = ("비평준화" if "고교비평준화" in found else "평준화" if "고교학교군" in found else "없음")
            if actual != sample["high"]:
                problems.append(f"표본 {sample['name']}: 고교 기대 {sample['high']} / 실제 {actual}")
    db.db.close()
    return problems


def check_counts(out: Path, zone_count: int, school_count: int, accept: bool) -> list[str]:
    if accept or not out.exists():
        return []
    try:
        db = sqlite3.connect(f"{out.resolve().as_uri()}?mode=ro", uri=True)
        old_z = db.execute("SELECT COUNT(*) FROM zone").fetchone()[0]
        old_s = db.execute("SELECT COUNT(*) FROM school").fetchone()[0]
        db.close()
    except sqlite3.Error:
        return []
    problems = []
    for label, old, new in (("구역", old_z, zone_count), ("학교", old_s, school_count)):
        if old and abs(new - old) / old > COUNT_TOLERANCE:
            problems.append(f"{label} 수가 지난번 {old:,}개에서 {new:,}개로 ±5%를 넘게 달라졌습니다"
                            "(원본이 일부만 들었는지 확인. 맞다면 --accept-count-change).")
    return problems


def build(raw: Path, out: Path, args, log=print) -> dict:
    zone_rows, members, schools, missing = assemble(raw, args, log)
    by_id = {s["id"]: s for s in schools}
    # 학교알리미와 잇기(미리 받은 기본정보가 있을 때만)
    basics = read_basics(Path(args.cache))
    links, failed, rate = {}, [], None
    used = sorted({sid for _, sid in members if by_id[sid]["level"] in ("초", "중") and by_id[sid]["open"]})
    if basics:
        links, failed = link_schools([by_id[s] for s in used], basics)
        rate = len(links) / len(used) if used else 1.0
        log(f"  학교알리미와 이은 학교 {len(links):,}/{len(used):,} ({rate:.1%})")
        if failed:
            log(f"  못 이은 학교(앞 10곳): {', '.join(failed[:10])}")
    else:
        log("  학교알리미 기본정보를 아직 받지 않아 학교 연결은 하지 않았습니다(이 상태로도 학교 이름·구역은 보입니다). "
            "tools\\warm_school_facts.py를 돌린 뒤 이 스크립트를 다시 실행하면 학생 수 등이 이어집니다.")
    problems = []
    if rate is not None and rate < MIN_LINK_RATE:
        problems.append(f"학교알리미와 이어진 비율 {rate:.1%}가 98% 미만입니다(warm_school_facts.py를 전국 대상으로 다 돌렸는지 확인).")
    elementary = [z for z in zone_rows if z["kind"] == "초등통학구역"]
    attached = {zid for zid, sid in members if by_id[sid]["level"] == "초" and by_id[sid]["open"]}
    empty = [z for z in elementary if z["id"] not in attached]
    if len(empty) > args.max_empty_zones:
        problems.append(f"학교가 이어지지 않은 초등 통학구역 {len(empty)}개(예: {', '.join(z['name'] for z in empty[:5])}).")
    problems += check_counts(out, len(zone_rows), len(schools), args.accept_count_change)
    date = args.source_date or infer_date(raw)
    meta = {"source_date": date, "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "zones": len(zone_rows), "schools": len(schools), "zone_school_rows": len(members),
            "link_rate": "" if rate is None else f"{rate:.4f}", "missing_kinds": ",".join(missing)}
    out.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(suffix=".sqlite3", dir=out.parent)
    os.close(handle)
    temp = Path(temp_name)
    try:
        temp.unlink()
        write_db(temp, zone_rows, members, schools, links, meta)
        problems += check_samples(temp, Path(args.samples), log)
        if problems:
            raise BuildError("검사에서 어긋난 것이 있어 기존 파일을 바꾸지 않았습니다.\n- " + "\n- ".join(problems))
        os.replace(temp, out)
    finally:
        if temp.exists():
            temp.unlink()
    return meta


def infer_date(raw: Path) -> str:
    """파일 이름의 8자리 날짜(예: 20260920) 가운데 가장 늦은 것. 없으면 오늘."""
    dates = []
    for path in raw.rglob("*"):
        for match in re.findall(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?([0-3]\d)", path.name):
            dates.append("-".join(match))
    return max(dates) if dates else datetime.now(UTC).date().isoformat()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--raw", default=str(DEFAULT_RAW), help="원본 파일 폴더")
    parser.add_argument("--out", default=os.getenv("HOMEFIT_SCHOOL_ZONES_PATH") or str(DEFAULT_OUT))
    parser.add_argument("--epsg", type=int, default=None, help=".prj를 못 읽을 때 좌표계(5186·5179·5181·5174 등)")
    parser.add_argument("--id-field", default=None, help="SHP의 학구 ID 열 이름")
    parser.add_argument("--name-field", default=None, help="SHP의 학구 이름 열 이름")
    parser.add_argument("--source-date", default=None, help="자료 기준일 YYYY-MM-DD(없으면 파일 이름에서 찾음)")
    parser.add_argument("--cache", default=str(DEFAULT_CACHE), help="학교알리미 기본정보가 든 public.sqlite3")
    parser.add_argument("--samples", default=str(DEFAULT_SAMPLES))
    parser.add_argument("--accept-count-change", action="store_true", help="구역·학교 수가 ±5% 넘게 달라져도 받아들인다")
    parser.add_argument("--max-empty-zones", type=int, default=0, help="학교가 없는 초등 통학구역을 몇 개까지 봐줄지")
    parser.add_argument("--map", action="append", default=[], metavar="종류=경로",
                        help="파일 이름으로 못 찾을 때 지정. 종류: 초등통학구역 중학교군 고교학교군 고교비평준화 "
                             "초중등학교위치(CSV) 학교학구도연계정보(CSV)")
    args = parser.parse_args(argv)
    args.files = {}
    for item in args.map:
        key, _, value = item.partition("=")
        args.files[key.strip()] = value.strip()
    return args


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    raw, out = Path(args.raw), Path(args.out)
    if not raw.is_dir():
        print(f"원본 폴더가 없습니다: {raw}\n학구도 파일을 내려받아 그 폴더에 넣으세요(builder/server_changes.md v0.5.0 장).")
        return 1
    try:
        print(f"가공 시작: {raw}")
        meta = build(raw, out, args)
    except (DataError, BuildError) as error:
        print(f"\n중단: {error}")
        return 1
    print(f"\n완료: {out}\n  구역 {meta['zones']:,}개 · 학교 {meta['schools']:,}곳 · 기준일 {meta['source_date']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
