from __future__ import annotations

import re
from datetime import UTC, date, datetime
from urllib.parse import quote

from .aio import gather_limited
from .conditions import KST, HomeConditions, backfill_months, josa, recent_months
from .kakao import MapError
from .life import collect_life
from .market import (
    EVIDENCE_SOLID,
    clean_complexes,
    exclusion_totals,
    full_place_name,
    group_dongs,
    merge_backfill,
)
from .models import Location, ResolvedLocation, haversine_m
from .regions import SECOND_RING, can_keep_limits, est_minutes, km_between, main_est, plan_regions
from .report import attach_burden, money, render
from .tradeoffs import compute_tradeoffs, empty_hint
from .units import half_up, move_word, span

RULES_VERSION = 4   # 판정·순위 규칙의 판 번호. 결과 캐시 키에 들어가 규칙이 바뀌면 옛 결과가 나가지 않는다.
PUBLIC_PARALLEL = 6    # 실거래 조회를 한 번에 몇 개씩 부를지. 캐시가 빈 첫 실행 시간을 줄인다.
GEOCODE_PARALLEL = 8   # 단지 주소 → 좌표
LIFE_PARALLEL = 5      # 최종 동네의 생활 시설
SOLID = ("충분", "충분(6개월)")
TIER_RANK = {"충분": 0, "충분(6개월)": 1, "참고": 2}


# ---------------------------------------------------------------------------
# 순위와 판정
# ---------------------------------------------------------------------------
def weekly_avg_of(minutes: dict, conditions):
    places = conditions.workplaces
    return sum(minutes[w.label] * w.weight for w in places) / sum(w.weight for w in places)


def weekly_average(item, conditions):
    """주 몇 번 가는지로 가중한 평균 통근 분. 횟수를 안 주면 주 5회로 본다."""
    return weekly_avg_of(item["commute"], conditions)


def rank_main(minutes: dict, conditions):
    hard = [w for w in conditions.workplaces if w.hard_limit] or conditions.workplaces
    times = [minutes[w.label] for w in hard]
    if conditions.priority == "fair":
        return max(times) - min(times)
    if conditions.priority.startswith("favor:"):
        return minutes[conditions.priority.split(":", 1)[1]]
    return max(times)


def rank_key(item, conditions):
    return (rank_main(item["commute"], conditions), round(weekly_average(item, conditions), 2),
            item["price"]["median_man"], item["key"])


def overshoot(minutes: dict, conditions) -> int:
    """상한을 넘는 분의 합(정수 분끼리의 차)."""
    return sum(max(0, minutes[w.label] - w.max_min) for w in conditions.workplaces if w.hard_limit)


def misses(item, conditions):
    """조건과 어긋난 점. 통근 초과 분과 예산 초과 %를 같은 저울(1분을 1%로)에 올려 얼마나 가까운지 잰다.
    통근은 '한 단지에서 상한을 모두 지키는지'로 판정한다. 맞는 단지가 하나도 없는 동네만 통근이 안 맞는 것이다."""
    texts, score = [], 0.0
    measured = item.get("_measured") or [item["commute"]]
    some_ok = any(overshoot(m, conditions) == 0 for m in measured)
    if not some_ok:
        n = len(measured)
        for w in conditions.workplaces:
            if not w.hard_limit:
                continue
            over = item["commute"][w.label] - w.max_min
            if over < 1:
                continue
            score += over
            word = move_word({"kind": w.kind})
            all_over = [m[w.label] - w.max_min for m in measured]
            if n >= 2 and min(all_over) >= 1:
                low, high = min(all_over), max(all_over)
                tail = "" if low == high else f"(잰 단지 {n}곳 모두)"
                texts.append(f"{w.label} {word} {span(low, high)}분 초과{tail}")
            else:
                assert over >= 1
                texts.append(f"{w.label} {word} {over}분 초과")
        if n >= 2 and not any("모두)" in t for t in texts):
            texts.append("단지마다 한쪽 통근이 상한을 넘어요(한 단지에서 모두 맞는 곳 없음)")
    if not item["budget_match"]:
        score += item["budget_over_pct"]
        if conditions.deal == "월세":
            if item.get("cheap_quarter_capped") and item.get("cheap_quarter_deposit_man") is not None:
                texts.append(f"보증금이 예산보다 많이 높음(싼 쪽 1/4 계약의 보증금 {money(item['cheap_quarter_deposit_man'])})")
            else:
                texts.append(f"예산 조금 넘음(싼 쪽 1/4 계약도 월 부담이 {half_up(item['budget_over_pct'])}% 높음)")
        else:
            texts.append(f"예산 안 계약이 적음(싼 쪽 1/4 시세가 예산보다 {half_up(item['budget_over_pct'])}% 높음)")
    return texts, score


TAIL_WORDS = re.compile(r"(지하)?\d+층|[A-Za-z]?\d+호|근처|부근|인근|주변|앞|옆|쪽|건너편|맞은편")


def simpler_names(query: str) -> list[str]:
    """장소를 못 찾았을 때 다시 찾아볼 이름. 순서가 정해져 있어 같은 입력이면 늘 같은 이름을 시도한다.
    ① 괄호 안과 쉼표 뒤를 뗀다 ② 층·호수와 '근처' 같은 꼬리말을 뗀다 ③ 끝 낱말을 하나씩 뗀다(최대 2번, 2자 이상)."""
    names = []

    def add(name):
        name = " ".join(name.split()).strip(" ,·-")
        if len(name) >= 2 and name != query and name not in names:
            names.append(name)

    base = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", query).split(",")[0]
    add(base)
    words = base.split()
    while len(words) > 1 and TAIL_WORDS.fullmatch(words[-1]):
        words = words[:-1]
    add(" ".join(words))
    for _ in range(2):
        if len(words) <= 1:
            break
        words = words[:-1]
        add(" ".join(words))
    return names


async def resolve_one(query: str, maps):
    """(찾은 위치 또는 None, 여러 곳일 때의 후보, 실제로 찾은 이름). 못 찾으면 이름을 줄여 가며 다시 찾는다."""
    for name in [query, *simpler_names(query)]:
        try:
            return await maps.resolve(Location(name=name[:100])), None, name
        except MapError as error:
            if error.code == "AMBIGUOUS_LOCATION" and error.details.get("matches"):
                return None, [ResolvedLocation(**m) for m in error.details["matches"]], name
            if error.code != "LOCATION_NOT_FOUND":
                raise
    raise MapError("LOCATION_NOT_FOUND", f"'{query}'{josa(query, '을', '를')} 지도에서 찾지 못했어요.",
                   details={"query": query})


async def resolve_places(conditions, maps):
    """'건국대학교'처럼 지점이 여럿이면 오류로 끝내지 않는다. 다른 장소와 가장 가까운 후보(같은 거리권이면
    카카오 검색 순서가 앞선 것)를 고르고, 무엇으로 봤는지 가정에 적는다.
    '카카오 판교오피스 3층'처럼 못 찾는 이름은 서버가 정해진 순서로 줄여 다시 찾는다(LLM이 장소를 바꿔 다시 부르지 않게)."""
    resolved, ambiguous, shortened, notes = {}, {}, {}, []
    for index, place in enumerate(conditions.workplaces):
        point, matches, used = await resolve_one(place.query, maps)
        if matches is not None:
            shortened[index] = used
        elif used != place.query:
            notes.append(f"'{place.query}'{josa(place.query, '을', '를')} 찾지 못해 '{used}'{josa(used, '으로', '로')} "
                         "찾았어요. 다른 곳이면 역 이름이나 주소를 적어 주세요.")
        if point is not None:
            resolved[index] = point
        else:
            ambiguous[index] = matches
    for index, matches in ambiguous.items():
        others = list(resolved.values())
        if others:
            distance = [sum(haversine_m(m, o) for o in others) for m in matches]
            best = min(distance)
            pick = next(m for m, d in zip(matches, distance, strict=True) if d <= best + 2000 * len(others))
        else:
            pick = matches[0]
        resolved[index] = pick
        where = f"{pick.name}({pick.address})" if pick.address else pick.name
        query = conditions.workplaces[index].query
        used = shortened[index]
        lead = (f"'{query}'{josa(query, '은', '는')} 여러 곳이 있어" if used == query else
                f"'{query}'{josa(query, '을', '를')} 찾지 못해 '{used}'{josa(used, '으로', '로')} 찾았고, 여러 곳이 있어")
        notes.append(f"{lead} {where}로 봤어요. 다른 곳이면 캠퍼스·지점 이름이나 주소를 적어 주세요.")
    places = [resolved[i] for i in range(len(conditions.workplaces))]
    first, warnings = region_notes(conditions, places, set(ambiguous))
    notes[:0] = first
    return places, notes, warnings


def region_notes(conditions, places, ambiguous: set[int]) -> tuple[list[str], list[str]]:
    """장소 앞에 지역 낱말('대전 정부청사역')이 있었으면, 고른 곳이 그 지역인지 알린다. (가정 줄들, 제목 아래 경고들)"""
    from .place_region import place_in_region, region_hint
    lines, warnings = [], []
    for index, place in enumerate(places):
        query = conditions.workplaces[index].query
        hint, _rest = region_hint(query)
        if not hint or not place.address:
            continue
        where = f"{place.name}({place.address})"
        if not place_in_region(place, hint):
            lines.append(f"'{query}'{josa(query, '을', '를')} {hint['label']}에서 찾지 못해 {where}{josa(where, '으로', '로')} "
                         "봤어요. 다른 곳이면 주소를 적어 주세요.")
            short = " ".join(place.address.split()[:2])
            warnings.append(f"장소 확인이 필요해요: '{query}'{josa(query, '을', '를')} {short}의 {place.name}"
                            f"{josa(place.name, '으로', '로')} 봤어요.")
        elif index not in ambiguous:
            lines.append(f"'{query}'{josa(query, '은', '는')} {where}{josa(where, '으로', '로')} 봤어요.")
    return lines, warnings


WHAT_IF_MINUTES = 10
WHAT_IF_BUDGET_PCT = 10


def fits_with(item, conditions, label=None, extra_min=0, budget_pct=0.0):
    for w in conditions.workplaces:
        if w.hard_limit and item["commute"][w.label] > w.max_min + (extra_min if w.label == label else 0):
            return False
    return item["budget_match"] or item["budget_over_pct"] <= budget_pct


def what_if(ranked, conditions):
    """(이전 판 호환) '상한 10분 늘리면·예산 10% 올리면 몇 곳이 더 맞는지'. 다음 판에서 뺀다. 보고서는 tradeoffs를 쓴다."""
    base = {d["key"] for d in ranked if d["fits"]}
    options = [({"kind": "commute", "label": w.label, "from": w.max_min, "to": w.max_min + WHAT_IF_MINUTES},
                {"label": w.label, "extra_min": WHAT_IF_MINUTES})
               for w in conditions.workplaces if w.hard_limit]
    if conditions.budget_given:
        options.append(({"kind": "budget", "pct": WHAT_IF_BUDGET_PCT, "deal": conditions.deal,
                         "deposit_from": conditions.deposit_max_man, "rent_from": conditions.rent_max_man},
                        {"budget_pct": WHAT_IF_BUDGET_PCT}))
    changes = []
    for change, rule in options:
        gained = [d["name"] for d in ranked if d["key"] not in base and fits_with(d, conditions, **rule)]
        if gained:
            changes.append({**change, "gained": gained, "fits_before": len(base),
                            "fits_after": len(base) + len(gained), "surveyed": len(ranked)})
    return changes


def refine_hints(raw, conditions, *, no_solid_fit=False):
    """말하지 않아 기본값을 쓴 것 중 결과를 가장 크게 바꾸는 것부터 최대 3개."""
    hints = []
    if raw.area_m2 is None and no_solid_fit and conditions.household != "1인":
        low, high = conditions.area_m2
        pyeong = {(79, 89): "(30평대)", (54, 64): "(20평대)"}.get((half_up(low), half_up(high)), "")
        hints.append(f"크기를 적지 않아 전용 {span(half_up(low), half_up(high))}㎡{pyeong}로 찾았어요. "
                     "이 예산이면 더 작은 크기를 적어야 맞는 동네가 나와요.")
    if not raw.budget_given:
        hints.append("예산을 적지 않아 예산으로 거르지 않았어요. 전세 보증금이나 월세 보증금·월세를 적으면 "
                     "예산 안 계약이 많은 동네만 골라요.")
    for given, used in zip(raw.workplaces, conditions.workplaces, strict=True):
        if used.hard_limit and given.max_min is None:
            hints.append(f"{used.label} 최대 {move_word({'kind': used.kind})} 시간을 적지 않아 {used.max_min}분으로 봤어요. "
                         "실제로 괜찮은 시간을 적으면 후보가 달라져요.")
            break
    for given, used in zip(raw.workplaces, conditions.workplaces, strict=True):
        arrive = used.arrive_by or "08:30"
        if given.leave_time is None and used.kind in ("학교", "기타") and arrive >= "15:00":
            hints.append("끝나는 시각을 적으면 돌아오는 길도 재 드려요.")
            break
    if raw.household is None and not (raw.family and (raw.family.kids or raw.family.stage)):
        hints.append(f"가구를 적지 않아 {conditions.household} 가구로 봤어요. 가구에 따라 크기와 확인하는 시설이 달라져요.")
    if conditions.household == "가족" and not (conditions.family and conditions.family.stage):
        hints.append("아이 시기(영유아·초등·중고등)를 적으면 그 시기에 필요한 시설만 골라 보여 드려요.")
    if raw.area_m2 is None and not any("크기를 적지" in h for h in hints):
        low, high = conditions.area_m2
        hints.append(f"크기를 적지 않아 전용 {span(half_up(low), half_up(high))}㎡로 찾았어요. 원하는 크기를 적으면 시세가 더 정확해져요.")
    return hints[:3]


async def locate(address: str, maps):
    """단지 주소의 좌표. 못 찾으면 None(치명적 오류만 올린다)."""
    try:
        return await maps.resolve(Location(name=address))
    except MapError as error:
        if error.fatal:
            raise
        return None


async def fetch_rents(public, region, house_type, month):
    try:
        return await public.rents(house_type, region["code"], month), None
    except MapError as error:
        if error.fatal:
            raise
        return None, error


async def load_rows(regions, house_types, months, public, unverified):
    """시군구 × 주택 유형 × 월을 동시에 조회하되, 결과는 넣은 순서대로 합쳐 같은 입력이면 같은 답이 나오게 한다."""
    rows, incomplete = [], False
    jobs = [(region, house_type, month) for region in regions for house_type in house_types for month in months]
    batches = await gather_limited([lambda job=job: fetch_rents(public, *job) for job in jobs], PUBLIC_PARALLEL)
    for (region, house_type, month), (batch, error) in zip(jobs, batches, strict=True):
        if error is not None:
            unverified.append({"kind": "fetch", "region": region["name"], "region_code": region["code"],
                               "region_short": region.get("sigungu") or region["name"],
                               "month": month, "house_type": house_type, "error": error.as_dict()})
            continue
        incomplete |= not batch["complete"]
        rows.extend({**row, "_region_code": region["code"], "_region_name": region["name"],
                     "_sido": region["sido"], "_sigungu": region["sigungu"], "_house_type": house_type,
                     "_month": month, "_retrieved_at": batch["retrieved_at"]} for row in batch["items"])
    return rows, incomplete


def public_room(public, jobs: int) -> bool:
    """공공데이터 호출 한도 안에서 jobs개 조회(쪽 나눔 30% 여유)를 더 할 수 있는지."""
    limit = getattr(public, "max_calls", None)
    if limit is None:
        return True
    return getattr(public, "calls", 0) + jobs * 1.3 <= limit


def google_room(routes) -> int:
    limit = getattr(routes, "max_elements", None)
    return 10**9 if limit is None else limit - getattr(routes, "elements", 0)


# ---------------------------------------------------------------------------
# 한 동네의 상태: 대표 단지별 좌표와 잰 통근
# ---------------------------------------------------------------------------
class Searcher:
    def __init__(self, conditions, workplaces, arrivals, maps, routes, public, unverified, now):
        self.c, self.workplaces, self.arrivals = conditions, workplaces, arrivals
        self.maps, self.routes, self.public, self.unverified, self.now = maps, routes, public, unverified, now
        self.state: dict[str, dict] = {}
        self.labels = [w.label for w in conditions.workplaces]
        self.limits = {w.label: w.max_min for w in conditions.workplaces if w.hard_limit}
        self.reduced: list[str] = []
        self.routed_dongs = 0

    def st(self, dong) -> dict:
        return self.state.setdefault(dong["key"], {"points": {}, "measures": {}, "first": None, "failed": False})

    async def locate_first(self, dongs):
        """대표 단지 1번의 좌표를 찾는다. 못 찾으면 2번, 3번으로 넘어간다. 셋 다 못 찾으면 위치를 못 찾은 동네."""
        pending = list(dongs)
        for idx in range(3):
            todo = [d for d in pending if idx < len(d["complexes"])]
            if not todo:
                break
            points = await gather_limited(
                [lambda d=d, idx=idx: locate(d["complexes"][idx]["address"], self.maps) for d in todo], GEOCODE_PARALLEL)
            todo_ids = {id(d) for d in todo}
            nxt = [d for d in pending if id(d) not in todo_ids]
            for dong, point in zip(todo, points, strict=True):
                st = self.st(dong)
                st["points"][idx] = point
                if point is not None:
                    st["first"] = idx
                else:
                    nxt.append(dong)
            pending = nxt
        for dong in pending:
            st = self.st(dong)
            st["failed"] = True
            self.unverified.append({"kind": "dong_unlocated", "name": dong["name"], "error": {
                "code": "DONG_UNLOCATED", "message": "동네 대표 단지 위치를 찾지 못했습니다."}})

    def estimates(self, point) -> dict[str, float]:
        return {w.label: est_minutes(km_between(point.latitude, point.longitude, p.latitude, p.longitude))
                for w, p in zip(self.c.workplaces, self.workplaces, strict=True)}

    def measure_from(self, point, cells):
        return {"minutes": {w.label: half_up(cell["minutes"]) for w, cell in zip(self.c.workplaces, cells, strict=True)},
                "cells": {w.label: cell for w, cell in zip(self.c.workplaces, cells, strict=True)}, "point": point}

    async def stage1(self, dongs, geocode_cap, slots):
        """상위 동네의 대표 단지 1번 좌표를 찾고, 경로 조회 자리를 priority에 맞춰 나눠 준다."""
        order = sorted(dongs, key=lambda d: (not d["budget_match"], d["evidence"] == "참고", d["budget_over_pct"],
                                             -d["evidence_n"], d["key"]))
        targets = order[:geocode_cap]
        await self.locate_first(targets)
        located = [d for d in targets if self.st(d)["first"] is not None]
        info = {}
        for dong in located:
            st = self.st(dong)
            est = self.estimates(st["points"][st["first"]])
            main = main_est(est, self.c, self.limits)
            info[dong["key"]] = (main, can_keep_limits(est, self.limits), max(est.values()))
        n_budget = slots * 2 // 5
        by_budget = sorted(located, key=lambda d: (not d["budget_match"], d["evidence"] == "참고",
                                                   not info[d["key"]][1], info[d["key"]][0], d["key"]))
        by_commute = sorted(located, key=lambda d: (not info[d["key"]][1], info[d["key"]][0], d["key"]))
        by_far = sorted(located, key=lambda d: (info[d["key"]][2], d["key"]))
        chosen, seen = [], set()
        for dong in by_budget[:n_budget] + by_commute + by_far:
            if dong["key"] not in seen and len(chosen) < slots:
                chosen.append(dong)
                seen.add(dong["key"])
        if not chosen:
            return []
        points = [self.st(d)["points"][self.st(d)["first"]] for d in chosen]
        matrix = await self.routes.matrix(points, self.workplaces, self.arrivals)
        self.routed_dongs += len(chosen)
        for dong, point, cells in zip(chosen, points, matrix, strict=True):
            st = self.st(dong)
            if any(cell is None for cell in cells):
                st["failed"] = True
                self.unverified.append({"kind": "dong_route", "name": dong["name"], "error": {
                    "code": "ROUTE_UNAVAILABLE",
                    "message": "자주 가는 곳 중 하나 이상의 도착 시각 경로를 확인하지 못했습니다."}})
                continue
            st["measures"][st["first"]] = self.measure_from(point, cells)
        return chosen

    async def stage2(self, dongs, per_dong=3):
        """대표 단지 2·3번의 좌표를 찾고 경로를 잰다."""
        pairs = [(d, idx) for d in dongs if self.st(d)["measures"] for idx in range(min(per_dong, len(d["complexes"])))
                 if idx not in self.st(d)["points"]]
        if not pairs:
            return
        points = await gather_limited(
            [lambda d=d, idx=idx: locate(d["complexes"][idx]["address"], self.maps) for d, idx in pairs], GEOCODE_PARALLEL)
        ready = []
        for (dong, idx), point in zip(pairs, points, strict=True):
            self.st(dong)["points"][idx] = point
            if point is not None:
                ready.append((dong, idx, point))
        if not ready:
            return
        matrix = await self.routes.matrix([p for _, _, p in ready], self.workplaces, self.arrivals)
        for (dong, idx, point), cells in zip(ready, matrix, strict=True):
            if any(cell is None for cell in cells):
                self.unverified.append({"kind": "complex_route", "name": dong["complexes"][idx]["name"],
                                        "dong": dong["name"], "error": {
                                            "code": "ROUTE_UNAVAILABLE",
                                            "message": "대표 단지의 도착 시각 경로를 확인하지 못했습니다."}})
                continue
            self.st(dong)["measures"][idx] = self.measure_from(point, cells)

    # -----------------------------------------------------------------------
    def evaluate(self, dong):
        """잰 단지들로 동네의 통근을 판정해 결과 항목으로 만든다. 한 단지에서 상한을 모두 지켜야 맞는 단지다."""
        st = self.st(dong)
        measures = st["measures"]
        if not measures:
            return None
        c = self.c
        ok = [i for i, m in measures.items() if overshoot(m["minutes"], c) == 0]
        if ok:
            best = min(ok, key=lambda i: (rank_main(measures[i]["minutes"], c),
                                          round(weekly_avg_of(measures[i]["minutes"], c), 2), i))
        else:
            best = min(measures, key=lambda i: (overshoot(measures[i]["minutes"], c),
                                                rank_main(measures[i]["minutes"], c), i))
        pick = measures[best]
        point = pick["point"]
        complexes = []
        for idx, row in enumerate(dong["complexes"]):
            row = dict(row)
            if idx in measures:
                row["commute"] = dict(measures[idx]["minutes"])
            complexes.append(row)
        item = {k: v for k, v in dong.items()}
        item["complexes"] = complexes
        item.update({
            "commute": dict(pick["minutes"]), "commute_evidence": dict(pick["cells"]),
            "best_complex": dong["complexes"][best]["name"],
            "commute_ok_complexes": len(ok), "commute_measured_complexes": len(measures),
            # 상한을 모두 지킨 단지(기준 단지가 첫째, 나머지는 단지 순서)와 하나라도 넘은 단지 이름
            "commute_ok_names": [dong["complexes"][i]["name"] for i in ([best] if ok else []) + sorted(set(ok) - {best})],
            "commute_over_names": [dong["complexes"][i]["name"] for i in sorted(measures) if i not in ok],
            "coordinates": {"longitude": point.longitude, "latitude": point.latitude},
            # 통학구역을 찾을 대표 단지 좌표(기준 단지가 첫째). 내부 계산용이라 응답에는 싣지 않는다.
            "_complex_points": [{"name": dong["complexes"][i]["name"], "longitude": measures[i]["point"].longitude,
                                 "latitude": measures[i]["point"].latitude}
                                for i in [best, *sorted(k for k in measures if k != best)]],
            "links": {"google_map": "https://www.google.com/maps/search/?api=1&query="
                                    + quote(full_place_name(dong["sido"], dong["sigungu"], dong["dong"])),
                      # 대표 단지 좌표로 네이버 부동산 지도를 연다(동네 이름 검색은 '결과 없음'이 뜬다).
                      "naver_land_map": (f"https://fin.land.naver.com/map?center="
                                         f"{point.longitude:.5f}-{point.latitude:.5f}&zoom=16")},
            "link_status": "대표 단지 좌표 지도 링크·현재 매물 여부 미검증",
            "_measured": [m["minutes"] for m in measures.values()],
            "_best_idx": best,
        })
        item["price"] = dict(dong["price"])
        if len(measures) >= 2:
            item["commute_range"] = {w.label: [min(m["minutes"][w.label] for m in measures.values()),
                                               max(m["minutes"][w.label] for m in measures.values())]
                                     for w in c.workplaces}
        item["weekly_avg_min"] = round(weekly_average(item, c), 1)
        item["misses"], item["miss_score"] = misses(item, c)
        item["fits"] = not item["misses"]
        return item

    def sort_items(self, items):
        c = self.c
        items.sort(key=lambda d: (not d["fits"], TIER_RANK.get(d.get("evidence"), 3) if d["fits"] else 0,
                                  round(d["miss_score"], 1), rank_key(d, c)))


def priority_note(conditions) -> str | None:
    if conditions.priority == "fair":
        return "통근 기준이 '서로 비슷하게'라서 두 분 통근 시간 차이가 작은 지역부터 찾았어요."
    if conditions.priority.startswith("favor:"):
        target = conditions.priority.split(":", 1)[1]
        place = next((w for w in conditions.workplaces if w.label == target), None)
        if place is None:
            return None
        others = [w for w in conditions.workplaces if w.label != target and w.hard_limit]
        tail = ""
        if others:
            names = "·".join(w.label for w in others)
            word = move_word({"kind": others[0].kind})
            limits = {w.max_min for w in others}
            limit_text = f"상한 {others[0].max_min}분" if len(limits) == 1 else "상한"
            tail = f" {names} {word}도 {limit_text} 안인 곳만 맞는 동네로 봤어요."
        return (f"통근 기준이 '{target} 쪽 가깝게'라서 {target} 쪽({place.query})에 가까운 지역부터 찾았어요.{tail}")
    return None


def month_label(month: str) -> str:
    return f"{month[:4]}.{month[4:]}"


async def search(conditions: HomeConditions, maps, routes, public, *, now=None, max_regions=10,
                 max_geocode_dongs=40, max_routed_dongs=20, schoolinfo=None):
    raw_conditions = conditions
    conditions, assumptions, arrivals = conditions.normalized(now)
    months = recent_months(now)
    workplaces, place_notes, place_warnings = await resolve_places(conditions, maps)
    assumptions = place_notes + assumptions
    unverified: list = []
    searcher = Searcher(conditions, workplaces, arrivals, maps, routes, public, unverified, now)
    top_k = conditions.top_k
    n_places = len(conditions.workplaces)

    plan = await plan_regions(conditions, workplaces, maps, public, max_regions)
    unverified.extend(plan.errors)
    assumptions += plan.notes
    note = priority_note(conditions)
    if note:
        assumptions.append(note)
    regions = list(plan.first)
    raw, incomplete_sources = await load_rows(regions, conditions.house_types, months, public, unverified)

    def build(rows):
        complexes, cleaning = clean_complexes(rows, conditions)
        return complexes, cleaning, group_dongs(complexes, conditions)

    complexes, cleaning_stats, dongs = build(raw)
    measured_keys: set[str] = set()
    await searcher.stage1(dongs, max_geocode_dongs, max_routed_dongs)
    measured_keys |= {k for k, st in searcher.state.items() if st["measures"] or st["failed"]}
    by_key = {d["key"]: d for d in dongs}

    def evaluated(keys=None):
        out = []
        for key, st in searcher.state.items():
            if st["measures"] and key in by_key and (keys is None or key in keys):
                out.append(searcher.evaluate(by_key[key]))
        searcher.sort_items(out)
        return out

    prov = evaluated()
    solid_prov = sum(1 for d in prov if d["fits"] and d["evidence"] in SOLID)
    budget_solid = sum(1 for d in prov if d["budget_match"] and d["evidence"] == "충분")
    second_ring = False
    # 맞는 동네가 모자라고 통근이 묶는 것이 아니면, 남은 후보 시군구로 한 번 더 넓힌다.
    if (solid_prov < top_k and budget_solid < top_k and plan.reserve and conditions.house_types is not None):
        extra_regions = plan.reserve[:SECOND_RING]
        jobs = len(extra_regions) * len(conditions.house_types) * len(months)
        while extra_regions and not public_room(public, jobs):
            extra_regions = extra_regions[:-1]
            jobs = len(extra_regions) * len(conditions.house_types) * len(months)
            searcher.reduced.append("2차 확대 시군구 수")
        if extra_regions:
            second_ring = True
            before = len(regions)
            regions += extra_regions
            more_rows, more_incomplete = await load_rows(extra_regions, conditions.house_types, months, public, unverified)
            incomplete_sources |= more_incomplete
            raw += more_rows
            complexes, cleaning_stats, dongs = build(raw)
            by_key = {d["key"]: d for d in dongs}
            new_dongs = [d for d in dongs if d["key"] not in searcher.state]
            slots = 10 if google_room(routes) >= 10 * n_places + 24 * n_places else 5
            if slots == 5:
                searcher.reduced.append("2차 확대 경로 조회 자리 10→5")
            slots = max(1, slots * max_routed_dongs // 20)
            await searcher.stage1(new_dongs, max(1, max_geocode_dongs // 2), slots)
            assumptions.append(f"맞는 동네가 적어 탐색 지역을 시군구 {before}곳 → {len(regions)}곳으로 넓혔어요.")
            prov = evaluated()
    # 2단계: 임시 순위 상위 동네의 대표 단지 2·3번을 마저 잰다
    stage2_n = max(8, top_k + 3)
    per_dong = 3
    room = google_room(routes)
    if room < stage2_n * 2 * n_places:
        per_dong = 2
        searcher.reduced.append("대표 단지 3곳 → 2곳")
    if room < stage2_n * 1 * n_places:
        stage2_n = max(top_k, room // max(1, n_places))
        searcher.reduced.append("2단계 동네 수")
    top = [by_key[d["key"]] for d in prov[:stage2_n]]
    await searcher.stage2(top, per_dong)
    stage2_keys = {d["key"] for d in top}
    pool = evaluated(stage2_keys)
    # 보충 한 번: 맞는 동네가 모자라고 2단계에 들지 못한 1단계 임시 맞음 동네가 있으면 최대 4곳을 더 잰다
    solid_now = sum(1 for d in pool if d["fits"] and d["evidence"] in SOLID)
    if solid_now < top_k:
        leftovers = [by_key[d["key"]] for d in prov if d["key"] not in stage2_keys and d["fits"]][:4]
        if leftovers and google_room(routes) >= len(leftovers) * 2 * n_places:
            await searcher.stage2(leftovers, per_dong)
            stage2_keys |= {d["key"] for d in leftovers}
            pool = evaluated(stage2_keys)
    all_measured = evaluated()  # 조건 바꾸기 안내 계산용(2단계 전 동네 포함)
    results = pool[:top_k]
    # 6개월 보강: 최종 표의 '참고' 등급 동네만 4~6개월 전 계약을 더 받아 근거를 보강한다
    thin = [d for d in results if d["fits"] and d.get("evidence") == "참고"]
    backfill_rows: list = []
    if thin:
        thin_regions = [r for r in regions if r["code"] in {d["region_code"] for d in thin}]
        jobs = len(thin_regions) * len(conditions.house_types) * 3
        if thin_regions and public_room(public, jobs):
            backfill_rows, extra_incomplete = await load_rows(thin_regions, conditions.house_types,
                                                              backfill_months(now), public, unverified)
            incomplete_sources |= extra_incomplete
        elif thin_regions:
            searcher.reduced.append("6개월 보강")
        extra_dongs = {d["key"]: d for d in group_dongs(clean_complexes(backfill_rows, conditions)[0], conditions)}
        for item in thin:
            six = merge_backfill(item, extra_dongs.get(item["key"]), conditions)
            item["price"]["six_month"] = six
            if six["budget_deals"] >= EVIDENCE_SOLID:
                item["evidence"] = "충분(6개월)"
        searcher.sort_items(results)
    for rank, item in enumerate(results, 1):
        item["rank"] = rank
        item["complexes"] = item["complexes"][:3]
    # 귀가 경로: 끝나는 시각을 준 곳만, 최종 동네의 대표 단지 1곳에서 그 시각 출발로 잰다(판정에는 쓰지 않는다)
    await attach_return_trips(results, conditions, workplaces, routes, unverified)

    async def life_of(item):
        point = ResolvedLocation(name=item["name"], **item["coordinates"], resolution="동네 대표 단지 위치")
        return await collect_life(point, {"sido": item["sido"], "sigungu": item["sigungu"], "code": item.get("region_code")},
                                  conditions, maps, public, schoolinfo, item.get("_complex_points"))

    lives = await gather_limited([lambda item=item: life_of(item) for item in results], LIFE_PARALLEL)
    for item, life in zip(results, lives, strict=True):
        item["life"] = life
    failed_months: dict[str, list[str]] = {}
    for u in unverified:
        if u.get("kind") == "fetch":
            failed_months.setdefault(u["region_code"], []).append(u["month"])
    for item in results:
        if item["region_code"] in failed_months:
            item["fetch_gap_months"] = sorted(set(failed_months[item["region_code"]]))
    school_mode = any((item.get("life") or {}).get("school") for item in results)
    refine = refine_hints(raw_conditions, conditions, no_solid_fit=solid_fits_of(results) == 0)
    if school_mode and len(refine) < 3 and any(
            set(((item.get("life") or {}).get("school") or {}).get("plan") or {}) == {"elem_line"} for item in results):
        refine.append("아이 계획이나 아이 시기를 적으면 통학구역 학교의 학생 수와 중학교군도 보여 드려요.")
    fits = sum(1 for item in results if item["fits"])
    solid_fits = sum(1 for item in results if item["fits"] and item["evidence"] in SOLID)
    exclusions = exclusion_totals(complexes, conditions)
    tradeoffs, empty = [], None
    if results and solid_fits < len(results):
        tradeoffs = await compute_tradeoffs(all_measured, conditions, raw_conditions, top_k, raw, regions, months,
                                            public, unverified, searcher)
    if not results:
        empty = await empty_hint(conditions, raw, regions, months, public, unverified, now, searcher)
    for item in [*all_measured, *results]:  # 내부 계산용 값(_로 시작)은 응답에 싣지 않는다
        for key in [k for k in item if k.startswith("_")]:
            item.pop(key)
    result = {
        "status": ("ok" if solid_fits and not unverified and not incomplete_sources
                   else "partial" if results else "no_candidates"),
        "assumptions": assumptions, "conditions": conditions.model_dump(mode="json"), "months": months,
        "results": results, "fits_count": fits, "solid_fits_count": solid_fits, "unverified": unverified,
        "tradeoffs": tradeoffs, "empty_hint": empty, "place_warnings": place_warnings,
        "what_if": what_if(all_measured, conditions), "refine": refine,
        "budget_given": conditions.budget_given,
        "stats": {"regions": len(regions), "reachable_regions": plan.reachable_count or len(regions),
                  "region_method": plan.method, "second_ring": second_ring,
                  "complexes_seen": len(complexes), "dongs_seen": len(dongs),
                  "dongs_located": sum(1 for st in searcher.state.values() if st["first"] is not None),
                  "routed": searcher.routed_dongs, "dongs_measured": len(all_measured), "reduced": searcher.reduced,
                  **cleaning_stats, **exclusions,
                  "kakao_calls": maps.calls, "google_calls": routes.calls, "google_elements": routes.elements,
                  "google_cache_hits": getattr(routes, "cache_hits", 0),
                  "public_calls": public.calls, "public_cache_hits": public.cache_hits},
        "regions": regions,
        "coverage": {"bounded_search": True, "source_pagination_complete": not incomplete_sources,
                     "max_regions": max_regions, "max_routed_dongs": max_routed_dongs,
                     "description": "통근 상한으로 닿을 수 있는 시군구 또는 명시한 지역에서 한도 내 탐색·전국의 모든 동네를 조사한 결과 아님"},
        "limitations": [
            "동네 시세는 최근 3개월 같은 크기·거래유형의 신규 신고계약 분포이며 현재 매물·호가·입주 가능 여부가 아닙니다.",
            "실거래 신고 지연·정정이 있을 수 있고, 계약 유형이 비어 있는 자료는 신규로 추정하지 않고 제외했습니다.",
            "통근은 동네 대표 단지 1~3곳에서 Google Routes 지정 도착 시각 예상시간으로 각각 잰 값이며 동네 안 위치에 따라 다릅니다.",
            "생활 시설 반경은 대표 단지에서의 직선거리입니다. 초등학교 도보 분은 참고 추정이며 배정 학교가 아닙니다.",
        ],
        "attribution": ("통근: Google Maps / 주소·시설: Kakao Local / 실거래·병의원·상권: 각 공공데이터 제공기관"
                        + (" / 통학구역·학교군: 한국교육시설안전원 학구도 / 학교 현황: 학교알리미(한국교육학술정보원)"
                           if school_mode else "")),
        "generated_at": datetime.now(UTC).isoformat(),
        "rules_version": RULES_VERSION,
    }
    attach_burden(result, conditions.assets_man)
    result["report_markdown"] = render(result)
    return result


def solid_fits_of(results) -> int:
    return sum(1 for item in results if item["fits"] and item["evidence"] in SOLID)


async def attach_return_trips(results, conditions, workplaces, routes, unverified):
    """끝나는 시각(leave_time)이 있는 곳에서 최종 동네의 대표 단지까지 그 시각 출발 경로를 잰다. 판정에는 넣지 않는다."""
    day = conditions.arrival_date
    if not results or not isinstance(day, date):
        return
    for index, place in enumerate(conditions.workplaces):
        if not place.leave_time or not results:
            continue
        hour, minute = map(int, place.leave_time.split(":"))
        depart = datetime(day.year, day.month, day.day, hour, minute, tzinfo=KST).isoformat()
        points = [ResolvedLocation(name="귀가 도착 단지", longitude=item["coordinates"]["longitude"],
                                   latitude=item["coordinates"]["latitude"], resolution="대표 단지")
                  for item in results]
        if google_room(routes) < len(points):
            continue
        try:
            matrix = await routes.matrix([workplaces[index]], points, [depart] * len(points), mode="departure")
        except MapError as error:
            if error.fatal and error.code != "GOOGLE_ELEMENT_BUDGET":
                raise
            continue
        for item, cell in zip(results, matrix[0], strict=True):
            trip = {"leave_time": place.leave_time, "minutes": None if cell is None else half_up(cell["minutes"]),
                    "no_route": cell is None, "night": hour >= 21}
            item.setdefault("return_trip", {})[place.label] = trip
