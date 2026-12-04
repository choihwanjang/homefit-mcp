"""Opt-in network smoke check: tiny API sample, never prints API keys."""
import asyncio
import json
import os

from homefit.conditions import HomeConditions, recent_months
from homefit.google_routes import GoogleRoutes
from homefit.kakao import MapError
from homefit.local import KakaoLocal
from homefit.models import Location
from homefit.public_data import PublicData
from homefit.server import get_server_info


async def main():
    status = get_server_info()
    if not all(status["keys_configured"].values()):
        print(json.dumps({"status": "keys_required", "keys_configured": status["keys_configured"]}, ensure_ascii=False))
        return 2
    try:
        async with KakaoLocal(os.environ["KAKAO_REST_API_KEY"]) as maps:
            origin = await maps.resolve(Location(name="판교역"))
            destination = await maps.resolve(Location(name="여의도역"))
            region = await maps.region(origin)
        _, _, arrivals = HomeConditions(workplaces=[{"query": "여의도역"}]).normalized()
        async with GoogleRoutes(os.getenv("GOOGLE_PLACES_API_KEY") or os.getenv("GOOGLE_MAPS_API_KEY")) as routes:
            matrix = await routes.matrix([origin], [destination], arrivals)
        async with PublicData(os.environ["DATA_GO_KR_SERVICE_KEY"]) as public:
            data = await public.rents("아파트", region["code"], recent_months()[-1])
        print(json.dumps({"status": "ok" if matrix[0][0] else "route_unavailable", "kakao_region": region["name"],
                          "google_route_found": matrix[0][0] is not None, "public_records": len(data["items"]),
                          "note": "연결 테스트이며 실제 주거 추천 결과가 아닙니다."}, ensure_ascii=False))
        return 0 if matrix[0][0] else 1
    except MapError as error:
        print(json.dumps({"status": "error", "error": error.as_dict()}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
