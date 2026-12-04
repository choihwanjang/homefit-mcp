from __future__ import annotations

from .kakao import KakaoMaps, MapError
from .models import ResolvedLocation, haversine_m


class KakaoLocal(KakaoMaps):
    async def region(self, point: ResolvedLocation):
        data, at = await self.get("/v2/local/geo/coord2regioncode.json", {"x": point.longitude, "y": point.latitude})
        legal = next((d for d in data.get("documents", []) if d.get("region_type") == "B"), None)
        if not legal or len(str(legal.get("code", ""))) != 10:
            raise MapError("REGION_NOT_FOUND", "좌표의 법정동 시군구 코드를 찾지 못했습니다.")
        sido, sigungu = legal.get("region_1depth_name", ""), legal.get("region_2depth_name", "")
        return {"code": str(legal["code"])[:5], "name": f"{sido} {sigungu}".strip(), "sido": sido,
                "sigungu": sigungu, "retrieved_at": at, "sample_point": point.model_dump()}

    async def category(self, point, code, radius, query=None):
        """query가 있으면 키워드 검색을 같은 카테고리로 좁혀 쓴다(예: 병원 중 '소아청소년과')."""
        params = {"category_group_code": code, "x": point.longitude, "y": point.latitude,
                  "radius": radius, "sort": "distance", "size": 15}
        if query:
            params["query"] = query
        path = "/v2/local/search/keyword.json" if query else "/v2/local/search/category.json"
        data, at = await self.get(path, params)
        total = data.get("meta", {}).get("total_count")
        if not isinstance(total, int):
            raise MapError("INVALID_MAP_RESPONSE", "시설 검색 결과의 개수를 확인할 수 없습니다.")
        places = []
        for d in data.get("documents", []):
            place = self.place(d)
            places.append({**place.model_dump(), "straight_distance_m": round(haversine_m(point, place))})
        return {"status": "verified", "count": total, "radius_m": radius, "places": places,
                "distance_basis": "직선 반경", "retrieved_at": at, "provider": "Kakao Local",
                "count_basis": "API meta.total_count·실제 영업 여부 미검증"}
