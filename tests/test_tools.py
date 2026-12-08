"""P1(search_homes_text)·S4(결과 캐시)·S6(도구 설명)·S7(check_place): 도구가 돌려주는 모양."""
import asyncio
import json

import pytest
from starlette.testclient import TestClient

from homefit import server
from homefit.conditions import HomeConditions

HEADERS = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer test-token"}
KEYS = ["status", "report_markdown", "result_count", "fits_count", "solid_fits_count", "tradeoffs", "error_code", "decline", "cached"]
REQUEST = {"workplaces": [{"query": "판교역", "label": "남편"}, {"query": "여의도역", "label": "아내"}],
           "deal": "전세", "deposit_max_man": 40000}


@pytest.fixture
def searches(monkeypatch):
    """외부 API 대신 받은 조건만 기록하는 검색."""
    calls = []

    async def fake(conditions):
        calls.append(conditions)
        return {"status": "ok", "report_markdown": "## 추천 동네\n| 순위 | 동네 |", "results": [1, 2, 3], "fits_count": 2}
    monkeypatch.setattr(server, "run_search", fake)
    return calls


def rpc(client, name, arguments, request_id=1):
    response = client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                                                          "params": {"name": name, "arguments": arguments}})
    assert response.status_code == 200, response.text
    return response.json()["result"]


# ---- P1 ------------------------------------------------------------------
async def test_text_tool_runs_a_plain_json_request(searches):
    out = await server.search_homes_text(json.dumps(REQUEST, ensure_ascii=False))
    assert list(out) == KEYS
    assert (out["status"], out["result_count"], out["fits_count"], out["error_code"]) == ("ok", 3, 2, None)
    assert out["report_markdown"].startswith("## 추천 동네")
    assert [w.label for w in searches[0].workplaces] == ["남편", "아내"] and searches[0].deposit_max_man == 40000


@pytest.mark.parametrize("wrap", [
    "```json\n{}\n```", "조건은 다음과 같습니다.\n\n```\n{}\n```\n이대로 검색하세요.", "{}\n", "﻿{}",
    '{"conditions": {}}', '{"request": {}}',
])
async def test_text_tool_reads_json_inside_fences_and_explanations(searches, wrap):
    out = await server.search_homes_text(wrap.replace("{}", json.dumps(REQUEST, ensure_ascii=False)))
    assert out["status"] == "ok" and searches[0].workplaces[1].query == "여의도역"


async def test_text_tool_forgives_trailing_commas_and_single_quotes(searches):
    out = await server.search_homes_text("{'workplaces': [{'query': '강남역', 'arrive_by': '9:00',},], 'deal': '월세',}")
    assert out["status"] == "ok"
    assert searches[0].deal == "월세" and searches[0].workplaces[0].arrive_by == "09:00"


@pytest.mark.parametrize("broken", ['{"workplaces": [{"query": "강남역"', "조건을 만들 수 없습니다", "[1, 2]", '"강남역"'])
async def test_text_tool_reports_broken_json_in_korean(searches, broken):
    out = await server.search_homes_text(broken)
    assert list(out) == KEYS and not searches
    assert (out["status"], out["error_code"], out["result_count"]) == ("error", "INVALID_INPUT", 0)
    assert out["report_markdown"].startswith("## 결과를 만들지 못했어요")
    assert "JSON" in out["report_markdown"] and "validation error" not in out["report_markdown"]


async def test_text_tool_names_the_wrong_field(searches):
    out = await server.search_homes_text(json.dumps({"workplaces": [{"query": "강"}], "deposit_max_man": "많이"},
                                                    ensure_ascii=False))
    assert (out["status"], out["error_code"]) == ("error", "INVALID_INPUT") and not searches
    text = out["report_markdown"]
    assert "- 자주 가는 곳 1의 장소 이름: 2자 이상으로 적어 주세요. 받은 값: 강 (`workplaces.0.query`)" in text
    assert "- 보증금(예산): 숫자로 적어 주세요. 받은 값: 많이 (`deposit_max_man`)" in text
    assert text.endswith("위 칸을 고쳐 다시 실행해 주세요.")


@pytest.mark.parametrize("request_text,reason", [
    ('{"decline": "매매"}', "매매"), ('{"decline": "장소없음"}', "장소없음"),
    ('{"workplaces": [{"query": "강남역"}], "deal": "매매"}', "매매"),   # decline을 쓰지 않고 매매로 보낸 경우
    ('{"deal": "전세", "deposit_max_man": 40000}', "장소없음"),          # 장소 없이 예산만
    ('{"workplaces": [{"query": ""}]}', "장소없음"), ("", "장소없음"),
])
async def test_text_tool_declines_without_searching(searches, request_text, reason):
    out = await server.search_homes_text(request_text)
    assert list(out) == KEYS and not searches
    assert (out["status"], out["decline"], out["error_code"], out["result_count"]) == ("declined", reason, None, 0)
    assert out["report_markdown"] == server.DECLINE_TEXT[reason]
    assert "다시 실행해 주세요" in out["report_markdown"]


def test_tools_over_http_never_answer_with_an_english_validation_error(searches):
    """SDK가 인자를 먼저 검증하면 값 하나가 틀려도 보고서 없이 'validation error' 글만 돌아간다."""
    with TestClient(server.create_app("test-token"), base_url="http://127.0.0.1:8000") as client:
        ok = rpc(client, "search_homes_text", {"request": json.dumps(REQUEST, ensure_ascii=False)})
        assert not ok.get("isError") and ok["structuredContent"]["status"] == "ok"
        # 모델 출력이 글이 아니라 객체로 이어져도 받는다
        assert rpc(client, "search_homes_text", {"request": REQUEST})["structuredContent"]["status"] == "ok"
        lenient = rpc(client, "search_homes", {"conditions": {
            "workplaces": [{"query": "강남역", "label": None, "arrive_by": "9:00"}], "household": "신혼부부",
            "priority": "", "wishes": "조용한 동네"}})
        assert not lenient.get("isError") and "structuredContent" not in lenient
        assert "(HomeFit 결과 끝 · 상태 ok" in lenient["content"][0]["text"]
        assert searches[-1].household == "신혼" and searches[-1].workplaces[0].arrive_by == "09:00"
        for arguments in ({"conditions": {"workplaces": [{"query": "강"}]}}, {}, {"conditions": 3}):
            bad = rpc(client, "search_homes", arguments)
            assert not bad.get("isError"), bad
            assert "structuredContent" not in bad and ("상태 error" in bad["content"][0]["text"] or "상태 declined" in bad["content"][0]["text"])
            assert "validation error" not in json.dumps(bad, ensure_ascii=False)
    assert len(searches) == 3


# ---- S6 ------------------------------------------------------------------
def test_tool_descriptions_carry_the_rules_the_model_needs():
    with TestClient(server.create_app("test-token"), base_url="http://127.0.0.1:8000") as client:
        init = client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "homefit-test", "version": "1.0"}}}).json()["result"]
        tools = {tool["name"]: tool for tool in client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]}
    assert "check_place" not in init["instructions"] and "한 번만" not in init["instructions"]
    assert "한 번만 호출" not in tools["search_homes"]["description"] and "그대로 출력" not in tools["search_homes"]["description"]
    schema = tools["search_homes"]["inputSchema"]
    assert schema["required"] == ["conditions"]
    conditions = schema["$defs"]["HomeConditions"]["properties"]
    assert "4억 = 40000" in conditions["deposit_max_man"]["description"]
    assert "만원" in conditions["rent_max_man"]["description"]
    for word in ("both", "fair", "favor:<label>"):
        assert word in conditions["priority"]["description"]
    for name in ("top_k", "region_queries", "arrival_date"):
        assert "때만" not in conditions[name]["description"]
    assert "기본 5" in conditions["top_k"]["description"] and "비어 있으면" in conditions["region_queries"]["description"]
    place = schema["$defs"]["HomeWorkplace"]["properties"]
    assert "pattern" not in json.dumps(place["arrive_by"])       # "9:00"을 클라이언트가 먼저 막지 않게
    assert conditions["workplaces"]["maxItems"] > 3              # 4곳이 와도 서버까지 온다
    text_schema = tools["search_homes_text"]["inputSchema"]
    assert text_schema["properties"]["request"]["type"] == "string" and text_schema["required"] == ["request"]
    assert "decline" in tools["search_homes_text"]["description"]


def test_builder_schema_file_matches_the_model():
    from pathlib import Path
    saved = json.loads((Path(__file__).parents[1] / "builder" / "conditions.schema.json").read_text(encoding="utf-8"))
    assert saved == HomeConditions.model_json_schema()


# ---- S7 ------------------------------------------------------------------
async def test_check_place_answers_in_the_compact_shape(monkeypatch):
    seen = []

    async def fake(conditions):
        seen.append(conditions)
        return {"status": "partial", "report_markdown": "## 표", "results": [{"big": "x" * 50000}], "fits_count": 0,
                "stats": {"huge": "y" * 50000}}
    monkeypatch.setattr(server, "run_search", fake)
    out = await server.check_place("성수동", {"workplaces": [{"query": "강남역"}]})
    assert list(out) == [*KEYS, "checked_place", "verification_scope"]
    assert out["checked_place"] == "성수동" and seen[0].region_queries == ["성수동"]
    assert len(json.dumps(out, ensure_ascii=False)) < 1000
    assert (await server.check_place("", {"workplaces": [{"query": "강남역"}]}))["error_code"] == "INVALID_INPUT"


def test_tools_can_be_left_out_of_a_builder_deployment(monkeypatch):
    def names(mcp):
        with TestClient(server.create_app("test-token", mcp), base_url="http://127.0.0.1:8000") as client:
            listed = client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            return {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert names(server.build_mcp({"check_place", "get_server_info"})) == {"search_homes", "search_homes_text", "search_homes_report"}
    monkeypatch.setenv("HOMEFIT_DISABLE_TOOLS", "check_place")
    assert names(server.build_mcp()) == {"get_server_info", "search_homes", "search_homes_text", "search_homes_report"}


# ---- S4 ------------------------------------------------------------------
@pytest.fixture
def engine(monkeypatch, tmp_path):
    """server._run_search가 부르는 search를 가짜로 바꾼다. 외부 API 클라이언트는 만들어지지만 호출되지 않는다."""
    for key in ("KAKAO_REST_API_KEY", "GOOGLE_PLACES_API_KEY", "DATA_GO_KR_SERVICE_KEY"):
        monkeypatch.setenv(key, "test-key")
    monkeypatch.setenv("HOMEFIT_CACHE_PATH", str(tmp_path / "public.sqlite3"))
    state = {"calls": 0, "result": {"status": "ok", "results": [], "unverified": [], "report_markdown": "## 보고서"},
             "limits": []}

    async def fake_search(conditions, maps, routes, public):
        state["calls"] += 1
        state["limits"].append((maps.max_calls, public.max_calls))
        await asyncio.sleep(0)
        if isinstance(state["result"], Exception):
            raise state["result"]
        return dict(state["result"])
    monkeypatch.setattr(server, "search", fake_search)
    return state


def same_request():
    return HomeConditions.model_validate(REQUEST)


async def test_same_conditions_reach_the_external_apis_only_once(engine):
    first = await server.run_search(same_request())
    second = await server.run_search(same_request())
    assert engine["calls"] == 1
    assert (first["cached"], second["cached"]) == (False, True)
    assert first["report_markdown"] == second["report_markdown"]
    other = await server.run_search(HomeConditions.model_validate({**REQUEST, "deposit_max_man": 45000}))
    assert engine["calls"] == 2 and other["cached"] is False
    assert (await server.answer(REQUEST))["cached"] is True  # 도구로 불러도 같은 캐시를 쓴다


async def test_identical_requests_at_the_same_moment_share_one_search(engine):
    results = await asyncio.gather(*(server.run_search(same_request()) for _ in range(3)))
    assert engine["calls"] == 1 and [r["status"] for r in results] == ["ok"] * 3


async def test_errors_are_not_cached_and_partial_results_only_briefly(engine, monkeypatch):
    from homefit.kakao import MapError
    engine["result"] = MapError("PUBLIC_UNAVAILABLE", "공공데이터 API에 연결할 수 없습니다.")
    failed = await server.run_search(same_request())
    assert failed["status"] == "error" and "잠시 뒤 같은 입력으로" in failed["report_markdown"]
    engine["result"] = {"status": "partial", "results": [], "unverified": [{"name": "x"}], "report_markdown": "## 일부"}
    assert (await server.run_search(same_request()))["status"] == "partial"
    assert engine["calls"] == 2  # 오류는 기억하지 않아 다시 조회했다
    ((expires, _),) = server.RESULT_CACHE.items.values()
    assert expires - server.RESULT_CACHE.clock() <= server.UNSETTLED_CACHE_SECONDS  # 일부만 조회된 결과는 잠깐만


async def test_crash_and_timeout_become_reports_not_exceptions(engine, monkeypatch):
    engine["result"] = RuntimeError("boom")
    crashed = await server.answer(REQUEST)
    assert (crashed["status"], crashed["error_code"]) == ("error", "INTERNAL_ERROR")
    assert "boom" not in crashed["report_markdown"]
    assert "진단 코드: RuntimeError @ " in crashed["report_markdown"]   # 호스팅 로그를 못 볼 때 원인 위치를 알려 준다
    assert server.get_server_info()["last_crash"]["type"] == "RuntimeError"

    async def slow(conditions, maps, routes, public):
        await asyncio.sleep(5)
    monkeypatch.setattr(server, "search", slow)
    monkeypatch.setattr(server, "TOOL_TIMEOUT", 0.05)
    timed_out = await server.answer({**REQUEST, "top_k": 3})
    assert timed_out["error_code"] == "TOOL_TIMEOUT"
    assert "다시 실행하면 더 빨리 끝나요" in timed_out["report_markdown"]
    assert "region_queries" not in timed_out["report_markdown"]


async def test_waiting_for_a_slot_counts_toward_the_time_limit(engine, monkeypatch):
    """S2: 앞선 조회 2건이 자리를 잡고 있으면 예전에는 제한 시간 없이 기다렸다."""
    release = asyncio.Event()

    async def held(conditions, maps, routes, public):
        await release.wait()
        return {"status": "ok", "results": [], "report_markdown": "## 끝"}
    monkeypatch.setattr(server, "search", held)
    monkeypatch.setattr(server, "TOOL_TIMEOUT", 0.2)
    monkeypatch.setattr(server, "tool_slots", asyncio.Semaphore(1))
    first = asyncio.ensure_future(server.run_search(same_request()))
    await asyncio.sleep(0.01)
    waiting = await server.run_search(HomeConditions.model_validate({**REQUEST, "top_k": 2}))
    assert waiting["error"]["code"] == "TOOL_TIMEOUT"
    release.set()
    assert (await first)["error"]["code"] == "TOOL_TIMEOUT"  # 첫 조회도 0.2초를 넘겼다


async def test_search_is_given_room_for_a_single_household_first_run(engine):
    """S2: 1인가구 첫 실행은 공공데이터 72회 + 쪽수만큼 부른다. 한도 100으로는 오류로 끝난다."""
    await server.run_search(same_request())
    kakao_limit, public_limit = engine["limits"][0]
    assert public_limit >= 300 and kakao_limit >= 500


# ---- v0.9.1 일부만 조회된 결과(degraded) -------------------------------------
DEGRADED = {"status": "ok", "results": [{"name": "A동", "rank": 1}], "unverified": [], "report_markdown": "## 일부",
            "degraded": [{"part": "academy", "code": "PUBLIC_HTTP_ERROR:429", "count": 2}]}


def test_a_degraded_result_is_not_settled_and_the_last_one_is_shown_in_server_info():
    assert not server.settled({"status": "ok", "results": [], "unverified": [], "degraded": DEGRADED["degraded"]})
    assert server.settled({"status": "ok", "results": [], "unverified": [], "degraded": []})
    server.note_degraded(DEGRADED)
    last = server.get_server_info()["last_degraded"]
    assert last["parts"] == [{"part": "academy", "code": "PUBLIC_HTTP_ERROR:429", "count": 2}] and last["at"]
    server.clear_caches()
    assert server.get_server_info()["last_degraded"] is None


async def test_degraded_results_are_kept_ten_minutes_even_when_the_ranking_order_was_the_commute_order(engine):
    engine["result"] = dict(DEGRADED)
    await server.run_search(same_request())
    ((expires, _),) = server.RESULT_CACHE.items.values()
    assert expires - server.RESULT_CACHE.clock() <= server.UNSETTLED_CACHE_SECONDS
    assert server.get_server_info()["last_degraded"]["parts"][0]["part"] == "academy"


async def test_asking_again_without_focus_after_a_minute_searches_again_but_focus_uses_the_cache(engine):
    engine["result"] = dict(DEGRADED)
    key = server.cache_key(same_request())
    await server.answer(REQUEST)
    assert engine["calls"] == 1 and key in server.UNSETTLED_AT
    await server.answer(REQUEST)
    assert engine["calls"] == 1   # 1분이 안 지났으면 캐시
    server.UNSETTLED_AT[key] -= server.UNSETTLED_RETRY_SECONDS + 1
    server.drop_stale_unsettled(same_request())
    await server.run_search(same_request())
    assert engine["calls"] == 2
    # focus가 있는 질문은 오래됐어도 같은 순서를 보게 캐시를 쓴다
    server.UNSETTLED_AT[key] -= server.UNSETTLED_RETRY_SECONDS + 1
    text = await server.agent_text(REQUEST, focus="없는동네")
    assert engine["calls"] == 2 and "(HomeFit 결과 끝" in text
    # focus 없는 질문이 다시 오면 그때 다시 조회한다
    await server.agent_text(REQUEST)
    assert engine["calls"] == 3


async def test_settled_results_are_never_dropped_by_the_retry_rule(engine):
    await server.run_search(same_request())
    assert server.cache_key(same_request()) not in server.UNSETTLED_AT
    assert server.drop_stale_unsettled(same_request()) is False
    await server.run_search(same_request())
    assert engine["calls"] == 1


async def test_an_unsettled_result_lifted_from_the_disk_cache_stays_ten_minutes(engine, monkeypatch):
    monkeypatch.setattr(server, "RESULT_DISK_CACHE", True)
    key = server.cache_key(same_request())
    server.disk_result_put(key, {**DEGRADED, "status": "ok"}, 6 * 3600)   # 예전 판이 6시간으로 적어 둔 경우
    again = await server.run_search(same_request())
    assert again["cached"] is True and engine["calls"] == 0
    ((expires, _),) = server.RESULT_CACHE.items.values()
    assert expires - server.RESULT_CACHE.clock() <= server.UNSETTLED_CACHE_SECONDS
    assert key in server.UNSETTLED_AT
