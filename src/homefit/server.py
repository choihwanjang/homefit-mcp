from __future__ import annotations

import argparse
import ast
import asyncio
import functools
import hmac
import json
import logging
import os
import re
import time
import traceback
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Annotated, Any

import uvicorn
from dotenv import load_dotenv
from mcp.server import MCPServer
from mcp.server.mcpserver.tools.base import Tool
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field, ValidationError
from starlette.responses import JSONResponse

from . import cache as cache_module
from .brief import pick_item, render_detail, unknown_focus_text
from .cache import MemoryCache, PublicCache
from .conditions import HomeConditions, explain_errors, is_blank, usable_places
from .google_routes import GoogleRoutes, route_budget
from .home_search import RULES_VERSION, search
from .kakao import MapError
from .local import KakaoLocal
from .public_data import PublicData
from .report import render, split_report
from .schoolinfo import SchoolInfo
from .schools import get_zone_db, zones_path
from .webui import is_local_ui_request, mount_web

PROJECT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_DIR / ".env", override=False)
for logger_name in ("httpx", "httpcore", "httpx2", "httpcore2"):
    logging.getLogger(logger_name).setLevel(logging.WARNING)
log = logging.getLogger("homefit")

VERSION = "0.11.0"
INSTRUCTIONS = (
    "출퇴근·통학 조건과 전월세 예산으로 살 만한 동네(법정동)를 추천하는 서버입니다. "
    "국토교통부 최근 3개월 신규 전월세 계약, 도착 시각 기준 대중교통 시간, 생활·교육 인프라를 묶어 동네 순위와 보고서(report_markdown)를 만듭니다. "
    "입력에 없는 조건은 서버가 기본값으로 채우고 보고서의 '이렇게 가정했어요'에 적습니다. "
    "장소 이름을 찾지 못하면 서버가 이름을 줄여 다시 찾고, 그래도 없으면 이유를 적은 안내 보고서를 돌려줍니다. "
    "같은 조건의 결과는 일정 시간 캐시됩니다. 현재 매물·호가와 매매는 다루지 않습니다."
)
# 2안(고정 파이프)의 긴 결과 대응. 플랫폼의 길이 제한을 측정하기 전에는 모두 꺼 둔다(0 = 나누지 않음).
#   HOMEFIT_PIPE_LIMIT: 한 조각의 최대 글자 수(측정한 한계 x 0.85). 0이면 나누지 않는다.
#   HOMEFIT_PIPE_MODE: items = (다) 한 번의 호출에 content 항목 여러 개 / parts = (라) part/of로 여러 번 호출
PIPE_LIMIT = int(os.getenv("HOMEFIT_PIPE_LIMIT", "0") or 0)
PIPE_MODE = os.getenv("HOMEFIT_PIPE_MODE", "items").strip() or "items"
# search_homes_text·check_place를 긴 보고서가 잘리는 연결에서 쓸 때 켠다: 보고서를 content 한 곳에만 싣고 상태는 끝의 보이는 한 줄로 둔다.
# search_homes는 이 값과 상관없이 늘 글 하나(요약)와 끝 줄만 돌려준다.
PLAIN_RESPONSE = os.getenv("HOMEFIT_PLAIN_RESPONSE", "").strip() == "1"
TOOL_TIMEOUT = float(os.getenv("HOMEFIT_TOOL_TIMEOUT", "90"))
tool_slots = asyncio.Semaphore(2)

# 같은 조건의 결과, 경로 조회 값, 카카오 응답을 메모리에만 잠깐 둔다(6시간). 사용자 장소가 들어 있어 디스크에는 쓰지 않는다.
CACHE_SECONDS = float(os.getenv("HOMEFIT_RESULT_CACHE_SECONDS", str(6 * 3600)))
UNSETTLED_CACHE_SECONDS = min(CACHE_SECONDS, 600)  # 일부를 조회하지 못한 결과는 10분만 기억하고 다시 조회한다
UNSETTLED_RETRY_SECONDS = 60   # 그 결과는 10분 동안 '동네 자세히(focus)'가 같은 순서를 보게 두되, 같은 조건을 focus 없이 다시 물으면 1분 뒤부터 다시 조회한다
UNSETTLED_AT: dict[str, float] = {}   # 결과 키 → 일부만 조회된 결과를 기억한 시각(time.monotonic)
RESULT_CACHE = MemoryCache(64, CACHE_SECONDS)
ROUTE_CACHE = MemoryCache(20000, float(os.getenv("HOMEFIT_ROUTE_CACHE_SECONDS", str(6 * 3600))))
KAKAO_CACHE = MemoryCache(8000, float(os.getenv("HOMEFIT_KAKAO_CACHE_SECONDS", str(6 * 3600))))
IN_FLIGHT: dict[str, asyncio.Task] = {}
# 결과를 디스크(공공데이터 캐시와 같은 SQLite 파일)에도 둘지. 결과에 사용자가 적은 장소 이름이 들어 있어 기본은 끈다(메모리에만 둔다).
# 켜면 서버가 다시 떠도 '동네 자세히'와 다시 찾기가 전체 검색을 다시 하지 않는다(외부 호출 0).
RESULT_DISK_CACHE = os.getenv("HOMEFIT_RESULT_DISK_CACHE", "").strip() == "1"
RESULT_NAMESPACE = "search_result"
LAST_STAGE_MS: dict[str, Any] = {}   # 마지막 검색의 단계별 시간(ms). get_server_info에만 보인다

DECLINE_TEXT = {
    "매매": "실제 매물을 확인할 수 없어 매매 추천은 하지 않아요. 전세나 월세 예산으로 다시 실행해 주세요.",
    "장소없음": "자주 가는 곳(회사·학교 이름이나 역 이름)을 1곳 이상 적어 다시 실행해 주세요.",
    "기타": "이 입력으로는 동네를 찾을 수 없어요. 자주 가는 곳과 전세·월세 예산을 적어 다시 실행해 주세요.",
}


def clear_caches():
    for cache in (RESULT_CACHE, ROUTE_CACHE, KAKAO_CACHE):
        cache.clear()
    UNSETTLED_AT.clear()
    LAST_DEGRADED.clear()


def school_zones_status() -> dict[str, Any]:
    """통학구역 자료가 있는지와 기준일. 파일을 열어 보기만 하고 외부 호출은 없다."""
    db = get_zone_db()
    if db is None:
        return {"loaded": False, "path": str(zones_path())}
    return {"loaded": True, "source_date": db.meta.get("source_date"), "zones": len(db.zones),
            "schools": len(db.schools), "has_elementary_zone": db.has_zone("초등통학구역")}


def get_server_info() -> dict[str, Any]:
    """서버 버전, 데이터 제공처, 지원 범위를 돌려줍니다. 외부 API를 쓰지 않습니다."""
    return {"name": "HomeFit Maps", "version": VERSION, "keys_configured": {
                "kakao_local": bool(os.getenv("KAKAO_REST_API_KEY")),
                "google_routes": bool(os.getenv("GOOGLE_PLACES_API_KEY") or os.getenv("GOOGLE_MAPS_API_KEY")),
                "public_data": bool(os.getenv("DATA_GO_KR_SERVICE_KEY")),
                "schoolinfo": bool(os.getenv("SCHOOLINFO_API_KEY"))},
            "school_zones": school_zones_status(),
            "supported_transport": "public_transit_with_arrival_time", "public_contract_budget_supported": True,
            "live_listings_supported": False,
            "search_tools": ["search_homes", "search_homes_text", "search_homes_report"],
            "rules_version": RULES_VERSION, "pipe_limit": PIPE_LIMIT, "plain_response": PLAIN_RESPONSE,
            "memory_cache": {"results": len(RESULT_CACHE), "routes": len(ROUTE_CACHE), "kakao": len(KAKAO_CACHE)},
            "public_cache": dict(cache_module.STORAGE), "last_crash": dict(LAST_CRASH) or None,
            "last_degraded": dict(LAST_DEGRADED) or None,
            "last_search_ms": dict(LAST_STAGE_MS) or None, "result_disk_cache": RESULT_DISK_CACHE,
            "providers": ["Kakao Local", "Google Routes", "국토교통부", "국립중앙의료원", "소상공인시장진흥공단",
                          *(["한국교육시설안전원 학구도", "학교알리미"] if get_zone_db() is not None else [])]}


# ---------------------------------------------------------------------------
# 검색 실행 (결과 캐시 + 같은 조건 동시 요청 합치기)
# ---------------------------------------------------------------------------
def cache_key(conditions: HomeConditions) -> str:
    """정규화한 조건(출근 날짜·가정 문구 포함)이 같으면 같은 답이다. 날이 바뀌면 출근 날짜가 달라져 키도 달라진다."""
    normalized, assumptions, arrivals = conditions.normalized()
    return json.dumps([RULES_VERSION, normalized.model_dump(mode="json"), assumptions, arrivals],
                      ensure_ascii=False, sort_keys=True)


def disk_cache() -> PublicCache:
    return PublicCache(Path(os.getenv("HOMEFIT_CACHE_PATH", str(PROJECT_DIR / ".cache" / "public.sqlite3"))))


def disk_result_get(key: str) -> dict[str, Any] | None:
    if not RESULT_DISK_CACHE:
        return None
    try:
        return disk_cache().get(RESULT_NAMESPACE, {"key": key})
    except Exception:  # noqa: BLE001  디스크 캐시는 보조라 실패해도 검색을 막지 않는다
        return None


def disk_result_put(key: str, result: dict[str, Any], ttl: float) -> None:
    if not RESULT_DISK_CACHE:
        return
    try:
        disk_cache().put(RESULT_NAMESPACE, {"key": key}, result, ttl)
    except Exception:  # noqa: BLE001
        return


async def run_search(conditions: HomeConditions) -> dict[str, Any]:
    key = cache_key(conditions)
    cached = RESULT_CACHE.get(key)
    if cached is None:
        cached = disk_result_get(key)
        if cached is not None:   # 일부만 조회된 결과를 디스크에서 올릴 때도 10분만 둔다(예전에는 6시간이 됐다)
            remember(key, cached)
    if cached is not None:
        return {**cached, "cached": True}
    task = IN_FLIGHT.get(key)
    shared = task is not None
    if task is None:
        task = asyncio.ensure_future(_search_and_remember(conditions, key))
        IN_FLIGHT[key] = task
        task.add_done_callback(lambda done: IN_FLIGHT.pop(key, None) if IN_FLIGHT.get(key) is done else None)
    # 요청이 끊겨도 조회는 끝까지 하고 결과를 기억한다. 다시 실행하면 바로 답이 나온다.
    result = await asyncio.shield(task)
    return {**result, "cached": shared}


async def _search_and_remember(conditions: HomeConditions, key: str) -> dict[str, Any]:
    result = await _run_search(conditions)
    if "report_markdown" not in result:
        result["report_markdown"] = render(result)
    if result.get("status") != "error":
        ttl = remember(key, result)
        disk_result_put(key, result, ttl)
        note_degraded(result)
        ms = (result.get("stats") or {}).get("ms")
        if ms:
            LAST_STAGE_MS.clear()
            LAST_STAGE_MS.update(ms)
    return result


def remember(key: str, result: dict[str, Any]) -> float:
    """결과를 메모리 캐시에 둔다. 다시 조회하면 달라질 결과는 10분만 두고 그 시각을 적어 둔다. 보관 초를 돌려준다."""
    ttl = CACHE_SECONDS if settled(result) else UNSETTLED_CACHE_SECONDS
    RESULT_CACHE.put(key, result, ttl)
    if ttl == CACHE_SECONDS:
        UNSETTLED_AT.pop(key, None)
    else:
        now = time.monotonic()
        for old, at in list(UNSETTLED_AT.items()):   # 목록이 커지지 않게 이미 만료된 것은 지운다
            if now - at > UNSETTLED_CACHE_SECONDS:
                del UNSETTLED_AT[old]
        UNSETTLED_AT[key] = now
    return ttl


def drop_stale_unsettled(conditions: HomeConditions) -> bool:
    """focus 없이 같은 조건을 다시 물었을 때, 일부만 조회됐던 결과가 UNSETTLED_RETRY_SECONDS보다 오래됐으면 지워서 다시 조회하게 한다.
    focus(동네 자세히)는 이 함수를 거치지 않아 방금 본 순서를 그대로 본다. 조회가 이미 돌고 있으면 건드리지 않는다. 외부 호출 없음."""
    key = cache_key(conditions)
    at = UNSETTLED_AT.get(key)
    if at is None or key in IN_FLIGHT or time.monotonic() - at < UNSETTLED_RETRY_SECONDS:
        return False
    UNSETTLED_AT.pop(key, None)
    RESULT_CACHE.items.pop(key, None)
    return True


LAST_DEGRADED: dict[str, Any] = {}   # 마지막으로 일부 부품(예: 학원 수)을 못 얻은 검색: 코드·수·시각. get_server_info에만 보인다


def note_degraded(result: dict[str, Any]) -> None:
    parts = result.get("degraded") or []
    if parts:
        LAST_DEGRADED.clear()
        LAST_DEGRADED.update(parts=[{"part": p.get("part"), "code": p.get("code"), "count": p.get("count")} for p in parts],
                             at=time.strftime("%Y-%m-%d %H:%M:%S"))


# 다시 조회해도 달라지지 않는 '조회 못 함'. 주소가 지도에 없거나 그 시각에 대중교통 경로가 없는 경우다.
LASTING_GAPS = {"DONG_UNLOCATED", "ROUTE_UNAVAILABLE", "LOCATION_NOT_FOUND", "AMBIGUOUS_LOCATION", "REGION_NOT_FOUND"}


def settled(result: dict[str, Any]) -> bool:
    """다시 조회해도 같은 답이 나올 결과인지. 외부 서비스가 잠깐 실패해 빠진 것이 있으면 아니다(10분만 기억)."""
    if result.get("degraded"):   # 학원 수 등 일부 부품을 못 얻어 순서나 표시가 달라진 결과
        return False
    gaps = [(item.get("error") or {}).get("code") for item in result.get("unverified") or []]
    for item in result.get("results") or []:
        gaps += [(value.get("error") or {}).get("code") for value in (item.get("life") or {}).values()
                 if isinstance(value, dict) and value.get("status") == "unverified" and value.get("error")]
    for item in result.get("results") or []:   # 학교알리미가 잠깐 실패해 학생 수가 빠진 결과도 10분만 기억한다
        school = (item.get("life") or {}).get("school") or {}
        if any((school.get(level) or {}).get("facts_state") == "failed" for level in ("elementary", "middle")):
            gaps.append("SCHOOLINFO_FAILED")
    return all(code in LASTING_GAPS for code in gaps)


async def _run_search(conditions: HomeConditions) -> dict[str, Any]:
    try:
        # 순서를 기다리는 시간도 제한 시간에 넣는다. 그러지 않으면 앞선 조회가 밀릴 때 끝없이 기다린다.
        async with asyncio.timeout(TOOL_TIMEOUT), tool_slots, AsyncExitStack() as stack:
            maps = await stack.enter_async_context(KakaoLocal(os.getenv("KAKAO_REST_API_KEY", ""), max_calls=600,
                                                              shared_cache=KAKAO_CACHE))
            routes = await stack.enter_async_context(GoogleRoutes(
                os.getenv("GOOGLE_PLACES_API_KEY") or os.getenv("GOOGLE_MAPS_API_KEY", ""), cache=ROUTE_CACHE,
                max_elements=route_budget(len(conditions.workplaces))))
            cache = PublicCache(Path(os.getenv("HOMEFIT_CACHE_PATH", str(PROJECT_DIR / ".cache" / "public.sqlite3"))))
            # 1인가구는 주택 유형 3종 × 시군구 8곳 × 3개월 = 72회가 기본이고 1,000건이 넘는 응답은 쪽마다 1회씩 더 든다.
            public = await stack.enter_async_context(PublicData(os.getenv("DATA_GO_KR_SERVICE_KEY", ""), cache,
                                                                max_calls=300))
            # 학교알리미는 통학구역 자료가 있을 때만 쓴다. 자료도 키도 없으면 외부로 나가지 않는다.
            extra = {}
            if get_zone_db() is not None:
                extra["schoolinfo"] = await stack.enter_async_context(SchoolInfo(os.getenv("SCHOOLINFO_API_KEY", ""), cache))
            return await search(conditions, maps, routes, public, **extra)
    except MapError as error:
        log.warning("search failed: %s %s", error.code, error.message)
        return {"status": "error", "error": error.as_dict(), "results": []}
    except ValueError as error:
        return {"status": "error", "error": {"code": "INVALID_CONDITIONS", "message": str(error)}, "results": []}
    except TimeoutError:
        log.warning("search timed out after %ss", TOOL_TIMEOUT)
        return {"status": "error", "results": [], "error": {
            "code": "TOOL_TIMEOUT", "message": f"{TOOL_TIMEOUT:.0f}초 안에 조회를 완료하지 못했습니다."}}
    except Exception as error:  # 예상하지 못한 오류도 영어 오류 글이 아니라 보고서로 돌려준다
        log.exception("search crashed")
        detail = crash_detail(error)
        LAST_CRASH.clear()
        LAST_CRASH.update(detail, at=time.strftime("%Y-%m-%d %H:%M:%S"))
        return {"status": "error", "results": [], "error": {
            "code": "INTERNAL_ERROR", "message": "서버에서 예상하지 못한 문제가 생겼습니다.",
            "diagnostic": f"{detail['type']} @ {detail['where']}"}}


LAST_CRASH: dict[str, str] = {}


def crash_detail(error: BaseException) -> dict[str, str]:
    """오류 종류와 이 패키지 안에서 마지막으로 거친 줄(파일:줄 함수). 오류 글·인자는 담지 않는다(키가 섞일 수 있어서)."""
    where = "?"
    for frame in traceback.extract_tb(error.__traceback__):
        if "homefit" in frame.filename:
            where = f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
    return {"type": type(error).__name__, "where": where}


# ---------------------------------------------------------------------------
# 도구 인자 읽기: 어떤 입력이 와도 영어 오류 글 대신 report_markdown이 든 같은 모양의 응답을 돌려준다
# ---------------------------------------------------------------------------
def compact(result: dict[str, Any]) -> dict[str, Any]:
    """에이전트에 돌려줄 최소 응답. 보고서를 맨 앞에 두어 응답이 잘려도 보고서부터 전달되게 한다."""
    return {"status": result.get("status"), "report_markdown": result.get("report_markdown", ""),
            "result_count": len(result.get("results") or []), "fits_count": result.get("fits_count", 0),
            "solid_fits_count": result.get("solid_fits_count", 0), "tradeoffs": result.get("tradeoffs") or [],
            "error_code": (result.get("error") or {}).get("code"), "decline": result.get("decline"),
            "cached": bool(result.get("cached"))}


def declined(reason: str) -> dict[str, Any]:
    reason = reason if reason in DECLINE_TEXT else "기타"
    return compact({"status": "declined", "report_markdown": DECLINE_TEXT[reason], "decline": reason})


def failed(code: str, message: str, fields: list[dict] | None = None) -> dict[str, Any]:
    result = {"status": "error", "error": {"code": code, "message": message, "fields": fields or []}}
    return compact({**result, "report_markdown": render(result)})


class RequestError(ValueError):
    pass


def extract_json(text: str) -> Any:
    """모델이 쓴 글에서 JSON 객체를 꺼낸다. 앞뒤 설명·코드 울타리를 떼고 첫 '{'부터 마지막 '}'까지를 읽는다."""
    text = text.strip().lstrip("\ufeff")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise RequestError("조건이 JSON 객체({ ... })로 오지 않았어요.")
    body = text[start:end + 1]
    attempts = [body, re.sub(r",\s*([}\]])", r"\1", body)]  # 끝에 남은 쉼표
    attempts.append(attempts[-1].replace("“", '"').replace("”", '"')
                    .replace("‘", "'").replace("’", "'"))  # 둥근 따옴표
    for attempt in attempts:
        try:
            return json.loads(attempt)
        except ValueError:
            continue
    try:  # 작은따옴표로 쓴 파이썬 꼴 dict
        words = {"true": "True", "false": "False", "null": "None"}
        return ast.literal_eval(re.sub(r"\b(true|false|null)\b", lambda found: words[found[1]], attempts[-1]))
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        raise RequestError("조건 JSON을 읽지 못했어요. 따옴표와 쉼표, 괄호 짝을 확인해 주세요.") from None


def decline_reason(value) -> str:
    text = str(value).replace(" ", "").lower()
    if any(word in text for word in ("매매", "매수", "sale", "buy")):
        return "매매"
    if any(word in text for word in ("장소", "없음", "place", "location")):
        return "장소없음"
    return "기타"


def read_conditions(raw: Any) -> HomeConditions | dict[str, Any]:
    """도구 인자를 조건으로 바꾼다. 조건이 되면 HomeConditions, 안 되면 그대로 돌려줄 응답(dict)이다."""
    try:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", "replace")
        if isinstance(raw, str):
            if len(raw) > 20000:
                raise RequestError("입력이 너무 길어요.")
            if not raw.strip():
                return declined("장소없음")
            raw = extract_json(raw)
        for wrapper in ("conditions", "request"):  # 도구 인자 모양 그대로 한 겹 더 싸서 보낸 경우
            if isinstance(raw, dict) and set(raw) == {wrapper}:
                raw = raw[wrapper]
                if isinstance(raw, str):
                    raw = extract_json(raw)
        if raw is None:
            return declined("장소없음")
        if not isinstance(raw, dict):
            raise RequestError("조건이 JSON 객체({ ... })로 오지 않았어요.")
    except RequestError as error:
        return failed("INVALID_INPUT", str(error))
    if not is_blank(raw.get("decline")) and raw.get("decline") is not False:
        return declined(decline_reason(raw["decline"]))
    if any(word in str(raw.get("deal") or "") for word in ("매매", "매수")):
        return declined("매매")
    if not usable_places(raw.get("workplaces")):
        return declined("장소없음")
    try:
        return HomeConditions.model_validate(raw)
    except ValidationError as error:
        return failed("INVALID_INPUT", "입력한 조건 중 읽지 못한 칸이 있어요.", explain_errors(error))


async def answer(raw: Any) -> dict[str, Any]:
    conditions = read_conditions(raw)
    if isinstance(conditions, dict):
        return conditions
    drop_stale_unsettled(conditions)
    return compact(await run_search(conditions))


def end_line(status: Any, count: int) -> str:
    """응답 맨 끝의 보이는 한 줄. 이 줄까지 받았으면 응답을 온전히 받은 것이다."""
    return f"(HomeFit 결과 끝 · 상태 {status} · 동네 {count}곳)"


async def agent_text(raw: Any, focus: Any = None) -> str:
    """에이전트에 돌려줄 글 하나. 요약(또는 focus가 가리키는 동네의 상세)과 끝 줄. 거절·오류도 안내 글과 끝 줄이다."""
    conditions = read_conditions(raw)
    if isinstance(conditions, dict):
        return f"{conditions['report_markdown']}\n\n{end_line(conditions['status'], conditions['result_count'])}"
    if focus is None or is_blank(focus):
        drop_stale_unsettled(conditions)   # 일부만 조회됐던 결과는 focus 없이 다시 물으면 1분 뒤부터 다시 조회한다
    result = await run_search(conditions)
    status, results = result.get("status"), result.get("results") or []
    if status == "error":
        text, count = result["report_markdown"], 0
    elif focus is not None and not is_blank(focus):
        item = pick_item(results, focus)
        if item is None:
            text, count = unknown_focus_text(results, " ".join(str(focus).split())[:40]), len(results)
        else:
            text, count = render_detail(result, item), 1
    else:
        text, count = result.get("summary_markdown") or result["report_markdown"], len(results)
    return f"{text}\n\n{end_line(status, count)}"


async def search_homes(conditions: Any = None, focus: Any = None) -> CallToolResult:
    """자주 가는 곳 1곳에서 4곳(직장·학교·기타), 가구 유형·함께 살 인원, 전월세 예산으로 살 만한 동네(법정동)를 추천합니다.

    최근 완료 3개월의 같은 크기 신규 전월세 계약을 동네별로 묶어 시세(중앙값·범위·계약 수)를 내고,
    동네 대표 단지 위치에서 도착 시각 기준 대중교통 통근과 가구 유형에 맞는 생활·교육 인프라를 확인합니다.
    조건을 다 맞춘 동네가 없어도 가장 가까운 동네를 '안 맞는 점'과 함께 돌려줍니다.
    결과는 현재 매물이 아닙니다. 동네마다 시세 예시와 네이버 부동산 지도 링크(대표 단지 위치)가 붙습니다.
    금액은 만원 단위입니다(4억 = 40000). 선택 항목이 비어 있으면 서버가 기본값을 쓰고 결과에 적습니다. 매매는 지원하지 않습니다.
    응답은 마크다운 글 하나입니다. 동네 비교 표, 동네별 한 줄, 조건을 바꿨을 때의 변화, 데이터 기준, 이번 조건을 한 줄로 적은 문장이 들어 있고 마지막 줄에 상태가 적힙니다.
    focus에 동네 이름이나 순위 번호가 있으면 같은 검색 결과에서 그 동네 하나의 상세(시세 예시 단지, 단지별 통근, 생활 시설, 학교, 확인할 점)가 돌아옵니다.
    오류와 거절도 이유와 다시 하는 방법을 적은 글로 돌아옵니다. 같은 조건의 결과는 캐시됩니다.
    """
    return CallToolResult(content=[TextContent(type="text", text=await agent_text(conditions, focus))])


async def search_homes_text(request: Any = None) -> dict[str, Any]:
    """search_homes와 같은 검색을 조건 JSON 글(문자열) 하나로 받습니다. 인자를 문자열 한 칸으로만 넘길 수 있는 연결용입니다.

    request는 search_homes의 conditions 객체를 JSON으로 쓴 글입니다. 앞뒤에 설명이나 코드 울타리가 붙어 있어도 읽습니다.
    {"decline": "매매"} 또는 {"decline": "장소없음"}이 오면 검색하지 않고 status "declined"와 안내 문장을 report_markdown에 담아 돌려줍니다.
    JSON이 깨졌거나 값이 틀리면 status "error"와 어느 칸이 왜 틀렸는지 적은 report_markdown을 돌려줍니다.
    응답은 status, report_markdown, result_count, fits_count, solid_fits_count, tradeoffs, error_code, decline, cached입니다.
    report_markdown은 표, 가정, 동네별 자세히, 확인할 점까지 담은 완성된 마크다운 보고서입니다. 성공, 거절, 오류 어느 경우든 안내 글은 report_markdown에 들어 있습니다.
    """
    return await answer(request)


PIECE_NOTICE = "(보고서가 길어 뒷부분을 싣지 못했어요. 같은 입력으로 다시 실행해 주세요.)"


def report_pieces(report: str, part: int, of: int) -> list[str]:
    """search_homes_report가 content에 담을 글 조각들. 기본(한도 0)은 보고서 전체 한 조각이다."""
    pieces = split_report(report, PIPE_LIMIT)
    if of <= 1 and PIPE_MODE != "parts":
        return pieces          # (다) 조각마다 content 항목 하나
    of, part = max(1, of), min(max(1, part), max(1, of))
    if part == of and len(pieces) > of:  # 일어나면 안 되는 일: 조각이 노드 수보다 많다
        log.warning("report has %d pieces but only %d parts were requested", len(pieces), of)
        return [pieces[part - 1] + "\n\n" + PIECE_NOTICE]
    return [pieces[part - 1] if part <= len(pieces) else ""]  # (라) 남는 part는 빈 글


async def search_homes_report(request: Any = None, part: int = 1, of: int = 1) -> CallToolResult:
    """search_homes_text와 같은 입력으로 같은 검색을 하고(결과 캐시 공유) 보고서 글만 content로 돌려줍니다. structured_content는 없습니다.

    오류와 거절도 안내 글로 돌려줍니다(is_error 표시 없음). 보고서가 길면 서버 설정에 따라 content 항목 여러 개로 나누거나
    part/of 조각으로 나눠 돌려줍니다. 기본은 보고서 전체가 한 항목입니다.
    """
    out = await answer(request)
    return CallToolResult(content=[TextContent(type="text", text=text)
                                   for text in report_pieces(out["report_markdown"], part, of)])


def plain_version(function):
    """HOMEFIT_PLAIN_RESPONSE=1일 때 search_homes_text·check_place에 쓰는 판: 보고서를 content 한 곳에만 싣고 상태는 끝의 보이는 한 줄로 둔다."""
    @functools.wraps(function)
    async def wrapper(*args, **kwargs):
        out = await function(*args, **kwargs)
        line = end_line(out.get("status"), out.get("result_count", 0))
        return CallToolResult(content=[TextContent(type="text", text=f"{out['report_markdown']}\n\n{line}")])
    return wrapper


FILL = {"ascii": "abcdefghij", "hangul": "가나다라마바사아자차",
        "table": "| 1 | 동네 | 값 | 통근 53분 | 전세 3억 5,000만 |\n"}


def echo_fill(chars: int = 1000, kind: str = "ascii", items: int = 1) -> CallToolResult:
    """진단용 도구입니다. 지정한 글자 수의 채움 글을 content 항목 여러 개에 담아 돌려줍니다. 도구 결과의 길이 한계를 재는 용도이고 외부 API를 쓰지 않습니다."""
    chars, items = max(1, min(int(chars), 200_000)), max(1, min(int(items), 10))
    unit = FILL.get(kind, FILL["ascii"])
    text = (unit * (chars // len(unit) + 1))[:chars]
    return CallToolResult(content=[TextContent(type="text", text=text) for _ in range(items)])


async def check_place(place: Any = None, conditions: Any = None) -> dict[str, Any]:
    """동네·역 이름 하나가 속한 시군구만 같은 조건으로 다시 검색합니다(search_homes의 region_queries를 그 한 곳으로 둔 것).

    특정 단지나 현재 매물을 확인하는 기능이 아닙니다. 응답 모양은 search_homes_text와 같고 checked_place가 붙습니다.
    """
    scoped = read_conditions(conditions)
    if isinstance(scoped, dict):
        return scoped
    name = " ".join(str(place or "").split())
    if not 2 <= len(name) <= 100:
        return failed("INVALID_INPUT", "확인할 동네나 역 이름을 2자 이상으로 적어 주세요.")
    scoped = scoped.model_copy(update={"region_queries": [name]})
    drop_stale_unsettled(scoped)
    result = compact(await run_search(scoped))
    return {**result, "checked_place": name,
            "verification_scope": "입력 지점이 속한 시군구의 동네 재검색·특정 단지 일치 또는 현재 매물 보장 아님"}


# 모델에 보여 줄 인자 스키마는 아래 함수들의 것이다. 실제 도구는 인자를 아무 값(Any)으로 받아 직접 검증한다.
# SDK가 먼저 검증하면 값 하나가 틀려도 보고서 없이 영어 오류 글("1 validation error …")만 돌아가기 때문이다.
def _search_homes_schema(conditions: HomeConditions, focus: Annotated[str, Field(
        max_length=40, description="자세히 볼 동네 이름이나 순위 번호(선택). 있으면 요약 대신 그 동네 하나의 "
                                   "단지 예시·통근·학교·확인할 점을 돌려줌")] = ""): ...


def _search_homes_text_schema(request: Annotated[str, Field(
        description="search_homes의 conditions 객체를 JSON으로 쓴 글. "
                    '예: {"workplaces": [{"query": "판교역"}], "deal": "전세", "deposit_max_man": 40000}. '
                    '{"decline": "매매"}나 {"decline": "장소없음"}이면 검색 없이 안내만 돌려줌')]): ...


def _search_homes_report_schema(
        request: Annotated[str, Field(description="search_homes의 conditions 객체를 JSON으로 쓴 글(search_homes_text와 같음)")],
        part: Annotated[int, Field(ge=1, le=10, description="돌려받을 조각 번호(기본 1)")] = 1,
        of: Annotated[int, Field(ge=1, le=10, description="전체 조각 수(기본 1 = 나누지 않음)")] = 1): ...


def _echo_fill_schema(chars: Annotated[int, Field(ge=1, le=200000, description="항목 하나의 글자 수")] = 1000,
                      kind: Annotated[str, Field(description="ascii | hangul | table")] = "ascii",
                      items: Annotated[int, Field(ge=1, le=10, description="content 항목 수")] = 1): ...


def _check_place_schema(place: Annotated[str, Field(min_length=2, max_length=100, description="다시 볼 동네·역 이름")],
                        conditions: HomeConditions): ...


SEARCH_ANNOTATIONS = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
LOCAL_ANNOTATIONS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
TOOL_META = {"search_homes": ("동네 추천 검색", SEARCH_ANNOTATIONS),
             "search_homes_text": ("동네 추천 검색(JSON 글 입력)", SEARCH_ANNOTATIONS),
             "search_homes_report": ("동네 추천 보고서(글만)", SEARCH_ANNOTATIONS),
             "check_place": ("한 지역만 다시 검색", SEARCH_ANNOTATIONS),
             "get_server_info": ("서버 정보", LOCAL_ANNOTATIONS),
             "echo_fill": ("진단용 채움 글", LOCAL_ANNOTATIONS)}

TOOLS = {"get_server_info": (get_server_info, None), "search_homes": (search_homes, _search_homes_schema),
         "search_homes_text": (search_homes_text, _search_homes_text_schema),
         "search_homes_report": (search_homes_report, _search_homes_report_schema),
         "check_place": (check_place, _check_place_schema)}
PLAIN_TOOLS = {"search_homes_text", "check_place"}


def disabled_tools() -> set[str]:
    """HOMEFIT_DISABLE_TOOLS=check_place,get_server_info처럼 적으면 그 도구를 등록하지 않는다(빌더 배포용)."""
    return {name.strip() for name in os.getenv("HOMEFIT_DISABLE_TOOLS", "").split(",") if name.strip()}


def build_mcp(disabled: set[str] | None = None) -> MCPServer:
    server = MCPServer("HomeFit Maps", version=VERSION, instructions=INSTRUCTIONS)
    disabled = disabled_tools() if disabled is None else disabled
    tools = dict(TOOLS)
    if os.getenv("HOMEFIT_DEBUG_TOOLS", "").strip() == "1":
        tools["echo_fill"] = (echo_fill, _echo_fill_schema)
    for name, (function, schema_source) in tools.items():
        if name in disabled:
            continue
        title, annotations = TOOL_META[name]
        if name in ("search_homes", "search_homes_report", "echo_fill"):
            server.add_tool(function, name=name, title=title, annotations=annotations, structured_output=False)
        elif PLAIN_RESPONSE and name in PLAIN_TOOLS:
            server.add_tool(plain_version(function), name=name, title=title, annotations=annotations,
                            structured_output=False)
        else:
            server.add_tool(function, name=name, title=title, annotations=annotations, structured_output=True)
        tool = server._tool_manager.get_tool(name)  # SDK에 스키마만 바꾸는 공개 API가 없다
        if schema_source is not None:
            tool.parameters = Tool.from_function(schema_source, name=name).parameters
        tool.parameters["title"] = f"{name}Arguments"  # 내부 함수 이름(_search_homes_schemaArguments)이 나가지 않게
    return server


mcp = build_mcp()


class BearerGuard:
    def __init__(self, app, token: str):
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") != "/health" and not is_local_ui_request(scope):
            supplied = dict(scope.get("headers", [])).get(b"authorization", b"")
            if self.token and not hmac.compare_digest(supplied, f"Bearer {self.token}".encode()):
                await JSONResponse({"error": "Unauthorized"}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def builder_hosted() -> bool:
    """Be My Agent 빌더가 직접 띄우는 컨테이너. 빌더가 보내는 Host·인증 헤더가 문서에 없어서
    이 모드에서는 Host 검사와 토큰을 끈다(컨테이너 주소는 빌더 안에서만 쓰인다는 전제)."""
    return os.getenv("HOMEFIT_HOSTED_BY_BUILDER", "").strip() == "1"


async def _web_search(conditions: HomeConditions) -> dict[str, Any]:
    return await run_search(conditions)  # 호출할 때 모듈의 run_search를 찾는다(테스트에서 바꿔 끼울 수 있게)


def create_app(token: str | None = None, server: MCPServer | None = None):
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    hosts += [host.strip() for host in os.getenv("HOMEFIT_ALLOWED_HOSTS", "").split(",") if host.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=not builder_hosted(),
        allowed_hosts=hosts,
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*"],
    )
    app = (server or mcp).streamable_http_app(stateless_http=True, json_response=True, max_request_body_size=32768,
                                              transport_security=security)

    async def health(_):
        return JSONResponse({"status": "ok", "service": "homefit-mcp"})

    app.add_route("/health", health, methods=["GET"])
    mount_web(app, _web_search, get_server_info)
    return BearerGuard(app, token if token is not None else os.getenv("HOMEFIT_MCP_TOKEN", ""))


def main():
    parser = argparse.ArgumentParser(description="HomeFit map-backed MCP server")
    parser.add_argument("--transport", choices=["http", "stdio"], default="http")
    args = parser.parse_args()
    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return
    host = os.getenv("HOMEFIT_HOST", "127.0.0.1")
    token = os.getenv("HOMEFIT_MCP_TOKEN", "")
    if host not in {"127.0.0.1", "localhost", "::1"} and len(token) < 24 and not builder_hosted():
        raise SystemExit("외부 주소 바인딩에는 HOMEFIT_MCP_TOKEN(24자 이상)을 설정하세요.")
    uvicorn.run(create_app(token), host=host, port=int(os.getenv("HOMEFIT_PORT", "8000")), access_log=False)


if __name__ == "__main__":
    main()
