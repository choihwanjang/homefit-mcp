"""탐색할 시군구를 정한다.

통근 상한으로 닿을 수 있는 시군구만 후보로 하고(상한이 짧으면 좁게, 길면 넓게), 후보 중 어디부터 볼지는
통근 기준(priority)과 예산 색인으로 정한다. 시군구 표(data/sigungu.json)가 없거나 비면 예전 격자 방식으로 대신한다.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from .kakao import MapError
from .models import Location, ResolvedLocation

TABLE_PATH = Path(__file__).parent / "data" / "sigungu.json"
_TABLE: list[dict] | None = None

FIRST_RING = 10          # 1차로 볼 시군구 수
FIRST_BY_TIME = 6        # 그중 어림 시간이 짧은 순으로 고르는 수
SECOND_RING = 8          # 2차 확대로 더 볼 시군구 수
BUDGET_MARGIN = 1.1      # 색인상 싼 쪽 1/4이 예산×1.1 이하면 '살 만한' 시군구로 본다
DEFAULT_LIMIT_MIN = 60   # 상한 있는 곳이 하나도 없으면 이 값을 상한으로 가정한다
SLACK_MIN = 15           # 어림 시간이 거칠어 둔 여유


def load_table() -> list[dict]:
    global _TABLE
    if _TABLE is None:
        try:
            data = json.loads(TABLE_PATH.read_text(encoding="utf-8"))
            _TABLE = [r for r in data if {"code", "sido", "sigungu", "lat", "lon", "radius_km"} <= set(r)]
        except (OSError, ValueError):
            _TABLE = []
    return _TABLE


def set_table(rows: list[dict] | None):
    """테스트에서 표를 바꿔 끼운다. None이면 파일에서 다시 읽는다."""
    global _TABLE
    _TABLE = rows


def km_between(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371.0088 * 2 * math.asin(math.sqrt(a))


def reach_radius_km(max_min: float) -> float:
    """상한 분 안에 닿을 수 있는 반지름. 문에서 문까지 가장 빠른 대중교통 시속 42km, 걷기·기다림 10분."""
    return max(4.0, (max_min - 10) * 0.7)


def est_minutes(distance_km: float) -> float:
    """직선거리로 어림한 통근 분. 경로 조회 순서를 정하는 데만 쓴다."""
    return distance_km * 2.2 + 15


def limited_places(conditions, workplaces):
    """[(장소 설정, 좌표, 상한 분)]. 상한 있는 곳만, 없으면 모든 곳을 60분 상한으로 본다."""
    pairs = list(zip(conditions.workplaces, workplaces, strict=True))
    hard = [(w, p, w.max_min) for w, p in pairs if w.hard_limit]
    return hard or [(w, p, DEFAULT_LIMIT_MIN) for w, p in pairs]


def main_est(est: dict[str, float], conditions, limits: dict[str, float]) -> float:
    """priority에 맞춘 주 어림 시간(작을수록 좋다).
    both: 상한에서 가장 많이 벗어나는 곳 기준 / fair: 곳끼리 시간 차이 / favor:L: 그 사람 쪽 시간."""
    hard = {label: value for label, value in est.items() if label in limits} or est
    if conditions.priority == "fair":
        return max(hard.values()) - min(hard.values())
    if conditions.priority.startswith("favor:"):
        target = conditions.priority.split(":", 1)[1]
        if target in est:
            return est[target]
    return max(value - limits.get(label, DEFAULT_LIMIT_MIN) for label, value in hard.items())


def can_keep_limits(est: dict[str, float], limits: dict[str, float]) -> bool:
    """어림으로 모든 상한을 지킬 수 있는지(15분 여유)."""
    return all(est[label] <= limit + SLACK_MIN for label, limit in limits.items() if label in est)


def region_est(row: dict, places) -> dict[str, float]:
    return {w.label: est_minutes(km_between(row["lat"], row["lon"], p.latitude, p.longitude)) for w, p, _ in places}


def reachable(table: list[dict], places, factor: float = 1.0) -> list[dict]:
    out = []
    for row in table:
        if all(km_between(row["lat"], row["lon"], p.latitude, p.longitude) - row["radius_km"]
               <= reach_radius_km(limit) * factor for _, p, limit in places):
            out.append(row)
    return out


def region_dict(row: dict) -> dict:
    return {"code": str(row["code"]), "name": f"{row['sido']} {row['sigungu']}".strip(), "sido": row["sido"],
            "sigungu": row["sigungu"], "retrieved_at": None,
            "sample_point": {"latitude": row["lat"], "longitude": row["lon"]}, "source": "sigungu_table"}


class RegionPlan:
    def __init__(self):
        self.first: list[dict] = []      # 1차로 볼 시군구
        self.reserve: list[dict] = []    # 2차 확대 후보(순서대로)
        self.errors: list[dict] = []
        self.notes: list[str] = []
        self.method = "table"
        self.reachable_count = 0
        self.index_used = False


def budget_limit(conditions):
    """색인과 견줄 예산 값과 열. 월세는 월세 상한이 있으면 월세, 없으면 보증금."""
    if conditions.deal == "전세":
        return conditions.deposit_max_man, "q25"
    if conditions.rent_max_man is not None:
        return conditions.rent_max_man, "q25"
    return conditions.deposit_max_man, "dep_q25"


def order_candidates(candidates: list[dict], conditions, places, public):
    """(1차로 고른 시군구, 남은 후보를 2차 확대 순서로, 색인 사용 여부)."""
    limits = {w.label: limit for w, _, limit in places}
    scored = sorted(candidates, key=lambda r: (main_est(region_est(r, places), conditions, limits), r["code"]))
    status = {r["code"]: "unknown" for r in scored}
    budget, column = budget_limit(conditions)
    if budget is not None and hasattr(public, "region_status"):
        status = public.region_status([r["code"] for r in scored], conditions.house_types, conditions.deal,
                                      conditions.area_m2, budget, column)
    index_used = any(value != "unknown" for value in status.values())
    chosen = scored[:FIRST_BY_TIME]
    taken = {r["code"] for r in chosen}
    affordable = [r for r in scored if status[r["code"]] == "ok" and r["code"] not in taken]
    chosen += affordable[:FIRST_RING - FIRST_BY_TIME]
    taken |= {r["code"] for r in chosen}
    # 색인이 없거나 모자라면 어림 시간 순으로 채운다. 예산 초과로 확인된 곳은 맨 뒤로 미룬다.
    rest = sorted((r for r in scored if r["code"] not in taken),
                  key=lambda r: (status[r["code"]] == "over", scored.index(r)))
    chosen += rest[:max(0, FIRST_RING - len(chosen))]
    taken = {r["code"] for r in chosen}
    rank = {"ok": 0, "unknown": 1, "over": 2}
    reserve = sorted((r for r in scored if r["code"] not in taken),
                     key=lambda r: (rank[status[r["code"]]], scored.index(r)))
    return chosen, reserve, index_used


async def grid_regions(conditions, workplaces, maps, max_regions):
    """예전 방식: 상한 있는 곳의 가중 중심 주변 격자를 역지오코딩한다(시군구 표를 못 쓸 때의 안전망)."""
    regions, errors = {}, []
    anchors = [(p, w.weight) for p, w in zip(workplaces, conditions.workplaces, strict=True) if w.hard_limit]
    anchors = anchors or [(p, w.weight) for p, w in zip(workplaces, conditions.workplaces, strict=True)]
    total = sum(weight for _, weight in anchors)
    lat = sum(p.latitude * weight for p, weight in anchors) / total
    lon = sum(p.longitude * weight for p, weight in anchors) / total
    samples = [p for p, _ in anchors]
    offsets = [(0, 0)] + [(x, y) for radius in (0.10, 0.20, 0.35) for x, y in
                          ((radius, 0), (-radius, 0), (0, radius), (0, -radius),
                           (radius, radius), (-radius, -radius), (radius, -radius), (-radius, radius))]
    for x, y in offsets:
        if 124 <= lon + x <= 132 and 33 <= lat + y <= 39:
            samples.append(ResolvedLocation(name="후보 시군구 탐색 지점", longitude=lon + x, latitude=lat + y,
                                            resolution="지역 탐색용 격자·주거 추천 지점 아님"))
    await collect_regions(samples, maps, regions, errors, max_regions)
    return list(regions.values()), errors


async def collect_regions(samples, maps, regions, errors, max_regions):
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


async def plan_regions(conditions, workplaces, maps, public, max_regions: int = FIRST_RING) -> RegionPlan:
    plan = RegionPlan()
    if conditions.region_queries:  # 사용자가 지역을 정했으면 그대로 본다(확대하지 않는다)
        plan.method = "queries"
        samples, regions = [], {}
        for query in conditions.region_queries:
            try:
                samples.append(await maps.resolve(Location(name=query)))
            except MapError as error:
                if error.fatal:
                    raise
                plan.errors.append({"query": query, "error": error.as_dict()})
        await collect_regions(samples, maps, regions, plan.errors, max_regions)
        plan.first = list(regions.values())
        return plan
    table = load_table()
    places = limited_places(conditions, workplaces)
    if not table:
        plan.method = "grid"
        plan.first, plan.errors = await grid_regions(conditions, workplaces, maps, max_regions)
        return plan
    candidates = reachable(table, places) or reachable(table, places, 1.3)
    if not candidates:
        # 두 곳이 너무 멀어 모든 상한을 지킬 수 있는 지역이 없다. 각 장소에서 가장 가까운 시군구 4곳씩을 본다.
        near = {}
        for _, p, _limit in places:
            ranked = sorted(table, key=lambda r: km_between(r["lat"], r["lon"], p.latitude, p.longitude) - r["radius_km"])
            for row in ranked[:4]:
                near[row["code"]] = row
        candidates = list(near.values())
        plan.notes.append("두 곳이 멀어 모든 상한을 지킬 수 있는 지역을 찾지 못했어요. 각 장소 주변을 봤어요.")
    plan.reachable_count = len(candidates)
    first, reserve, plan.index_used = order_candidates(candidates, conditions, places, public)
    plan.first = [region_dict(r) for r in first[:max_regions]]
    plan.reserve = [region_dict(r) for r in reserve]
    return plan


def code_from_address(address: str | None) -> str | None:
    """도로명·지번 주소 앞부분('경기도 수원시 장안구 …')에서 시군구 코드를 읽는다.
    시도가 같고 시군구 이름이 가장 길게 맞는 줄의 코드. 모르면 None(옛 이름이거나, 구가 빠진 화성시처럼 못 읽는 주소)."""
    from .market import sido_short  # 늦게 가져온다(market이 conditions를 거쳐 무겁다)
    tokens = str(address or "").split()
    if len(tokens) < 2:
        return None
    sido, rest = sido_short(tokens[0]), " ".join(tokens[1:])
    rows = [row for row in load_table() if sido_short(row["sido"]) == sido]
    if len(rows) == 1:   # 세종처럼 시도 하나가 시군구 하나인 곳
        return str(rows[0]["code"])
    best = None
    for row in rows:
        name = str(row["sigungu"])
        if (rest == name or rest.startswith(name + " ")) and (best is None or len(name) > len(best["sigungu"])):
            best = row
    return None if best is None else str(best["code"])
