from __future__ import annotations

import asyncio
import json
from pathlib import Path

from pydantic import ValidationError
from starlette.responses import FileResponse, JSONResponse, Response

from .conditions import HomeConditions

WEB_DIR = Path(__file__).parent / "web"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
LOCAL_CLIENTS = {"127.0.0.1", "::1"}
UI_PATHS = {"/", "/test", "/web/style.css", "/web/app.js", "/api/ui/status", "/api/ui/search"}
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                              "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}


def is_local_ui_request(scope):
    client = scope.get("client")
    return bool(client and client[0] in LOCAL_CLIENTS and scope.get("path") in UI_PATHS)


def local_request(request):
    return is_local_ui_request(request.scope) and request.url.hostname in LOCAL_HOSTS


def mount_web(app, run_search, server_info):
    search_lock = asyncio.Lock()

    async def static_file(request):
        if not local_request(request):
            return Response(status_code=404)
        names = {"/": "index.html", "/test": "index.html", "/web/style.css": "style.css", "/web/app.js": "app.js"}
        return FileResponse(WEB_DIR / names[request.url.path], headers=PAGE_HEADERS)

    async def status(request):
        if not local_request(request):
            return Response(status_code=404)
        info = server_info()
        return JSONResponse({"status": "ok", "keys_configured": info["keys_configured"], "version": info["version"]},
                            headers={"Cache-Control": "no-store"})

    async def search_request(request):
        if not local_request(request):
            return Response(status_code=404)
        origin = request.headers.get("origin", "")
        if origin != f"{request.url.scheme}://{request.headers.get('host', '')}":
            return JSONResponse({"status": "error", "error": {"code": "INVALID_ORIGIN", "message": "같은 로컬 테스트 화면에서 실행하세요."}}, status_code=403)
        if request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/json":
            return JSONResponse({"status": "error", "error": {"code": "JSON_REQUIRED", "message": "JSON 입력이 필요합니다."}}, status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 32768:
                return JSONResponse({"status": "error", "error": {"code": "INPUT_TOO_LARGE", "message": "입력이 너무 큽니다."}}, status_code=413)
        try:
            conditions = HomeConditions.model_validate(json.loads(body))
        except (ValueError, ValidationError) as error:
            if isinstance(error, ValidationError):
                fields = [{"field": ".".join(map(str, item["loc"])), "message": item["msg"]}
                          for item in error.errors(include_input=False, include_url=False)]
            else:
                fields = []
            return JSONResponse({"status": "error", "error": {"code": "INVALID_INPUT",
                "message": "입력한 조건을 확인해 주세요.", "fields": fields}}, status_code=422)
        if search_lock.locked():
            return JSONResponse({"status": "error", "error": {"code": "SEARCH_IN_PROGRESS",
                "message": "다른 검색을 처리 중입니다. 완료 후 다시 실행해 주세요."}}, status_code=409)
        async with search_lock:
            result = await run_search(conditions)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    for path in ("/", "/test", "/web/style.css", "/web/app.js"):
        app.add_route(path, static_file, methods=["GET"])
    app.add_route("/api/ui/status", status, methods=["GET"])
    app.add_route("/api/ui/search", search_request, methods=["POST"])
