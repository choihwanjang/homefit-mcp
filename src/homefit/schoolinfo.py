"""학교알리미(schoolinfo.go.kr) OpenAPI에서 학교별 공시 값을 받아 정리한다.

- 실행 중에는 디스크 캐시(public.sqlite3의 school_facts 표)에서 읽기만 하는 것이 기본이다.
  tools/warm_school_facts.py가 미리 채워 두고, 표에 없는 시군구·학교급만 키가 있을 때 그 자리에서 받는다.
- 아래 항목 번호와 열 이름은 2026-12 실제 응답으로 확인한 것이다.
    apiType 0   학교 기본정보           SCHUL_CODE, SCHUL_NM, COEDU_SC_CODE(남녀공학), FOND_SC_CODE(공립·사립), CLOSE_YN, LTTUD·LGTUD
    apiType 09  초등 학급·학생 수        COL_S_SUM(전교생) COL_C_SUM(학급 수) COL_SUM(학급당 학생 수)
    apiType 59  방과후학교·돌봄교실       ECC_PM_*(오후돌봄) ECC_DINNR_*(저녁돌봄)  (ECC = 초등돌봄교실)
    apiType 62  중등 학급·학생 수        COL_FGR_SUM('940(15)' = 전교생(특수 15)) AVG_FGR_SUM(학급당 학생 수)
- 졸업생 진로(진학처별 인원)는 apiType 22·64에 COL_n 열로 오지만 열 번호의 뜻을 문서 없이는 알 수 없어
  GRADUATE_SPEC을 비워 두었다. 비어 있으면 서버는 그 줄을 내지 않는다(추측한 이름을 붙이지 않는다).
  채우는 방법은 builder/server_changes.md의 v0.5.0 장과 tools/schoolinfo_columns.py에 있다.
"""
from __future__ import annotations

import re
import time
from datetime import UTC, datetime

import httpx

from .aio import Pending
from .kakao import MapError

BASE_URL = "https://www.schoolinfo.go.kr"
LEVEL_CODES = {"초": "02", "중": "03"}
API_BASIC = "0"
API_ELEMENTARY = "09"
API_CARE = "59"
API_MIDDLE = "62"
APIS_BY_LEVEL = {"초": (API_BASIC, API_ELEMENTARY, API_CARE), "중": (API_BASIC, API_MIDDLE)}

# 졸업생 진로. 열 번호의 뜻이 확인된 뒤에 아래 모양으로 채운다(빈 값이면 기능이 꺼진다).
#   {"api_type": "22", "total": "COL_S", "groups": [("일반고", ["COL_4"]), ("특성화고", ["COL_3"]), ...]}
# groups의 이름은 보고서에 그대로 나가므로 공시 용어 그대로 쓴다.
GRADUATE_SPEC: dict | None = None

WARM_TTL = 200 * 86400   # 미리 받은 값은 반년쯤 쓴다(공시는 해마다 4월·9월).
LAZY_TTL = 30 * 86400    # 그 자리에서 받은 값은 30일


def number(value):
    """' 22.0' → 22.0, '940(15)' → 940, '' → None."""
    match = re.match(r"\s*(-?\d[\d,]*\.?\d*)", str(value if value is not None else ""))
    if not match:
        return None
    text = match.group(1).replace(",", "")
    return float(text) if "." in text else int(text)


def whole(value):
    found = number(value)
    return None if found is None else int(found)


def basic_payload(row: dict) -> dict:
    return {"name": row.get("SCHUL_NM"), "coedu": (row.get("COEDU_SC_CODE") or "").strip() or None,
            "founding": (row.get("FOND_SC_CODE") or "").strip() or None,
            "closed": str(row.get("CLOSE_YN") or "N").strip().upper() == "Y",
            "office": row.get("JU_ORG_NM"), "sido_office": row.get("ATPT_OFCDC_ORG_NM"), "office_code": row.get("ATPT_OFCDC_ORG_CODE"),
            "lat": row.get("LTTUD"), "lon": row.get("LGTUD"),
            "address": " ".join(str(row.get(k) or "").strip() for k in ("SCHUL_RDNMA", "SCHUL_RDNDA")).strip() or None}


def elementary_payload(row: dict) -> dict:
    return {"students": whole(row.get("COL_S_SUM")), "classes": whole(row.get("COL_C_SUM")),
            "per_class": number(row.get("COL_SUM"))}


def care_payload(row: dict) -> dict:
    pm = {"rooms": whole(row.get("ECC_PM_OPER_CCCLA_FGR")), "students": whole(row.get("ECC_PM_PTPT_STDNT_FGR"))}
    dinner = {"rooms": whole(row.get("ECC_DINNR_OPER_CCCLA_FGR")), "students": whole(row.get("ECC_DINNR_PTPT_STDNT_FGR"))}
    return {"care": {"pm": pm, "dinner": dinner}}


def middle_payload(row: dict) -> dict:
    return {"students": whole(row.get("COL_FGR_SUM")), "classes": whole(row.get("COL_SUM")),
            "per_class": number(row.get("AVG_FGR_SUM"))}


def graduate_payload(row: dict, spec=None) -> dict:
    """졸업생 진로 값. spec이 없으면 아무것도 내지 않는다."""
    spec = GRADUATE_SPEC if spec is None else spec
    if not spec:
        return {}
    total = whole(row.get(spec["total"]))
    groups = []
    for name, columns in spec["groups"]:
        counts = [whole(row.get(column)) for column in columns]
        if any(count is None for count in counts):
            return {}
        groups.append([name, sum(counts)])
    if total is None or sum(count for _, count in groups) > total:
        return {}   # 합이 졸업생 수보다 크면 열 뜻을 잘못 짚은 것이다. 틀린 값을 내지 않는다.
    return {"graduates": {"total": total, "groups": groups}}


def merge_rows(level: str, rows_by_api: dict[str, list[dict]], spec=None) -> dict[str, dict]:
    """학교급 하나의 항목별 응답 → {학교코드: 합친 payload}. 기본정보에 없는 학교(코드만 있는 행)도 담는다."""
    maker = {API_BASIC: basic_payload, API_ELEMENTARY: elementary_payload, API_CARE: care_payload,
             API_MIDDLE: middle_payload}
    out: dict[str, dict] = {}
    for api, rows in rows_by_api.items():
        for row in rows or []:
            code = row.get("SCHUL_CODE")
            if not code:
                continue
            if api == (spec or GRADUATE_SPEC or {}).get("api_type"):
                out.setdefault(code, {}).update(graduate_payload(row, spec))
            elif api in maker:
                piece = maker[api](row)
                if api == API_BASIC:
                    piece = {k: v for k, v in piece.items() if v is not None}
                out.setdefault(code, {}).update(piece)
    return out


def store_level(cache, region: str, level: str, rows_by_api: dict, year: int, source: str) -> dict:
    """받은 응답을 합쳐 표에 쓰고 '이 시군구·학교급은 받았다'고 표시한다(학교가 없어도 표시는 남긴다)."""
    merged = merge_rows(level, rows_by_api)
    cache.facts_put(level, year, {code: {**payload, "year": year} for code, payload in merged.items()}, source)
    cache.facts_mark(region, level, year, source)
    return merged


class SchoolInfo:
    """학교알리미 공시 값 읽기. 키가 없으면 외부로 나가지 않고 디스크 캐시만 읽는다."""

    def __init__(self, key: str | None, cache=None, *, transport=None, max_calls=24, year=None):
        self.key = (key or "").strip()
        self.cache = cache
        self.calls, self.max_calls = 0, max_calls
        self.year = year or datetime.now(UTC).year
        self.pending = Pending()
        self.failed: set[tuple[str, str]] = set()
        self.client = (httpx.AsyncClient(base_url=BASE_URL, timeout=20, transport=transport, follow_redirects=False)
                       if self.key else None)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        if self.client:
            await self.client.aclose()

    @property
    def configured(self) -> bool:
        return bool(self.key)

    def fresh(self, marker) -> bool:
        if not marker:
            return False
        ttl = WARM_TTL if marker["source"] == "warm" else LAZY_TTL
        return time.time() - marker["fetched_at"] < ttl

    async def call(self, api: str, year: int, region: str, level: str):
        """(rows, 상태). 상태: ok · empty(그 시군구에 학교 없음) · unpublished(그 연도에 공시 없음)."""
        if self.calls >= self.max_calls:
            raise MapError("SCHOOLINFO_CALL_BUDGET", "학교알리미 요청 한도에 도달했습니다.")
        self.calls += 1
        params = {"apiKey": self.key, "apiType": api, "pbanYr": year, "sidoCode": region[:2], "sggCode": region,
                  "schulKndCode": LEVEL_CODES[level]}
        try:
            response = await self.client.get("/openApi.do", params=params)
            if response.status_code != 200:
                raise MapError("SCHOOLINFO_HTTP_ERROR", f"학교알리미가 HTTP {response.status_code}를 반환했습니다.")
            data = response.json()
        except (httpx.HTTPError, ValueError):
            raise MapError("SCHOOLINFO_UNAVAILABLE", "학교알리미 응답을 받지 못했습니다.") from None
        if not isinstance(data, dict):
            raise MapError("SCHOOLINFO_INVALID_RESPONSE", "학교알리미 응답을 해석할 수 없습니다.")
        if data.get("resultCode") == "success":
            return data.get("list") or [], "ok"
        message = str(data.get("resultMsg") or "")
        if "공시되지 않은" in message:
            return [], "unpublished"
        if "존재하지 않" in message:
            return [], "empty"
        # 인증·한도 오류는 값이 없는 것과 다르다. 빈 값으로 기억하지 않도록 오류로 올린다.
        raise MapError("SCHOOLINFO_ERROR", "학교알리미가 오류를 반환했습니다. 인증키·승인 상태를 확인하세요.",
                       details={"message": message[:80]})

    async def fetch_level(self, region: str, level: str):
        """한 시군구·학교급의 모든 항목을 받아 (rows_by_api, 공시 연도)로 돌려준다. 올해 값이 없으면 지난해를 쓴다."""
        year_used, out = self.year, {}
        for api in [*APIS_BY_LEVEL[level], *([GRADUATE_SPEC["api_type"]] if GRADUATE_SPEC and level == "중" else [])]:
            rows, status = await self.call(api, self.year, region, level)
            if status == "unpublished":
                rows, status = await self.call(api, self.year - 1, region, level)
                if rows:
                    year_used = min(year_used, self.year - 1)
            out[api] = rows
            if status == "empty":
                break   # 학교가 없는 시군구·학교급이면 나머지 항목도 비어 있다
        return out, year_used

    async def ensure(self, region: str, level: str) -> bool:
        """그 시군구·학교급의 값이 표에 있게 한다. 키가 없고 표시도 없으면 False(받지 못함이 아니라 '자료 없음')."""
        marker = self.cache.facts_marker(region, level) if self.cache else None
        if self.fresh(marker):
            return True
        if not self.configured or self.cache is None:
            return bool(marker)   # 오래됐어도 표에 있는 값은 쓴다
        if (region, level) in self.failed:
            return bool(marker)
        try:
            async def run():
                rows_by_api, year = await self.fetch_level(region, level)
                store_level(self.cache, region, level, rows_by_api, year, "lazy")
            await self.pending.once((region, level), run)
            return True
        except MapError:
            self.failed.add((region, level))
            return bool(marker)

    async def facts(self, region: str, level: str, codes) -> tuple[dict, str]:
        """({학교코드: payload}, 상태). 상태: none(자료 없음·키 없음) · ok · failed(받으려다 실패)."""
        if self.cache is None:
            return {}, "none"
        ready = await self.ensure(region, level)
        found = self.cache.facts_get(level, codes)
        if (region, level) in self.failed and not found:
            return {}, "failed"
        if not ready and not found:
            return {}, "none"
        return found, "ok"
