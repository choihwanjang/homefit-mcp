"""(pytest 테스트가 아니라 점검 스크립트) 디스크 캐시에 받아 둔 실거래 단지 이름 가운데 '입주 자격이 필요한 임대'로 걸러지는
이름을 모아 보여 준다. 일반 단지인데 잘못 걸린 이름이 있으면 market.RESTRICTED_EXCEPT에 (공백을 뺀 꼴로) 넣는다.

    .venv\\Scripts\\python tests\\data_check_restricted.py [캐시 파일 경로]

외부 호출 없음. 캐시가 비어 있으면 아무것도 나오지 않는다.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from homefit.market import restricted_kind

NAME_FIELDS = ("aptNm", "offiNm", "mhouseNm")


def main():
    path = Path(sys.argv[1] if len(sys.argv) > 1 else os.getenv("HOMEFIT_CACHE_PATH", PROJECT_DIR / ".cache" / "public.sqlite3"))
    if not path.exists():
        print(f"캐시 파일이 없어요: {path}")
        return
    names, total = Counter(), 0
    with sqlite3.connect(path) as db:
        for (payload,) in db.execute("SELECT payload FROM responses"):
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            for item in (data.get("items") or []) if isinstance(data, dict) else []:
                for field in NAME_FIELDS:
                    if item.get(field):
                        total += 1
                        names[str(item[field]).strip()] += 1
    flagged = {n: c for n, c in names.items() if restricted_kind(n)}
    print(f"단지 이름 {len(names)}종(계약 {total}건) 중 제한 임대로 걸린 것 {len(flagged)}종")
    for name, count in sorted(flagged.items(), key=lambda kv: -kv[1])[:400]:
        print(f"  {count:4d}  {name}  -> {restricted_kind(name)}")
    print("일반 단지가 섞여 있으면 그 이름(공백 제거)을 market.RESTRICTED_EXCEPT에 넣으세요.")


if __name__ == "__main__":
    main()
