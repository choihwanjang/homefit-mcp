from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from .aio import Pending
from .models import Location, ResolvedLocation, haversine_m

DOCS_URL = "https://developers.kakao.com/docs/ko/kakaomap/rest-api"


class MapError(Exception):
    def __init__(self, code: str, message: str, *, details: dict | None = None, fatal: bool = False):
        super().__init__(message)
        self.code, self.message, self.details, self.fatal = code, message, details or {}, fatal

    def as_dict(self):
        return {"code": self.code, "message": self.message, **self.details}


LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-]{24,}")


def rejection_reason(service: str, response: httpx.Response, secret: str = "") -> str:
    """키를 거부한 서비스가 JSON으로 밝힌 사유(예: 카카오의 'ip mismatched! callerIp=…', 'App disabled …').
    배포 서버 로그를 볼 수 없을 때 원인을 가리려고 남긴다. 형식 없는 본문은 담지 않고, 키와 키처럼 보이는
    긴 글자열은 지우고 160자로 자른다."""
    try:
        body = response.json()
    except ValueError:
        body = None
    reason = ""
    if isinstance(body, dict):
        reason = f"{body.get('errorType') or body.get('code') or ''} {body.get('message') or body.get('msg') or ''}"
        if secret:
            reason = reason.replace(secret, "[가림]")
        reason = LONG_TOKEN.sub("[가림]", reason.strip())[:160]
    return f"{service} HTTP {response.status_code}" + (f" {reason}" if reason else "")


def address_key(text: str) -> str:
    """'경기도 용인시 기흥구 보라동 570' → '경기용인시기흥구보라동570'. 시도는 짧은 이름으로, 띄어쓰기는 뺀다."""
    from .market import SIDO_SHORT
    tokens = (text or "").split()
    if tokens and tokens[0] in SIDO_SHORT:
        tokens[0] = SIDO_SHORT[tokens[0]]
    return "".join(tokens)


def same_address(query: str, document: dict) -> bool:
    key = address_key(query)
    names = [document.get("address_name"), (document.get("address") or {}).get("address_name"),
             (document.get("road_address") or {}).get("address_name")]
    return bool(key) and any(name and address_key(name) == key for name in names)


class KakaoMaps:
    """One request-scoped client; no persistent storage of queried locations."""

    def __init__(self, key: str, *, transport: httpx.AsyncBaseTransport | None = None, max_calls: int = 100,
                 shared_cache=None):
        if not key or key.strip().lower() in {"your-key", "your_api_key", "여기에_키_입력"}:
            raise MapError("MISSING_API_KEY", "프로젝트 .env의 KAKAO_REST_API_KEY를 설정하세요.", fatal=True)
        self.client = httpx.AsyncClient(
            base_url="https://dapi.kakao.com", headers={"Authorization": f"KakaoAK {key.strip()}"},
            timeout=httpx.Timeout(12), transport=transport, follow_redirects=False,
        )
        self.calls = 0
        self.max_calls = max_calls
        # shared_cache를 주면 요청 사이에도 같은 응답을 다시 쓴다(메모리에만 둔다). 없으면 이 요청 안에서만 쓴다.
        self.cache = shared_cache if shared_cache is not None else {}
        self.pending = Pending()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    async def get(self, path: str, params: dict[str, Any]) -> tuple[dict, str]:
        cache_key = (path, tuple(sorted(params.items())))
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        return await self.pending.once(cache_key, lambda: self.fetch(cache_key, path, params))

    async def fetch(self, cache_key, path: str, params: dict[str, Any]) -> tuple[dict, str]:
        for attempt in range(2):
            if self.calls >= self.max_calls:
                raise MapError("CALL_BUDGET_EXCEEDED", "한 번의 추천에 허용된 지도 호출 수를 초과했습니다.", fatal=True)
            self.calls += 1
            try:
                response = await self.client.get(path, params=params)
            except (httpx.TimeoutException, httpx.NetworkError):
                if not attempt:
                    await asyncio.sleep(0.2)
                    continue
                raise MapError("MAP_UNAVAILABLE", "지도 API 연결 시간이 초과되었거나 연결할 수 없습니다.") from None
            status = response.status_code
            if status in (401, 403):
                raise MapError("MAP_AUTH_ERROR", "카카오 REST API 키와 카카오맵 사용 설정·접근 권한을 확인하세요.", fatal=True,
                               details={"diagnostic": rejection_reason(
                                   "kakao", response, self.client.headers.get("Authorization", "").removeprefix("KakaoAK "))})
            if status == 429:
                raise MapError("MAP_QUOTA_EXCEEDED", "카카오 API 호출 한도에 도달했습니다. 자동 반복 호출을 중단합니다.", fatal=True)
            if status >= 500 and not attempt:
                await asyncio.sleep(0.2)
                continue
            if status != 200:
                raise MapError("MAP_HTTP_ERROR", f"지도 API가 HTTP {status}를 반환했습니다.")
            try:
                data = response.json()
            except ValueError:
                raise MapError("INVALID_MAP_RESPONSE", "지도 API의 JSON 응답을 해석할 수 없습니다.") from None
            if not isinstance(data, dict):
                raise MapError("INVALID_MAP_RESPONSE", "지도 API 응답 형식이 올바르지 않습니다.")
            retrieved = datetime.now(UTC).isoformat()
            self.cache[cache_key] = (data, retrieved)
            return data, retrieved
        raise AssertionError("unreachable")

    @staticmethod
    def place(document: dict) -> ResolvedLocation:
        try:
            return ResolvedLocation(
                name=document["place_name"], longitude=float(document["x"]), latitude=float(document["y"]),
                address=document.get("road_address_name") or document.get("address_name", ""),
                source_url=document.get("place_url") or None, resolution="카카오 장소 검색",
            )
        except (KeyError, TypeError, ValueError):
            raise MapError("INVALID_MAP_RESPONSE", "장소 응답에 이름 또는 좌표가 누락되었습니다.") from None

    async def search(self, query: str, *, center: tuple[float, float] | None = None, radius_m: int = 20000):
        params: dict[str, Any] = {"query": query, "size": 5}
        if center:
            params.update({"x": f"{center[1]:.6f}", "y": f"{center[0]:.6f}", "radius": radius_m})
        data, at = await self.get("/v2/local/search/keyword.json", params)
        return [self.place(d) for d in data.get("documents", [])], at

    async def station(self, name: str) -> list[ResolvedLocation]:
        """'군자' → 지하철역 '군자역'. 카카오의 지하철역 분류(SW8)로 찾고, '군자역 5호선'처럼 노선이 붙은 이름은
        노선을 떼어 '<이름>역'과 정확히 같은 문서만 돌려준다. 없으면 빈 목록."""
        target = f"{name}역"
        data, _ = await self.get("/v2/local/search/keyword.json",
                                 {"query": target, "category_group_code": "SW8", "size": 5})
        found = []
        for document in data.get("documents", []):
            title = re.sub(r"\s+\S*(?:호선|선)$", "", str(document.get("place_name") or "").strip())
            if title.replace(" ", "") == target:
                found.append(self.place(document).model_copy(update={"name": title}))
        return found

    async def resolve(self, location: Location) -> ResolvedLocation:
        if location.longitude is not None:
            return ResolvedLocation(
                **location.model_dump(), resolution="사용자 제공 좌표·미검증",
            )
        data, _ = await self.get("/v2/local/search/address.json", {"query": location.name, "size": 5})
        documents = data.get("documents", [])
        if not (len(documents) == 1 and data.get("meta", {}).get("total_count", 1) == 1):
            # 카카오는 '보라동 570'에 '지곡동 570'처럼 번지가 같은 다른 동을 함께 돌려준다. 주소가 그대로 맞는 것이
            # 하나뿐이면 그것을 쓴다(단지 주소가 이 경우로 버려져 동네가 통째로 '위치를 찾지 못함'이 되곤 했다).
            matched = [d for d in documents if same_address(location.name, d)]
            documents = matched if len(matched) == 1 else documents
        if len(documents) == 1:
            d = documents[0]
            try:
                return ResolvedLocation(
                    name=location.name, longitude=float(d["x"]), latitude=float(d["y"]),
                    address=d.get("address_name", ""), resolution="카카오 주소 검색",
                )
            except (KeyError, ValueError, TypeError):
                raise MapError("INVALID_MAP_RESPONSE", "주소 검색 응답에 좌표가 없습니다.") from None
        from .place_region import address_in_region, region_center, region_hint
        hint, rest = region_hint(location.name)
        places, _ = await self.search(location.name)
        pool = places
        if hint:
            pool = [p for p in places if address_in_region(p.address, hint)]
            center = None if pool else region_center(hint)
            if not pool and center:
                retried, _ = await self.search(rest, center=center)
                pool = [p for p in retried if address_in_region(p.address, hint)]
            if not pool:
                pool = places   # 그 지역에서 끝내 못 찾았다: 지역 없이 찾은 후보를 쓰고, 어긋남은 호출한 쪽이 알린다
        if not pool:
            raise MapError("LOCATION_NOT_FOUND", f"장소를 찾을 수 없습니다: {location.name}")
        # Different lines of the same station can share a name and nearby entrances.
        def normalized(value):
            value = re.sub(r"\s+\S*(?:호선|선)$", "", value)
            return re.sub(r"^(서울특별시|서울)\s*", "", value).replace(" ", "")
        names = {normalized(location.name)} | ({normalized(rest)} if hint else set())
        exact = [p for p in pool if normalized(p.name) in names]
        if len(exact) == 1:
            return exact[0]
        if exact and all(haversine_m(exact[0], p) <= 250 for p in exact):
            return exact[0].model_copy(update={"resolution": "동일 역의 250m 이내 대표 검색 지점"})
        if len(pool) == 1:
            return pool[0]
        raise MapError(
            "AMBIGUOUS_LOCATION", f"'{location.name}'은 여러 지점이 있습니다. 정확한 건물명 또는 도로명 주소를 입력하세요.",
            details={"matches": [p.model_dump() for p in pool]},
        )

    async def transit(self, origin: ResolvedLocation, destination: ResolvedLocation):
        data, at = await self.get("/v2/routing/publictraffic", {
            "start_x": origin.longitude, "start_y": origin.latitude,
            "end_x": destination.longitude, "end_y": destination.latitude,
        })
        if data.get("status") != "OK":
            raise MapError("ROUTE_NOT_FOUND", "대중교통 경로를 확인할 수 없습니다.",
                           details={"provider_status": str(data.get("status", "MISSING_STATUS"))})
        routes = []
        for route in data.get("routes", []):
            p = route.get("properties", {})
            seconds, transfers = p.get("totalTime"), p.get("transfers")
            if (isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0
                    and isinstance(transfers, int) and transfers >= 0):
                routes.append(p)
        if not routes:
            raise MapError("INVALID_ROUTE_RESPONSE", "유효한 대중교통 소요 시간이 없습니다. 0분으로 처리하지 않습니다.")
        best = min(routes, key=lambda p: (p["totalTime"], p["transfers"]))
        return {
            "duration_seconds": best["totalTime"], "duration_minutes": round(best["totalTime"] / 60, 2),
            "transfers": best["transfers"], "route_type": best.get("type"),
            "source_url": data.get("properties", {}).get("landingURL") or DOCS_URL,
            "retrieved_at": at, "basis": "API 조회 시점의 최단 소요시간 경로·출근 시간대 예측 아님",
        }

    async def amenity(self, center: ResolvedLocation, kind: str, radius: int):
        categories = {"마트": "MT1", "편의점": "CS2", "병원": "HP8", "약국": "PM9", "어린이집": "PS3"}
        params = {"x": center.longitude, "y": center.latitude, "radius": radius, "sort": "distance", "size": 5}
        path = "/v2/local/search/category.json" if kind in categories else "/v2/local/search/keyword.json"
        params.update({"category_group_code": categories[kind]} if kind in categories else {"query": kind})
        data, at = await self.get(path, params)
        places = []
        for d in data.get("documents", []):
            point = self.place(d)
            # Geographic distance, never label it as a walking distance.
            distance = haversine_m(center, point)
            if distance <= radius:
                places.append({**point.model_dump(), "distance_m": round(distance), "distance_basis": "직선거리"})
        places.sort(key=lambda p: (p["distance_m"], p["name"]))
        return {"kind": kind, "status": "verified", "places": places, "retrieved_at": at,
                "source_url": DOCS_URL, "scope": "검색 결과 최대 5건·전체 시설 수 아님"}
