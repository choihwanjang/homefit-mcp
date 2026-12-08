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
        pageable = data.get("meta", {}).get("pageable_count")
        return {"status": "verified", "count": total, "radius_m": radius, "places": places,
                "pageable_count": pageable if isinstance(pageable, int) else None,
                "distance_basis": "직선 반경", "retrieved_at": at, "provider": "Kakao Local",
                "count_basis": "API meta.total_count·실제 영업 여부 미검증"}

    async def keyword_near(self, point, query, radius):
        """키워드로 반경 안 장소를 거리순 15곳까지 받는다. 이름이 비슷한 다른 업종(예: '공원부동산')을 가를 수 있게
        category_name을 함께 돌려준다. count는 검색 전체 개수(meta.total_count)다."""
        params = {"query": query, "x": point.longitude, "y": point.latitude, "radius": radius,
                  "sort": "distance", "size": 15}
        data, at = await self.get("/v2/local/search/keyword.json", params)
        total = data.get("meta", {}).get("total_count")
        if not isinstance(total, int):
            raise MapError("INVALID_MAP_RESPONSE", "시설 검색 결과의 개수를 확인할 수 없습니다.")
        places = [{"name": str(d.get("place_name", "")), "category_name": str(d.get("category_name", "")),
                   "category_group_code": str(d.get("category_group_code", ""))} for d in data.get("documents", [])]
        return {"status": "verified", "count": total, "radius_m": radius, "places": places,
                "retrieved_at": at, "provider": "Kakao Local"}
