"""시군구 표(src/homefit/data/sigungu.json)를 만든다. 1회 실행(카카오 주소 검색 + 좌표→법정동 약 2회 x 시군구 수).

    .venv\\Scripts\\python tools\\build_sigungu.py [--areas 넓이표.csv] [--out 경로]

- 시군구 이름 목록은 아래 SEED(시도별, 일반구가 있는 시는 구 단위)다.
- 이 목록은 손으로 관리하므로 행정구역이 개편되면(2026: 화성시 4개 구, 인천 서구·중구·동구 개편) 빠진다. 표를 만든 뒤
  --lawd 법정동코드.txt(행정표준코드관리시스템 '법정동코드 전체자료')를 주면 그 원본에는 있는데 표에 없는 시군구를 알려 준다.
  국토부 실거래 API의 LAWD_CD는 이 5자리를 그대로 쓰므로 표에 없는 시군구는 집 찾기 후보에서 통째로 빠진다.
- 좌표와 법정동 코드(5자리)·시도·시군구 이름은 카카오가 돌려준 값을 그대로 쓴다(실행 중 역지오코딩과 같은 이름이 되도록).
- radius_km = sqrt(넓이 / pi). 넓이(km2)는 --areas(code,area_km2 CSV, 통계청 행정구역 넓이표에서 만든 것)가 있으면 그 값,
  없으면 아래 AREAS의 어림값, 그것도 없으면 종류별 기본값(AREA_DEFAULT)을 쓴다. 반지름은 '닿을 수 있는지' 판정의
  여유(경계 쪽 동네까지 포함)에만 쓰므로 어림값이어도 결과가 크게 달라지지 않는다. 항목마다 area_source를 남긴다.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "homefit" / "data" / "sigungu.json"

SEED = {
    "서울": "종로구 중구 용산구 성동구 광진구 동대문구 중랑구 성북구 강북구 도봉구 노원구 은평구 서대문구 마포구 양천구 강서구 구로구 금천구 영등포구 동작구 관악구 서초구 강남구 송파구 강동구",
    "부산": "중구 서구 동구 영도구 부산진구 동래구 남구 북구 해운대구 사하구 금정구 강서구 연제구 수영구 사상구 기장군",
    "대구": "중구 동구 서구 남구 북구 수성구 달서구 달성군 군위군",
    # 2026년 개편: 중구→영종구·제물포구, 동구→제물포구, 서구→서해구·검단구(옛 코드 28110·28140·28260은 실거래가 0건이다).
    "인천": "제물포구 영종구 미추홀구 연수구 남동구 부평구 계양구 서해구 검단구 강화군 옹진군",
    "광주": "동구 서구 남구 북구 광산구",
    "대전": "동구 중구 서구 유성구 대덕구",
    "울산": "중구 남구 동구 북구 울주군",
    "세종": "세종특별자치시",
    "경기": ("수원시장안구 수원시권선구 수원시팔달구 수원시영통구 성남시수정구 성남시중원구 성남시분당구 의정부시 "
             "안양시만안구 안양시동안구 부천시원미구 부천시소사구 부천시오정구 광명시 평택시 동두천시 안산시상록구 안산시단원구 "
             "고양시덕양구 고양시일산동구 고양시일산서구 과천시 구리시 남양주시 오산시 시흥시 군포시 의왕시 하남시 "
             "용인시처인구 용인시기흥구 용인시수지구 파주시 이천시 안성시 김포시 화성시만세구 화성시효행구 화성시병점구 화성시동탄구 광주시 양주시 포천시 여주시 "
             "연천군 가평군 양평군"),
    "강원": "춘천시 원주시 강릉시 동해시 태백시 속초시 삼척시 홍천군 횡성군 영월군 평창군 정선군 철원군 화천군 양구군 인제군 고성군 양양군",
    "충북": "청주시상당구 청주시서원구 청주시흥덕구 청주시청원구 충주시 제천시 보은군 옥천군 영동군 증평군 진천군 괴산군 음성군 단양군",
    "충남": ("천안시동남구 천안시서북구 공주시 보령시 아산시 서산시 논산시 계룡시 당진시 금산군 부여군 서천군 청양군 홍성군 "
             "예산군 태안군"),
    "전북": ("전주시완산구 전주시덕진구 군산시 익산시 정읍시 남원시 김제시 완주군 진안군 무주군 장수군 임실군 순창군 고창군 부안군"),
    "전남": ("목포시 여수시 순천시 나주시 광양시 담양군 곡성군 구례군 고흥군 보성군 화순군 장흥군 강진군 해남군 영암군 무안군 "
             "함평군 영광군 장성군 완도군 진도군 신안군"),
    "경북": ("포항시남구 포항시북구 경주시 김천시 안동시 구미시 영주시 영천시 상주시 문경시 경산시 의성군 청송군 영양군 영덕군 "
             "청도군 고령군 성주군 칠곡군 예천군 봉화군 울진군 울릉군"),
    "경남": ("창원시의창구 창원시성산구 창원시마산합포구 창원시마산회원구 창원시진해구 진주시 통영시 사천시 김해시 밀양시 거제시 "
             "양산시 의령군 함안군 창녕군 고성군 남해군 하동군 산청군 함양군 거창군 합천군"),
    "제주": "제주시 서귀포시",
}

# 어림 넓이(km2). 서울 구는 서울시 통계, 나머지는 기억에 의존한 어림값이다(표에 없으면 종류별 기본값).
AREAS = {
    "서울 종로구": 24, "서울 중구": 10, "서울 용산구": 22, "서울 성동구": 17, "서울 광진구": 17, "서울 동대문구": 14,
    "서울 중랑구": 19, "서울 성북구": 25, "서울 강북구": 24, "서울 도봉구": 21, "서울 노원구": 35, "서울 은평구": 30,
    "서울 서대문구": 18, "서울 마포구": 24, "서울 양천구": 17, "서울 강서구": 41, "서울 구로구": 20, "서울 금천구": 13,
    "서울 영등포구": 25, "서울 동작구": 16, "서울 관악구": 30, "서울 서초구": 47, "서울 강남구": 39, "서울 송파구": 34,
    "서울 강동구": 25, "경기 수원시": 121, "경기 성남시": 142, "경기 고양시": 267, "경기 용인시": 591, "경기 안양시": 58,
    "경기 부천시": 53, "경기 안산시": 149, "경기 평택시": 458, "경기 화성시": 700, "경기 남양주시": 458, "경기 파주시": 673,
    "경기 김포시": 277, "경기 하남시": 93, "경기 광명시": 39, "경기 구리시": 33, "경기 과천시": 36, "경기 의정부시": 82,
    "경기 시흥시": 135, "경기 군포시": 36, "경기 의왕시": 54, "경기 오산시": 43, "경기 광주시": 431, "경기 이천시": 461,
    "경기 양주시": 310, "경기 안성시": 553, "경기 포천시": 826, "경기 여주시": 608, "경기 동두천시": 96, "경기 양평군": 878,
    "경기 가평군": 843, "경기 연천군": 676, "부산 기장군": 218, "부산 강서구": 181, "대구 달성군": 426, "대구 군위군": 614,
    "인천 강화군": 411, "인천 옹진군": 168, "울산 울주군": 757, "세종 세종특별자치시": 465, "대전 유성구": 177,
    "대전 대덕구": 68, "대전 동구": 136, "대전 서구": 95, "대전 중구": 62, "광주 광산구": 222, "광주 북구": 120,
    "강원 춘천시": 1116, "강원 원주시": 868, "강원 강릉시": 1040, "강원 홍천군": 1818, "강원 인제군": 1645,
    "충북 청주시": 940, "충남 천안시": 636, "충남 아산시": 542, "충남 당진시": 664, "충남 서산시": 741,
    "전북 전주시": 206, "경남 창원시": 748, "경남 김해시": 463, "경남 양산시": 485, "경북 포항시": 1127,
    "경북 구미시": 615, "제주 제주시": 978, "제주 서귀포시": 871,
}
AREA_DEFAULT = {"서울구": 25, "광역시구": 60, "일반구": 45, "시": 250, "군": 500}


def lawd_sigungu(text: str) -> dict[str, str]:
    """법정동코드 전체자료(탭 구분: 법정동코드, 법정동명, 폐지여부) → {시군구 5자리 코드: 이름}.
    시도(앞 2자리만 있는 줄)와 읍면동 줄, 폐지된 줄, 일반구가 있는 시(수원시처럼 구 코드가 따로 있는 줄)는 뺀다."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        parts = [piece.strip() for piece in line.split("	")]
        if len(parts) < 2 or not parts[0].isdigit() or len(parts[0]) != 10:
            continue
        code, name = parts[0], parts[1]
        if code[5:] != "00000" or code[2:5] == "000":
            continue
        if len(parts) >= 3 and parts[2] and parts[2] != "존재":
            continue
        found[code[:5]] = name
    return {code: name for code, name in found.items()
            if not (code[4] == "0" and any(other != code and other[:4] == code[:4] for other in found))}


def missing_from_table(lawd: dict[str, str], table_codes) -> dict[str, str]:
    """법정동 원본에는 있는데 시군구 표에 없는 시군구."""
    have = set(table_codes)
    return {code: name for code, name in lawd.items() if code not in have}


def read_text_any(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def split_name(sido_short: str, token: str) -> tuple[str, str]:
    """'수원시장안구' → ('수원시', '장안구'). 시 이름 뒤에 구가 붙은 토큰을 나눈다."""
    for marker in ("시",):
        index = token.find(marker)
        if 0 < index < len(token) - 1 and token.endswith("구"):
            return token[:index + 1], token[index + 1:]
    return token, ""


def query_for(sido: str, token: str) -> str:
    city, ward = split_name(sido, token)
    return f"{sido} {city} {ward}".strip() if ward else f"{sido} {token}"


def kind_of(sido: str, sigungu: str) -> str:
    if sido == "서울":
        return "서울구"
    if " " in sigungu:
        return "일반구"
    if sigungu.endswith("구"):
        return "광역시구"
    return "군" if sigungu.endswith("군") else "시"


def area_of(sido_short: str, token: str, sigungu: str, overrides: dict, code: str):
    if code in overrides:
        return overrides[code], "통계청 넓이표"
    city, _ward = split_name(sido_short, token)
    for key in (f"{sido_short} {token}", f"{sido_short} {city}"):
        if key in AREAS:
            area = AREAS[key]
            # 일반구가 있는 시의 넓이는 구 수로 나눠 어림한다
            if key == f"{sido_short} {city}" and _ward:
                siblings = [t for t in SEED[sido_short].split() if split_name(sido_short, t)[0] == city]
                area = area / max(1, len(siblings))
            return area, "어림값"
    return AREA_DEFAULT[kind_of(sido_short, sigungu)], "종류별 기본값"


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--areas", help="code,area_km2 CSV(통계청 행정구역 넓이표에서 만든 것)")
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--lawd", help="법정동코드 전체자료 텍스트. 주면 표에 없는 시군구를 알려 준다")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    key = os.getenv("KAKAO_REST_API_KEY", "").strip()
    if not key:
        sys.exit("KAKAO_REST_API_KEY가 필요해요(.env).")
    overrides = {}
    if args.areas:
        lines = Path(args.areas).read_text(encoding="utf-8").splitlines()
        overrides = {r[0]: float(r[1]) for r in csv.reader(lines) if r and r[0].isdigit()}
    rows, problems = {}, []
    async with httpx.AsyncClient(base_url="https://dapi.kakao.com", headers={"Authorization": f"KakaoAK {key}"},
                                 timeout=15) as client:
        for sido, names in SEED.items():
            for token in names.split():
                query = query_for(sido, token)
                try:
                    found = (await client.get("/v2/local/search/address.json", params={"query": query, "size": 1})).json()
                    doc = (found.get("documents") or [None])[0]
                    if not doc:
                        problems.append((query, "주소 검색 결과 없음"))
                        continue
                    x, y = float(doc["x"]), float(doc["y"])
                    region = (await client.get("/v2/local/geo/coord2regioncode.json", params={"x": x, "y": y})).json()
                    legal = next((d for d in region.get("documents", []) if d.get("region_type") == "B"), None)
                    if not legal or len(str(legal.get("code", ""))) != 10:
                        problems.append((query, "법정동 코드 없음"))
                        continue
                except (httpx.HTTPError, ValueError, KeyError) as error:
                    problems.append((query, str(error)[:80]))
                    continue
                code = str(legal["code"])[:5]
                sigungu = legal.get("region_2depth_name", "")
                area, source = area_of(sido, token, sigungu, overrides, code)
                rows[code] = {"code": code, "sido": legal["region_1depth_name"], "sigungu": sigungu,
                              "lat": round(y, 5), "lon": round(x, 5), "area_km2": area, "area_source": source,
                              "radius_km": round(math.sqrt(area / math.pi), 1)}
    data = sorted(rows.values(), key=lambda r: r["code"])
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"{len(data)}곳 저장: {args.out}")
    for query, why in problems:
        print("확인 필요:", query, why)
    if args.lawd:
        gaps = missing_from_table(lawd_sigungu(read_text_any(Path(args.lawd))), rows)
        for code, name in sorted(gaps.items()):
            print("법정동 원본에는 있으나 표에 없음:", code, name, "(SEED에 더하세요)")
        print("법정동 대조: " + ("빠진 시군구 없음" if not gaps else f"{len(gaps)}곳 빠짐"))


if __name__ == "__main__":
    asyncio.run(main())
