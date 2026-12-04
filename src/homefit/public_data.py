from __future__ import annotations

import json
from datetime import UTC, datetime
from urllib.parse import unquote
from xml.etree.ElementTree import ParseError

import httpx
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from .cache import PublicCache
from .kakao import MapError

RENT_SERVICES = {
    "아파트": ("RTMSDataSvcAptRent/getRTMSDataSvcAptRent", "aptNm", "https://www.data.go.kr/data/15126474/openapi.do"),
    "오피스텔": ("RTMSDataSvcOffiRent/getRTMSDataSvcOffiRent", "offiNm", "https://www.data.go.kr/data/15126475/openapi.do"),
    "연립다세대": ("RTMSDataSvcRHRent/getRTMSDataSvcRHRent", "mhouseNm", "https://www.data.go.kr/data/15126473/openapi.do"),
}
HOSPITAL_PATH = "/B552657/HsptlAsembySearchService/getHsptlMdcncListInfoInqire"
HOSPITAL_DETAIL_PATH = "/B552657/HsptlAsembySearchService/getHsptlBassInfoInqire"
STORES_PATH = "/B553077/api/open/sdsc2/storeListInRadius"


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
        rows, total, at = [], None, datetime.now(UTC).isoformat()
        for page in range(1, 11):
            if self.calls >= self.max_calls:
                raise MapError("PUBLIC_CALL_BUDGET", "공공데이터 요청 한도에 도달했습니다.", fatal=True)
            self.calls += 1
            try:
                response = await self.client.get(path, params={**params, "serviceKey": self.key,
                                                                "numOfRows": 1000, "pageNo": page})
            except httpx.HTTPError:
                raise MapError("PUBLIC_UNAVAILABLE", "공공데이터 API에 연결할 수 없습니다.") from None
            if response.status_code != 200:
                raise MapError("PUBLIC_HTTP_ERROR", f"공공데이터 API가 HTTP {response.status_code}를 반환했습니다.")
            page_rows, total = self.parse_response(response.content)
            rows.extend(page_rows)
            if len(rows) >= total or not page_rows:
                break
        complete = len(rows) >= (total or 0)
        result = {"items": rows, "total_count": total, "complete": complete, "retrieved_at": at, "from_cache": False}
        if self.cache and complete:
            self.cache.put(path, params, result, ttl)
        return result

    async def rents(self, house_type, region_code, month):
        path, _, source = RENT_SERVICES[house_type]
        data = await self.items(f"/1613000/{path}", {"LAWD_CD": region_code, "DEAL_YMD": month}, ttl=30 * 86400)
        return {**data, "source_url": source, "month": month, "house_type": house_type}

    async def hospitals(self, sido, sigungu):
        return await self.items(HOSPITAL_PATH, {"Q0": sido, "Q1": sigungu, "QD": "D002"}, ttl=7 * 86400)

    async def hospital_detail(self, hospital_id):
        return await self.items(HOSPITAL_DETAIL_PATH, {"HPID": hospital_id}, ttl=7 * 86400)

    async def stores(self, longitude, latitude, radius=500):
        return await self.items(STORES_PATH, {"cx": longitude, "cy": latitude, "radius": radius, "type": "json"},
                                ttl=7 * 86400)
