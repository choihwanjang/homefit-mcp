from starlette.testclient import TestClient

from homefit import server

HEADERS = {"Origin": "http://127.0.0.1:8000"}
CONDITIONS = {"workplaces": [{"query": "판교역"}], "region_queries": ["서울 관악구"]}


def local_client():
    return TestClient(server.create_app("protected-mcp-token"), base_url="http://127.0.0.1:8000",
                      client=("127.0.0.1", 50100))


def test_local_test_page_and_assets_are_available_without_exposing_mcp_token():
    with local_client() as client:
        response = client.get("/")
        assert response.status_code == 200
        assert "HomeFit" in response.text
        assert "protected-mcp-token" not in response.text
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
        assert client.get("/web/app.js").status_code == 200
        assert client.get("/web/style.css").status_code == 200
        assert client.get("/api/ui/status").json()["status"] == "ok"
        assert client.post("/mcp").status_code == 401  # Existing MCP protection is preserved.


def test_web_search_calls_the_same_recommendation_engine(monkeypatch):
    calls = []
    async def fake_search(conditions):
        calls.append(conditions)
        return {"status": "ok", "results": [], "near_miss": []}
    monkeypatch.setattr(server, "run_search", fake_search)
    with local_client() as client:
        response = client.post("/api/ui/search", headers=HEADERS, json=CONDITIONS)
        assert response.status_code == 200
        assert response.json()["status"] == "ok"
        assert calls[0].workplaces[0].query == "판교역"


def test_cross_origin_and_missing_origin_requests_are_rejected():
    with local_client() as client:
        assert client.post("/api/ui/search", headers={"Origin": "https://evil.example"}, json=CONDITIONS).status_code == 403
        assert client.post("/api/ui/search", json=CONDITIONS).status_code == 403


def test_validation_and_request_size_are_checked_before_engine_calls(monkeypatch):
    async def must_not_run(_):
        raise AssertionError("Engine must not run for invalid input")
    monkeypatch.setattr(server, "run_search", must_not_run)
    with local_client() as client:
        response = client.post("/api/ui/search", headers=HEADERS, json={"workplaces": []})
        assert response.status_code == 422
        assert response.json()["error"]["fields"]
        assert client.post("/api/ui/search", headers={**HEADERS, "Content-Type": "application/json"}, content="x" * 32769).status_code == 413
        assert client.post("/api/ui/search", headers=HEADERS, content="plain text").status_code == 415


def test_ui_is_not_available_to_external_clients_even_with_mcp_auth():
    with TestClient(server.create_app("token"), base_url="http://127.0.0.1:8000",
                    client=("192.0.2.10", 50000)) as client:
        assert client.get("/", headers={"Authorization": "Bearer token"}).status_code == 404
        assert client.get("/api/ui/status", headers={"Authorization": "Bearer token"}).status_code == 404


def test_spoofed_host_cannot_use_the_local_ui():
    with TestClient(server.create_app(""), base_url="http://evil.example", client=("127.0.0.1", 50000)) as client:
        assert client.get("/").status_code == 404
