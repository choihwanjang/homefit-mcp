from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime

import httpx

from .aio import gather_limited
from .kakao import MapError
from .models import ResolvedLocation

GOOGLE_ROUTES_DOCS = "https://developers.google.com/maps/documentation/routes/compute_route_matrix"


ELEMENTS_UP_TO_3_PLACES = 200   # 장소 3곳 이하 한 번의 검색이 쓸 수 있는 Google 행렬 원소 수(최악 195)
ELEMENTS_4_PLACES = 260         # 장소 4곳(최악 260)


def route_budget(places: int) -> int:
    """자주 가는 곳 수에 맞는 한 번의 검색 원소 한도. 3곳까지는 200, 4곳은 260이다."""
    return ELEMENTS_4_PLACES if places >= 4 else ELEMENTS_UP_TO_3_PLACES


class GoogleRoutes:
    """Arrival-time TRANSIT matrix, with different arrival times in separate requests."""
    def __init__(self, key: str, *, transport=None, max_elements=200, cache=None, parallel=4):
        if not key:
            raise MapError("MISSING_GOOGLE_KEY", "GOOGLE_PLACES_API_KEY 또는 GOOGLE_MAPS_API_KEY를 설정하세요.", fatal=True)
        self.client = httpx.AsyncClient(headers={"X-Goog-Api-Key": key,
            "X-Goog-FieldMask": "originIndex,destinationIndex,duration,condition,status"},
            timeout=30, transport=transport, follow_redirects=False)
        self.calls, self.elements, self.cache_hits = 0, 0, 0
        self.max_elements = max_elements
        # cache를 주면 (출발 좌표, 도착 좌표, 도착 시각)이 같은 값은 다시 부르지 않는다. 경로 조회는 원소마다 과금된다.
        # 예산만 바꿔 다시 실행하면 동네는 거의 같으므로 대부분 여기서 채워진다. 메모리에만 둔다.
        self.cache, self.parallel = cache, parallel

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def waypoint(point: ResolvedLocation):
        return {"waypoint": {"location": {"latLng": {"latitude": point.latitude, "longitude": point.longitude}}}}

    @staticmethod
    def cell_key(origin: ResolvedLocation, destination: ResolvedLocation, arrival: str, mode: str = "arrival"):
        key = (round(origin.latitude, 6), round(origin.longitude, 6),
               round(destination.latitude, 6), round(destination.longitude, 6), arrival)
        return key if mode == "arrival" else key + (mode,)  # 방향·방식이 다르면 다른 칸(출발 시각 조회는 귀가용)

    async def matrix(self, origins: list[ResolvedLocation], destinations: list[ResolvedLocation], arrivals: list[str],
                     mode: str = "arrival"):
        """mode가 'arrival'이면 arrivals는 도착 시각, 'departure'이면 출발 시각이다(귀가 경로)."""
        results = [[None for _ in destinations] for _ in origins]
        groups = defaultdict(list)
        for i, arrival in enumerate(arrivals):
            groups[arrival].append(i)
        requests = []
        for arrival, destination_indexes in groups.items():
            missing = []
            for row, origin in enumerate(origins):
                cells = [self.cache.get(self.cell_key(origin, destinations[i], arrival, mode)) if self.cache is not None
                         else None for i in destination_indexes]
                if all(cell is not None for cell in cells):
                    self.cache_hits += len(cells)
                    for i, cell in zip(destination_indexes, cells, strict=True):
                        results[row][i] = cell
                else:
                    missing.append(row)
            chunk_size = 100 // len(destination_indexes)
            requests += [(arrival, destination_indexes, missing[start:start + chunk_size])
                         for start in range(0, len(missing), chunk_size)]
        # 한도는 네트워크 호출 전에 한꺼번에 확인한다. 일부만 부르고 멈추면 돈만 쓰고 답을 못 낸다.
        count = sum(len(rows) * len(destination_indexes) for _, destination_indexes, rows in requests)
        if self.elements + count > self.max_elements:
            raise MapError("GOOGLE_ELEMENT_BUDGET", "한 번의 검색에 허용한 Google 행렬 원소 수를 초과했습니다.", fatal=True)
        self.elements += count
        self.calls += len(requests)
        await gather_limited([lambda request=request: self.request(origins, destinations, results, *request, mode=mode)
                              for request in requests], self.parallel)
        return results

    async def request(self, origins, destinations, results, arrival, destination_indexes, rows, mode="arrival"):
        try:
            response = await self.client.post(
                "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix",
                json={"origins": [self.waypoint(origins[row]) for row in rows],
                      "destinations": [self.waypoint(destinations[i]) for i in destination_indexes],
                      "travelMode": "TRANSIT", "arrivalTime" if mode == "arrival" else "departureTime": arrival, "languageCode": "ko-KR"},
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
            if not (isinstance(origin_index, int) and 0 <= origin_index < len(rows)
                    and isinstance(dest_index, int) and 0 <= dest_index < len(destination_indexes)):
                continue
            row, target = rows[origin_index], destination_indexes[dest_index]
            duration = str(item.get("duration", ""))
            element_status = item.get("status", {})
            valid = (item.get("condition") == "ROUTE_EXISTS" and isinstance(element_status, dict)
                     and element_status.get("code", 0) == 0
                     and re.fullmatch(r"\d+(?:\.\d+)?s", duration) and float(duration[:-1]) > 0)
            if valid:
                cell = {
                    "duration_seconds": float(duration[:-1]), "minutes": round(float(duration[:-1]) / 60, 2),
                    "arrival_time" if mode == "arrival" else "departure_time": arrival, "retrieved_at": datetime.now(UTC).isoformat(),
                    "provider": "Google Routes", "source_url": GOOGLE_ROUTES_DOCS,
                    "basis": "시간표·제공 정보에 따른 예상 통근시간·실측 아님",
                }
                results[row][target] = cell
                if self.cache is not None:  # 경로가 없다는 답은 기억하지 않는다(다음에 다시 물어본다)
                    self.cache.put(self.cell_key(origins[row], destinations[target], arrival, mode), cell)
