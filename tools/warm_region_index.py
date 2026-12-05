"""시군구 시세 색인 예열: 아직 색인에 없는 (시군구, 주택 유형, 달)을 공공 API에서 받아 색인을 채운다.

색인은 검색할 때도 받은 만큼 저절로 채워진다. 이 스크립트는 그것을 미리 하고 싶을 때만 쓴다.
공공 API 호출이 든다(하루 한도가 있다). 그래서 --limit(이번 실행에서 부를 최대 횟수)을 꼭 두고 조금씩 나눠 돌린다.

    .venv\\Scripts\\python tools\\warm_region_index.py --limit 60            # 60회까지, 안 받은 것부터
    .venv\\Scripts\\python tools\\warm_region_index.py --limit 30 --sido 서울 --types 아파트
    .venv\\Scripts\\python tools\\warm_region_index.py --dry-run             # 몇 건이 비었는지만 센다
    .venv\\Scripts\\python tools\\warm_region_index.py --codes 41593,41595,41597,28275   # 새로 표에 넣은 시군구만

받은 응답은 디스크 캐시(30일)에도 남아 같은 조건의 검색이 다시 부르지 않는다. DATA_GO_KR_SERVICE_KEY는 .env에서 읽는다(출력하지 않는다).
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from homefit.cache import PublicCache
from homefit.conditions import recent_months
from homefit.market import sido_short
from homefit.public_data import RENT_SERVICES, PublicData
from homefit.regions import load_table


def load_env():
    env = PROJECT_DIR / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, default=60, help="이번 실행에서 공공 API를 부를 최대 횟수(기본 60)")
    parser.add_argument("--types", default=",".join(RENT_SERVICES), help="쉼표로 나눈 주택 유형(기본: 전부)")
    parser.add_argument("--months", type=int, default=1, help="최근 몇 달까지(1~3, 기본 1)")
    parser.add_argument("--sido", default="", help="시도 줄임말(예: 서울, 경기). 비우면 전체")
    parser.add_argument("--codes", default="", help="쉼표로 나눈 시군구 코드. 주면 그 시군구만(표에 있는 것)")
    parser.add_argument("--dry-run", action="store_true", help="호출하지 않고 비어 있는 개수만 센다")
    args = parser.parse_args()
    load_env()
    cache = PublicCache(Path(os.getenv("HOMEFIT_CACHE_PATH", str(PROJECT_DIR / ".cache" / "public.sqlite3"))))
    codes = {c.strip() for c in args.codes.split(",") if c.strip()}
    types = [t for t in args.types.split(",") if t in RENT_SERVICES]
    months = recent_months()[-max(1, min(args.months, 3)):][::-1]
    todo = [(row["code"], house_type, month) for row in load_table()
            if (not args.sido or sido_short(row["sido"]) == args.sido) and (not codes or row["code"] in codes)
            for house_type in types for month in months if not cache.index_has(row["code"], house_type, month)]
    print(f"비어 있는 (시군구, 유형, 달): {len(todo)}건. 이번에 받을 수: {min(len(todo), args.limit)}건")
    if args.dry_run or not todo:
        return
    done = 0
    async with PublicData(os.getenv("DATA_GO_KR_SERVICE_KEY", ""), cache, max_calls=args.limit + 5) as public:
        for code, house_type, month in todo[: args.limit]:
            try:
                await public.rents(house_type, code, month)
                done += 1
            except Exception as error:  # noqa: BLE001  한 건 실패(한도·일시 오류)로 멈추지 않고 알린 뒤 이어 간다
                print(f"  실패 {code} {house_type} {month}: {type(error).__name__}")
                if "LIMIT" in str(error).upper():
                    break
    print(f"받은 것 {done}건. 다시 돌리면 남은 것부터 이어 받습니다.")


if __name__ == "__main__":
    asyncio.run(main())
