"""시군구 표(sigungu.json)가 현재 법정동 시군구를 빠뜨리지 않는지 지킨다.
표에 없는 시군구는 집 찾기 후보에서 통째로 빠지고(2026-12 화성시 3개 구·인천 서구가 그랬다) 학교 값도 이어지지 않는다."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_sigungu

from homefit import regions

FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "lawd_sigungu_checked.json").read_text(encoding="utf-8"))
LAWD_LINES = [
    "법정동코드\t법정동명\t폐지여부",
    "4100000000\t경기도\t존재",
    "4111000000\t경기도 수원시\t존재",              # 구가 따로 있는 시: 표에는 구만 둔다
    "4111100000\t경기도 수원시 장안구\t존재",
    "4111110100\t경기도 수원시 장안구 파장동\t존재",   # 읍면동 줄은 쓰지 않는다
    "4159000000\t경기도 화성시\t존재",
    "4159100000\t경기도 화성시 만세구\t존재",
    "4159700000\t경기도 화성시 동탄구\t존재",
    "4159300000\t경기도 화성시 효행구\t존재",
    "4182000000\t경기도 가평군\t존재",
    "2826000000\t인천광역시 서구\t폐지",              # 폐지된 줄은 쓰지 않는다
    "2827500000\t인천광역시 서해구\t존재",
]
LAWD_TEXT = "\n".join(LAWD_LINES)


def table_codes():
    return {row["code"] for row in regions.load_table()}


def test_every_checked_2026_sigungu_is_in_the_table_and_retired_codes_are_not():
    assert FIXTURE["checked"]
    missing = [item for item in FIXTURE["checked"] if item["code"] not in table_codes()]
    assert not missing, f"시군구 표에 없는 시군구: {missing}"
    assert not (set(FIXTURE["retired_without_data"]) & table_codes())


def test_table_rows_have_unique_codes_and_names_match_the_checked_list():
    rows = regions.load_table()
    assert len({row["code"] for row in rows}) == len(rows)
    by_code = {row["code"]: f"{row['sido']} {row['sigungu']}" for row in rows}
    for item in FIXTURE["checked"]:
        assert by_code[item["code"]] == item["name"]


def test_lawd_parser_keeps_only_current_sigungu_rows():
    found = build_sigungu.lawd_sigungu(LAWD_TEXT)
    assert found == {"41111": "경기도 수원시 장안구", "41591": "경기도 화성시 만세구", "41597": "경기도 화성시 동탄구",
                     "41593": "경기도 화성시 효행구", "41820": "경기도 가평군", "28275": "인천광역시 서해구"}


def test_a_sigungu_in_the_lawd_source_but_not_in_the_table_is_reported():
    lawd = build_sigungu.lawd_sigungu(LAWD_TEXT)
    gaps = build_sigungu.missing_from_table(lawd, {"41111", "41591", "41820", "28275"})
    assert gaps == {"41597": "경기도 화성시 동탄구", "41593": "경기도 화성시 효행구"}
    assert build_sigungu.missing_from_table(lawd, set(lawd)) == {}
