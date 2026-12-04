from __future__ import annotations

from datetime import UTC, datetime

from .kakao import DOCS_URL, KakaoMaps, MapError
from .models import Location, RecommendationRequest

DEFAULT_CANDIDATES = [
    "서울 사당역", "서울 대방역", "서울 당산역", "서울 신도림역",
    "서울 서울대입구역", "서울 왕십리역", "서울 공덕역", "서울 건대입구역",
]


def score_candidate(commutes: list[dict], amenities: list[dict], request: RecommendationRequest):
    ratios = [c["duration_seconds"] / (w.max_commute_minutes * 60)
              for c, w in zip(commutes, request.workplaces, strict=True)]
    worst_ratio = max(ratios)
    weighted_ratio = sum(r * w.days_per_week for r, w in zip(ratios, request.workplaces, strict=True))
    weighted_ratio /= sum(w.days_per_week for w in request.workplaces)
    commute_score = max(0, 1 - (0.7 * worst_ratio + 0.3 * weighted_ratio))
    amenity_score = 0.0
    if amenities:
        amenity_score = sum(
            max(0, 1 - a["places"][0]["distance_m"] / request.radius_m) if a["places"] else 0
            for a in amenities
        ) / len(amenities)
    weight = request.commute_weight if amenities else 1.0
    return {"total": round(100 * (weight * commute_score + (1 - weight) * amenity_score), 4),
            "commute": round(100 * commute_score, 4), "amenities": round(100 * amenity_score, 4)}


async def recommend(request: RecommendationRequest, maps: KakaoMaps) -> dict:
    workplaces = [await maps.resolve(w.location) for w in request.workplaces]
    candidates = request.candidates or [Location(name=name) for name in DEFAULT_CANDIDATES]
    eligible, excluded, unverified = [], [], []
    seen_coordinates = set()
    aborted = False
    evaluated = 0
    for index, candidate in enumerate(candidates):
        evaluated += 1
        try:
            center = await maps.resolve(candidate)
            coordinate = (round(center.longitude, 5), round(center.latitude, 5))
            if coordinate in seen_coordinates:
                excluded.append({"name": candidate.name, "reason": "이미 평가한 동일 대표 지점입니다."})
                continue
            seen_coordinates.add(coordinate)
            commutes = []
            for workplace, point in zip(request.workplaces, workplaces, strict=True):
                route = await maps.transit(center, point)
                commutes.append({"workplace": point.model_dump(), "days_per_week": workplace.days_per_week,
                                 "limit_minutes": workplace.max_commute_minutes, **route})
            violations = [f"{c['workplace']['name']} 통근 {c['duration_minutes']}분 > 상한 {c['limit_minutes']}분"
                          for c in commutes if c["duration_seconds"] > c["limit_minutes"] * 60]
            if violations:
                excluded.append({"name": candidate.name, "center": center.model_dump(),
                                 "reasons": violations, "commutes": commutes})
                continue
            amenities = [await maps.amenity(center, kind, request.radius_m) for kind in request.amenities]
            eligible.append({"name": candidate.name, "center": center.model_dump(), "commutes": commutes,
                             "worst_commute_minutes": max(c["duration_minutes"] for c in commutes),
                             "amenities": amenities, "score": score_candidate(commutes, amenities, request),
                             "budget_status": "not_evaluated", "housing_availability": "not_evaluated"})
        except MapError as error:
            unverified.append({"name": candidate.name, "error": error.as_dict()})
            if error.fatal:
                aborted = True
                unverified.extend({"name": p.name, "error": {"code": "NOT_EVALUATED",
                                   "message": "인증·쿼터 또는 호출 한도로 평가를 중단했습니다."}}
                                  for p in candidates[index + 1:])
                break
    eligible.sort(key=lambda c: (-c["score"]["total"], c["worst_commute_minutes"], c["name"]))
    for rank, item in enumerate(eligible, 1):
        item["rank"] = rank
    complete = not unverified
    status = "ok" if eligible and complete else "partial" if eligible else "no_verified_candidates"
    return {
        "status": status, "scope": "제공된 후보 대표 지점의 통근·인프라 비교. 동네 전체 또는 서울 전체의 최적해가 아님",
        "data_mode": "live_kakao_api", "generated_at": datetime.now(UTC).isoformat(),
        "request": request.model_dump(), "workplaces": [p.model_dump() for p in workplaces],
        "recommendations": eligible[:request.top_k], "eligible_count": len(eligible),
        "excluded_candidates": excluded, "unverified_candidates": unverified,
        "evaluation_complete": complete, "aborted": aborted,
        "candidate_count": len(candidates), "evaluated_count": evaluated, "api_calls": maps.calls,
        "scoring": {
            "version": "1.0", "range": "0~100의 비교용 적합도·통계적 확률 아님",
            "commute": "100 × max(0, 1 − (0.7×최대 통근/허용시간 비율 + 0.3×주간 출근일 가중평균 비율))",
            "amenities": "선택 항목별 100 × max(0, 1 − 최근접 검색 시설의 직선거리/검색반경)의 평균. 정상 검색 결과가 없으면 0점",
            "total": "통근점수×commute_weight + 인프라점수×(1−commute_weight). 인프라 미선택 시 통근만 반영",
            "tie_break": "총점 내림차순 → 가장 긴 통근시간 오름차순 → 후보명 오름차순",
        },
        "limitations": [
            "예산·주택 가격·매물·입주 가능 여부는 조회하거나 평가하지 않았습니다.",
            "후보 역·주소의 대표 지점 기준이며 실제 집에서 역까지의 이동은 달라집니다.",
            "통근은 API 조회 시점 경로 기준입니다. 특정 날짜·출근 시각의 혼잡·지연을 보장하지 않습니다.",
            "시설 거리는 직선거리이며 검색 결과는 항목별 최대 5건입니다. 전체 시설 개수나 보행 접근성 지표가 아닙니다.",
            "조회 실패 후보는 점수 0점이나 부적합으로 단정하지 않고 미확인으로 분리합니다.",
        ],
        "sources": [{"provider": "Kakao Maps REST API", "documentation": DOCS_URL}],
    }
