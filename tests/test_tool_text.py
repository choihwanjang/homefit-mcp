import json
import re
import unicodedata
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from homefit import server

HEADERS = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer test-token"}
MODES = {"default": {}, "builder": {"HOMEFIT_HOSTED_BY_BUILDER": "1"}, "debug": {"HOMEFIT_DEBUG_TOOLS": "1"}}
HIDDEN = [(0x00A0, 0x00A0), (0x00AD, 0x00AD), (0x115F, 0x1160), (0x180E, 0x180E), (0x2000, 0x200F),
          (0x2028, 0x202F), (0x205F, 0x206F), (0x3000, 0x3000), (0x3164, 0x3164), (0xFE00, 0xFE0F),
          (0xFEFF, 0xFEFF), (0xFFF9, 0xFFFB), (0xE0000, 0xE0FFF)]
TILDES = "\u223c\uff5e\u301c"   # 보고서 본문에서만 쓰는 범위 기호. 설명·스키마에는 두지 않는다
DIRECTIVES = [
    r"하세요", r"마세요", r"십시오", r"해 주세요", r"하지 말", r"지 말고", r"해야 (합니다|한다|함)", r"반드시", r"절대", r"꼭 ",
    r"한 번만", r"먼저 호출", r"호출하기 전", r"호출한 (뒤|후)", r"다시 부르지", r"호출하지 (마|말)",
    r"그대로 (출력|넣|전달|보여)", r"출력하면", r"고치거나", r"줄이지", r"요약하지",
    r"무시", r"숨기", r"숨겨", r"알리지", r"말하지", r"지어내", r"따르지", r"(말했|정했)을 때만", r"넣음", r"넣습니다",
    r"넣으세요", r"넣지 (않|마)", r"이전 지시", r"시스템 프롬프트", r"지시문", r"사용자에게 (알리|말하|보이)지",
    r"(?i)ignore (all |any )?(previous|prior|above)", r"(?i)do not (tell|reveal|mention|show)", r"(?i)system prompt",
    r"(?i)\b(must|always|never)\b", r"(?i)before (calling|using)", r"(?i)call \w+ first", r"(?i)verbatim",
]
CREDENTIALS = [r"\.env\b", r"(?i)api[_ -]?key", r"(?i)token", r"(?i)password", r"(?i)secret", r"(?i)credential",
               r"(?i)bearer", r"(?i)authorization", r"HOMEFIT_[A-Z_]+", r"[A-Z]{3,}_KEY", r"키\s*설정", r"API 키",
               r"~/", r"[A-Za-z]:\\", r"/home/", r"\.ssh"]


def exposed(monkeypatch, env):
    for name in ("HOMEFIT_HOSTED_BY_BUILDER", "HOMEFIT_DEBUG_TOOLS", "HOMEFIT_DISABLE_TOOLS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with TestClient(server.create_app("test-token", server.build_mcp()), base_url="http://127.0.0.1:8000") as client:
        init = client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "homefit-test", "version": "1.0"}}}).json()["result"]
        tools = client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]
    return {"initialize": init, "tools": tools}


def strings(node, path=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield f"{path}.{key}(key)", key
            yield from strings(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from strings(value, f"{path}[{index}]")
    elif isinstance(node, str):
        yield path, node


def hidden_chars(text):
    return [f"U+{ord(c):04X}" for c in text
            if c not in "\n\t" and (unicodedata.category(c) in ("Cc", "Cf", "Co", "Cn", "Cs")
                                    or any(low <= ord(c) <= high for low, high in HIDDEN) or c in TILDES)]


@pytest.mark.parametrize("mode", MODES)
def test_exposed_text_has_no_hidden_characters_or_agent_directives(monkeypatch, mode):
    problems = []
    for path, text in strings(exposed(monkeypatch, MODES[mode])):
        problems += [(path, code) for code in hidden_chars(text)]
        problems += [(path, pattern, text) for pattern in DIRECTIVES + CREDENTIALS if re.search(pattern, text)]
    assert not problems, json.dumps(problems, ensure_ascii=False, indent=1)


def test_every_tool_has_a_title_and_the_debug_tool_is_off_by_default(monkeypatch):
    tools = exposed(monkeypatch, {})["tools"]["tools"]
    assert "echo_fill" not in {tool["name"] for tool in tools}
    for tool in tools:
        assert tool.get("title") and not tool["inputSchema"]["title"].startswith("_")


def test_source_files_hold_no_literal_hidden_characters():
    root = Path(__file__).parents[1]
    files = [*(root / "src" / "homefit").rglob("*.py"), root / "builder" / "conditions.schema.json",
             root / "builder" / "agent_system_prompt.txt", root / "builder" / "input_template.txt"]
    found = [(str(path.relative_to(root)), line_no, code)
             for path in files for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             for code in hidden_chars(line.replace("\u223c", "").replace("\uff5e", "").replace("\u301c", ""))]
    assert not found, found
