"""'조건을 바꾸면' 안내. 이미 통근을 잰 동네와 이미 받은 실거래만 쓰고, 새 호출은 주택 유형 넓히기(㉳) 하나뿐이다."""
from __future__ import annotations

from .conditions import HomeConditions
from .market import EVIDENCE_SOLID, budget_ratio, clean_complexes, group_dongs, spread
from .units import move_word

SOLID = ("충분", "충분(6개월)")
COMMUTE_STEPS = (5, 10, 15, 20, 25, 30)
BUDGET_STEPS = (5, 10, 15, 20, 30, 50, 75, 100)
SMALLER_AREA = {"가족": [54.0, 64.0], "신혼": [39.0, 49.0]}   # 한 단계 작은 크기대(1인은 하지 않는다)
SHARE_LADDER = ([50, 85], [40, 70], [30, 50], [15, 40])   # 셰어는 큰 크기대부터 한 칸씩 내려간다


def smaller_area(conditions):
    """한 단계 작은 크기대. 1인과 가장 작은 크기대([15, 40])는 None."""
    household = conditions.household
    if household in SMALLER_AREA:
        return SMALLER_AREA[household]
    if household == "셰어" and conditions.area_m2:
        current = [float(v) for v in conditions.area_m2]
        for index, step in enumerate(SHARE_LADDER[:-1]):
            if current == [float(v) for v in step]:
                return list(SHARE_LADDER[index + 1])
    return None
ORDER = {"area_first": 0, "commute": 1, "budget": 2, "min_budget": 3, "min_commute": 4, "area": 5, "house_type": 6}


def commute_ok(item: dict, conditions, extra: dict | None = None) -> bool:
    """잰 단지 중 한 곳이라도 상한(+extra)을 모두 지키는지."""
    extra = extra or {}
    hard = [w for w in conditions.workplaces if w.hard_limit]
    return any(all(m[w.label] <= w.max_min + extra.get(w.label, 0) for w in hard) for m in item["_measured"])


def solid_under(item: dict, scaled: HomeConditions | None) -> bool:
    """예산 맞음 + 충분한 근거. scaled가 있으면 그 예산으로 받아 둔 계약을 다시 센다."""
    if scaled is None:
        return item["budget_match"] and item.get("evidence") in SOLID
    ratios = [budget_ratio(d["deposit"], d["rent"], scaled) for d in item["_deals"]]
    return spread(ratios)[0] <= 1 and sum(1 for r in ratios if r <= 1) >= EVIDENCE_SOLID


def fitting(pool, conditions, extra=None, scaled=None) -> list[dict]:
    return [d for d in pool if commute_ok(d, conditions, extra) and solid_under(d, scaled)]


def scaled_budget(conditions, pct: int) -> HomeConditions:
    scale = 1 + pct / 100
    return conditions.model_copy(update={
        "deposit_max_man": None if conditions.deposit_max_man is None else round(conditions.deposit_max_man * scale),
        "rent_max_man": None if conditions.rent_max_man is None else round(conditions.rent_max_man * scale)})


def first_steps(steps, count_for, base: int, top_k: int):
    """(맞는 동네가 처음 늘어나는 단계, 그 결과, top_k곳이 되는 단계)."""
    first, reach = None, None
    for step in steps:
        found = count_for(step)
        if first is None and len(found) > base:
            first = (step, found)
        if reach is None and len(found) >= top_k:
            reach = step
        if first and reach:
            break
    return first, reach


async def probe_villa_rows(conditions, regions, months, public, unverified, searcher):
    """연립·다세대 실거래를 더 받아 둔다(최대 시군구 수×3개월, 디스크 캐시). 한 번 받으면 다시 받지 않는다."""
    from .home_search import load_rows, public_room
    cached = getattr(searcher, "villa_rows", None)
    if cached is not None:
        return cached
    jobs = len(regions) * len(months)
    if not public_room(public, jobs):
        searcher.reduced.append("주택 유형 넓히기 탐색")
        searcher.villa_rows = []
        return []
    rows, _ = await load_rows(regions, ["연립다세대"], months, public, unverified)
    searcher.villa_rows = rows
    return rows


def count_solid_dongs(rows, conditions, keys: set[str]) -> list[dict]:
    """rows를 이 조건으로 다시 정리해, keys(통근이 맞는 동네) 중 예산 맞음·충분이 되는 동네."""
    dongs = group_dongs(clean_complexes(rows, conditions)[0], conditions)
    return [d for d in dongs if d["key"] in keys and d["budget_match"] and d["evidence"] == "충분"]


async def compute_tradeoffs(pool, conditions, raw_conditions, top_k, raw, regions, months, public, unverified, searcher):
    base_items = fitting(pool, conditions)
    base_n = len(base_items)
    base_keys = {d["key"] for d in base_items}
    out = []
    hard = [w for w in conditions.workplaces if w.hard_limit]
    for w in hard:
        first, reach = first_steps(COMMUTE_STEPS, lambda step, w=w: fitting(pool, conditions, {w.label: step}),
                                   base_n, top_k)
        if first:
            step, found = first
            out.append({"kind": "commute", "label": w.label, "move": move_word({"kind": w.kind}), "from": w.max_min,
                        "to": w.max_min + step, "fits_before": base_n, "fits_after": len(found),
                        "gained": [d["name"] for d in found if d["key"] not in base_keys][:3],
                        "top_k": top_k, "top_k_at": None if reach is None else w.max_min + reach})
    if conditions.budget_given:
        first, reach = first_steps(BUDGET_STEPS, lambda pct: fitting(pool, conditions, None, scaled_budget(conditions, pct)),
                                   base_n, top_k)
        if first:
            pct, found = first
            after = scaled_budget(conditions, pct)
            out.append({"kind": "budget", "pct": pct, "deal": conditions.deal,
                        "deposit_from": conditions.deposit_max_man, "rent_from": conditions.rent_max_man,
                        "deposit_to": after.deposit_max_man, "rent_to": after.rent_max_man,
                        "fits_before": base_n, "fits_after": len(found), "top_k": top_k,
                        "gained": [d["name"] for d in found if d["key"] not in base_keys][:3],
                        "top_k_at_pct": reach})
        # 통근을 지키는 동네 중 싼 쪽 시세가 가장 낮은 곳
    if base_n == 0:
        reachable = [d for d in pool if commute_ok(d, conditions)]
        if conditions.budget_given and reachable:
            cheapest = min(reachable, key=lambda d: (d["price"]["low_man"], d["key"]))
            out.append({"kind": "min_budget", "name": cheapest["name"], "deal": conditions.deal,
                        "low_man": cheapest["price"]["low_man"],
                        "deposit_median_man": cheapest["price"]["deposit_median_man"]})
        affordable = [d for d in pool if d["budget_match"] and d.get("evidence") in SOLID]
        if affordable:
            from .home_search import rank_main
            nearest = min(affordable, key=lambda d: (rank_main(d["commute"], conditions), d["key"]))
            out.append({"kind": "min_commute", "name": nearest["name"], "commute": dict(nearest["commute"])})
    reach_keys = {d["key"] for d in pool if commute_ok(d, conditions)}
    household = conditions.household
    small = smaller_area(conditions)
    if reach_keys and raw_conditions.area_m2 is None and small and base_n < top_k:
        found = count_solid_dongs(raw, conditions.model_copy(update={"area_m2": small}), reach_keys)
        if found:
            out.append({"kind": "area", "area_m2": small, "count": len(found),
                        "names": [d["name"] for d in found[:3]], "first": base_n == 0})
    if (reach_keys and raw_conditions.house_types is None and household in ("신혼", "가족") and base_n == 0
            and "연립다세대" not in conditions.house_types):
        rows = await probe_villa_rows(conditions, regions, months, public, unverified, searcher)
        found = count_solid_dongs(rows, conditions, reach_keys) if rows else []
        if found:
            out.append({"kind": "house_type", "types": ["연립다세대"], "count": len(found),
                        "names": [d["name"] for d in found[:3]]})
    out.sort(key=lambda t: ORDER["area_first"] if t["kind"] == "area" and t.get("first") else ORDER[t["kind"]])
    return out


async def empty_hint(conditions, raw, regions, months, public, unverified, now, searcher):
    """동네가 한 곳도 없을 때: 기간을 6개월로, 크기를 한 단계 작게, 주택 유형을 넓히면 계약이 몇 건 있는지."""
    from .conditions import backfill_months
    from .home_search import load_rows, public_room

    def contracts(rows, cond):
        return sum(c["price"]["new_deals"] for c in clean_complexes(rows, cond)[0])

    hint = {"regions": len(regions), "deal": conditions.deal, "area_m2": list(conditions.area_m2),
            "house_types": list(conditions.house_types), "now_deals": contracts(raw, conditions),
            "months6_deals": None, "small_area": None, "house_type": None}
    more = []
    jobs = len(regions) * len(conditions.house_types) * 3
    if regions and public_room(public, jobs):
        more, _ = await load_rows(regions, conditions.house_types, backfill_months(now), public, unverified)
    hint["months6_deals"] = contracts(raw + more, conditions) if more or raw else 0
    small = smaller_area(conditions)
    if small and conditions.area_m2 != small:
        hint["small_area"] = {"area_m2": small, "deals": contracts(raw, conditions.model_copy(update={"area_m2": small}))}
    if conditions.household in ("신혼", "가족") and "연립다세대" not in conditions.house_types:
        rows = await probe_villa_rows(conditions, regions, months, public, unverified, searcher)
        hint["house_type"] = {"types": ["연립다세대"], "deals": contracts(rows, conditions)}
    return hint
