from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime
from urllib.parse import quote

from .aio import gather_limited
from .brief import (
    ACADEMY_PARTIAL_NOTE,
    ACADEMY_RANK_NOTE,
    ACADEMY_SKIP_NOTE,
    build_given,
    build_notes,
    ranking_note,
    render_summary,
    resume_line,
    station_parts,
)
from .conditions import KST, HomeConditions, backfill_months, josa, label_names, recent_months
from .kakao import MapError
from .life import academy_edu, collect_life
from .links import attach_naver_links, filter_enabled, kakao_car_url, link_conditions, naver_land_url
from .market import (
    EVIDENCE_SOLID,
    clean_complexes,
    evidence_band,
    exclusion_totals,
    full_place_name,
    group_dongs,
    merge_backfill,
    rent_extra,
    sido_short,
)
from .models import Location, ResolvedLocation, haversine_m
from .regions import SECOND_RING, can_keep_limits, est_minutes, km_between, main_est, plan_regions
from .report import attach_burden, money, render
from .tradeoffs import commute_ok, compute_tradeoffs, empty_hint
from .units import half_up, move_word, span

log = logging.getLogger("homefit")
RULES_VERSION = 16  # 판정·순위 규칙의 판 번호. 결과 캐시 키에 들어가 규칙이 바뀌면 옛 결과가 나가지 않는다.
PUBLIC_PARALLEL = 6    # 실거래 조회를 한 번에 몇 개씩 부를지. 캐시가 빈 첫 실행 시간을 줄인다.
GEOCODE_PARALLEL = 8   # 단지 주소 → 좌표
LIFE_PARALLEL = 5      # 최종 동네의 생활 시설
SOLID = ("충분", "충분(6개월)")
ACADEMY_PROV_MAX = 30   # 학군 중시일 때 2단계 전에 학원 수를 세는 1단계 맞는 동네 수(30일 캐시, 동네당 1회). 강남역 45분에서 17번째였던 대치동이 들도록 16에서 올렸다.
ACADEMY_NEW_CALLS_MAX = 24   # 그중 캐시에 없어 새로 부르는 동네는 통근 순으로 이만큼(캐시에 있는 동네는 호출이 없어 모두 든다)
ACADEMY_ATTEMPTS = 2   # 한 동네를 센 시도 수의 상한(묶음 1회 + 다시 세기 1회)
ACADEMY_RETRY_MAX = 6   # 묶음 뒤 실패분을 하나씩 다시 세는 동네 수(통근 순)
ACADEMY_RETRY_PAUSE = 1.0   # 다시 세기 전에 쉬는 시간(초)
ACADEMY_STAGE_SECONDS = 25   # 한 번의 학원 수 세기 단계가 쓸 수 있는 시간(초). 넘으면 남은 동네는 부르지 않는다. 상가정보가 캐시 없이 호출당 1초 남짓 걸려(동시 2개) 10초로는 8곳밖에 못 세서 25초로 했다(2026-12 실호출).
ACADEMY_RESERVE = 40   # 학원 수에 쓰지 않고 남겨 둘 공공데이터 호출 수(생활·실거래 조회 몫)
ACADEMY_PARTIAL_RATIO = 3   # 못 센 동네 수 × 3 ≤ 맞는 동네 수일 때만 센 동네끼리 순위를 매긴다
COST_MARKET_SLOTS = 4   # 비용 우선일 때 경로 자리 가운데 계약이 많은 동네(예산 안 EVIDENCE_WIDE건 이상)에 따로 두는 수
COST_MARKET_GEOCODE = 6   # 같은 기준으로 좌표를 먼저 찾는 동네 수
ACADEMY_BANDS = (200, 90)   # 반경 1km 입시·교과학원 수 구간 경계. 12곳 표본(2026-12)에서 비어 있던 자리라 표본이 늘어 바뀌면 RULES_VERSION을 올린다.
STATION_RADIUS_M = 500    # 자주 가는 곳 근처 역(노선 이름을 알려고 한 번 찾는다)


class StageTimer:
    """검색 단계별 걸린 시간(ms). 사용자 글에는 싣지 않고 stats["ms"]와 로그, get_server_info에만 둔다."""

    def __init__(self):
        self.ms: dict[str, int] = {}
        self.begin = time.perf_counter()

    @contextmanager
    def stage(self, name: str):
        started = time.perf_counter()
        try:
            yield
        finally:
            self.ms[name] = self.ms.get(name, 0) + round((time.perf_counter() - started) * 1000)

    def done(self) -> dict[str, int]:
        return {**self.ms, "total": round((time.perf_counter() - self.begin) * 1000)}


ACADEMY_REL_MIN = 20   # 90곳 미만 동네끼리 상대 구간을 나누는 하한: 그중 가장 많은 곳이 이 수 이상일 때만 나눈다
ACADEMY_UNCOUNTED = len(ACADEMY_BANDS) + 2   # 학원 수를 세지 않은 동네는 센 동네(구간 0~3) 모두의 뒤


def academy_bands_for(counts: dict[str, int]) -> tuple[dict[str, int], int | None]:
    """동네별 학원 수 → (구간, 상대 기준 수). 절대 구간(200곳 이상 0, 90곳 이상 1)이 항상 먼저다.
    90곳 미만인 동네끼리는 그중 가장 많은 곳 m이 ACADEMY_REL_MIN 이상이고 둘 이상일 때만, m의 절반(올림) 이상을 2, 미만을 3으로 나눈다.
    나누지 않으면 모두 2이고 기준 수는 None이다."""
    bands = {key: academy_band(count) for key, count in counts.items()}
    low = {key: count for key, count in counts.items() if bands[key] == len(ACADEMY_BANDS)}
    top = max(low.values(), default=0)
    if top < ACADEMY_REL_MIN or len(low) < 2:
        return bands, None
    cut = -(-top // 2)
    for key, count in low.items():
        bands[key] = len(ACADEMY_BANDS) if count >= cut else len(ACADEMY_BANDS) + 1
    return bands, cut


def academy_reason(info: dict) -> str:
    """못 센 까닭 코드. 오류 코드에 HTTP 상태나 예외 클래스 이름만 붙인다(PUBLIC_HTTP_ERROR:429, PUBLIC_UNAVAILABLE:ReadTimeout).
    오류 글·주소·인자는 담지 않는다(키가 섞일 수 있어서)."""
    error = info.get("error") or {}
    code = str(error.get("code") or "UNKNOWN")
    extra = (error.get("http_status") if code == "PUBLIC_HTTP_ERROR"
             else error.get("error_class") if code == "PUBLIC_UNAVAILABLE" else None)
    return re.sub(r"[^A-Za-z0-9_:]", "", f"{code}:{extra}" if extra else code)[:60]


def academy_room(public) -> int:
    """공공데이터 호출 한도에서 ACADEMY_RESERVE를 남기고 학원 수에 더 쓸 수 있는 호출 수(쪽 나눔 30% 여유)."""
    limit = getattr(public, "max_calls", None)
    if limit is None:
        return 10**9
    return max(0, int((limit - getattr(public, "calls", 0) - ACADEMY_RESERVE) / 1.3))


def degraded_parts(state: dict | None, first: dict | None = None) -> list[dict]:
    """일부를 못 얻은 부품 목록(server.settled가 10분만 기억하게 하고, get_server_info가 마지막 것을 보여 준다).
    마지막 순위 단계에서 못 센 동네가 있으면 그것을, 없어도 2단계 전 단계에서 못 센 동네가 있었으면 그것을 적는다
    (그 동네는 2단계 후보에서 밀렸을 수 있어, 조금 뒤 다시 찾으면 캐시에 쌓인 값으로 채워진다)."""
    for found in (state, first):
        if found and found.get("uncounted"):
            return [{"part": "academy", "code": found.get("reason") or "UNKNOWN", "count": found["uncounted"]}]
    return []


def academy_band(count: int) -> int:
    """입시·교과학원 수 구간: 0(200곳 이상) / 1(90곳 이상) / 2(그 밖). 거르지 않고 같은 묶음 안의 순서에만 쓴다."""
    return 0 if count >= ACADEMY_BANDS[0] else 1 if count >= ACADEMY_BANDS[1] else 2


def tier_of(item) -> int:
    """맞는 동네의 순위 등급. 요약의 묶음 순서(조건에 맞는 동네 → 보증금을 더 내면 맞는 동네 → 계약이 적어 참고)와 같다:
    상한 그대로 맞고 근거가 충분(6개월 보강 포함) 0 → 보증금을 더 내야 맞음 1 → 참고 2. 순위 번호가 표시 순서와 어긋나지 않게 한다."""
    if item.get("evidence") == "참고":
        return 2
    return 0 if item.get("strict_solid", True) else 1


# ---------------------------------------------------------------------------
# 순위와 판정
# ---------------------------------------------------------------------------
def weekly_avg_of(minutes: dict, conditions):
    places = conditions.workplaces
    return sum(minutes[w.label] * w.trips for w in places) / sum(w.trips for w in places)


def weekly_average(item, conditions):
    """주 몇 번 가는지로 가중한 평균 통근 분. 횟수를 안 주면 주 5회로 본다."""
    return weekly_avg_of(item["commute"], conditions)


COMMUTE_MAX_SHARE = 0.5   # 둘 이상일 때 가장 오래 걸리는 곳의 비중. 나머지 반은 주 횟수로 가중한 평균.
STAGE2_MARGIN_MIN = 2.0   # 2단계 마지막 자리와 통근 순위값 차가 이 분 이하면 같은 줄로 본다.
STAGE2_MARGIN_MAX = 3     # 그렇게 덧붙이는 동네는 최대 이 수만큼.


def person_trips(hard, occupants) -> list[list[tuple[object, int]]] | None:
    """사람마다 다니는 곳 [(장소, 주 횟수)]. 함께 가는 사람이 있을 때 쓴다. 배정할 수 없으면 None.
    여러 이름이 적힌 호칭은 그 이름들에, 전체 인원(함께 살 인원·이름 수·가장 많이 함께 가는 인원 중 큰 값) 이상이 가는 곳은 전원에 배정한다
    (이름이 모자라면 이름 없는 사람으로 채움). 혼자 가는 곳은 적힌 호칭에, 호칭이 없으면 남는 이름 없는 자리에 차례로 두고
    자리가 없으면 따로 한 사람으로 센다. 일부만 함께 가는데 이름이 없으면 배정할 수 없다."""
    names: list[str] = []
    for w in hard:
        names += [name for name in label_names(w.label) if name not in names]
    total = max(occupants or 0, len(names), max(w.riders for w in hard))
    people: list[list] = [[] for _ in range(total)]   # 앞 len(names)자리는 이름 있는 사람, 나머지는 이름 없는 사람
    free = len(names)
    for w in hard:
        own = [names.index(name) for name in label_names(w.label)]
        if w.riders >= total:
            seats = list(range(total))
        elif w.riders >= 2:
            fill = w.riders - len(own)
            if not own or fill < 0 or free + fill > len(people):
                return None
            seats = own + list(range(free, free + fill))
            free += fill
        elif own:
            seats = own[:1]
        else:
            if free >= len(people):
                people.append([])
            seats = [free]
            free += 1
        for seat in seats:
            people[seat].append((w, w.weight))
    return [trips for trips in people if trips]


def rank_main(minutes: dict, conditions):
    hard = [w for w in conditions.workplaces if w.hard_limit] or conditions.workplaces
    times = [minutes[w.label] for w in hard]
    if conditions.priority == "fair":
        return max(times) - min(times)
    if conditions.priority.startswith("favor:"):
        return minutes[conditions.priority.split(":", 1)[1]]
    if len(hard) == 1:
        return max(times)
    avg = sum(minutes[w.label] * w.trips for w in hard) / sum(w.trips for w in hard)
    longest = max(times)
    if any(w.riders >= 2 for w in hard):   # 함께 가는 사람이 있으면 가장 긴 곳이 아니라 통근이 가장 긴 사람의 평균을 본다
        groups = person_trips(hard, getattr(conditions, "occupants", None))
        if groups:
            longest = max(sum(minutes[w.label] * days for w, days in trips) / sum(days for _, days in trips)
                          for trips in groups)
    return round(COMMUTE_MAX_SHARE * longest + (1 - COMMUTE_MAX_SHARE) * avg, 2)


def margin_dongs(prov, stage2_n, conditions, band_of, room, n_places) -> list:
    """2단계 마지막 자리 바로 뒤에서 순서 앞머리가 같고 통근 순위값이 STAGE2_MARGIN_MIN분 안인 동네를 최대 STAGE2_MARGIN_MAX곳 덧붙인다.
    경로 자리(room)가 모자라면 덧붙이는 수를 줄인다."""
    if not 0 < stage2_n <= len(prov):
        return []
    cutoff = prov[stage2_n - 1]

    def head_of(d):
        return (d["fits"], tier_of(d) if d["fits"] else 0,
                evidence_band(d) if d["fits"] else 0,
                band_of(d) if d["fits"] and conditions.ranking_goal not in ("cost", "commute") else 0,
                round(d["miss_score"], 1))

    limit = rank_main(cutoff["commute"], conditions) + STAGE2_MARGIN_MIN
    extra = []
    for d in prov[stage2_n:]:
        if len(extra) >= STAGE2_MARGIN_MAX:
            break
        if head_of(d) == head_of(cutoff) and rank_main(d["commute"], conditions) <= limit:
            extra.append(d)
    while extra and room < (stage2_n + len(extra)) * 2 * n_places:
        extra.pop()
    return extra


def range_upper(item, conditions) -> dict:
    """표에 보이는 통근 범위의 끝(가장 먼 단지). 맞는 동네는 상한을 지킨 단지들의 범위를 쓴다."""
    spans = item.get("commute_range_ok") or item.get("commute_range") or {}
    return {w.label: (spans.get(w.label) or [item["commute"][w.label]] * 2)[1] for w in conditions.workplaces}


def cost_rank(item, conditions) -> float:
    """전세는 예산 안 계약 중앙값, 월세는 표에 쓰는 실제 예시 계약의 환산 월 부담이다."""
    price = item["price"]
    if conditions.deal == "전세":
        matching = price.get("matching_median_man")
        return price["median_man"] if matching is None else matching
    deposit, rent = price.get("example_deposit_man"), price.get("example_rent_man")
    if deposit is None or rent is None:
        return float("inf")   # 서로 다른 계약의 보증금·월세 중앙값을 한 계약으로 조합하지 않는다.
    return rent + rent_extra(deposit, conditions)


def rank_key(item, conditions):
    # 가장 가까운 단지의 통근이 같으면 범위 끝이 짧은 동네가 앞선다(30∼33분이 30∼40분보다 먼저)
    commute = (rank_main(item["commute"], conditions), rank_main(range_upper(item, conditions), conditions),
               round(weekly_average(item, conditions), 2), item["price"]["median_man"], item["key"])
    return (cost_rank(item, conditions), *commute) if getattr(conditions, "ranking_goal", None) == "cost" else commute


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
                tail = "" if low == high else f"(단지 {n}곳 모두)"
                texts.append(f"{w.label} {word} {span(low, high)}분 초과{tail}")
            else:
                assert over >= 1
                texts.append(f"{w.label} {word} {over}분 초과")
        if n >= 2 and not any("모두)" in t for t in texts):
            texts.append("단지마다 한쪽 통근이 원하신 시간을 넘어요(한 단지에서 모두 맞는 곳 없음)")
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


STATION_NEAR_M = 600   # 같은 이름의 역 문서가 모두 이 거리 안이면 한 역(노선·출구가 다른 문서)으로 본다


async def station_first(query: str, maps, kind: str):
    """'군자'처럼 이름만 적은 곳을 역 이름으로 먼저 찾는다. 역이 없으면 None(기존 흐름), 같은 이름의 역이 멀리 떨어진
    여러 곳이면 (None, 후보, 이름)이다. 학교·'역'으로 끝나는 이름·글자 수 밖의 이름은 부르지 않는다."""
    if (kind == "학교" or query.endswith("역") or not re.fullmatch(r"[가-힣0-9]{2,10}", query)
            or not hasattr(maps, "station")):
        return None
    try:
        stations = await maps.station(query)
    except MapError as error:
        if error.fatal:
            raise
        return None
    if not stations:
        return None
    if any(haversine_m(a, b) > STATION_NEAR_M for a in stations for b in stations):
        return None, stations, query
    return stations[0].model_copy(update={"resolution": "역 이름으로 찾음"}), None, query


async def resolve_one(query: str, maps, kind: str = "직장"):
    """(찾은 위치 또는 None, 여러 곳일 때의 후보, 실제로 찾은 이름). 못 찾으면 이름을 줄여 가며 다시 찾는다."""
    first = await station_first(query, maps, kind)
    if first is not None:
        return first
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
        point, matches, used = await resolve_one(place.query, maps, place.kind)
        if point is not None and point.resolution == "역 이름으로 찾음":
            notes.append(f"'{place.query}'{josa(place.query, '은', '는')} {point.name}{josa(point.name, '으로', '로')} 봤어요. "
                         "다른 곳이면 건물 이름이나 주소를 적어 주세요.")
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


HOUSEHOLD_SEEN = {"1인": "1인 가구로", "신혼": "신혼 가구로", "가족": "자녀 있는 가족으로", "셰어": "친구·룸메이트와 함께 사는 집으로"}


def refine_hints(raw, conditions, *, no_solid_fit=False):
    """말하지 않아 기본값을 쓴 것 중 결과를 가장 크게 바꾸는 것부터 최대 3개."""
    hints = []
    if not raw.area_given and no_solid_fit and conditions.household in ("신혼", "가족"):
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
        hints.append(f"가구를 적지 않아 {HOUSEHOLD_SEEN[conditions.household]} 봤어요. 가구에 따라 크기와 확인하는 시설이 달라져요.")
    if conditions.household == "가족" and not (conditions.family and conditions.family.stage):
        hints.append("아이 시기(영유아·초등·중고등)를 적으면 그 시기에 필요한 시설만 골라 보여 드려요.")
    if not raw.area_given and not any("크기를 적지" in h for h in hints):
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
        self.academy: dict[str, dict] = {}       # 동네 key → 학원 수 조회 결과(학군 중시일 때만)
        self.academy_bands: dict[str, int] = {}  # 모든 맞는 동네의 수를 얻었을 때만 채운다
        self.academy_cut: int | None = None      # 90곳 미만 동네를 둘로 나눈 기준 수(나누지 않았으면 None)
        self.academy_attempts: dict[str, int] = {}   # 동네 key → 학원 수를 센 시도 수(ACADEMY_ATTEMPTS까지)
        self.academy_state: dict | None = None   # 마지막 학원 순위 단계의 결과 {state, uncounted, reason}
        self.academy_first: dict | None = None   # 2단계 전 순위 단계의 결과(그때 못 센 동네는 2단계 후보에서 밀렸을 수 있다)

    def academy_band_of(self, item) -> int:
        """구간을 쓰지 않으면 0(순서 그대로). 쓰는데 세지 않은 동네(2단계 전 통근 순 뒤쪽)는 센 동네 모두의 뒤에 둔다."""
        if not self.academy_bands:
            return 0
        return self.academy_bands.get(item["key"], ACADEMY_UNCOUNTED)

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
        cost = self.c.ranking_goal == "cost"
        order = sorted(dongs, key=lambda d: (not d["budget_match"], d["evidence"] == "참고", evidence_band(d),
                                             d["budget_over_pct"],
                                             cost_rank(d, self.c) if cost else 0,
                                             -d["evidence_n"], d["key"]))
        # 비용 우선이면 계약이 많은 동네(예산 안 EVIDENCE_WIDE건 이상)가 싼 동네에 밀려 좌표·경로를 못 받지 않게 자리를 따로 둔다.
        market = sorted([d for d in dongs if d["budget_match"] and d["evidence"] != "참고" and evidence_band(d) == 0],
                        key=lambda d: (-d["evidence_n"], d["key"])) if cost else []
        targets = order[:geocode_cap]
        if market and geocode_cap > COST_MARKET_GEOCODE:
            targets = order[:geocode_cap - COST_MARKET_GEOCODE]
            seen_targets = {d["key"] for d in targets}
            for dong in market[:COST_MARKET_GEOCODE]:
                if dong["key"] not in seen_targets:
                    targets.append(dong)
                    seen_targets.add(dong["key"])
            for dong in order[len(targets):]:   # 겹쳐서 빈 자리는 순서대로 채워 호출 수를 같게 둔다
                if len(targets) >= geocode_cap:
                    break
                if dong["key"] not in seen_targets:
                    targets.append(dong)
                    seen_targets.add(dong["key"])
        await self.locate_first(targets)
        located = [d for d in targets if self.st(d)["first"] is not None]
        info = {}
        for dong in located:
            st = self.st(dong)
            est = self.estimates(st["points"][st["first"]])
            main = main_est(est, self.c, self.limits)
            info[dong["key"]] = (main, can_keep_limits(est, self.limits), max(est.values()))
        n_budget = slots * 2 // 5
        by_budget = sorted(located, key=lambda d: (not d["budget_match"], d["evidence"] == "참고", evidence_band(d),
                                                   not info[d["key"]][1], info[d["key"]][0], d["key"]))
        # 계약이 적은 동네(EVIDENCE_WIDE건 미만)는 어차피 뒤에 서므로 통근 자리도 계약이 많은 동네에 먼저 준다.
        by_commute = sorted(located, key=lambda d: (evidence_band(d), not info[d["key"]][1], info[d["key"]][0], d["key"]))
        by_far = sorted(located, key=lambda d: (evidence_band(d), info[d["key"]][2], d["key"]))
        market_picks: list = []
        if cost:
            # 경로 조회 한도에 들 후보를 고를 때부터 비용을 반영한다. 최종 표만 재정렬하지 않는다.
            by_budget = sorted(located, key=lambda d: (not d["budget_match"], d["evidence"] == "참고", evidence_band(d),
                                                       not info[d["key"]][1], cost_rank(d, self.c),
                                                       info[d["key"]][0], d["key"]))
            n_budget = slots
            market_picks = [d for d in market if d["key"] in info and info[d["key"]][1]][:COST_MARKET_SLOTS]
            if market_picks and slots > COST_MARKET_SLOTS:
                n_budget = slots - COST_MARKET_SLOTS
            else:
                market_picks = []
        chosen, seen = [], set()
        rest = by_budget[n_budget:] if cost else []   # 비용 우선은 계약이 많은 동네 몫을 뺀 나머지도 비용 순으로 채운다
        for dong in by_budget[:n_budget] + market_picks + rest + by_commute + by_far:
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
        # 통근이 맞는 단지에 예산 안 계약이 없으면 그 통근은 쓸 수 없다. 예산을 말했으면 예산 안 계약이 있는 단지에서만 판정한다.
        basis = list(measures)
        if c.budget_given:
            basis = [i for i in measures if (dong["complexes"][i].get("budget_deals") or 0) >= 1] or basis
        ok = [i for i in basis if overshoot(measures[i]["minutes"], c) == 0]
        if ok:
            best = min(ok, key=lambda i: (rank_main(measures[i]["minutes"], c),
                                          round(weekly_avg_of(measures[i]["minutes"], c), 2), i))
        else:
            best = min(basis, key=lambda i: (overshoot(measures[i]["minutes"], c),
                                             rank_main(measures[i]["minutes"], c), i))
        pick = measures[best]
        point = pick["point"]
        complexes = []
        for idx, row in enumerate(dong["complexes"]):
            row = dict(row)
            if idx in measures:
                row["commute"] = dict(measures[idx]["minutes"])
                row["commute_basis"] = idx in basis
            complexes.append(row)
        item = {k: v for k, v in dong.items()}
        item["complexes"] = complexes
        item.update({
            "commute": dict(pick["minutes"]), "commute_evidence": dict(pick["cells"]),
            "best_complex": dong["complexes"][best]["name"],
            "commute_ok_complexes": len(ok), "commute_measured_complexes": len(basis),
            # 상한을 모두 지킨 단지(기준 단지가 첫째, 나머지는 단지 순서)와 하나라도 넘은 단지 이름
            "commute_ok_names": [dong["complexes"][i]["name"] for i in ([best] if ok else []) + sorted(set(ok) - {best})],
            "commute_over_names": [dong["complexes"][i]["name"] for i in sorted(basis) if i not in ok],
            "coordinates": {"longitude": point.longitude, "latitude": point.latitude},
            # 통학구역을 찾을 대표 단지 좌표(기준 단지가 첫째). 내부 계산용이라 응답에는 싣지 않는다.
            "_complex_points": [{"name": dong["complexes"][i]["name"], "longitude": measures[i]["point"].longitude,
                                 "latitude": measures[i]["point"].latitude}
                                for i in [best, *sorted(k for k in measures if k != best)]],
            "links": {"google_map": "https://www.google.com/maps/search/?api=1&query="
                                    + quote(full_place_name(dong["sido"], dong["sigungu"], dong["dong"])),
                      # 대표 단지 좌표로 네이버 부동산 지도를 연다(동네 이름 검색은 '결과 없음'이 뜬다).
                      "naver_land_map": naver_land_url(point.longitude, point.latitude, c)},
            "link_status": ("대표 단지 좌표 지도 링크·확인된 거래 종류·주택 유형·보증금 필터만 포함·현재 매물 여부 미검증" if filter_enabled(c)
                            else "대표 단지 좌표 지도 링크·현재 매물 여부 미검증"),
            "_measured": [measures[i]["minutes"] for i in sorted(basis)],
            "_best_idx": best,
        })
        item["price"] = dict(dong["price"])
        if len(basis) >= 2:
            item["commute_range"] = {w.label: [min(measures[i]["minutes"][w.label] for i in basis),
                                               max(measures[i]["minutes"][w.label] for i in basis)]
                                     for w in c.workplaces}
        if filter_enabled(c):   # 글자가 모자라면 요약이 필터 없는 주소로 되돌린다
            item["links"]["naver_land_map_plain"] = naver_land_url(point.longitude, point.latitude, c, with_filter=False)
            item["links"]["naver_land_map_no_deposit"] = naver_land_url(point.longitude, point.latitude, c,
                                                                       with_deposit=False)
            # 요약용 짧은 주소(면적 빼기). 동네 상세는 위의 전체 주소를 쓴다.
            item["links"]["naver_land_map_short"] = naver_land_url(point.longitude, point.latitude, c, with_area=False)
            item["links"]["naver_land_map_short_no_deposit"] = naver_land_url(point.longitude, point.latitude, c,
                                                                             with_deposit=False, with_area=False)
        if ok:   # 맞는 동네의 표는 상한을 모두 지킨 단지의 범위를 쓴다(넘는 단지 분이 '맞는 동네' 표에 서지 않게)
            item["commute_range_ok"] = {w.label: [min(measures[i]["minutes"][w.label] for i in ok),
                                                  max(measures[i]["minutes"][w.label] for i in ok)]
                                        for w in c.workplaces}
        item["weekly_avg_min"] = round(weekly_average(item, c), 1)
        item["misses"], item["miss_score"] = misses(item, c)
        item["fits"] = not item["misses"]
        return item

    def sort_items(self, items):
        c = self.c
        # 근거 구간(예산 안 계약 8건 이상 먼저)은 학원 구간·통근·비용보다 앞선다. 맞지 않는 동네는 0이라 순서가 같다.
        # 학원 구간은 학군을 중시하고 모든 맞는 동네의 수를 얻었을 때만 academy_bands에 있다. 없으면 0이라 순서가 같다.
        items.sort(key=lambda d: (not d["fits"], tier_of(d) if d["fits"] else 0,
                                  evidence_band(d) if d["fits"] else 0,
                                  self.academy_band_of(d) if d["fits"] and c.ranking_goal not in ("cost", "commute") else 0,
                                  round(d["miss_score"], 1), rank_key(d, c)))


def priority_note(conditions) -> str | None:
    if conditions.ranking_goal == "cost":
        return ranking_note(conditions.model_dump())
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
    hard = [w for w in conditions.workplaces if w.hard_limit]
    if len(hard) >= 2 and any(w.riders >= 2 for w in hard):
        return "순서는 통근이 가장 긴 사람의 평균과 모든 이동(인원 × 주 횟수)의 평균을 반씩 본 값이 짧은 동네부터예요."
    if len(hard) >= 2:
        return "순서는 가장 오래 걸리는 분의 통근과 주 횟수로 본 평균 통근을 반씩 본 값이 짧은 동네부터예요."
    return None


def month_label(month: str) -> str:
    return f"{month[:4]}.{month[4:]}"


LINE_TAIL = re.compile(r"\s+\S*(?:호선|선)$")


def sigungu_of(address: str) -> tuple[str, str] | None:
    """카카오 주소 '경기 성남시 분당구 …' → ('경기', '성남시 분당구'). 읽을 수 없으면 None."""
    tokens = (address or "").split()
    if len(tokens) < 2:
        return None
    sido = sido_short(tokens[0])
    if sido == "세종":
        return sido, ""
    rest = tokens[1:]
    if len(rest) >= 2 and rest[0].endswith("시") and rest[1].endswith("구"):
        return sido, f"{rest[0]} {rest[1]}"
    return sido, rest[0]


def same_region(item: dict, place: dict) -> bool:
    return place.get("sigungu") is not None and (sido_short(item.get("sido") or ""), item.get("sigungu") or "") == (
        place["sido"], place["sigungu"])


async def station_lines_near(point, maps) -> dict[str, str]:
    """자주 가는 곳 근처(500m) 역의 {노선: 역 이름}. 카카오 역 이름은 '역 이름 + 빈칸 + 노선' 꼴이다. 실패하면 빈 값(조각 하나가 빠질 뿐이다)."""
    category = getattr(maps, "category", None)
    if category is None:
        return {}
    try:
        data = await category(point, "SW8", STATION_RADIUS_M)
    except MapError:
        return {}
    lines: dict[str, str] = {}
    for found in data.get("places") or []:
        name, line = station_parts(found.get("name"))
        if line and line not in lines:
            lines[line] = name
    return lines


async def build_places(conditions, workplaces, maps) -> list[dict]:
    """자주 가는 곳마다 풀린 이름·좌표·시군구·근처 역 노선. 호출은 곳마다 카카오 1회(6시간 캐시)."""
    out = []
    for w, point in zip(conditions.workplaces, workplaces, strict=True):
        region = sigungu_of(getattr(point, "address", "") or "")
        out.append({"label": w.label, "name": LINE_TAIL.sub("", point.name or w.query).strip() or w.query,
                    "longitude": point.longitude, "latitude": point.latitude,
                    "sido": region[0] if region else None, "sigungu": region[1] if region else None,
                    "station_lines": await station_lines_near(point, maps)})
    return out


def attach_place_values(results, places, conditions):
    """동네마다 장소까지 직선 km와 자동차 길찾기 링크(링크만 만들고 시간은 재지 않는다)."""
    for item in results:
        coords = item["coordinates"]
        item["distance_km"] = {p["label"]: round(km_between(coords["latitude"], coords["longitude"],
                                                          p["latitude"], p["longitude"]), 1) for p in places}
        item["links"]["car"] = [{"label": p["label"], "name": p["name"],
                                 "url": kakao_car_url(item["name"], coords["latitude"], coords["longitude"],
                                                      p["name"], p["latitude"], p["longitude"])} for p in places]


def absent_regions(results, all_measured, places, conditions) -> list[dict]:
    """기대한 지역(자주 가는 곳이 있는 시군구)이 결과에 없을 때 그 이유(최대 1건). 통근을 잰 동네 묶음의 값만 쓰고 호출은 없다."""
    if not results:
        return []
    hard = [w for w in conditions.workplaces if w.hard_limit] or list(conditions.workplaces)
    by_label = {p["label"]: p for p in places}
    for w in sorted(hard, key=lambda w: -(w.days_per_week or 5)):
        place = by_label.get(w.label)
        if not place or place.get("sigungu") is None or any(same_region(item, place) for item in results):
            continue
        pool = [d for d in all_measured if same_region(d, place)]
        if not pool:
            continue
        region = place["sigungu"] or place["sido"]
        reach = [d for d in pool if commute_ok(d, conditions)]
        base = {"region": region, "place": place["name"], "measured": len(pool)}
        if not reach:
            return [{**base, "kind": "commute", "limit_min": w.max_min, "word": move_word({"kind": w.kind})}]
        if not conditions.budget_given:
            continue
        nearest = min(reach, key=lambda d: (d["budget_over_pct"], d["key"]))
        pct = nearest["budget_over_pct"]
        if half_up(pct) >= 1:
            kind = "budget"
        elif nearest.get("budget_match") and nearest.get("evidence") in SOLID:
            kind = "rank"   # 통근도 예산도 맞는 동네가 있지만 순위에서 밀렸다
        else:
            kind = "thin"   # 예산은 맞지만 예산 안 계약이 적다
        return [{**base, "kind": kind, "name": nearest["dong"], "over_pct": pct}]
    return []


OMITTED_MAX = 2   # 요약에 이름을 적는 빠진 동네 수


def omitted_dongs(results, all_measured, conditions, academy=None) -> list[dict]:
    """조건에 맞고 계약도 많은데(근거 구간 0, 충분) 표에 들지 못한 동네(최대 2곳, 계약 많은 순). 통근을 잰 동네 묶음의 값만 쓰고 호출은 없다.
    why는 표 끝 동네와 값을 견줘 사실일 때만 비용·통근으로 적고, 아니면 order(순서에서 뒤)로 둔다."""
    if not results:
        return []
    shown = {item["key"] for item in results}
    pool = [d for d in all_measured if d["fits"] and tier_of(d) == 0 and evidence_band(d) == 0 and d["key"] not in shown]
    pool.sort(key=lambda d: (-d["evidence_n"], d["key"]))
    picked = pool[:OMITTED_MAX]
    if not picked:
        return []
    last = results[-1]
    budget_given = conditions.budget_given
    out = []
    why, values = "order", None
    if conditions.ranking_goal == "cost":
        costs = [cost_rank(d, conditions) for d in picked]
        if all(c != float("inf") and c > cost_rank(last, conditions) for c in costs):
            why, values = "cost", costs
    elif conditions.academy_ranking and academy:
        # 학원 접근성 우선이면 실제로 앞을 가른 값(학원 수)을 적는다. 세지 못한 동네가 있으면 순서에서 뒤로만 둔다.
        counts = [(academy.get(d["key"]) or {}).get("count") for d in picked]
        last_count = (academy.get(last["key"]) or {}).get("count")
        if last_count is not None and all(c is not None and c < last_count for c in counts):
            why, values = "academy", counts
    elif not conditions.academy_ranking and (conditions.priority == "both" or conditions.priority.startswith("favor:")):
        mains = [rank_main(d["commute"], conditions) for d in picked]
        if all(m > rank_main(last["commute"], conditions) for m in mains):
            why, values = "commute", mains
    for index, d in enumerate(picked):
        out.append({"key": d["key"], "name": d["name"], "dong": d["dong"], "evidence_n": d["evidence_n"],
                    "why": why, "value": None if values is None else round(values[index], 1),
                    "budget_given": budget_given})
    return out


PRICIER_MAX = 2            # 예산을 조금 넘어 뺀 동네를 몇 곳까지 알릴지
PRICIER_OVER_PCT = 20.0   # 싼 쪽 1/4 시세가 예산을 이만큼(%)까지 넘는 동네만(훨씬 비싼 곳은 말하지 않는다)
PRICIER_MIN_DEALS = 8     # 같은 크기 계약이 이만큼 있는 동네만(거래가 많아 사람들이 찾는 곳)


def pricier_dongs(dongs, results, all_measured, conditions) -> list[dict]:
    """예산을 조금 넘어 처음부터 뺀, 거래가 많은 동네(최대 2곳, 예산에 가까운 순). 호출은 없고 통근은 재지 않았다.
    통근 범위 밖 동네를 고르지 않도록, 맞는 동네가 하나라도 나온 시군구 안에서만 고른다."""
    if not results or not conditions.budget_given:
        return []
    shown = {item["key"] for item in results}
    fit_regions = {d["region_code"] for d in all_measured if d.get("fits")}
    pool = [d for d in dongs if not d["budget_match"] and d["key"] not in shown and d["region_code"] in fit_regions
            and d["budget_over_pct"] <= PRICIER_OVER_PCT and len(d.get("_deals") or ()) >= PRICIER_MIN_DEALS]
    pool.sort(key=lambda d: (d["budget_over_pct"], -len(d["_deals"]), d["key"]))   # 예산에 가까운 곳부터
    return [{"key": d["key"], "name": d["name"], "dong": d["dong"], "deals": len(d["_deals"]),
             "median_man": d["price"]["median_man"]} for d in pool[:PRICIER_MAX]]


async def search(conditions: HomeConditions, maps, routes, public, *, now=None, max_regions=10,
                 max_geocode_dongs=40, max_routed_dongs=20, schoolinfo=None):
    timer = StageTimer()
    raw_conditions = conditions
    conditions, assumptions, arrivals = conditions.normalized(now)
    months = recent_months(now)
    with timer.stage("places"):
        workplaces, place_notes, place_warnings = await resolve_places(conditions, maps)
    assumptions = place_notes + assumptions
    unverified: list = []
    searcher = Searcher(conditions, workplaces, arrivals, maps, routes, public, unverified, now)
    top_k = conditions.top_k
    n_places = len(conditions.workplaces)

    with timer.stage("regions"):
        plan = await plan_regions(conditions, workplaces, maps, public, max_regions)
    unverified.extend(plan.errors)
    assumptions += plan.notes
    note = priority_note(conditions)
    if note:
        assumptions.append(note)
    regions = list(plan.first)
    with timer.stage("rents"):
        raw, incomplete_sources = await load_rows(regions, conditions.house_types, months, public, unverified)

    def build(rows):
        complexes, cleaning = clean_complexes(rows, conditions)
        return complexes, cleaning, group_dongs(complexes, conditions)

    complexes, cleaning_stats, dongs = build(raw)
    measured_keys: set[str] = set()
    with timer.stage("stage1"):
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
    second_ring = False
    # 맞는 동네가 모자라면, 남은 후보 시군구로 한 번 더 넓힌다.
    if solid_prov < top_k and plan.reserve and conditions.house_types is not None:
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
            with timer.stage("rents"):
                more_rows, more_incomplete = await load_rows(extra_regions, conditions.house_types, months, public,
                                                             unverified)
            incomplete_sources |= more_incomplete
            raw += more_rows
            complexes, cleaning_stats, dongs = build(raw)
            by_key = {d["key"]: d for d in dongs}
            new_dongs = [d for d in dongs if d["key"] not in searcher.state]
            slots = 10 if google_room(routes) >= 10 * n_places + 24 * n_places else 5
            if slots == 5:
                searcher.reduced.append("2차 확대 경로 조회 자리 10→5")
            slots = max(1, slots * max_routed_dongs // 20)
            with timer.stage("stage1"):
                await searcher.stage1(new_dongs, max(1, max_geocode_dongs // 2), slots)
            assumptions.append(f"맞는 동네가 적어 탐색 지역을 시군구 {before}곳 → {len(regions)}곳으로 넓혔어요.")
            prov = evaluated()
    async def rank_by_academy(items, new_call_cap: int | None = None) -> dict:
        """학군 중시: 맞는 동네의 학원 수를 (아직 없으면) 세고 구간을 정한다. 결과는 {state, uncounted, reason}.
        ranked = 모두 셌다. partial = 일부를 못 셌지만 못 센 수 x 3 <= 맞는 동네 수이고 센 곳이 둘 이상이라 센 동네끼리 순위를 매기고
        못 센 동네는 맨 뒤(ACADEMY_UNCOUNTED 구간). skipped = 그 밖(구간을 비우고 통근 순 그대로).
        new_call_cap: 캐시에 없어 새로 부를 동네 수의 상한(통근 순). 캐시에 있는 동네는 모두 든다. 넘친 동네는 이번 순위에서 뺀다."""
        fit_items = [d for d in items if d["fits"]]
        deadline = time.monotonic() + ACADEMY_STAGE_SECONDS

        def counted(d) -> bool:
            info = searcher.academy.get(d["key"])
            return bool(info and info["status"] == "verified")

        def reason_of(d) -> str | None:
            info = searcher.academy.get(d["key"])
            return None if info is None or info["status"] == "verified" else academy_reason(info)

        def settle(item, info):
            searcher.academy[item["key"]] = info

        def skip(item, code):   # 부르지 않은 동네: 시도 수는 올리지 않아 다음 단계에서 다시 셀 수 있다
            settle(item, {"status": "unverified", "error": {"code": code}, "radius_m": 1000})

        async def count(item):
            if time.monotonic() > deadline:
                skip(item, "ACADEMY_DEADLINE")
                return
            searcher.academy_attempts[item["key"]] = searcher.academy_attempts.get(item["key"], 0) + 1
            settle(item, await academy_edu(public, item["coordinates"]["longitude"], item["coordinates"]["latitude"]))

        def has_cache(item) -> bool:
            lookup = getattr(public, "academy_cached", None)
            return bool(lookup and lookup(item["coordinates"]["longitude"], item["coordinates"]["latitude"]) is not None)

        with timer.stage("academy"):
            todo = [d for d in fit_items if not counted(d) and searcher.academy_attempts.get(d["key"], 0) < ACADEMY_ATTEMPTS]
            free = [d for d in todo if has_cache(d)]
            fresh = [d for d in todo if d not in free]
            if new_call_cap is not None:
                for item in fresh[new_call_cap:]:
                    fit_items.remove(item)   # 이번 순위를 정하는 동네에서 뺀다(맨 뒤 구간에 둔다)
                fresh = fresh[:new_call_cap]
            room = academy_room(public)
            for item in fresh[room:]:
                skip(item, "NO_ROOM")
            fresh = fresh[:room]
            await gather_limited([lambda d=d: count(d) for d in [*free, *fresh]], LIFE_PARALLEL)
            # 묶음에서 실패한 동네는 쉬었다가 하나씩 다시 센다(상한 ACADEMY_RETRY_MAX곳, 통근 순)
            failed = [d for d in fit_items if not counted(d) and searcher.academy_attempts.get(d["key"], 0) == 1
                      and reason_of(d) not in ("PUBLIC_CALL_BUDGET", "ACADEMY_DEADLINE", "NO_ROOM")]
            if failed[:ACADEMY_RETRY_MAX]:
                await asyncio.sleep(ACADEMY_RETRY_PAUSE)
                for item in failed[:ACADEMY_RETRY_MAX]:
                    if academy_room(public) < 1:
                        skip(item, "NO_ROOM")
                        continue
                    await count(item)
        good = [d for d in fit_items if counted(d)]
        missing = [d for d in fit_items if not counted(d)]
        state = {"state": "skipped", "uncounted": len(missing), "reason": None}
        if missing:
            state["reason"] = reason_of(missing[0])
        if good and (not missing or (len(good) >= 2 and len(missing) * ACADEMY_PARTIAL_RATIO <= len(fit_items))):
            searcher.academy_bands, searcher.academy_cut = academy_bands_for(
                {d["key"]: searcher.academy[d["key"]]["count"] for d in good})
            state["state"] = "partial" if missing else "ranked"
        else:
            searcher.academy_bands, searcher.academy_cut = {}, None
        searcher.academy_state = state
        return state

    # 학군 중시면 2단계에 들 동네를 고르기 전에 1단계 맞는 동네(통근 순 앞쪽 ACADEMY_PROV_MAX곳)의 학원 수로 순서를 정한다.
    # 그래야 통근이 조금 더 걸리는 학원가 동네(예: 강남역 기준 대치동)가 2단계 자리에서 밀려나지 않는다.
    if conditions.academy_ranking:
        head = [d for d in prov if d["fits"]][:ACADEMY_PROV_MAX]
        searcher.academy_first = await rank_by_academy(head, ACADEMY_NEW_CALLS_MAX)
        if searcher.academy_first["state"] != "skipped":
            searcher.sort_items(prov)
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
    extra_dongs = []
    if per_dong == 3 and conditions.ranking_goal != "cost":
        extra_dongs = margin_dongs(prov, stage2_n, conditions, searcher.academy_band_of, google_room(routes), n_places)
    top = [by_key[d["key"]] for d in prov[:stage2_n] + extra_dongs]
    with timer.stage("stage2"):
        await searcher.stage2(top, per_dong)
    stage2_keys = {d["key"] for d in top}
    pool = evaluated(stage2_keys)
    # 보충 한 번: 맞는 동네가 모자라고 2단계에 들지 못한 1단계 임시 맞음 동네가 있으면 최대 4곳을 더 잰다
    solid_now = sum(1 for d in pool if d["fits"] and d["evidence"] in SOLID)
    if solid_now < top_k:
        leftovers = [by_key[d["key"]] for d in prov if d["key"] not in stage2_keys and d["fits"]][:4]
        if leftovers and google_room(routes) >= len(leftovers) * 2 * n_places:
            with timer.stage("stage2"):
                await searcher.stage2(leftovers, per_dong)
            stage2_keys |= {d["key"] for d in leftovers}
            pool = evaluated(stage2_keys)
    all_measured = evaluated()  # 조건 바꾸기 안내 계산용(2단계 전 동네 포함)
    if conditions.academy_ranking and any(d["fits"] for d in pool):
        # 2단계 뒤 풀의 맞는 동네 전부로 다시 판정한다(새로 맞게 된 동네만 더 센다). 하나라도 못 얻으면 재정렬하지 않는다.
        rank_state = await rank_by_academy(pool)
        if rank_state["state"] == "skipped":
            assumptions.append(ACADEMY_SKIP_NOTE)
        else:
            assumptions.append(ACADEMY_RANK_NOTE)
            if rank_state["state"] == "partial":
                assumptions.append(ACADEMY_PARTIAL_NOTE.format(n=rank_state["uncounted"]))
        searcher.sort_items(pool)
        for item in pool:
            if item["key"] in searcher.academy:
                item["_academy"] = searcher.academy[item["key"]]
    results = pool[:top_k]
    # 6개월 보강: 최종 표의 '참고' 등급 동네만 4~6개월 전 계약을 더 받아 근거를 보강한다
    thin = [d for d in results if d["fits"] and d.get("evidence") == "참고"]
    backfill_rows: list = []
    if thin:
        thin_regions = [r for r in regions if r["code"] in {d["region_code"] for d in thin}]
        jobs = len(thin_regions) * len(conditions.house_types) * 3
        if thin_regions and public_room(public, jobs):
            with timer.stage("rents"):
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
                item["strict_solid"] = not conditions.budget_given or six["strict_deals"] >= EVIDENCE_SOLID
        searcher.sort_items(results)
    for rank, item in enumerate(results, 1):
        item["rank"] = rank
        item["complexes"] = item["complexes"][:3]
    fits = sum(1 for item in results if item["fits"])
    solid_fits = sum(1 for item in results if item["fits"] and item["evidence"] in SOLID)

    async def life_of(item):
        point = ResolvedLocation(name=item["name"], **item["coordinates"], resolution="동네 대표 단지 위치")
        return await collect_life(point, {"sido": item["sido"], "sigungu": item["sigungu"], "code": item.get("region_code")},
                                  conditions, maps, public, schoolinfo, item.get("_complex_points"),
                                  item.get("_academy"))

    # 끝 단계 네 가지는 서로의 결과를 읽지 않으므로 함께 돌린다: 귀가 경로는 results에 return_trip만, 생활은 results의
    # life만 쓰고, 조건 바꾸기는 all_measured·raw만 읽는다. 순서에 따라 글이 달라지지 않게 조회 못 한 항목은 따로 모았다가
    # 정해진 순서로 합친다.
    async def return_stage():
        with timer.stage("return_trips"):
            await attach_return_trips(results, conditions, workplaces, routes, [])

    async def life_stage():
        with timer.stage("life"):
            return await gather_limited([lambda item=item: life_of(item) for item in results], LIFE_PARALLEL)

    async def tradeoff_stage():
        local: list = []
        with timer.stage("tradeoffs"):
            found, empty_found = [], None
            if results and solid_fits < len(results):
                found = await compute_tradeoffs(all_measured, conditions, raw_conditions, top_k, raw, regions, months,
                                                public, local, searcher)
            if not results:
                empty_found = await empty_hint(conditions, raw, regions, months, public, local, now, searcher)
        return found, empty_found, local

    async def places_stage():
        with timer.stage("stations"):
            return await build_places(conditions, workplaces, maps)

    outcomes = await asyncio.gather(return_stage(), life_stage(), tradeoff_stage(), places_stage(), return_exceptions=True)
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
    lives, (tradeoffs, empty, tradeoff_unverified), places = outcomes[1], outcomes[2], outcomes[3]
    unverified.extend(tradeoff_unverified)
    for item, life in zip(results, lives, strict=True):
        item["life"] = life
    attach_place_values(results, places, conditions)
    absent = absent_regions(results, all_measured, places, conditions)
    omitted = omitted_dongs(results, all_measured, conditions, searcher.academy)
    pricier = pricier_dongs(dongs, results, all_measured, conditions)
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
    strict_fits = sum(1 for item in results if item["fits"] and item["evidence"] in SOLID and item.get("strict_solid", True))
    exclusions = exclusion_totals(complexes, conditions)
    for item in [*all_measured, *results]:  # 내부 계산용 값(_로 시작)은 응답에 싣지 않는다
        for key in [k for k in item if k.startswith("_")]:
            item.pop(key)
    result = {
        "academy_rank": {"relative_min": searcher.academy_cut, **(searcher.academy_state or {})},
        "degraded": degraded_parts(searcher.academy_state, searcher.academy_first),
        "status": ("ok" if solid_fits and not unverified and not incomplete_sources
                   else "partial" if results else "no_candidates"),
        "assumptions": assumptions, "conditions": conditions.model_dump(mode="json"), "months": months,
        "results": results, "fits_count": fits, "solid_fits_count": solid_fits, "strict_fits_count": strict_fits,
        "unverified": unverified,
        "tradeoffs": tradeoffs, "empty_hint": empty, "place_warnings": place_warnings,
        "places": places, "absent": absent, "omitted": omitted, "pricier": pricier,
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
                  "public_calls": public.calls, "public_cache_hits": public.cache_hits,
                  "public_stale_used": getattr(public, "stale_used", 0)},
        "regions": regions,
        "coverage": {"bounded_search": True, "source_pagination_complete": not incomplete_sources,
                     "max_regions": max_regions, "max_routed_dongs": max_routed_dongs,
                     "description": "통근 상한으로 닿을 수 있는 시군구 또는 명시한 지역에서 한도 내 탐색·전국의 모든 동네를 조사한 결과 아님"},
        "limitations": [
            "동네 시세는 최근 3개월 같은 크기·거래유형의 신규 신고계약 분포이며 현재 매물·호가·입주 가능 여부가 아닙니다.",
            "실거래 신고 지연·정정이 있을 수 있고, 계약 유형이 비어 있는 자료는 신규로 추정하지 않고 제외했습니다.",
            "통근은 동네 대표 단지 1~3곳에서 Google Routes 지정 도착 시각 예상시간으로 각각 잰 값이며 동네 안 위치에 따라 다릅니다.",
            "생활 시설 반경은 대표 단지에서의 직선거리입니다. 학원 수는 업종 등록 기준이며 실제 영업 여부와 배정 학교는 따로 확인해야 합니다.",
        ],
        "attribution": ("통근: Google Maps / 주소·시설: Kakao Local / 실거래·병의원·상권: 각 공공데이터 제공기관"
                        + (" / 통학구역·학교군: 한국교육시설안전원 학구도 / 학교 현황: 학교알리미(한국교육학술정보원)"
                           if school_mode else "")),
        "generated_at": datetime.now(UTC).isoformat(),
        "rules_version": RULES_VERSION,
    }
    attach_burden(result, conditions.assets_man)
    # 요약이 쓰는 값: 사용자가 직접 준 값, 기본값이 아닌 알림, 다시 찾기 문장
    result["given"] = build_given(raw_conditions)
    # 지도 링크 필터는 사용자가 직접 준 조건만 쓴다(서버가 가정한 주택 유형·면적은 걸지 않는다)
    attach_naver_links(results, link_conditions(conditions, raw_conditions))
    result["notes"] = build_notes(raw_conditions, place_notes, plan.notes, note)
    pyeong_note = next((a for a in assumptions if "평형은 보통 전용" in a), None)   # 평형으로 읽었으면 요약에도 알린다
    if pyeong_note:
        result["notes"].insert(0, pyeong_note)
    result["resume_line"] = resume_line(result["conditions"], result["given"])
    with timer.stage("render"):
        result["report_markdown"] = render(result)
        result["summary_markdown"] = render_summary(result)
    result["stats"]["ms"] = timer.done()
    log.info("search stage ms: %s", result["stats"]["ms"])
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
