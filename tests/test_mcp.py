from starlette.testclient import TestClient

from homefit.server import create_app

HEADERS = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer test-token"}


def test_streamable_http_initialize_list_and_call():
    with TestClient(create_app("test-token"), base_url="http://127.0.0.1:8000") as client:
        response = client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "homefit-test", "version": "1.0"}},
        })
        assert response.status_code == 200, response.text
        assert response.json()["result"]["serverInfo"]["name"] == "HomeFit Maps"
        response = client.post("/mcp", headers=HEADERS,
                               json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert response.status_code == 200, response.text
        tools = response.json()["result"]["tools"]
        assert {tool["name"] for tool in tools} == {"get_server_info", "search_homes", "search_homes_text",
                                                    "search_homes_report", "check_place"}
        response = client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "get_server_info", "arguments": {}},
        })
        assert response.status_code == 200, response.text
        assert not response.json()["result"].get("isError", False)
        assert response.json()["result"]["structuredContent"]["live_listings_supported"] is False


def test_no_token_or_wrong_token_cannot_call_mcp_and_health_has_no_secrets():
    with TestClient(create_app("test-token"), base_url="http://127.0.0.1:8000") as client:
        assert client.get("/health").json() == {"status": "ok", "service": "homefit-mcp"}
        assert client.post("/mcp").status_code == 401
        assert client.post("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_unknown_host_is_rejected():
    with TestClient(create_app(""), base_url="http://untrusted.example") as client:
        assert client.post("/mcp", headers={"Accept": "application/json, text/event-stream"},
                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 421


def test_builder_hosted_mode_accepts_platform_host_without_token(monkeypatch):
    monkeypatch.setenv("HOMEFIT_HOSTED_BY_BUILDER", "1")
    with TestClient(create_app(""), base_url="http://homefit-housing-mcp.internal:8000") as client:
        response = client.post("/mcp", headers={"Accept": "application/json, text/event-stream"},
                               json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        assert response.status_code == 200
        names = {tool["name"] for tool in response.json()["result"]["tools"]}
        assert {"search_homes", "check_place", "get_server_info"} <= names
