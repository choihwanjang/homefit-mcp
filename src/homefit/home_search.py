from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import quote

from .conditions import HomeConditions, recent_months
from .kakao import MapError
from .life import collect_life
from .market import clean_complexes
from .models import Location, ResolvedLocation, haversine_m
from .report import attach_burden, half_up, render


async def candidate_regions(conditions, workplaces, maps, max_regions=8):
    regions, errors = {}, []
    if conditions.region_queries:
        samples = []
        for query in conditions.region_queries:
            try:
                samples.append(await maps.resolve(Location(name=query)))
            except MapError as error:
                if error.fatal:
                    raise
                errors.append({"query": query, "error": error.as_dict()})
    else:
        lat = sum(p.latitude for p in workplaces) / len(workplaces)
        lon = sum(p.longitude for p in workplaces) / len(workplaces)
        samples = list(workplaces)
        # Region discovery works nationwide through reverse geocoding, without a Seoul-only catalog.
        offsets = [(0, 0)] + [(x, y) for radius in (0.10, 0.20, 0.35) for x, y in
                              ((radius, 0), (-radius, 0), (0, radius), (0, -radius),
                               (radius, radius), (-radius, -radius), (radius, -radius), (-radius, radius))]
        for x, y in offsets:
            if 124 <= lon + x <= 132 and 33 <= lat + y <= 39:
                samples.append(ResolvedLocation(name="후보 시군구 탐색 지점", longitude=lon + x,
                               latitude=lat + y, resolution="지역 탐색용 격자·주거 추천 지점 아님"))
    for sample in samples:
        try:
            region = await maps.region(sample)
            regions.setdefault(region["code"], region)
            if len(regions) >= max_regions:
                break
        except MapError as error:
            if error.fatal:
                raise
            errors.append({"query": sample.name, "error": error.as_dict()})
    return list(regions.values()), errors


def rank_key(item, conditions):
    times = list(item["commute"].values())
    if conditions.priority == "fair":
        main = max(times) - min(times)
    elif conditions.priority.startswith("favor:"):
        main = item["commute"][conditions.priority.split(":", 1)[1]]
    else:
        main = max(times)
    return (main, item["price"]["median_man"], max(times), item["key"])


async def search(conditions: HomeConditions, maps, routes, public, *, now=None, max_regions=8, max_complexes=40):
    conditions, assumptions, arrivals = conditions.normalized(now)
    months = recent_months(now)
    workplaces = [await maps.resolve(Location(name=w.query)) for w in conditions.workplaces]
    regions, unverified = await candidate_regions(conditions, workplaces, maps, max_regions)
    raw, incomplete_sources = [], False
    for region in regions:
        for house_type in conditions.house_types:
            for month in months:
                try:
                    batch = await public.rents(house_type, region["code"], month)
                    incomplete_sources |= not batch["complete"]
                    raw.extend({**row, "_region_code": region["code"], "_region_name": region["name"],
                                "_sido": region["sido"], "_sigungu": region["sigungu"], "_house_type": house_type,
                                "_month": month, "_retrieved_at": batch["retrieved_at"]} for row in batch["items"])
                except MapError as error:
                    if error.fatal:
                        raise
                    unverified.append({"region": region["name"], "month": month, "house_type": house_type,
                                       "error": error.as_dict()})
    complexes, cleaning_stats = clean_complexes(raw, conditions)
    complexes.sort(key=lambda c: (not c["budget_match"], c["price"]["median_man"], c["key"]))
    # An approximate travel-time model is not a safe lower bound. Use it to order routing work only.
    geocoded = []
    geocode_limit = min(len(complexes), max_complexes * 2)
    for item in complexes[:geocode_limit]:
        try:
            point = await maps.resolve(Location(name=item["address"]))
            estimate = max(haversine_m(point, work) / 1000 * 2.2 + 15 for work in workplaces)
            geocoded.append({**item, "point": point, "approximate_minutes_for_ordering_only": estimate})
        except MapError as error:
            if error.fatal:
                raise
            unverified.append({"name": item["name"], "error": error.as_dict()})
    geocoded.sort(key=lambda c: (c["approximate_minutes_for_ordering_only"], c["price"]["median_man"], c["key"]))
    selected = geocoded[:max_complexes]
    matrix = await routes.matrix([c["point"] for c in selected], workplaces, arrivals) if selected else []
    passed, near_miss, rejected = [], [], []
    for item, cells in zip(selected, matrix, strict=True):
        if any(cell is None for cell in cells):
            unverified.append({"name": item["name"], "error": {"code": "ROUTE_UNAVAILABLE",
                              "message": "직장 중 하나 이상의 도착 시각 경로를 확인하지 못했습니다."}})
            continue
        commute = {w.label: cell["minutes"] for w, cell in zip(conditions.workplaces, cells, strict=True)}
        overages = [cell["duration_seconds"] / 60 - w.max_min
                    for w, cell in zip(conditions.workplaces, cells, strict=True)]
        reasons = [f"{w.label} 통근 {half_up(cell['duration_seconds'] / 60)}분 (상한 {w.max_min}분 초과)"
                   for w, cell in zip(conditions.workplaces, cells, strict=True)
                   if cell["duration_seconds"] > w.max_min * 60]
        if not item["budget_match"]:
            reasons.append("예산 상한 이내 신규 계약은 없고, 10% 이내 초과한 계약만 있습니다.")
        point = item.pop("point")
        item.update({"commute": commute, "commute_evidence": dict(zip([w.label for w in conditions.workplaces], cells, strict=True)),
                     "coordinates": {"longitude": point.longitude, "latitude": point.latitude},
                     "links": {"google_map": "https://www.google.com/maps/search/?api=1&query=" + quote(item["address"]),
                               "naver_land_search": "https://m.land.naver.com/search/result/" + quote(item["name"])},
                     "link_status": "주소·단지명 검색 링크·현재 매물·검색 성공 미검증"})
        item.pop("approximate_minutes_for_ordering_only", None)
        if not reasons:
            passed.append(item)
        elif max(overages) <= 10:
            near_miss.append({**item, "why": reasons})
        else:
            rejected.append({"name": item["name"], "why": reasons})
    passed.sort(key=lambda c: rank_key(c, conditions))
    near_miss.sort(key=lambda c: rank_key(c, conditions))
    for item in passed[:8]:
        point = ResolvedLocation(name=item["name"], **item["coordinates"], resolution="카카오 주소 검색")
        item["life"] = await collect_life(point, {"sido": item["sido"], "sigungu": item["sigungu"]},
                                           conditions, maps, public)
    for rank, item in enumerate(passed, 1):
        item["rank"] = rank
    bounded = len(complexes) > geocode_limit or len(geocoded) > max_complexes or not conditions.region_queries
    result = {
        "status": "ok" if passed and not unverified and not incomplete_sources else "partial" if passed else "no_verified_match",
        "assumptions": assumptions, "conditions": conditions.model_dump(mode="json"), "months": months,
        "results": passed[:conditions.top_k], "near_miss": near_miss[:5], "unverified": unverified,
        "rejected": rejected[:20], "stats": {"regions": len(regions), "complexes_seen": len(complexes),
            "geocoded": len(geocoded), "routed": len(selected), "passed": len(passed), **cleaning_stats,
            "kakao_calls": maps.calls, "google_calls": routes.calls, "google_elements": routes.elements,
            "public_calls": public.calls, "public_cache_hits": public.cache_hits},
        "regions": regions, "coverage": {"bounded_search": bounded, "source_pagination_complete": not incomplete_sources,
            "max_regions": max_regions, "max_routed_complexes": max_complexes,
            "description": "직장 주변 격자 또는 명시한 지역에서 한도 내 탐색·전국의 모든 후보를 조사한 결과 아님"},
        "relaxation_suggestions": (["near_miss에 표시된 예산·통근 초과량을 확인하고 허용할 조건만 조정하세요."]
                                   if near_miss else ["탐색 지역·면적·예산·통근 상한을 하나씩 조정해 보세요."] if not passed else []),
        "limitations": [
            "신규 신고계약이 있었던 단지 후보이며 현재 매물·호가·입주 가능 여부를 확인한 결과가 아닙니다.",
            "실거래 신고 지연·정정이 있을 수 있고, 계약 유형이 비어 있는 자료는 신규로 추정하지 않고 제외했습니다.",
            "가격은 지정 전용면적 범위의 계약 기준이며 층·향·상태·보증금 조합은 서로 다를 수 있습니다. 관리비는 미포함입니다.",
            "Google Routes의 지정 도착 시각 예상시간입니다. 실측·정시 도착 보장·출근 혼잡 반영 보장이 아닙니다.",
            "생활 시설 반경은 직선거리입니다. 초등학교 도보 분은 직선거리 기반 참고 추정이며 배정 학교가 아닙니다.",
            "Google 경로 응답은 영속 캐시하지 않습니다. 동일 원자료·경로·조건이면 정렬은 동일하지만 실시간 응답은 달라질 수 있습니다.",
        ], "attribution": "통근: Google Maps / 주소·시설: Kakao Local / 실거래·병의원·상권: 각 공공데이터 제공기관",
        "generated_at": datetime.now(UTC).isoformat(),
    }
    attach_burden(result, conditions.assets_man)
    result["report_markdown"] = render(result)
    return result
