"""학교알리미 공시 값을 시군구마다 미리 받아 디스크 캐시(public.sqlite3의 school_facts 표)에 넣는다. 무료이고 호출 한도가 없다.

    .venv\\Scripts\\python tools\\warm_school_facts.py --dry-run            # 호출 없이 횟수만 센다
    .venv\\Scripts\\python tools\\warm_school_facts.py                      # 전국(약 1,300회, 한 번에 4개씩, 10분 안팎)
    .venv\\Scripts\\python tools\\warm_school_facts.py --sido 서울 --limit 20

- SCHOOLINFO_API_KEY는 .env에서 읽는다(화면에 출력하지 않는다). 없으면 이유를 알리고 멈춘다.
- 시군구 252곳 x 학교급(초·중)마다 기본정보·학급 학생 수(·초등은 돌봄교실)를 받는다. 올해 공시가 아직 없으면 지난해 값을 쓰고 연도를 남긴다.
- 이미 미리 받은 시군구·학교급은 건너뛴다(--refresh로 다시 받는다). 받은 값은 200일 동안 서버가 그대로 쓴다.
- 인증 오류가 나면 키 활성화를 기다려야 할 수 있다. 첫 호출에서 멈추고 오류 코드를 알린다.
- 해마다 5월 말(4월 공시 뒤)과 10월 말(9월 공시 뒤)에 --refresh로 다시 돌린다.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from homefit.aio import gather_limited
from homefit.cache import PublicCache
from homefit.kakao import MapError
from homefit.market import sido_short
from homefit.regions import load_table
from homefit.schoolinfo import APIS_BY_LEVEL, SchoolInfo, store_level

PARALLEL = 4


def load_env():
    env = PROJECT_DIR / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def pending(cache, regions, levels, refresh: bool):
    jobs = []
    for row in regions:
        for level in levels:
            marker = cache.facts_marker(row["code"], level)
            if refresh or not marker or marker["source"] != "warm":
                jobs.append((row["code"], level))
    return jobs


async def run(args) -> int:
    load_env()
    cache = PublicCache(Path(os.getenv("HOMEFIT_CACHE_PATH", str(PROJECT_DIR / ".cache" / "public.sqlite3"))))
    regions = [r for r in load_table() if not args.sido or sido_short(r["sido"]) == args.sido]
    levels = [lv for lv in args.levels.split(",") if lv in APIS_BY_LEVEL]
    jobs = pending(cache, regions, levels, args.refresh)
    if args.limit:
        jobs = jobs[: args.limit]
    calls = sum(len(APIS_BY_LEVEL[level]) for _, level in jobs)
    print(f"받을 (시군구, 학교급) {len(jobs)}건 · 예상 호출 {calls}회 (공시 연도 대체 호출이 더 들 수 있음)")
    if args.dry_run or not jobs:
        return 0
    key = os.getenv("SCHOOLINFO_API_KEY", "")
    if not key:
        print("SCHOOLINFO_API_KEY가 없습니다. 학교알리미 인증키를 .env에 넣은 뒤 다시 실행하세요.")
        return 1
    done, schools, failed = 0, 0, []
    async with SchoolInfo(key, cache, max_calls=calls * 2 + 50, year=args.year) as info:
        async def one(code, level):
            nonlocal done, schools
            rows_by_api, year = await info.fetch_level(code, level)
            merged = store_level(cache, code, level, rows_by_api, year, "warm")
            done += 1
            schools += len(merged)
            if done % 25 == 0:
                print(f"  {done}/{len(jobs)} 완료 (학교 {schools:,}곳)")

        async def guarded(code, level):
            try:
                await one(code, level)
            except MapError as error:
                if error.code in ("SCHOOLINFO_ERROR", "SCHOOLINFO_CALL_BUDGET"):
                    raise
                failed.append(f"{code}/{level}:{error.code}")

        try:
            await gather_limited([lambda c=c, lv=lv: guarded(c, lv) for c, lv in jobs], PARALLEL)
        except MapError as error:
            print(f"\n중단: {error.message} {error.details}\n"
                  "인증키를 막 발급받았다면 활성화까지 기다려야 할 수 있습니다. 받은 만큼은 저장돼 있어 다시 돌리면 이어집니다.")
            return 1
    print(f"\n완료: {done}/{len(jobs)}건, 학교 {schools:,}곳 저장" + (f", 실패 {len(failed)}건 {failed[:5]}" if failed else ""))
    print("다음: tools\\build_school_zones.py를 다시 실행하면 학구도 학교와 학교알리미 학교가 이어집니다.")
    return 1 if failed else 0


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="호출하지 않고 횟수만 센다")
    parser.add_argument("--sido", default="", help="시도 줄임말(예: 서울, 경기). 비우면 전체")
    parser.add_argument("--levels", default="초,중", help="쉼표로 나눈 학교급(초,중)")
    parser.add_argument("--limit", type=int, default=0, help="이번에 받을 (시군구, 학교급) 수 제한(0 = 제한 없음)")
    parser.add_argument("--refresh", action="store_true", help="이미 받은 곳도 다시 받는다")
    parser.add_argument("--year", type=int, default=None, help="공시 연도(기본: 올해, 없으면 지난해)")
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
