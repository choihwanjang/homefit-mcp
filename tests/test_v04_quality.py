"""0.4.0 품질 수정: 지역 낱말(12장), 범위 표기(13장), 긴 응답 나누기·진단 도구(11장), 기본 규칙들."""
import httpx
import pytest

from homefit import server
from homefit.conditions import HomeConditions
from homefit.home_search import resolve_places
from homefit.kakao import KakaoMaps, MapError
from homefit.market import dong_name, restricted_kind
from homefit.models import ResolvedLocation
from homefit.place_region import address_in_region, region_center, region_hint
from homefit.report import sanitize_tilde, split_report
from homefit.units import half_up, move_word, span


# ---- 12장: 장소의 지역 낱말 -------------------------------------------------------------
def names(hint):
    return sorted({s for shorts, _ in hint["areas"] for s in shorts}), [g for _, g in hint["areas"]]


def test_region_hint():
    hint, rest = region_hint("대전 정부청사역")
    assert rest == "정부청사역" and names(hint) == (["대전"], [None])
    assert region_hint("대전정부청사역")[1] == "정부청사역"
    hint, rest = region_hint("분당 서울대병원")
    assert rest == "서울대병원" and names(hint)[1] == ["성남시 분당구"]
    hint, rest = region_hint("광주 송정역")
    assert rest == "송정역" and "광주시" in names(hint)[1] and {"광주", "전남광주"} <= set(names(hint)[0])
    assert region_hint("대전") == (None, "대전")
    assert region_hint("서울역") == (None, "서울역")
    assert region_hint("중앙대학교") == (None, "중앙대학교")


def test_address_in_region_and_center():
    hint, _ = region_hint("대전 정부청사역")
    assert address_in_region("대전 서구 둔산동", hint) and not address_in_region("경기 과천시 중앙동", hint)
    assert region_center(hint)[0] == pytest.approx(36.35, abs=0.1)
    gwacheon, _ = region_hint("과천 정부청사역")
    assert address_in_region("경기 과천시 중앙동", gwacheon)


def kakao_handler(requests, keyword_docs):
    def handler(request):
        requests.append(dict(request.url.params))
        if request.url.path.endswith("address.json"):
            return httpx.Response(200, json={"documents": [], "meta": {"total_count": 0}})
        docs = keyword_docs(dict(request.url.params))
        return httpx.Response(200, json={"documents": docs, "meta": {"total_count": len(docs)}})
    return handler


def doc(name, address, x, y):
    return {"place_name": name, "address_name": address, "x": str(x), "y": str(y)}


GWACHEON = doc("정부과천청사역", "경기 과천시 중앙동", 126.99, 37.43)
DAEJEON = doc("정부청사역", "대전 서구 둔산동", 127.38, 36.35)


async def test_resolve_filters_candidates_by_region():
    seen = []
    handler = kakao_handler(seen, lambda p: [GWACHEON, DAEJEON])
    async with KakaoMaps("k", transport=httpx.MockTransport(handler)) as maps:
        from homefit.models import Location
        place = await maps.resolve(Location(name="대전 정부청사역"))
    assert place.name == "정부청사역" and place.address == "대전 서구 둔산동"


async def test_resolve_retries_with_region_center_when_no_candidate_in_region():
    seen = []

    def docs(params):
        return [DAEJEON] if "x" in params else [GWACHEON]
    async with KakaoMaps("k", transport=httpx.MockTransport(kakao_handler(seen, docs))) as maps:
        from homefit.models import Location
        place = await maps.resolve(Location(name="대전 정부청사역"))
    retry = [p for p in seen if "x" in p]
    assert place.address.startswith("대전") and len(retry) == 1
    assert retry[0]["query"] == "정부청사역" and retry[0]["radius"] == "20000"
    assert float(retry[0]["x"]) == pytest.approx(127.38, abs=0.1)


class OneMap:
    def __init__(self, place):
        self.place = place

    async def resolve(self, location):
        return self.place


async def test_region_mismatch_is_flagged_and_matching_pick_names_its_address():
    gwacheon = ResolvedLocation(name="정부과천청사역", longitude=126.99, latitude=37.43, address="경기 과천시 중앙동",
                                resolution="카카오 장소 검색")
    conditions = HomeConditions(workplaces=[{"query": "대전 정부청사역"}])
    _, notes, warnings = await resolve_places(conditions, OneMap(gwacheon))
    assert "대전에서 찾지 못해 정부과천청사역(경기 과천시 중앙동)" in notes[0]
    assert warnings and "경기 과천시" in warnings[0] and "정부과천청사역" in warnings[0]
    daejeon = ResolvedLocation(name="정부청사역", longitude=127.38, latitude=36.35, address="대전 서구 둔산동",
                               resolution="카카오 장소 검색")
    _, notes, warnings = await resolve_places(conditions, OneMap(daejeon))
    assert notes == ["'대전 정부청사역'은 정부청사역(대전 서구 둔산동)으로 봤어요."] and warnings == []


async def test_ambiguous_pick_stays_inside_region():
    seen = []
    busan = [doc("중앙역", "부산 동구 초량동", 129.04, 35.11), doc("중앙역 2번출구", "부산 동구 초량동", 129.05, 35.12)]
    seoul = [doc("중앙역", "경기 안산시 단원구 고잔동", 126.83, 37.32)]
    async with KakaoMaps("k", transport=httpx.MockTransport(kakao_handler(seen, lambda p: seoul + busan))) as maps:
        from homefit.models import Location
        with pytest.raises(MapError) as info:
            await maps.resolve(Location(name="부산 중앙 광장"))
    assert {m["address"] for m in info.value.details["matches"]} == {"부산 동구 초량동"}


async def test_seoul_prefix_still_works():
    seen = []
    handler = kakao_handler(seen, lambda p: [doc("시청역", "서울 중구 태평로1가", 126.97, 37.56)])
    async with KakaoMaps("k", transport=httpx.MockTransport(handler)) as maps:
        from homefit.models import Location
        assert (await maps.resolve(Location(name="서울 시청역"))).name == "시청역"


# ---- 13장: 범위 표기 --------------------------------------------------------------------
def test_span_and_tilde_guard():
    assert span(3, 7, "분") == "3∼7분" and span("5", "5", "분") == "5분"
    text = "통근 3~7분, 8~9분\n```\n최소 ~ 최대 ~\n```\n[링크](https://a.b/~x) 40~50"
    out = sanitize_tilde(text)
    assert "3∼7분" in out and "40∼50" in out
    assert "최소 ~ 최대 ~" in out and "(https://a.b/~x)" in out


def test_half_up_and_words():
    assert half_up(2.5) == 3 and half_up(7.399999999999999) == 7 and half_up(None) is None
    assert move_word({"kind": "학교"}) == "통학" and move_word({"kind": "기타"}) == "이동" and move_word(None) == "통근"


# ---- 11장: 긴 응답 나누기와 진단 도구 -----------------------------------------------------
def long_report():
    head = "## 제목\n\n"
    table = "| 순위 | 동네 |\n|---|---|\n" + "".join(f"| {i} | {'가' * 40} |\n" for i in range(60))
    bullets = "## 점검\n" + "".join(f"- 항목 {i} " + "나" * 80 + "\n" for i in range(30))
    fence = "```\n" + "\n".join("입력 " + "다" * 50 for _ in range(10)) + "\n```\n"
    return head + table + "\n" + bullets + "\n" + fence


def test_split_report_keeps_tables_and_fences_whole():
    report = long_report()
    pieces = split_report(report, 1200)
    assert len(pieces) > 1 and all(len(p) <= 1300 for p in pieces[:-1])
    for piece in pieces:
        if "|---|---|" in piece:
            assert piece.lstrip().startswith(("|", "##")) or "| 순위 | 동네 |" in piece
        assert piece.count("```") % 2 == 0
    joined = "\n".join(pieces)
    for needle in ("항목 0 ", "항목 29 ", "| 59 |", "입력 "):
        assert needle in joined
    assert split_report(report, 0) == [report]


def test_report_pieces_modes(monkeypatch):
    report = long_report()
    monkeypatch.setattr(server, "PIPE_LIMIT", 1200)
    monkeypatch.setattr(server, "PIPE_MODE", "items")
    pieces = server.report_pieces(report, 1, 1)
    assert len(pieces) > 1
    monkeypatch.setattr(server, "PIPE_MODE", "parts")
    one = server.report_pieces(report, 1, 3)
    assert len(one) == 1 and one[0] == pieces[0]
    monkeypatch.setattr(server, "PIPE_LIMIT", 0)
    assert server.report_pieces(report, 1, 1) == [report]


def test_echo_fill_is_exact_and_bounded():
    result = server.echo_fill(chars=2500, kind="hangul", items=2)
    assert len(result.content) == 2 and all(len(c.text) == 2500 for c in result.content)
    assert len(server.echo_fill(chars=10**9).content[0].text) == 200_000
    assert "|" in server.echo_fill(chars=100, kind="table").content[0].text


def test_echo_fill_is_registered_only_with_the_debug_switch(monkeypatch):
    def tool_names():
        import asyncio
        return {t.name for t in asyncio.run(server.build_mcp().list_tools())}
    monkeypatch.delenv("HOMEFIT_DEBUG_TOOLS", raising=False)
    assert "echo_fill" not in tool_names()
    monkeypatch.setenv("HOMEFIT_DEBUG_TOOLS", "1")
    assert "echo_fill" in tool_names()


# ---- 기본 규칙 --------------------------------------------------------------------------
def test_dong_names_and_restricted_complexes():
    assert dong_name("세종특별자치시", "", "아름동") == "세종 아름동"
    assert dong_name("부산광역시", "중구", "남포동") == "부산 중구 남포동"
    assert dong_name("서울특별시", "영등포구", "여의도동") == "영등포구 여의도동"
    for name in ("행복주택 1단지", "OO 청 년 주택", "삼성 영구임대", "OO사원아파트", "한양 뉴스테이"):
        assert restricted_kind(name), name
    assert not restricted_kind("래미안 퍼스티지")
