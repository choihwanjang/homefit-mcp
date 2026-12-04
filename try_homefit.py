"""Run HomeFit examples against the local MCP server. Python 3.10+, no extra packages."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent


def local_token():
    if os.getenv("HOMEFIT_MCP_TOKEN"):
        return os.environ["HOMEFIT_MCP_TOKEN"]
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith("HOMEFIT_MCP_TOKEN="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def rpc(url, method, params, request_id):
    payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
    headers = {"Content-Type": "application/json; charset=utf-8", "Accept": "application/json, text/event-stream"}
    token = local_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    with urlopen(request, timeout=260) as response:
        data = json.load(response)
    if data.get("error"):
        raise ValueError("MCP 요청 실패: " + str(data["error"].get("message", "알 수 없는 오류")))
    return data["result"]


def explain(result):
    lines = [f"실행 상태: {result.get('status', 'unknown')}"]
    if result.get("error"):
        error = result["error"]
        lines.append(f"오류 [{error.get('code')}]: {error.get('message')}")
        for match in error.get("matches", [])[:5]:
            lines.append(f"  장소 후보: {match['name']} / {match['address']}")
        return "\n".join(lines)
    for assumption in result.get("assumptions", []):
        lines.append("가정: " + assumption)
    for item in result.get("results", []):
        price = item["price"]
        lines += ["", f"{item['rank']}. {item['name']} / {item['address']}",
                  "   예상 통근: " + " / ".join(f"{who} {minutes:g}분" for who, minutes in item["commute"].items()),
                  f"   신규 {price['deal']} 중앙값: {price['median_man']:,.0f}만원 (신규 {price['new_deals']}건)"]
        if price["deal"] == "월세":
            lines.append(f"   예산 범위에 든 계약 조합 중앙값: 보증금 {price['matching_deposit_median_man']:,.0f}만원 / 월세 {price['matching_rent_median_man']:g}만원")
        lines.append("   가격 기준: " + price["basis"])
        life = item.get("life", {})
        for label, key in (("마트 1km", "mart_1km"), ("편의점 500m", "convenience_500m"),
                           ("어린이집·유치원 500m", "daycare_500m")):
            if key in life:
                value = life[key]
                lines.append(f"   {label}: " + (f"검색 {value['count']}곳" if value.get("status") == "verified" else "미확인"))
        lines.append("   지도: " + item["links"]["google_map"])
    if not result.get("results"):
        lines.append("조건을 통과한 검증 후보가 없습니다.")
    near = result.get("near_miss", [])
    if near:
        lines += ["", "아깝게 놓친 후보:"]
        lines += ["- " + item["name"] + ": " + " / ".join(item["why"]) for item in near]
    if result.get("unverified"):
        lines.append(f"\n조회하지 못했거나 위치가 불명확한 항목: {len(result['unverified'])}개")
    if result.get("coverage", {}).get("bounded_search"):
        lines.append("탐색 한도가 적용된 결과입니다. 전체 지역의 최적 후보를 보장하지 않습니다.")
    lines += ["", "※ 현재 매물 조회가 아닙니다. 신규 신고계약 기준이며 관리비·공실·입주 가능 여부는 미확인입니다.",
              "※ 통근은 Google Maps의 지정 도착 시각 예상시간입니다."]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="HomeFit 실제 추천 테스트")
    parser.add_argument("conditions", nargs="?", help="조건 JSON 파일. 생략하면 판교·여의도 예시")
    parser.add_argument("--single", action="store_true", help="강남 직장 1인 월세 오피스텔 예시")
    parser.add_argument("--status", action="store_true", help="서버·키 설정 상태만 확인. 지도 API 호출 없음")
    parser.add_argument("--json", action="store_true", help="응답 JSON을 화면에 표시")
    parser.add_argument("--check-place", help="특정 동네·역·단지가 속한 지역을 추가 검증")
    args = parser.parse_args()
    try:
        url = "http://127.0.0.1:8000/mcp"
        rpc(url, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                               "clientInfo": {"name": "homefit-manual-test", "version": "1.0"}}, 1)
        if args.status:
            tool, arguments = "get_server_info", {}
        else:
            path = Path(args.conditions) if args.conditions else ROOT / "examples" / (
                "single-officetel.json" if args.single else "pangyo-yeouido.json")
            conditions = json.loads(path.read_text(encoding="utf-8-sig"))
            tool = "check_place" if args.check_place else "search_homes"
            arguments = {"conditions": conditions}
            if args.check_place:
                arguments["place"] = args.check_place
            print(f"조건 파일: {path}")
            print("실제 지도·공공데이터를 조회합니다. 잠시 기다려 주세요...", flush=True)
        response = rpc(url, "tools/call", {"name": tool, "arguments": arguments}, 2)
        if response.get("isError"):
            raise ValueError("도구 입력을 처리하지 못했습니다. JSON 필드와 값의 형식을 확인하세요.")
        result = response.get("structuredContent")
        if result is None:
            raise ValueError("서버에서 구조화 결과를 받지 못했습니다.")
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json or args.status else explain(result))
        return 1 if result.get("status") == "error" else 0
    except (URLError, HTTPError, TimeoutError):
        print("로컬 서버에 연결할 수 없습니다. 서버를 실행했는지 확인하세요. 인증을 설정했다면 .env의 MCP 토큰도 확인하세요.")
        return 1
    except (OSError, ValueError, KeyError) as error:
        print(f"테스트 실패: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
