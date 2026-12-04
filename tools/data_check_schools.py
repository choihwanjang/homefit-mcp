"""가공된 학교 자료를 점검한다(인터넷 호출 없음).

    .venv\\Scripts\\python tools\\data_check_schools.py
    .venv\\Scripts\\python tools\\data_check_schools.py --at 127.2593,36.5120     # 이 좌표의 통학구역·학교와 학교알리미 값 보기

보여 주는 것: 자료 기준일과 개수, 학교알리미와 이어진 비율, 이어진 학교 중 공시 값(학생 수 등)이 받아져 있는 비율,
학교가 이어지지 않은 초등 통학구역, 표본 좌표 검사 결과.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_school_zones import DEFAULT_CACHE, DEFAULT_OUT, DEFAULT_SAMPLES, check_samples

from homefit.schools import ZoneDB, data_age_months


def facts_coverage(cache_path: Path, db: ZoneDB):
    if not cache_path.exists():
        return None
    con = sqlite3.connect(cache_path)
    try:
        have = {row[0] for row in con.execute("SELECT school_code FROM school_facts")}
    except sqlite3.Error:
        return None
    finally:
        con.close()
    used = {sid for members in db.members.values() for sid in members
            if sid in db.schools and db.schools[sid]["open"] and db.schools[sid]["level"] in ("초", "중")}
    return len(used), sum(1 for sid in used if db.code_of(sid) in have)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=os.getenv("HOMEFIT_SCHOOL_ZONES_PATH") or str(DEFAULT_OUT))
    parser.add_argument("--cache", default=str(DEFAULT_CACHE))
    parser.add_argument("--samples", default=str(DEFAULT_SAMPLES))
    parser.add_argument("--at", default=None, help="경도,위도")
    args = parser.parse_args()
    path = Path(args.db)
    if not path.exists():
        print(f"통학구역 자료가 없습니다: {path}\n먼저 tools\\build_school_zones.py를 실행하세요.")
        return 1
    db = ZoneDB(path)
    age = data_age_months(db.meta.get("source_date"))
    print(f"기준일 {db.meta.get('source_date')}" + (f" ({age}개월 전{', 오래됨' if age and age > 13 else ''})" if age is not None else ""))
    kinds = {}
    for zone in db.zones:
        kinds[zone["kind"]] = kinds.get(zone["kind"], 0) + 1
    print(f"구역 {len(db.zones):,}개 {kinds} · 학교 {len(db.schools):,}곳 · 연계 {sum(len(v) for v in db.members.values()):,}행")
    if not db.has_zone("초등통학구역"):
        print("주의: 초등 통학구역이 없습니다. 초등은 가까운 학교로만 보입니다.")
    empty = [z for z in db.zones if z["kind"] == "초등통학구역" and not db.zone_schools(z["id"], "초")]
    print(f"학교가 없는 초등 통학구역: {len(empty)}개" + (f" (예: {', '.join(z['name'] for z in empty[:5])})" if empty else ""))
    print(f"학교알리미와 이어진 학교: {len(db.links):,}곳 (메타 비율 {db.meta.get('link_rate') or '연결 안 함'})")
    coverage = facts_coverage(Path(args.cache), db)
    if coverage:
        print(f"학교알리미 공시 값이 받아져 있는 학교: {coverage[1]:,}/{coverage[0]:,}")
    else:
        print("학교알리미 공시 값을 아직 받지 않았습니다(tools\\warm_school_facts.py).")
    problems = check_samples(path, Path(args.samples), print)
    print("표본 검사: " + ("어긋남 없음" if not problems else "\n  " + "\n  ".join(problems)))
    if args.at:
        lon, lat = (float(v) for v in args.at.split(","))
        for kind, zone in db.zones_at(lon, lat).items():
            names = [s["name"] for s in db.zone_schools(zone["id"])]
            print(f"  {kind}: {zone['name']} -> {names[:8]}{' ...' if len(names) > 8 else ''}")
        near = db.nearest("초", lon, lat)
        print(f"  가장 가까운 초등학교: {near['name'] + ' ' + str(near['distance_m']) + 'm' if near else '1.5km 안에 없음'}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
