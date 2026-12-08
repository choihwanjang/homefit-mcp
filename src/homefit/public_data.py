from __future__ import annotations

import asyncio
import json
import os
import random
import time
from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import unquote
from xml.etree.ElementTree import ParseError

import httpx
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from .aio import Pending
from .cache import PublicCache
from .kakao import MapError

RENT_SERVICES = {
    "아파트": ("RTMSDataSvcAptRent/getRTMSDataSvcAptRent", "aptNm", "https://www.data.go.kr/data/15126474/openapi.do"),
    "오피스텔": ("RTMSDataSvcOffiRent/getRTMSDataSvcOffiRent", "offiNm", "https://www.data.go.kr/data/15126475/openapi.do"),
    "연립다세대": ("RTMSDataSvcRHRent/getRTMSDataSvcRHRent", "mhouseNm", "https://www.data.go.kr/data/15126473/openapi.do"),
    # 단독·다가구는 건물명·지번·전용면적이 없다(2026-12 성동구 222건 중 지번 0건). 동네 단위로만 묶는다.
    "단독다가구": ("RTMSDataSvcSHRent/getRTMSDataSvcSHRent", None, "https://www.data.go.kr/data/15126472/openapi.do"),
}
HOSPITAL_PATH = "/B552657/HsptlAsembySearchService/getHsptlMdcncListInfoInqire"
HOSPITAL_DETAIL_PATH = "/B552657/HsptlAsembySearchService/getHsptlBassInfoInqire"
STORES_PATH = "/B553077/api/open/sdsc2/storeListInRadius"
# 입시·교과학원 소분류 코드. 2026-12 실호출에서 P1 응답 행의 indsSclsCd로 읽었고, indsSclsCd 필터가 듣는 것도 확인했다
# (대치 인근 1km: P1 전체 1,140건 중 이 코드 601건 = 필터 호출의 totalCount 601).
ACADEMY_CODE = "P10501"
ACADEMY_NAMESPACE = "derived/academy_count/v1"
ACADEMY_TTL = 30 * 86400   # HOMEFIT_ACADEMY_CACHE_SECONDS
ACADEMY_RADIUS_M = 1000


KST = timezone(timedelta(hours=9))
RECENT_RENT_MONTHS = 3   # 이번 달과 앞 두 달: 실거래 신고가 아직 들어오는 달이라 자료가 날마다 는다


def seconds_from_env(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default


def rent_ttl(month: str, today=None) -> tuple[float, bool]:
    """(보관 초, 최근 달인가). 이번 달·지난달·지지난달은 하루(HOMEFIT_RECENT_RENT_CACHE_SECONDS, 기본 86400),
    그보다 오래된 달은 30일(HOMEFIT_OLD_RENT_CACHE_SECONDS). 같은 날 같은 조건이면 같은 자료로 순위를 내려는 것이다."""
    today = today or datetime.now(KST).date()
    index = today.year * 12 + today.month - (int(month[:4]) * 12 + int(month[4:6]))
    if 0 <= index < RECENT_RENT_MONTHS:
        return seconds_from_env("HOMEFIT_RECENT_RENT_CACHE_SECONDS", 86400), True
    return seconds_from_env("HOMEFIT_OLD_RENT_CACHE_SECONDS", 30 * 86400), False


AREA_BANDS = ("≤40", "40~60", "60~85", ">85")


def area_band(area: float | None) -> str:
    if area is None:
        return "none"
    return AREA_BANDS[0] if area <= 40 else AREA_BANDS[1] if area <= 60 else AREA_BANDS[2] if area <= 85 else AREA_BANDS[3]


def bands_for(area_range) -> list[str]:
    """전용면적 범위와 겹치는 면적대 목록(단독·다가구는 'none'도 포함)."""
    low, high = area_range
    return [band for band, (a, b) in zip(AREA_BANDS, ((0, 40), (40, 60), (60, 85), (85, 10_000)), strict=True)
            if low <= b and high >= a] + ["none"]


def index_rows(items: list[dict]) -> list[tuple]:
    """한 시군구·유형·월의 실거래 → 색인 행. 신규 계약만, 전세는 보증금·월세는 월세(와 보증금) 기준."""
    from statistics import median, quantiles

    def number(value):
        text = str(value or "").replace(",", "").strip()
        try:
            return float(text)
        except ValueError:
            return None

    buckets: dict[tuple, list[tuple]] = {}
    for row in items:
        if str(row.get("contractType", "")).strip() != "신규":
            continue
        deposit, rent = number(row.get("deposit")), number(row.get("monthlyRent"))
        if deposit is None or rent is None or row.get("cdealType") == "Y":
            continue
        area = number(row.get("excluUseAr"))
        deal = "전세" if rent == 0 else "월세"
        buckets.setdefault((deal, area_band(area)), []).append((deposit, rent))
    rows = []
    for (deal, band), values in buckets.items():
        main = sorted(v[1] if deal == "월세" else v[0] for v in values)
        deposits = sorted(v[0] for v in values)

        def q25(ordered):
            return ordered[0] if len(ordered) < 4 else quantiles(ordered, n=4, method="inclusive")[0]
        rows.append((deal, band, q25(main), median(main), len(main), q25(deposits) if deal == "월세" else None))
    return rows


STORES_PARALLEL = 2      # 상가정보 동시 호출 수(프로세스 전체). 학원 수·생활 가게 조회가 한꺼번에 몰리면 429가 났다(2026-12).
RATE_LIMIT_RETRIES = 2   # 429면 0.5초, 1초 쉬고 다시
STORES_RATE_LIMIT_RETRIES = 4   # 상가정보만: 0.5·1·2·4초(×0.8~1.3 흔들기) 쉬고 다시. 학원 수를 한꺼번에 셀 때 429가 잦았다(2026-12).
ACADEMY_TIMEOUT = 8   # 학원 수 조회 한 번의 제한 시간(초). 기본 20초를 다 기다리면 단계 시간 상한을 넘기기 쉽다.
# 상가정보 게이트웨이는 순간 호출이 몰리면(초당 10번 남짓) 429를 주고, 그 뒤 약 1분 동안 이 키의 상가정보 호출을
# 모두 막는다(x-ratelimit-remaining 0, 2026-12-08 실측). 막힌 동안 다시 해 봐야 소용이 없으므로
# (1) 보내는 간격을 STORES_MIN_INTERVAL초 이상으로 벌리고 (2) 429를 받으면 STORES_BLOCK_SECONDS 동안 상가정보 호출을 바로 실패로 돌린다.
STORES_MIN_INTERVAL = 0.2
STORES_BLOCK_SECONDS = 60.0
_STORES_GATES: dict[int, asyncio.Semaphore] = {}
_STORES_PACE: dict[str, float] = {"next": 0.0, "blocked_until": 0.0}
_STORES_PACE_LOCKS: dict[int, asyncio.Lock] = {}


def stores_pace_lock() -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    lock = _STORES_PACE_LOCKS.get(loop_id)
    if lock is None:
        _STORES_PACE_LOCKS.clear()
        lock = _STORES_PACE_LOCKS[loop_id] = asyncio.Lock()
    return lock


async def stores_wait_turn() -> None:
    """상가정보 요청 시작 간격을 프로세스 전체에서 STORES_MIN_INTERVAL초 이상으로 둔다. 막힌 동안이면 바로 실패한다."""
    loop = asyncio.get_running_loop()
    if loop.time() < _STORES_PACE["blocked_until"]:
        raise MapError("PUBLIC_HTTP_ERROR", "공공데이터 API가 HTTP 429를 반환했습니다.", details={"http_status": 429})
    async with stores_pace_lock():
        wait = _STORES_PACE["next"] - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        _STORES_PACE["next"] = loop.time() + STORES_MIN_INTERVAL


def stores_block() -> None:
    _STORES_PACE["blocked_until"] = asyncio.get_running_loop().time() + STORES_BLOCK_SECONDS


def stores_gate() -> asyncio.Semaphore:
    """이벤트 루프마다 하나(테스트는 루프를 새로 만든다)."""
    loop_id = id(asyncio.get_running_loop())
    gate = _STORES_GATES.get(loop_id)
    if gate is None:
        _STORES_GATES.clear()
        gate = _STORES_GATES[loop_id] = asyncio.Semaphore(STORES_PARALLEL)
    return gate


class PublicData:
    def __init__(self, key: str, cache: PublicCache | None = None, *, transport=None, max_calls=100):
        if not key:
            raise MapError("MISSING_PUBLIC_DATA_KEY", "DATA_GO_KR_SERVICE_KEY와 각 공공데이터 서비스 활용신청을 확인하세요.", fatal=True)
        # Accept either portal key form. httpx performs URL encoding exactly once.
        self.key = unquote(key.strip())
        self.cache = cache
        self.client = httpx.AsyncClient(base_url="https://apis.data.go.kr", timeout=20, transport=transport,
                                         follow_redirects=False)
        self.calls, self.cache_hits, self.max_calls = 0, 0, max_calls
        self.stale_used = 0   # 새로 받지 못해 보관 기간이 지난 응답을 대신 쓴 횟수
        self.pending = Pending()
        self.retry_wait = 0.5

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def parse_response(content: bytes):
        if len(content) > 10_000_000:
            raise MapError("PUBLIC_RESPONSE_TOO_LARGE", "공공데이터 응답 크기 제한을 초과했습니다.")
        try:
            if content.lstrip().startswith(b"{"):
                root = json.loads(content)
                root = root.get("response", root)
                header, body = root.get("header", {}), root.get("body", {})
                code = str(header.get("resultCode", header.get("resultCd", "")))
                items = body.get("items", []) or []
                if isinstance(items, dict):
                    items = items.get("item", []) or []
                if isinstance(items, dict):
                    items = [items]
                total = body.get("totalCount")
            else:
                root = fromstring(content)
                code = root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or ""
                body = root.find(".//body")
                if body is None and code in {"00", "000", "0000", "0"}:
                    raise ValueError("Missing body")
                items = [{child.tag: (child.text or "").strip() for child in item}
                         for item in root.findall(".//items/item")]
                total = root.findtext(".//totalCount")
            if code not in {"00", "000", "0000", "0", "INFO-000"}:
                raise MapError("PUBLIC_SERVICE_ERROR", "공공데이터 서비스가 오류를 반환했습니다. 키·활용승인·일일 한도를 확인하세요.",
                               details={"provider_code": code or "MISSING_CODE"},
                               fatal=code in {"20", "22", "30", "31", "SERVICE_KEY_IS_NOT_REGISTERED_ERROR"})
            if not isinstance(items, list) or total is None:
                raise ValueError("Missing items/count")
            total = int(total)
            if total < 0 or any(not isinstance(item, dict) for item in items):
                raise ValueError("Invalid count/items")
            return items, total
        except MapError:
            raise
        except (ValueError, TypeError, AttributeError, KeyError, ParseError, DefusedXmlException):
            raise MapError("INVALID_PUBLIC_RESPONSE", "공공데이터 응답을 해석할 수 없습니다. 빈 결과로 처리하지 않습니다.") from None

    async def items(self, path: str, params: dict, ttl=86400, max_age: float | None = None, stale_ok: bool = False):
        """max_age: 받은 지 이만큼(초) 지난 캐시는 새로 받는다(예전에 더 길게 보관한 응답이 남아 있어도).
        stale_ok: 새로 받는 데 실패하면 보관 기간이 지난 응답이라도 쓴다."""
        cached = self.cache.get(path, params) if self.cache else None
        old = None
        if cached is not None and max_age is not None and self.age_seconds(cached) > max_age:
            old, cached = cached, None
        if cached is not None:
            self.cache_hits += 1
            return {**cached, "from_cache": True}
        if stale_ok and old is None and self.cache and hasattr(self.cache, "get_stale"):
            old = self.cache.get_stale(path, params)
        try:
            # 같은 시군구의 병의원처럼 같은 조회가 동시에 들어오면 한 번만 부른다.
            return await self.pending.once(PublicCache.key(path, params), lambda: self.fetch(path, params, ttl))
        except MapError as error:
            if old is None or (error.fatal and error.code != "PUBLIC_CALL_BUDGET"):
                raise
            self.stale_used += 1
            return {**old, "from_cache": True, "stale": True}

    @staticmethod
    def age_seconds(cached: dict) -> float:
        try:
            return time.time() - datetime.fromisoformat(cached["retrieved_at"]).timestamp()
        except (KeyError, ValueError, TypeError):
            return 0.0

    async def fetch(self, path: str, params: dict, ttl):
        rows, total, at = [], None, datetime.now(UTC).isoformat()
        for page in range(1, 11):
            response = await self.get_page(path, {**params, "serviceKey": self.key, "numOfRows": 1000, "pageNo": page})
            page_rows, total = self.parse_response(response.content)
            rows.extend(page_rows)
            if len(rows) >= total or not page_rows:
                break
        complete = len(rows) >= (total or 0)
        result = {"items": rows, "total_count": total, "complete": complete, "retrieved_at": at, "from_cache": False}
        if self.cache and complete:
            self.cache.put(path, params, result, ttl)
        return result

    async def get_page(self, path: str, params: dict, timeout: float | None = None):
        """한 쪽을 받는다. 상가정보는 짧은 시간에 몰리면 429를 주므로 프로세스 전체에서 동시에 STORES_PARALLEL개만 보낸다."""
        if path != STORES_PATH:
            return await self.get_page_once(path, params, timeout)
        async with stores_gate():
            return await self.get_page_once(path, params, timeout)

    async def get_page_once(self, path: str, params: dict, timeout: float | None = None):
        """연결 실패·5xx는 잠깐 쉬고 한 번만 더 해 본다. 429(호출 빈도 제한)는 쉬는 시간을 늘려 가며 더 해 본다
        (상가정보는 네 번까지, 0.5·1·2·4초에 0.8~1.3배 흔들기. 다른 서비스는 두 번까지).
        한 달 치가 빠지면 그 동네 시세가 달라지고, 일부만 조회된 결과는 오래 기억하지 못한다."""
        attempt = 0
        rate_retries = STORES_RATE_LIMIT_RETRIES if path == STORES_PATH else RATE_LIMIT_RETRIES
        options = {} if timeout is None else {"timeout": timeout}
        while True:
            if self.calls >= self.max_calls:
                raise MapError("PUBLIC_CALL_BUDGET", "공공데이터 요청 한도에 도달했습니다.", fatal=True)
            if path == STORES_PATH and STORES_MIN_INTERVAL > 0:
                await stores_wait_turn()
            self.calls += 1
            try:
                response = await self.client.get(path, params=params, **options)
            except httpx.HTTPError as error:
                if not attempt:
                    attempt += 1
                    await asyncio.sleep(self.retry_wait)
                    continue
                # 진단용으로 예외 클래스 이름만 남긴다(오류 글에는 요청 주소·키가 섞일 수 있어 담지 않는다).
                raise MapError("PUBLIC_UNAVAILABLE", "공공데이터 API에 연결할 수 없습니다.",
                               details={"error_class": type(error).__name__}) from None
            if path == STORES_PATH and response.status_code == 429 and STORES_MIN_INTERVAL > 0:
                stores_block()   # 약 1분 동안 막히므로 다시 해 보지 않고 바로 실패로 돌린다
                raise MapError("PUBLIC_HTTP_ERROR", "공공데이터 API가 HTTP 429를 반환했습니다.", details={"http_status": 429})
            retry = (response.status_code == 429 and attempt < rate_retries) or (
                response.status_code >= 500 and not attempt)
            if retry:
                attempt += 1
                if path == STORES_PATH and response.status_code == 429:
                    await asyncio.sleep(self.retry_wait * 2 ** (attempt - 1) * random.uniform(0.8, 1.3))
                else:
                    await asyncio.sleep(self.retry_wait * attempt)
                continue
            if response.status_code != 200:
                raise MapError("PUBLIC_HTTP_ERROR", f"공공데이터 API가 HTTP {response.status_code}를 반환했습니다.",
                               details={"http_status": response.status_code})
            return response

    async def rents(self, house_type, region_code, month):
        path, _, source = RENT_SERVICES[house_type]
        ttl, recent = rent_ttl(month)
        data = await self.items(f"/1613000/{path}", {"LAWD_CD": region_code, "DEAL_YMD": month}, ttl=ttl,
                                max_age=ttl if recent else None, stale_ok=True)
        self.index_month(region_code, house_type, month, data)
        return {**data, "source_url": source, "month": month, "house_type": house_type}

    def index_month(self, region_code, house_type, month, data):
        """받을 때마다 그 시군구·유형·월의 값을 색인에 쓴다(쓸수록 채워진다). 완전히 받은 달만."""
        cache = self.cache
        if cache is None or not hasattr(cache, "index_put") or not data.get("complete", True):
            return
        try:
            if not cache.index_has(region_code, house_type, month):
                cache.index_put(region_code, house_type, month, index_rows(data["items"]))
        except Exception:  # noqa: BLE001  색인은 보조 자료라 실패해도 조회를 막지 않는다
            return

    def region_status(self, codes, house_types, deal, area, budget, field="q25"):
        """시군구별 '싼 쪽 1/4이 예산×1.1 이하인지'(ok/over/unknown). 색인이 없으면 모두 unknown."""
        cache = self.cache
        if cache is None or not hasattr(cache, "index_status") or budget is None:
            return {code: "unknown" for code in codes}
        try:
            return cache.index_status(codes, house_types, deal, bands_for(area), budget * 1.1, field)
        except Exception:  # noqa: BLE001
            return {code: "unknown" for code in codes}

    async def hospitals(self, sido, sigungu):
        return await self.items(HOSPITAL_PATH, {"Q0": sido, "Q1": sigungu, "QD": "D002"}, ttl=7 * 86400)

    async def hospital_detail(self, hospital_id):
        return await self.items(HOSPITAL_DETAIL_PATH, {"HPID": hospital_id}, ttl=7 * 86400)

    async def stores(self, longitude, latitude, radius=500):
        return await self.items(STORES_PATH, {"cx": longitude, "cy": latitude, "radius": radius, "type": "json"},
                                ttl=7 * 86400)

    async def academy_count(self, longitude, latitude):
        """반경 1km 입시·교과학원 수. 소분류 코드 필터로 한 건만 받아 totalCount를 읽는다(호출 1회, 행은 저장하지 않음).
        파생 값 {count, complete, retrieved_at}만 30일 보관하고(HOMEFIT_ACADEMY_CACHE_SECONDS), 새로 받지 못하면
        보관 기간이 지난 값을 stale로 대신 쓴다. 좌표는 소수 3자리(약 100m)로 맞춰 같은 동네 점이 같은 값을 쓴다."""
        params = {"cx": round(float(longitude), 3), "cy": round(float(latitude), 3), "radius": ACADEMY_RADIUS_M,
                  "indsSclsCd": ACADEMY_CODE, "type": "json"}
        cached = self.cache.get(ACADEMY_NAMESPACE, params) if self.cache else None
        if cached is not None:
            self.cache_hits += 1
            return {**cached, "from_cache": True}
        old = self.cache.get_stale(ACADEMY_NAMESPACE, params) if self.cache and hasattr(self.cache, "get_stale") else None
        try:
            return await self.pending.once(PublicCache.key(ACADEMY_NAMESPACE, params), lambda: self.fetch_academy(params))
        except MapError as error:
            if old is None or (error.fatal and error.code != "PUBLIC_CALL_BUDGET"):
                raise
            self.stale_used += 1
            return {**old, "from_cache": True, "stale": True}

    def academy_cached(self, longitude, latitude):
        """디스크 캐시에 새 값이 있으면 그 값, 없으면 None. 외부 호출을 하지 않는다(보관 기간이 지난 값은 쓰지 않는다)."""
        if not self.cache:
            return None
        params = {"cx": round(float(longitude), 3), "cy": round(float(latitude), 3), "radius": ACADEMY_RADIUS_M,
                  "indsSclsCd": ACADEMY_CODE, "type": "json"}
        try:
            return self.cache.get(ACADEMY_NAMESPACE, params)
        except Exception:  # noqa: BLE001  보조 조회라 실패하면 없는 것으로 본다
            return None

    async def fetch_academy(self, params: dict):
        at = datetime.now(UTC).isoformat()
        response = await self.get_page(STORES_PATH, {**params, "serviceKey": self.key, "numOfRows": 1, "pageNo": 1},
                                       timeout=ACADEMY_TIMEOUT)
        rows, total = self.parse_response(response.content)
        if any(row.get("indsSclsCd") != ACADEMY_CODE for row in rows):   # 필터가 듣지 않은 응답을 학원 수로 쓰지 않는다
            raise MapError("INVALID_PUBLIC_RESPONSE", "공공데이터 응답을 해석할 수 없습니다. 빈 결과로 처리하지 않습니다.")
        result = {"count": total, "complete": True, "retrieved_at": at}
        if self.cache:
            self.cache.put(ACADEMY_NAMESPACE, params, result, seconds_from_env("HOMEFIT_ACADEMY_CACHE_SECONDS", ACADEMY_TTL))
        return {**result, "from_cache": False}
