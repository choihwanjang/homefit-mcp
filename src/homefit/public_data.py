from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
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

    async def items(self, path: str, params: dict, ttl=86400):
        cached = self.cache.get(path, params) if self.cache else None
        if cached is not None:
            self.cache_hits += 1
            return {**cached, "from_cache": True}
        # 같은 시군구의 병의원처럼 같은 조회가 동시에 들어오면 한 번만 부른다.
        return await self.pending.once(PublicCache.key(path, params), lambda: self.fetch(path, params, ttl))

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

    async def get_page(self, path: str, params: dict):
        """한 쪽을 받는다. 여러 조회를 동시에 부르므로 연결 실패·5xx·429는 잠깐 쉬고 한 번만 더 해 본다.
        한 달 치가 빠지면 그 동네 시세가 달라지고, 일부만 조회된 결과는 오래 기억하지 못한다."""
        for attempt in range(2):
            if self.calls >= self.max_calls:
                raise MapError("PUBLIC_CALL_BUDGET", "공공데이터 요청 한도에 도달했습니다.", fatal=True)
            self.calls += 1
            try:
                response = await self.client.get(path, params=params)
            except httpx.HTTPError:
                if not attempt:
                    await asyncio.sleep(self.retry_wait)
                    continue
                raise MapError("PUBLIC_UNAVAILABLE", "공공데이터 API에 연결할 수 없습니다.") from None
            if (response.status_code >= 500 or response.status_code == 429) and not attempt:
                await asyncio.sleep(self.retry_wait)
                continue
            if response.status_code != 200:
                raise MapError("PUBLIC_HTTP_ERROR", f"공공데이터 API가 HTTP {response.status_code}를 반환했습니다.")
            return response
        raise AssertionError("unreachable")

    async def rents(self, house_type, region_code, month):
        path, _, source = RENT_SERVICES[house_type]
        data = await self.items(f"/1613000/{path}", {"LAWD_CD": region_code, "DEAL_YMD": month}, ttl=30 * 86400)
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
