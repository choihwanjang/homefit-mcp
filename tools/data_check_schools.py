"""가공된 학교 자료를 점검한다. 기본은 인터넷 호출이 없다.

    .venv\\Scripts\\python tools\\data_check_schools.py
    .venv\\Scripts\\python tools\\data_check_schools.py --at 127.2593,36.5120     # 이 좌표의 통학구역·학교 보기
    .venv\\Scripts\\python tools\\data_check_schools.py --link                    # 학교알리미와 이어지는지(전국 시군구 목록을 받는다)

보여 주는 것: 자료 기준일과 개수, 학교가 이어지지 않은 초등 통학구역, 표본 좌표 검사 결과.

--link: 학교알리미에서 전국 시군구 x 학교급 목록을 받아(약 1,300번, 몇 초, 7일 보관) 서버가 검색할 때 쓰는 규칙(src/homefit/schoollink.py)으로
학구도 학교를 이어 보고 적는다: 전체 비율, 90% 아래인 시군구, 못 이은 학교 목록, 시군구 표에서 읽지 못한 주소의 시도·시군구 이름.
경고만 한다(끝남 코드 0). --strict를 주면 전체 비율이 98% 아래일 때 1이다. 한 지역이 통째로 낮으면 학교 문제가 아니라
시군구 표(src/homefit/data/sigungu.json)·코드 문제일 가능성이 크다.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections import Counter
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_school_zones import DEFAULT_OUT, DEFAULT_SAMPLES, check_samples

from homefit.aio import gather_limited
from homefit.cache import PublicCache
from homefit.market import sido_short
from homefit.regions import code_from_address, load_table
from homefit.schoolinfo import SchoolInfo
from homefit.schoollink import match
from homefit.schools import ZoneDB, data_age_months

DEFAULT_CACHE = PROJECT_DIR / ".cache" / "public.sqlite3"
LEVELS = ("초", "중")
LOW_REGION_RATE = 0.90
MIN_LINK_RATE = 0.98
PARALLEL = 8


class NoBreaker:
    """점검 도구는 몇 번 실패해도 멈추지 않고 끝까지 받아 본다(서버의 차단 장치를 쓰지 않는다)."""

    def blocked(self):
        return False

    def failure(self):
        pass

    success = block = failure


def load_env():
    env = PROJECT_DIR / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def used_schools(db: ZoneDB) -> list[dict]:
    """통학구역·학교군에 든 운영 중인 초·중학교."""
    ids = {sid for members in db.members.values() for sid in members}
    return [db.schools[sid] for sid in sorted(ids) if sid in db.schools and db.schools[sid]["open"]
            and db.schools[sid]["level"] in LEVELS]


def candidate_regions(school: dict, table: list[dict]) -> tuple[str | None, list[str]]:
    """(주소에서 읽은 시군구 코드, 이 학교를 찾아볼 시군구 코드들). 주소를 못 읽으면 같은 시도에서 이름이 앞부분만 맞는 시군구를 본다
    (구가 빠진 화성시처럼), 그래도 없으면 그 시도 전체를 본다."""
    own = code_from_address(school.get("address"))
    if own:
        return own, [own]
    tokens = str(school.get("address") or "").split()
    if len(tokens) < 2:
        return None, []
    sido = sido_short(tokens[0])
    same_sido = [row for row in table if sido_short(row["sido"]) == sido]
    named = [row for row in same_sido if str(row["sigungu"]).split()[0] == tokens[1]]
    # 이름이 옛 이름이면(인천 서구·중구·동구) 그 시도의 모든 시군구를 본다. 서버는 동네의 시군구 코드로 찾으므로 같은 학교가 이어진다.
    return None, [str(row["code"]) for row in (named or same_sido)]


async def link_check(db: ZoneDB, info: SchoolInfo, table: list[dict] | None = None) -> dict:
    """서버와 같은 규칙으로 학구도 학교를 이어 본다. 반환: 전체·시군구별 수, 못 이은 학교, 읽지 못한 주소 이름, 받지 못한 목록."""
    table = table if table is not None else load_table()
    schools = used_schools(db)
    plans = [(school, *candidate_regions(school, table)) for school in schools]
    needed = sorted({(region, school["level"]) for school, _, regions in plans for region in regions})
    fetched: dict[tuple[str, str], tuple[dict, str]] = {}

    async def fetch(region, level):
        fetched[(region, level)] = await info.region_rows(region, level)

    await gather_limited([lambda r=r, lv=lv: fetch(r, lv) for r, lv in needed], PARALLEL)
    by_region: dict[str, list[int]] = {}
    unlinked, unknown_names = [], Counter()
    for school, own, regions in plans:
        key = own or "미확인"
        counts = by_region.setdefault(key, [0, 0])
        counts[0] += 1
        found = None
        for region in regions:
            rows, _state = fetched[(region, school["level"])]
            found = match(school, rows, own=region == own) if rows else None
            if found:
                break
        if found:
            counts[1] += 1
            continue
        tokens = str(school.get("address") or "").split()
        if not own:
            unknown_names[" ".join(tokens[:2]) or "(주소 없음)"] += 1
        unlinked.append(school)
    failed = sorted(f"{region}/{level}" for (region, level), (_, state) in fetched.items() if state == "failed")
    return {"total": len(schools), "linked": len(schools) - len(unlinked), "by_region": by_region, "unlinked": unlinked,
            "unknown_names": unknown_names, "failed": failed, "calls": info.calls}


def print_link_report(result: dict, table: list[dict]) -> float:
    names = {str(row["code"]): f"{row['sido']} {row['sigungu']}" for row in table}
    total, linked = result["total"], result["linked"]
    rate = linked / total if total else 1.0
    print(f"\n학교알리미와 이어진 학교: {linked:,}/{total:,} ({rate:.1%}) · 학교알리미 호출 {result['calls']}번")
    low = sorted(((counts[1] / counts[0], key, counts) for key, counts in result["by_region"].items()
                  if counts[0] and counts[1] / counts[0] < LOW_REGION_RATE), key=lambda item: (item[0], item[1]))
    if low:
        print(f"시군구별 비율이 {LOW_REGION_RATE:.0%} 아래인 곳 {len(low)}곳(전체 비율 하나로는 안 보이는 문제):")
        for region_rate, key, counts in low:
            print(f"  {names.get(key, key)}({key}): {counts[1]}/{counts[0]} ({region_rate:.0%})")
    else:
        print(f"시군구별 비율이 {LOW_REGION_RATE:.0%} 아래인 곳: 없음")
    if result["unknown_names"]:
        print("시군구 표에서 주소를 읽지 못한 시도·시군구 이름(옛 이름이거나 표에 없는 구):")
        for name, count in result["unknown_names"].most_common(15):
            print(f"  {name}: {count}곳")
    if result["failed"]:
        print(f"학교알리미에서 받지 못한 시군구·학교급 {len(result['failed'])}건(다시 실행하면 이어서 받습니다): {result['failed'][:8]}")
    if result["unlinked"]:
        print(f"못 이은 학교 {len(result['unlinked'])}곳(앞 40곳. 학교알리미에 없는 새 학교인지, 다른 이름인지 사람이 판단):")
        for school in result["unlinked"][:40]:
            print(f"  {school['name']} · {school.get('office') or '교육청 미상'} · {str(school.get('address') or '')[:24]}")
    return rate


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=os.getenv("HOMEFIT_SCHOOL_ZONES_PATH") or str(DEFAULT_OUT))
    parser.add_argument("--samples", default=str(DEFAULT_SAMPLES))
    parser.add_argument("--at", default=None, help="경도,위도")
    parser.add_argument("--link", action="store_true", help="학교알리미와 이어지는지 점검(인터넷 호출)")
    parser.add_argument("--strict", action="store_true", help="--link에서 전체 비율이 98%% 아래면 끝남 코드 1")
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
    problems = check_samples(path, Path(args.samples), print)
    print("표본 검사: " + ("어긋남 없음" if not problems else "\n  " + "\n  ".join(problems)))
    if args.at:
        lon, lat = (float(v) for v in args.at.split(","))
        for kind, zone in db.zones_at(lon, lat).items():
            names = [s["name"] for s in db.zone_schools(zone["id"])]
            print(f"  {kind}: {zone['name']} -> {names[:8]}{' ...' if len(names) > 8 else ''}")
        near = db.nearest("초", lon, lat)
        print(f"  가장 가까운 초등학교: {near['name'] + ' ' + str(near['distance_m']) + 'm' if near else '1.5km 안에 없음'}")
    exit_code = 1 if problems else 0
    if args.link:
        load_env()
        key = os.getenv("SCHOOLINFO_API_KEY", "")
        if not key:
            print("\n--link에는 SCHOOLINFO_API_KEY가 필요합니다(.env).")
            return 1
        table = load_table()
        cache = PublicCache(Path(os.getenv("HOMEFIT_CACHE_PATH", str(DEFAULT_CACHE))))

        async def run():
            async with SchoolInfo(key, cache, max_calls=3000, breaker=NoBreaker()) as info:
                return await link_check(db, info, table)
        rate = print_link_report(asyncio.run(run()), table)
        if rate < MIN_LINK_RATE:
            print(f"\n경고: 전체 비율 {rate:.1%}가 98% 미만입니다. 위 시군구별 목록을 보세요(가공 결과는 막지 않습니다).")
            if args.strict:
                exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
