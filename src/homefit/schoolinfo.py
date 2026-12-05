"""학교알리미(schoolinfo.go.kr) OpenAPI에서 학교별 공시 값을 받아 정리한다.

- 검색할 때 그 시군구·학교급의 학교 목록(기본정보+학급·학생 수)을 받아 디스크 캐시(public.sqlite3의 school_facts 표)에
  7일 보관한다. 학구도 학교와 잇는 일도 그 자리에서 한다(schoollink.py, schools.attach_facts).
- 학교알리미가 느리거나 죽어도 보고서를 막지 않는다: 항목은 동시에 부르고, 시군구×학교급 하나에 4초 제한,
  연속 두 번 실패하면 프로세스 전체가 2분 동안 나가지 않는다(BREAKER). 어떤 실패도 예외로 올리지 않고 상태로만 알린다.
- 아래 항목 번호와 열 이름은 2026-12 실제 응답으로 확인한 것이다.
    apiType 0   학교 기본정보           SCHUL_CODE, SCHUL_NM, COEDU_SC_CODE(남녀공학), FOND_SC_CODE(공립·사립), CLOSE_YN, LTTUD·LGTUD
    apiType 09  초등 학급·학생 수        COL_S_SUM(전교생) COL_C_SUM(학급 수) COL_SUM(학급당 학생 수)
    apiType 59  방과후학교·돌봄교실       ECC_PM_*(오후돌봄) ECC_DINNR_*(저녁돌봄)  (ECC = 초등돌봄교실)
    apiType 62  중등 학급·학생 수        COL_FGR_SUM('940(15)' = 전교생(특수 15)) AVG_FGR_SUM(학급당 학생 수)
- 졸업생 진로(진학처별 인원)는 apiType 22·64에 COL_n 열로 오지만 열 번호의 뜻을 문서 없이는 알 수 없어
  GRADUATE_SPEC을 비워 두었다. 비어 있으면 서버는 그 줄을 내지 않는다(추측한 이름을 붙이지 않는다).
  채우는 방법은 builder/server_changes.md의 v0.5.0 장과 tools/schoolinfo_columns.py에 있다.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import UTC, datetime

import httpx

from .aio import Pending, gather_limited
from .kakao import MapError

log = logging.getLogger("homefit")

BASE_URL = "https://www.schoolinfo.go.kr"
LEVEL_CODES = {"초": "02", "중": "03"}
API_BASIC = "0"
API_ELEMENTARY = "09"
API_CARE = "59"
API_MIDDLE = "62"
APIS_BY_LEVEL = {"초": (API_BASIC, API_ELEMENTARY, API_CARE), "중": (API_BASIC, API_MIDDLE)}

# 졸업생 진로. 열 번호의 뜻이 확인된 뒤에 아래 모양으로 채운다(빈 값이면 기능이 꺼진다).
#   {"api_type": "22", "total": "COL_S", "groups": [("일반고", ["COL_4"]), ("특성화고", ["COL_3"]), ...]}
# groups의 이름은 보고서에 그대로 나가므로 공시 용어 그대로 쓴다.
GRADUATE_SPEC: dict | None = None

FACTS_TTL = 7 * 86400          # 공시는 해마다 4월·9월에 바뀌므로 7일이면 늦어도 일주일 안에 반영된다
CONNECT_TIMEOUT = 2.0          # 호출 한 번: 연결 2초, 응답 3초
READ_TIMEOUT = 3.0
LEVEL_TIMEOUT = 4.0            # 시군구×학교급 하나(항목 여럿)에 거는 전체 제한
FAILURES_TO_BLOCK = 2          # 연속 실패가 이만큼이면 차단
FAIL_BLOCK_SECONDS = 120       # 차단 시간(그 뒤 한 번 시험해 보고 되면 푼다)
AUTH_BLOCK_SECONDS = 600       # 인증 오류는 10분
UNPUBLISHED_MEMORY = 86400     # '올해 이 항목은 아직 공시 전'을 프로세스가 기억하는 시간
TRANSIENT_ERRORS = {"SCHOOLINFO_UNAVAILABLE", "SCHOOLINFO_HTTP_ERROR", "SCHOOLINFO_TIMEOUT", "SCHOOLINFO_INVALID_RESPONSE"}


class Breaker:
    """연속으로 실패하면 잠깐 학교알리미로 나가지 않게 한다(프로세스 전체가 하나를 공유)."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.fails = 0
        self.blocked_until = 0.0

    def blocked(self) -> bool:
        return self.clock() < self.blocked_until

    def failure(self):
        self.fails += 1
        if self.fails >= FAILURES_TO_BLOCK:
            self.blocked_until = self.clock() + FAIL_BLOCK_SECONDS

    def success(self):
        self.fails, self.blocked_until = 0, 0.0

    def block(self, seconds: float):
        self.blocked_until = max(self.blocked_until, self.clock() + seconds)


BREAKER = Breaker()
UNPUBLISHED: dict[tuple[str, int], float] = {}   # (항목, 연도) → 기억이 끝나는 시각
_AUTH_LOGGED = False


def reset_runtime_state():
    """프로세스에 기억해 둔 차단·공시 전 표시를 지운다(테스트용)."""
    global _AUTH_LOGGED
    BREAKER.success()
    UNPUBLISHED.clear()
    _AUTH_LOGGED = False


def number(value):
    """' 22.0' → 22.0, '940(15)' → 940, '' → None."""
    match = re.match(r"\s*(-?\d[\d,]*\.?\d*)", str(value if value is not None else ""))
    if not match:
        return None
    text = match.group(1).replace(",", "")
    return float(text) if "." in text else int(text)


def whole(value):
    found = number(value)
    return None if found is None else int(found)


def basic_payload(row: dict) -> dict:
    return {"name": row.get("SCHUL_NM"), "coedu": (row.get("COEDU_SC_CODE") or "").strip() or None,
            "founding": (row.get("FOND_SC_CODE") or "").strip() or None,
            "closed": str(row.get("CLOSE_YN") or "N").strip().upper() == "Y",
            "office": row.get("JU_ORG_NM"), "sido_office": row.get("ATPT_OFCDC_ORG_NM"), "office_code": row.get("ATPT_OFCDC_ORG_CODE"),
            "lat": row.get("LTTUD"), "lon": row.get("LGTUD"),
            "address": " ".join(str(row.get(k) or "").strip() for k in ("SCHUL_RDNMA", "SCHUL_RDNDA")).strip() or None}


def elementary_payload(row: dict) -> dict:
    return {"students": whole(row.get("COL_S_SUM")), "classes": whole(row.get("COL_C_SUM")),
            "per_class": number(row.get("COL_SUM"))}


def care_payload(row: dict) -> dict:
    pm = {"rooms": whole(row.get("ECC_PM_OPER_CCCLA_FGR")), "students": whole(row.get("ECC_PM_PTPT_STDNT_FGR"))}
    dinner = {"rooms": whole(row.get("ECC_DINNR_OPER_CCCLA_FGR")), "students": whole(row.get("ECC_DINNR_PTPT_STDNT_FGR"))}
    return {"care": {"pm": pm, "dinner": dinner}}


def middle_payload(row: dict) -> dict:
    return {"students": whole(row.get("COL_FGR_SUM")), "classes": whole(row.get("COL_SUM")),
            "per_class": number(row.get("AVG_FGR_SUM"))}


def graduate_payload(row: dict, spec=None) -> dict:
    """졸업생 진로 값. spec이 없으면 아무것도 내지 않는다."""
    spec = GRADUATE_SPEC if spec is None else spec
    if not spec:
        return {}
    total = whole(row.get(spec["total"]))
    groups = []
    for name, columns in spec["groups"]:
        counts = [whole(row.get(column)) for column in columns]
        if any(count is None for count in counts):
            return {}
        groups.append([name, sum(counts)])
    if total is None or sum(count for _, count in groups) > total:
        return {}   # 합이 졸업생 수보다 크면 열 뜻을 잘못 짚은 것이다. 틀린 값을 내지 않는다.
    return {"graduates": {"total": total, "groups": groups}}


def merge_rows(level: str, rows_by_api: dict[str, list[dict]], spec=None) -> dict[str, dict]:
    """학교급 하나의 항목별 응답 → {학교코드: 합친 payload}. 기본정보에 없는 학교(코드만 있는 행)도 담는다."""
    maker = {API_BASIC: basic_payload, API_ELEMENTARY: elementary_payload, API_CARE: care_payload,
             API_MIDDLE: middle_payload}
    out: dict[str, dict] = {}
    for api, rows in rows_by_api.items():
        for row in rows or []:
            code = row.get("SCHUL_CODE")
            if not code:
                continue
            if api == (spec or GRADUATE_SPEC or {}).get("api_type"):
                out.setdefault(code, {}).update(graduate_payload(row, spec))
            elif api in maker:
                piece = maker[api](row)
                if api == API_BASIC:
                    piece = {k: v for k, v in piece.items() if v is not None}
                out.setdefault(code, {}).update(piece)
    return out


def store_level(cache, region: str, level: str, rows_by_api: dict, year: int, source: str) -> dict:
    """받은 응답을 합쳐 표에 쓴다. 그 시군구·학교급의 옛 줄은 통째로 바뀐다(학교가 없어도 '받았다'는 표시는 남긴다)."""
    merged = merge_rows(level, rows_by_api)
    cache.facts_replace(region, level, year, {code: {**payload, "year": year} for code, payload in merged.items()}, source)
    return merged


class SchoolInfo:
    """학교알리미 공시 값 읽기. 키가 없으면 외부로 나가지 않고 디스크 캐시만 읽는다."""

    def __init__(self, key: str | None, cache=None, *, transport=None, max_calls=120, year=None, breaker=None,
                 level_timeout=LEVEL_TIMEOUT):
        self.key = (key or "").strip()
        self.cache = cache
        self.calls, self.max_calls = 0, max_calls
        self.year = year or datetime.now(UTC).year
        self.pending = Pending()
        self.failed: set[tuple[str, str]] = set()
        self.breaker = breaker or BREAKER
        self.level_timeout = level_timeout
        self.client = (httpx.AsyncClient(base_url=BASE_URL, timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT),
                                         transport=transport, follow_redirects=False)
                       if self.key else None)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        if self.client:
            await self.client.aclose()

    @property
    def configured(self) -> bool:
        return bool(self.key)

    @staticmethod
    def fresh(marker) -> bool:
        return bool(marker) and time.time() - marker["fetched_at"] < FACTS_TTL

    async def call(self, api: str, year: int, region: str, level: str):
        """(rows, 상태). 상태: ok · empty(그 시군구에 학교 없음) · unpublished(그 연도에 공시 없음)."""
        if self.calls >= self.max_calls:
            raise MapError("SCHOOLINFO_CALL_BUDGET", "학교알리미 요청 한도에 도달했습니다.")
        self.calls += 1
        params = {"apiKey": self.key, "apiType": api, "pbanYr": year, "sidoCode": region[:2], "sggCode": region,
                  "schulKndCode": LEVEL_CODES[level]}
        try:
            response = await self.client.get("/openApi.do", params=params)
            if response.status_code != 200:
                raise MapError("SCHOOLINFO_HTTP_ERROR", f"학교알리미가 HTTP {response.status_code}를 반환했습니다.")
            data = response.json()
        except (httpx.HTTPError, ValueError):
            raise MapError("SCHOOLINFO_UNAVAILABLE", "학교알리미 응답을 받지 못했습니다.") from None
        if not isinstance(data, dict):
            raise MapError("SCHOOLINFO_INVALID_RESPONSE", "학교알리미 응답을 해석할 수 없습니다.")
        if data.get("resultCode") == "success":
            return data.get("list") or [], "ok"
        message = str(data.get("resultMsg") or "")
        if "공시되지 않은" in message:
            return [], "unpublished"
        if "존재하지 않" in message:
            return [], "empty"
        # 인증·한도 오류는 값이 없는 것과 다르다. 빈 값으로 기억하지 않도록 오류로 올린다.
        raise MapError("SCHOOLINFO_ERROR", "학교알리미가 오류를 반환했습니다. 인증키·승인 상태를 확인하세요.",
                       details={"message": message[:80]})

    async def fetch_api(self, api: str, region: str, level: str):
        """한 항목의 (rows, 공시 연도). 올해 공시가 없으면 지난해 값을 쓴다. 올해 공시 전이라는 것은 하루 기억한다."""
        now = time.time()
        remembered = UNPUBLISHED.get((api, self.year), 0) > now and api != API_BASIC
        if not remembered:
            rows, status = await self.call(api, self.year, region, level)
            if status != "unpublished":
                return rows, self.year
            UNPUBLISHED[(api, self.year)] = now + UNPUBLISHED_MEMORY
        rows, _ = await self.call(api, self.year - 1, region, level)
        return rows, (self.year - 1 if rows else self.year)

    async def fetch_level(self, region: str, level: str):
        """한 시군구·학교급의 모든 항목을 동시에 받아 (rows_by_api, 공시 연도)로 돌려준다. 전체에 제한 시간이 있다."""
        apis = [*APIS_BY_LEVEL[level], *([GRADUATE_SPEC["api_type"]] if GRADUATE_SPEC and level == "중" else [])]
        try:
            async with asyncio.timeout(self.level_timeout):
                results = await gather_limited([lambda api=api: self.fetch_api(api, region, level) for api in apis],
                                               len(apis))
        except TimeoutError:
            raise MapError("SCHOOLINFO_TIMEOUT", "학교알리미가 제한 시간 안에 답하지 않았습니다.") from None
        year_used = min([self.year, *(year for _, year in results)])
        return {api: rows for api, (rows, _) in zip(apis, results, strict=True)}, year_used

    async def refresh(self, region: str, level: str):
        try:
            rows_by_api, year = await self.fetch_level(region, level)
        except MapError as error:
            self.note_failure(error)
            raise
        store_level(self.cache, region, level, rows_by_api, year, "lazy")
        self.breaker.success()

    def note_failure(self, error: MapError):
        global _AUTH_LOGGED
        if error.code in TRANSIENT_ERRORS:
            self.breaker.failure()
        elif error.code == "SCHOOLINFO_ERROR":
            self.breaker.block(AUTH_BLOCK_SECONDS)
            if not _AUTH_LOGGED:
                _AUTH_LOGGED = True
                log.warning("학교알리미 인증·승인 오류로 10분 동안 호출을 멈춥니다(SCHOOLINFO_API_KEY 확인): %s",
                            error.details)

    async def region_rows(self, region: str, level: str) -> tuple[dict[str, dict], str]:
        """({학교알리미 코드: payload}, 상태). 그 시군구·학교급의 학교 목록이다.
        상태: none(키도 캐시도 없어 값이 없음) · ok · failed(받으려다 실패했고 캐시에도 없음). 예외는 올리지 않는다."""
        if self.cache is None:
            return {}, "none"
        marker = self.cache.facts_marker(region, level)
        if self.fresh(marker):
            return self.cache.facts_rows(region, level), "ok"
        if not self.configured:
            return self.cache.facts_rows(region, level), "ok" if marker else "none"   # 키가 없어도 캐시에 남은 값은 쓴다
        if (region, level) in self.failed or self.breaker.blocked():
            return self.stale_or_failed(region, level, marker)
        try:
            await self.pending.once((region, level), lambda: self.refresh(region, level))
        except Exception as error:   # noqa: BLE001  어떤 실패도 보고서를 막지 않는다(상태로만 알린다)
            if not isinstance(error, MapError):
                log.warning("학교알리미 값을 처리하지 못했습니다: %s", type(error).__name__)
            self.failed.add((region, level))
            return self.stale_or_failed(region, level, marker)
        return self.cache.facts_rows(region, level), "ok"

    def stale_or_failed(self, region: str, level: str, marker):
        """오래된 값이라도 캐시에 있으면 그것을 쓰고(상태 ok), 없으면 failed."""
        return (self.cache.facts_rows(region, level), "ok") if marker else ({}, "failed")
