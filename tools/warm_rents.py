"""실거래 미리 데우기: 시군구 × 주택 유형 × 최근 3개월의 전월세 응답을 디스크 캐시에 미리 넣는다.

기본으로는 아무것도 돌지 않는다(서버가 자동으로 부르지 않는다). 배포 직후나 새벽에 한 번 사람이 돌릴 때만 쓴다.
공공 API 호출이 든다(계정의 하루 한도가 있다). 그래서 --dry-run으로 호출 수를 먼저 보고, --limit으로 나눠 돌린다.
이미 캐시에 있는 (최근 달은 하루 안, 오래된 달은 30일 안) 항목은 건너뛰므로 같은 날 다시 돌려도 호출이 늘지 않는다.

    .venv\\Scripts\\python tools\\warm_rents.py --dry-run
    .venv\\Scripts\\python tools\\warm_rents.py --limit 200 --regions 수도권

DATA_GO_KR_SERVICE_KEY는 .env에서 읽는다(출력하지 않는다).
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
from homefit.conditions import recent_months
from homefit.market import sido_short
from homefit.public_data import RENT_SERVICES, PublicData
from homefit.regions import load_table

METRO = {"서울", "경기", "인천"}
CITIES = {"부산", "대구", "광주", "전남광주", "대전", "울산", "세종"}


def load_env():
    env = PROJECT_DIR / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def plan_calls(scope: str = "all", types: list[str] | None = None, months: list[str] | None = None) -> list[tuple[str, str, str]]:
    """받을 (시군구 코드, 주택 유형, 달) 목록. scope: 수도권(서울·경기·인천) / 광역시 / all(둘 다)."""
    types = types or list(RENT_SERVICES)
    months = months or recent_months()
    allowed = {"수도권": METRO, "광역시": CITIES}.get(scope, METRO | CITIES)
    return [(row["code"], house_type, month) for row in load_table() if sido_short(row["sido"]) in allowed
            for house_type in types for month in months]


def uncached(calls, cache):
    """이미 보관 기간 안인 응답은 뺀다."""
    from homefit.public_data import rent_ttl
    out = []
    for code, house_type, month in calls:
        path = RENT_SERVICES[house_type][0]
        cached = cache.get(f"/1613000/{path}", {"LAWD_CD": code, "DEAL_YMD": month})
        if cached is None or (rent_ttl(month)[1] and PublicData.age_seconds(cached) > rent_ttl(month)[0]):
            out.append((code, house_type, month))
    return out


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, default=0, help="이번 실행에서 부를 최대 횟수(0이면 제한 없음)")
    parser.add_argument("--regions", default="all", choices=["all", "수도권", "광역시"], help="받을 지역 범위")
    parser.add_argument("--types", default=",".join(RENT_SERVICES), help="쉼표로 나눈 주택 유형(기본: 전부)")
    parser.add_argument("--dry-run", action="store_true", help="호출하지 않고 받을 목록의 개수만 센다")
    args = parser.parse_args()
    load_env()
    types = [t for t in args.types.split(",") if t in RENT_SERVICES]
    calls = plan_calls(args.regions, types)
    if args.dry_run:
        print(f"받을 수 있는 (시군구, 유형, 달): {len(calls)}건(쪽 나눔이 있으면 호출은 더 든다)")
        return
    cache = PublicCache(Path(os.getenv("HOMEFIT_CACHE_PATH", str(PROJECT_DIR / ".cache" / "public.sqlite3"))))
    todo = uncached(calls, cache)
    if args.limit:
        todo = todo[: args.limit]
    print(f"캐시에 없어 받을 것: {len(todo)}건 (전체 {len(calls)}건)")
    done = 0
    async with PublicData(os.getenv("DATA_GO_KR_SERVICE_KEY", ""), cache, max_calls=max(len(todo) * 3, 10)) as public:
        async def one(job):
            nonlocal done
            code, house_type, month = job
            try:
                await public.rents(house_type, code, month)
                done += 1
            except Exception as error:  # noqa: BLE001  한 건 실패로 멈추지 않고 알린 뒤 이어 간다
                print(f"  실패 {code} {house_type} {month}: {type(error).__name__}")
        await gather_limited([lambda job=job: one(job) for job in todo], 4)
    print(f"받은 것 {done}건.")


if __name__ == "__main__":
    asyncio.run(main())
