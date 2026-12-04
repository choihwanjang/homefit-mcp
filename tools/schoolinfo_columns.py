"""학교알리미 OpenAPI의 열 이름(COL_1 등)이 무슨 뜻인지 찾는 도우미. 졸업생 진로 줄을 켤 때 쓴다.

    .venv\\Scripts\\python tools\\schoolinfo_columns.py --xlsx docs\\schoolinfo\\OpenAPI_Output.xlsx --find 졸업
    .venv\\Scripts\\python tools\\schoolinfo_columns.py --probe 22 --level 중 --region 11680     # 호출 1회

--xlsx: 학교알리미 OpenAPI 안내 페이지에서 내려받은 OpenAPI_Output.xlsx에서 찾는 말이 든 행을 모두 보여 준다(apiType 번호와 열 이름·설명).
--probe: 한 시군구의 한 항목을 받아 첫 학교의 열 이름과 값을 보여 준다(어느 열이 졸업생 수인지 값으로 맞춰 볼 때).

뜻을 확인했으면 src/homefit/schoolinfo.py의 GRADUATE_SPEC을 채운다(합이 졸업생 수를 넘으면 서버가 그 줄을 내지 않으므로 틀린 뜻을 붙여도 숫자가 새지는 않지만,
이름을 잘못 붙이면 사실과 다른 글이 나가니 문서로 확인한 뒤 채운다).
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
import zipfile
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))


def xlsx_rows(path: Path):
    from defusedxml.ElementTree import fromstring
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as archive:
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = fromstring(archive.read("xl/sharedStrings.xml"))
            strings = ["".join(t.text or "" for t in si.iter(f"{ns}t")) for si in root.iter(f"{ns}si")]
        for name in sorted(n for n in archive.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml", n)):
            root = fromstring(archive.read(name))
            for row in root.iter(f"{ns}row"):
                cells = []
                for cell in row.iter(f"{ns}c"):
                    value = cell.find(f"{ns}v")
                    text = ""
                    if cell.get("t") == "s" and value is not None and (value.text or "").isdigit():
                        text = strings[int(value.text)]
                    elif cell.get("t") == "inlineStr":
                        text = "".join(t.text or "" for t in cell.iter(f"{ns}t"))
                    elif value is not None:
                        text = value.text or ""
                    cells.append(text.strip())
                if any(cells):
                    yield name.rsplit("/", 1)[-1], cells


async def probe(args) -> int:
    import os

    from homefit.schoolinfo import LEVEL_CODES, SchoolInfo
    env = PROJECT_DIR / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    if not os.getenv("SCHOOLINFO_API_KEY"):
        print("SCHOOLINFO_API_KEY가 없습니다.")
        return 1
    async with SchoolInfo(os.getenv("SCHOOLINFO_API_KEY"), None, max_calls=3) as info:
        rows, status = await info.call(args.probe, args.year or info.year, args.region, args.level)
    print(f"apiType {args.probe} · 학교급 {args.level}({LEVEL_CODES[args.level]}) · 상태 {status} · 학교 {len(rows)}곳")
    for row in rows[:2]:
        print({k: v for k, v in row.items() if v not in ("", None)})
    return 0


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--xlsx")
    parser.add_argument("--find", default="졸업")
    parser.add_argument("--probe")
    parser.add_argument("--level", default="중", choices=["초", "중"])
    parser.add_argument("--region", default="11680")
    parser.add_argument("--year", type=int, default=None)
    args = parser.parse_args()
    if args.xlsx:
        shown = 0
        for sheet, cells in xlsx_rows(Path(args.xlsx)):
            if any(args.find in c for c in cells):
                print(f"[{sheet}] " + " | ".join(c for c in cells if c))
                shown += 1
        print(f"\n'{args.find}'가 든 행 {shown}개")
        return
    if args.probe:
        raise SystemExit(asyncio.run(probe(args)))
    parser.print_help()


if __name__ == "__main__":
    main()
