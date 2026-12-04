from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime

import httpx

from .kakao import MapError
from .models import ResolvedLocation

GOOGLE_ROUTES_DOCS = "https://developers.google.com/maps/documentation/routes/compute_route_matrix"


class GoogleRoutes:
    """Arrival-time TRANSIT matrix, with different arrival times in separate requests."""
    def __init__(self, key: str, *, transport=None, max_elements=200):
        if not key:
            raise MapError("MISSING_GOOGLE_KEY", "GOOGLE_PLACES_API_KEY 또는 GOOGLE_MAPS_API_KEY를 설정하세요.", fatal=True)
        self.client = httpx.AsyncClient(headers={"X-Goog-Api-Key": key,
            "X-Goog-FieldMask": "originIndex,destinationIndex,duration,condition,status"},
            timeout=30, transport=transport, follow_redirects=False)
        self.calls, self.elements = 0, 0
        self.max_elements = max_elements

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def waypoint(point: ResolvedLocation):
        return {"waypoint": {"location": {"latLng": {"latitude": point.latitude, "longitude": point.longitude}}}}

    async def matrix(self, origins: list[ResolvedLocation], destinations: list[ResolvedLocation], arrivals: list[str]):
        results = [[None for _ in destinations] for _ in origins]
        groups = defaultdict(list)
        for i, arrival in enumerate(arrivals):
            groups[arrival].append(i)
        for arrival, destination_indexes in groups.items():
            chunk_size = 100 // len(destination_indexes)
            for start in range(0, len(origins), chunk_size):
                chunk = origins[start:start + chunk_size]
                count = len(chunk) * len(destination_indexes)
                if self.elements + count > self.max_elements:
                    raise MapError("GOOGLE_ELEMENT_BUDGET", "한 번의 검색에 허용한 Google 행렬 원소 수를 초과했습니다.", fatal=True)
                self.elements += count
                self.calls += 1
                try:
                    response = await self.client.post(
                        "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix",
                        json={"origins": [self.waypoint(p) for p in chunk],
                              "destinations": [self.waypoint(destinations[i]) for i in destination_indexes],
                              "travelMode": "TRANSIT", "arrivalTime": arrival, "languageCode": "ko-KR"},
                    )
                except httpx.HTTPError:
                    raise MapError("GOOGLE_UNAVAILABLE", "Google 경로 API에 연결할 수 없습니다.") from None
                if response.status_code in (401, 403, 429):
                    raise MapError("GOOGLE_ACCESS_OR_QUOTA", "Google Routes API 사용 설정·키 제한·결제 또는 호출 한도를 확인하세요.", fatal=True)
                if response.status_code != 200:
                    raise MapError("GOOGLE_HTTP_ERROR", f"Google 경로 API가 HTTP {response.status_code}를 반환했습니다.")
                try:
                    data = response.json()
                except ValueError:
                    raise MapError("INVALID_GOOGLE_RESPONSE", "Google 경로 JSON을 해석할 수 없습니다.") from None
                if not isinstance(data, list):
                    raise MapError("INVALID_GOOGLE_RESPONSE", "Google 경로 행렬 응답이 목록이 아닙니다.")
                for item in data:
                    if not isinstance(item, dict):
                        raise MapError("INVALID_GOOGLE_RESPONSE", "Google 경로 행렬 원소의 형식이 올바르지 않습니다.")
                    origin_index, dest_index = item.get("originIndex", 0), item.get("destinationIndex", 0)
                    if not (isinstance(origin_index, int) and 0 <= origin_index < len(chunk)
                            and isinstance(dest_index, int) and 0 <= dest_index < len(destination_indexes)):
                        continue
                    target = destination_indexes[dest_index]
                    duration = str(item.get("duration", ""))
                    element_status = item.get("status", {})
                    valid = (item.get("condition") == "ROUTE_EXISTS" and isinstance(element_status, dict)
                             and element_status.get("code", 0) == 0
                             and re.fullmatch(r"\d+(?:\.\d+)?s", duration) and float(duration[:-1]) > 0)
                    if valid:
                        results[start + origin_index][target] = {
                            "duration_seconds": float(duration[:-1]), "minutes": round(float(duration[:-1]) / 60, 2),
                            "arrival_time": arrival, "retrieved_at": datetime.now(UTC).isoformat(),
                            "provider": "Google Routes", "source_url": GOOGLE_ROUTES_DOCS,
                            "basis": "시간표·제공 정보에 따른 예상 통근시간·실측 아님",
                        }
        return results
