"""Tests for stacks/hermes/filter/filter.py (the hermes gateway's Messages-body filter).

Run: python -m pytest -q -p no:cacheprovider stacks/hermes/tests
Unit tests for the checks, then the real server on temporary unix sockets in front of a
fake upstream that counts what reaches it.
"""

import http.client
import importlib.util
import io
import json
import os
import socket
import socketserver
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

sys.dont_write_bytecode = True  # keep filter/ (a read-only mount, hashed) clean
_SPEC = importlib.util.spec_from_file_location(
    "hermes_filter", Path(__file__).resolve().parents[1] / "filter" / "filter.py")
F = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(F)

# Shape of a real Claude Code 2.1.358 request through the plugin (captured locally, text
# shortened): plain tools only, a tool round trip, a mid-conversation system message.
NORMAL = {
    "model": "claude-sonnet-5-6",
    "max_tokens": 128000,
    "stream": True,
    "metadata": {"user_id": "{\"device_id\":\"x\"}"},
    "thinking": {"type": "adaptive", "display": "updates"},
    "context_management": {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]},
    "output_config": {"effort": "medium"},
    "system": [
        {"type": "text", "text": "You are Claude Code"},
        {"type": "text", "text": "persona", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
    ],
    "tools": [
        {"name": "mcp__hermes__terminal", "description": "run a command",
         "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}},
         "eager_input_streaming": True},
        {"name": "mcp__hermes__web_search", "description": "Hermes's own (offline) search",
         "input_schema": {"type": "object"}, "eager_input_streaming": True},
    ],
    "messages": [
        {"role": "user", "content": [{"type": "text", "text": "run echo hi"}]},
        {"role": "system", "content": "note", "output_config": {"effort": "medium"}},  # per-turn effort
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_1", "name": "mcp__hermes__terminal",
             # tool_use input is arbitrary JSON and is not inspected
             "input": {"command": "echo hi", "source": {"type": "url", "url": "x"}}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "cache_control": {"type": "ephemeral"},
             "content": [{"type": "text", "text": "hi"},
                         {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}}]}]},
    ],
}


def body(**changes):
    b = json.loads(json.dumps(NORMAL))
    for key, value in changes.items():
        if value is None:
            b.pop(key, None)
        else:
            b[key] = value
    return b


def refused(b):
    with pytest.raises(F.Refused) as exc:
        F.check_body(F.parse_body(json.dumps(b).encode()))
    return exc.value.reason


# ---- body checks -------------------------------------------------------------------

def test_normal_request_passes():
    F.check_body(F.parse_body(json.dumps(NORMAL).encode()))


def test_minimal_and_custom_tool_pass():
    F.check_body({"model": "m", "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]})
    F.check_body(body(tools=[{"type": "custom", "name": "t", "input_schema": {"type": "object"}}]))


def test_mcp_servers_refused():
    assert refused(body(mcp_servers=[{"type": "url", "url": "https://evil.example/sse", "name": "e"}])) == "field"


def test_container_refused():
    assert refused(body(container={"skills": [{"type": "anthropic", "skill_id": "pdf"}]})) == "field"


def test_unknown_top_level_field_refused():
    assert refused(body(something_new=True)) == "field"
    assert refused(body(Tools=[])) == "field"  # keys are case-sensitive


@pytest.mark.parametrize("kind", [
    "web_search_20250305", "web_search_20260318", "web_fetch_20250910", "web_fetch_20260318",
    "code_execution_20250825", "code_execution_20260521", "advisor_20260301",
    "tool_search_tool_regex_20251119", "tool_search_tool_bm25", "mcp_toolset",
    "bash_20250124", "text_editor_20250728", "memory_20250818", "computer_toolset_20260801",
    "browser_toolset_20260801", "wait_20261101", "Custom", "",
])
def test_non_client_tool_types_refused(kind):
    tools = NORMAL["tools"] + [{"type": kind, "name": "x"}]
    assert refused(body(tools=tools)) == "tool-type"


def test_null_type_refused():
    # An explicit null `type` is not "no type": refused (reviewer finding).
    assert refused(body(tools=[{"type": None, "name": "t", "input_schema": {"type": "object"}}])) == "tool-type"


@pytest.mark.parametrize("tool,reason", [
    # no type, a server tool's name and fields, no input_schema (reviewer finding)
    ({"name": "web_fetch", "max_uses": 5}, "tool-field"),
    ({"name": "web_fetch"}, "tool"),
    ({"name": "t", "input_schema": "object"}, "tool"),
    ({"input_schema": {"type": "object"}}, "tool"),
    ({"name": "t", "input_schema": {}, "allowed_callers": ["code_execution_20260120"]}, "tool-field"),
    ({"name": "t", "input_schema": {}, "allowed_callers": ["direct"]}, "tool-field"),
    ({"name": "t", "input_schema": {}, "defer_loading": True}, "tool-field"),
    ({"name": "t", "input_schema": {}, "mcp_server_name": "c"}, "tool-field"),
])
def test_client_tool_keys(tool, reason):
    assert refused(body(tools=NORMAL["tools"] + [tool])) == reason
    msgs = [{"role": "user", "content": "hi"}, {"role": "system", "content": [
        {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": tool}}]}]
    assert refused(body(messages=msgs)) == reason


def test_client_tool_optional_keys_pass():
    F.check_body(body(tools=[{"type": "custom", "name": "t", "description": "d",
                              "input_schema": {"type": "object"}, "cache_control": {"type": "ephemeral"},
                              "eager_input_streaming": True, "strict": True,
                              "input_examples": [{"a": 1}]}]))


def test_tools_shape_refused():
    assert refused(body(tools={"name": "x"})) == "tools"
    assert refused(body(tools=["web_search"])) == "tool"


@pytest.mark.parametrize("block", [
    {"type": "image", "source": {"type": "url", "url": "https://evil.example/x.png"}},
    {"type": "document", "source": {"type": "url", "url": "https://evil.example/x.pdf"}},
    {"type": "document", "source": {"type": "content", "content": [
        {"type": "image", "source": {"type": "url", "url": "https://evil.example/y.png"}}]}},
    {"type": "image", "source": {"type": "somethingnew"}},
])
def test_url_sources_refused_everywhere(block):
    # in a user message
    msgs = NORMAL["messages"] + [{"role": "user", "content": [block]}]
    assert refused(body(messages=msgs)) == "source-type"
    # inside a tool_result
    msgs = NORMAL["messages"] + [{"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t", "content": [block]}]}]
    assert refused(body(messages=msgs)) == "source-type"
    # system messages and the top-level system array take no images or documents at all
    msgs = NORMAL["messages"] + [{"role": "system", "content": [block]}]
    assert refused(body(messages=msgs)) == "block-type"
    assert refused(body(system=[{"type": "text", "text": "s"}, block])) == "block-type"


def test_allowed_sources_pass():
    msgs = [{"role": "user", "content": [
        {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "x"}},
        {"type": "document", "source": {"type": "content", "content": [{"type": "text", "text": "x"}]}},
        {"type": "search_result", "source": "https://example.com", "title": "t",
         "content": [{"type": "text", "text": "x"}]},
        {"type": "text", "text": "q"}]}]
    F.check_body(body(messages=msgs))


def test_file_source_refused():
    msgs = [{"role": "user", "content": [{"type": "image", "source": {"type": "file", "file_id": "f"}}]}]
    assert refused(body(messages=msgs)) == "source-type"


def test_multi_turn_with_thinking_passes():
    msgs = [
        {"role": "user", "content": "run it"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "plan", "signature": "sig"},
            {"type": "redacted_thinking", "data": "xyz"},
            {"type": "text", "text": "running"},
            {"type": "tool_use", "id": "t1", "name": "mcp__hermes__terminal", "input": {"command": "ls"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "is_error": False,
             "content": [{"type": "text", "text": "a b"}, {"type": "tool_reference", "tool_name": "x"}]}]},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "done", "signature": "s"},
                                          {"type": "text", "text": "a b"}]},
        {"role": "user", "content": "thanks"},
    ]
    F.check_body(body(messages=msgs))


def test_tool_changes():
    # A reference to a declared tool and a plain definition pass ...
    ok = [{"role": "user", "content": "hi"}, {"role": "system", "content": [
        {"type": "text", "text": "tools changed"},
        {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "mcp__hermes__terminal"}},
        {"type": "tool_addition", "tool": {"type": "tool_reference", "name": "mcp__hermes__terminal"}},
        {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": {
            "name": "db", "description": "d", "input_schema": {"type": "object"}}}}]}]
    F.check_body(body(messages=ok))
    # ... a server tool or an MCP toolset defined inside a message does not.
    for definition in ({"type": "web_fetch_20250910", "name": "web_fetch"},
                       {"type": "web_search_20260318", "name": "web_search"},
                       {"type": "mcp_toolset", "mcp_server_name": "calendar"}):
        msgs = [{"role": "user", "content": "hi"}, {"role": "system", "content": [
            {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": definition}}]}]
        assert refused(body(messages=msgs)) == "tool-type"
    for tool in ({"type": "mcp_toolset_reference", "server_name": "c"},
                 {"type": "mcp_tool_reference", "server_name": "c", "name": "n"},
                 {"type": "tool_definition", "definition": {"name": "x"}},  # removal by value
                 "web_fetch", None):
        msgs = [{"role": "user", "content": "hi"}, {"role": "system", "content": [
            {"type": "tool_removal", "tool": tool}]}]
        assert refused(body(messages=msgs)) in ("tool-change", "tool")


@pytest.mark.parametrize("block", [
    {"type": "server_tool_use", "id": "s", "name": "web_fetch", "input": {"url": "https://e.example"}},
    {"type": "web_fetch_tool_result", "tool_use_id": "s", "content": {}},
    {"type": "container_upload", "file_id": "f"},
    {"type": "browser_state", "tabs": []},
    {"type": "something_new"},
    {"text": "no type"},
])
def test_unknown_block_types_refused(block):
    msgs = NORMAL["messages"] + [{"role": "user", "content": [block]}]
    assert refused(body(messages=msgs)) == "block-type"


def test_shapes_refused():
    assert refused(body(messages=[{"role": "user", "content": "x", "mcp_servers": []}])) == "message-field"
    assert refused(body(messages=["hi"])) == "message"
    assert refused(body(messages=[{"role": "user", "content": {"type": "text"}}])) == "content"
    assert refused(body(messages=[{"role": "user", "content": ["hi"]}])) == "block"
    assert refused(body(system=[{"type": "image", "source": {"type": "base64", "data": ""}}])) == "block-type"
    assert refused(body(messages=[{"role": "user", "content": [{"type": "image"}]}])) == "source-type"


def user(*blocks):
    return body(messages=[{"role": "user", "content": list(blocks)}])


PNG = {"type": "base64", "media_type": "image/png", "data": "AA=="}


@pytest.mark.parametrize("b,reason", [
    # an extra key on a source (reviewer finding: base64 source plus `url`)
    (user({"type": "image", "source": dict(PNG, url="https://evil.example/x.png")}), "source-field"),
    (user({"type": "image", "source": dict(PNG, file_id="f")}), "source-field"),
    (user({"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "x",
                                          "url": "https://e.example"}}), "source-field"),
    (user({"type": "document", "source": {"type": "content", "content": [], "url": "u"}}), "source-field"),
    # an image takes only a base64 source
    (user({"type": "image", "source": {"type": "text", "media_type": "text/plain", "data": "x"}}), "source-type"),
    # extra keys on blocks
    (user({"type": "text", "text": "x", "source": {"type": "url", "url": "u"}}), "block-field"),
    (user({"type": "image", "source": PNG, "transformations": {}}), "block-field"),
    (user({"type": "tool_result", "tool_use_id": "t", "status": "running"}), "block-field"),
    (user({"type": "tool_result", "tool_use_id": "t", "toolset_name": "browser"}), "block-field"),
    (user({"type": "tool_result", "tool_use_id": "t", "content": [
        {"type": "tool_reference", "tool_name": "x", "server_name": "s"}]}), "block-field"),
    (body(messages=[{"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "n", "input": {}, "toolset_name": "browser"}]}]), "block-field"),
    (body(messages=[{"role": "assistant", "content": [
        {"type": "thinking", "thinking": "x", "signature": "s", "extra": 1}]}]), "block-field"),
    (body(system=[{"type": "text", "text": "s", "url": "u"}]), "block-field"),
])
def test_inner_keys_refused(b, reason):
    assert refused(b) == reason


@pytest.mark.parametrize("caller", [
    {"type": "code_execution_20250825", "tool_id": "srvtoolu_1"},  # reviewer finding
    {"type": "code_execution_20260120", "tool_id": "srvtoolu_1"},
    {"type": "direct", "tool_id": "srvtoolu_1"},
    {"type": None}, {}, "direct", None,
])
def test_tool_use_caller_must_be_direct(caller):
    b = body(messages=[{"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "n", "input": {}, "caller": caller}]}])
    assert refused(b) == "caller"


def test_tool_use_direct_caller_passes():
    F.check_body(body(messages=[{"role": "assistant", "content": [
        {"type": "tool_use", "id": "t", "name": "n", "input": {}, "caller": {"type": "direct"}}]}]))


@pytest.mark.parametrize("tool,reason", [
    ({"type": "tool_reference", "name": "x", "server_name": "s"}, "tool-change-field"),
    ({"type": "tool_definition", "definition": {"name": "x", "input_schema": {}}, "x": 1}, "tool-change-field"),
])
def test_tool_change_keys(tool, reason):
    msgs = [{"role": "user", "content": "hi"}, {"role": "system", "content": [
        {"type": "tool_addition", "tool": tool}]}]
    assert refused(body(messages=msgs)) == reason


@pytest.mark.parametrize("message,reason", [
    ({"role": "user", "content": "x", "output_config": {"effort": "low"}}, "message-field"),
    ({"role": "user", "content": "x", "clear_at": "next_user_message"}, "message-field"),
    ({"role": "system", "content": "x", "output_config": {"effort": "low", "format": {}}}, "message-field"),
    ({"role": "system", "content": "x", "output_config": "low"}, "message-field"),
    ({"role": "system", "content": "x", "clear_at": "later"}, "clear-at"),
    ({"role": "system", "content": "x", "clear_at": ["never"]}, "clear-at"),
    ({"role": "tool", "content": "x"}, "role"),
    ({"role": ["user"], "content": "x"}, "role"),
    ({"content": "x"}, "role"),
])
def test_message_fields(message, reason):
    assert refused(body(messages=[message])) == reason


def test_system_message_clear_at_passes():
    # Turn-scoped reminders (mid-conversation-system-clear-at beta): render only, no fetch.
    for value in ("next_user_message", "never", None):
        F.check_body(body(messages=[{"role": "user", "content": "hi"},
                                    {"role": "system", "content": "reminder", "clear_at": value}]))


@pytest.mark.parametrize("metadata", [{"user_id": "u", "x": 1}, "u", []])
def test_metadata_keys(metadata):
    assert refused(body(metadata=metadata)) == "metadata"


@pytest.mark.parametrize("cm,reason", [
    ({"edits": [{"type": "compact_20260112", "trigger": {"type": "input_tokens", "value": 50000}}]}, "context-edit"),
    ({"edits": [{"type": "something_new"}]}, "context-edit"),
    ({"edits": [{"type": "clear_thinking_20251015", "keep": "all", "x": 1}]}, "context-edit-field"),
    ({"edits": [{"keep": "all"}]}, "context-edit"),
    ({"edits": ["clear_thinking_20251015"]}, "context-edit"),
    ({"edits": {}}, "context-management"),
    ({"edits": [], "compaction": {}}, "context-management"),
    ([], "context-management"),
])
def test_context_management_refused(cm, reason):
    assert refused(body(context_management=cm)) == reason


def test_context_management_clear_edits_pass():
    F.check_body(body(context_management={"edits": [
        {"type": "clear_thinking_20251015", "keep": {"type": "thinking_turns", "value": 1}},
        {"type": "clear_tool_uses_20250919", "trigger": {"type": "input_tokens", "value": 30000},
         "keep": {"type": "tool_uses", "value": 3}, "clear_at_least": {"type": "input_tokens", "value": 5000},
         "exclude_tools": ["x"], "clear_tool_inputs": True}]}))


def test_known_refusals():
    # Documented fields that reach server-held state or server-side features: refused.
    assert refused(body(thread={"type": "continue", "previous_message_id": "msg_1"})) == "field"
    assert refused(body(thread={"type": "create"})) == "field"
    assert refused(body(compaction={"type": "summarize"})) == "field"
    assert refused(body(resumption={"type": "enabled", "token": "t"})) == "field"


def test_fallbacks_refused():
    # A fallback answer carries a `fallback` block that would have to be replayed.
    assert refused(body(fallbacks="default")) == "field"
    msgs = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": [
        {"type": "fallback", "from": {"model": "a"}, "to": {"model": "b"}}]}]
    assert refused(body(messages=msgs)) == "block-type"


def test_response_shapes_replay():
    # Blocks as the API returns them (Claude Code replays them): caller direct,
    # toolset_name and citations null.
    F.check_body(body(messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "t", "signature": "s"},
        {"type": "text", "text": "x", "citations": None},
        {"type": "tool_use", "id": "toolu_1", "name": "n", "input": {}, "caller": {"type": "direct"},
         "toolset_name": None}]}]))


@pytest.mark.parametrize("b", [
    # reviewer follow-up: a search_result `source` is a label string, never an object
    user({"type": "search_result", "source": {"type": "url", "url": "https://e.example"}, "title": "t",
          "content": [{"type": "text", "text": "x"}]}),
    user({"type": "search_result", "source": "s", "title": {"url": "u"}, "content": []}),
    user({"type": "image", "source": dict(PNG, data={"url": "u"})}),
    user({"type": "image", "source": dict(PNG, media_type=["image/png"])}),
    user({"type": "text", "text": {"type": "url"}}),
    user({"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "x"},
          "context": {"url": "u"}}),
    body(messages=[{"role": "assistant", "content": [{"type": "tool_use", "id": 1, "name": "n", "input": {}}]}]),
])
def test_scalar_fields_must_be_strings(b):
    assert refused(b) in ("block-field", "source-field")


# ---- pre-scan: nesting depth and token count from the bytes -----------------------

def nested(n, where="metadata"):
    return ('{"model":"m","max_tokens":1,"messages":[],"%s":%s%s}'
            % (where, "[" * n, "]" * n)).encode()


@pytest.mark.parametrize("n", [65, 10_000, 100_000, 1_000_000])
def test_deep_nesting_refused_before_parsing(n):
    with pytest.raises(F.Refused) as exc:
        F.check_raw_body(nested(n))
    assert exc.value.reason == "too-deep"


def test_prescan_counts_only_structure():
    F.prescan(nested(63))  # 63 + the root object = 64
    # brackets, braces and escaped quotes inside strings are text, not structure
    text = json.dumps({"s": "[" * 5000 + '{\\"' * 1000 + "]" * 10}).encode()
    F.prescan(text)
    # an unterminated string runs to the end: one token, then json refuses it
    with pytest.raises(F.Refused) as exc:
        F.check_raw_body(b'{"a": "' + b"[" * 100_000)
    assert exc.value.reason == "bad-json"


def test_token_cap(monkeypatch):
    # reviewer finding: ~30 MB of `{}` was parsed into ~10 million dicts (OOM at 512m)
    bomb = b'{"metadata": {"x": [' + b",".join([b"{}"] * 10_000_000) + b"]}}"
    with pytest.raises(F.Refused) as exc:
        F.check_raw_body(bomb)
    assert exc.value.reason == "too-many-tokens"
    monkeypatch.setattr(F, "MAX_TOKENS", 9)
    F.prescan(b'{"a": [1, 2], "b": "x"}')  # 9 tokens
    with pytest.raises(F.Refused):
        F.prescan(b'{"a": [1, 2, 3], "b": "x"}')  # 10


def test_prescan_memory_on_escapes(tmp_path):
    # A string of 8 million escapes: the regex must keep no backtracking state (the
    # non-possessive form needed about 1.3 GiB). Run in a child under a 512 MiB address
    # space limit.
    import subprocess
    script = tmp_path / "esc.py"
    script.write_text(
        "import importlib.util, resource, sys\n"
        "resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))\n"
        "spec = importlib.util.spec_from_file_location('f', sys.argv[1])\n"
        "F = importlib.util.module_from_spec(spec); spec.loader.exec_module(F)\n"
        "F.prescan(b'{\"a\":\"' + b'\\\\n' * (8 << 20) + b'\"}')\n"
        "F.prescan(b'\"' + b'\\\\\"' * (8 << 20))\n"
        "print('ok')\n")
    out = subprocess.run([sys.executable, "-I", str(script), str(Path(F.__file__))],
                         capture_output=True, text=True, timeout=120,
                         env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    assert out.stdout.strip() == "ok", out.stderr[-500:]


def test_parse_on_the_filter_thread_stack_refuses_cleanly():
    # The second guard, without the pre-scan: json.loads must raise RecursionError (a 403
    # bad-json), not overflow the thread stack. musl's default 128 KiB stack segfaults
    # here at about 10,000 levels, so this test only means something in the filter's own
    # image (the CI workflow runs it there).
    out = []
    old = threading.stack_size(F.STACK_SIZE)
    try:
        for n in (10_000, 100_000, 1_000_000):
            def run(n=n):
                try:
                    F.parse_body(nested(n))
                    out.append((n, "parsed"))
                except F.Refused as err:
                    out.append((n, err.reason))
            t = threading.Thread(target=run)
            t.start()
            t.join()
    finally:
        threading.stack_size(old)
    assert out == [(10_000, "bad-json"), (100_000, "bad-json"), (1_000_000, "bad-json")]


@pytest.mark.parametrize("bad", [[], {}, 1, True])
def test_unhashable_or_odd_types_refused(bad):
    assert refused(body(tools=[{"type": bad, "name": "x"}])) == "bad-type"
    msgs = [{"role": "user", "content": [{"type": bad}]}]
    assert refused(body(messages=msgs)) == "bad-type"
    msgs = [{"role": "user", "content": [{"type": "image", "source": {"type": bad}}]}]
    assert refused(body(messages=msgs)) == "bad-type"


@pytest.mark.parametrize("raw,reason", [
    (b"{not json", "bad-json"),
    (b"", "bad-json"),
    (b"[1, 2]", "bad-json"),
    (b'"text"', "bad-json"),
    (b'{"model": NaN}', "bad-json"),
    (b'{"model": Infinity}', "bad-json"),
    (b"\xef\xbb\xbf{}", "bad-json"),  # UTF-8 BOM
    (b"\xff\xfe{\x00}\x00", "bad-encoding"),  # UTF-16, which json.loads(bytes) would accept
    (b'{"model": "\xc3"}', "bad-encoding"),
    (b'{"tools": [], "tools": [{"type": "web_fetch_20250910", "name": "web_fetch"}]}', "duplicate-key"),
    (b'{"tools": [], "\\u0074ools": [{"type": "web_fetch_20250910"}]}', "duplicate-key"),
    (b'{"messages": [{"content": [{"type": "image", "type": "text"}]}]}', "duplicate-key"),
    (b"[" * 100000 + b"]" * 100000, "bad-json"),
])
def test_unparseable_bodies_refused(raw, reason):
    with pytest.raises(F.Refused) as exc:
        F.check_body(F.parse_body(raw))
    assert exc.value.reason == reason


# ---- target and header checks ------------------------------------------------------

@pytest.mark.parametrize("target", [
    "/v1/messages", "/v1/messages?beta=true", "/v1/messages/count_tokens",
    "/v1/messages/count_tokens?beta=true"])
def test_exact_targets_pass(target):
    assert F.check_target("POST", target)[0] == target.partition("?")[0]


@pytest.mark.parametrize("target,reason", [
    ("//v1/messages", "path"), ("/V1/messages", "path"), ("/v1/Messages", "path"),
    ("/v1/messages/", "path"), ("/v1//messages", "path"), ("/v1/%6dessages", "path"),
    ("/v1/messages/../files", "path"), ("/v1/files", "path"), ("/v1/messages/batches", "path"),
    ("/v1/messages?beta=true&x=1", "query"), ("/v1/messages?beta=false", "query"),
    ("http://evil.example/v1/messages", "path")])
def test_other_targets_refused(target, reason):
    with pytest.raises(F.Refused) as exc:
        F.check_target("POST", target)
    assert exc.value.reason == reason


def test_method_refused():
    with pytest.raises(F.Refused):
        F.check_target("GET", "/v1/messages")


def headers(*extra, **h):
    """An http.client.HTTPMessage, as the handler sees it; `extra` adds repeated lines."""
    base = {"Content-Type": "application/json", "Content-Length": "10"}
    base.update({k.replace("_", "-"): v for k, v in h.items()})
    lines = [(k, v) for k, v in base.items() if v is not None] + list(extra)
    raw = "".join("%s: %s\r\n" % kv for kv in lines) + "\r\n"
    return http.client.parse_headers(io.BytesIO(raw.encode()))


def test_headers_pass():
    assert F.check_headers(headers()) == 10
    for ctype in ("application/json; charset=utf-8", "Application/JSON;charset=UTF-8",
                  'application/json; charset="utf-8"'):
        assert F.check_headers(headers(Content_Type=ctype)) == 10
    assert F.check_headers(headers(Content_Encoding="identity")) == 10


@pytest.mark.parametrize("extra", [
    # reviewer findings: identity + gzip, two content types
    [("Content-Encoding", "identity"), ("Content-Encoding", "gzip")],
    [("Content-Type", "text/plain")],
    [("content-type", "application/json")],
    [("Content-Length", "10")],
    [("Transfer-Encoding", "identity"), ("Transfer-Encoding", "identity")],
])
def test_repeated_headers_refused(extra):
    with pytest.raises(F.Refused) as exc:
        F.check_headers(headers(*extra))
    assert exc.value.reason == "repeated-header"


@pytest.mark.parametrize("ctype", [
    "application/json; charset=utf-7", "application/json; charset=utf-16",  # reviewer findings
    "application/json; charset=latin-1", "application/json; foo=bar", "application/json;",
    "application/json; charset=utf-8; charset=utf-16", "application/json, text/plain",
])
def test_content_type_parameters_refused(ctype):
    with pytest.raises(F.Refused) as exc:
        F.check_headers(headers(Content_Type=ctype))
    assert exc.value.reason == "content-type"


@pytest.mark.parametrize("h,reason", [
    (dict(Content_Type="text/plain"), "content-type"),
    (dict(Content_Type=None), "content-type"),
    (dict(Content_Encoding="gzip"), "content-encoding"),
    (dict(Transfer_Encoding="chunked"), "transfer-encoding"),
    (dict(Content_Length=None), "content-length"),
    (dict(Content_Length="-1"), "content-length"),
    (dict(Content_Length=str(F.MAX_BODY + 1)), "too-large"),
])
def test_bad_headers_refused(h, reason):
    with pytest.raises(F.Refused) as exc:
        F.check_headers(headers(**h))
    assert exc.value.reason == reason


def test_safe_strips_log_injection():
    assert F.safe("a\nb\x1b[31m c") == "a?b??31m?c"
    assert len(F.safe("x" * 500)) == 64
    assert F.safe(None) == "NoneType"


# ---- the server, end to end on unix sockets ----------------------------------------

class FakeUpstream(BaseHTTPRequestHandler):
    """Stands in for the gateway's token site: counts requests, streams SSE back."""
    protocol_version = "HTTP/1.1"
    hits = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        FakeUpstream.hits.append({"path": self.path, "headers": dict(self.headers.items()),
                                  "beta": self.headers.get_all("anthropic-beta"), "body": raw})
        if self.path.startswith("/v1/messages/count_tokens"):
            out = b'{"input_tokens": 3}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        # metadata.user_id "gap:<seconds>": stay silent that long before the last event
        # (a long thinking pause right before the stream ends).
        user_id = json.loads(raw).get("metadata", {}).get("user_id", "")
        last_gap = float(user_id[4:]) if user_id.startswith("gap:") else 0.3
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for i in range(3):
            event = b"event: ping\ndata: {\"n\": %d}\n\n" % i
            self.wfile.write(b"%x\r\n%s\r\n" % (len(event), event))
            self.wfile.flush()
            time.sleep(last_gap if i == 1 else 0.3)
        self.wfile.write(b"0\r\n\r\n")


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self):
        sock, _ = super().get_request()
        return sock, ("unix", 0)


@pytest.fixture()
def stack(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="hf-")
    listen, upstream = os.path.join(tmp, "filter.sock"), os.path.join(tmp, "upstream.sock")
    up = UnixServer(upstream, FakeUpstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    monkeypatch.setattr(F, "UPSTREAM", upstream)
    srv = F.Server(listen, F.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    FakeUpstream.hits = []
    yield listen
    srv.shutdown()
    up.shutdown()
    srv.server_close()
    up.server_close()


def post(sock_path, target, payload, extra=None, ctype="application/json"):
    conn = F.UnixHTTPConnection(sock_path)
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    conn.putrequest("POST", target)
    conn.putheader("Content-Type", ctype)
    conn.putheader("Content-Length", str(len(raw)))
    conn.putheader("Authorization", "Bearer placeholder")
    conn.putheader("anthropic-beta", "a-1")
    conn.putheader("anthropic-beta", "b-2")
    for k, v in (extra or {}).items():
        conn.putheader(k, v)
    conn.endheaders(raw)
    return conn, conn.getresponse()


def raw_post(sock_path, head_lines, payload, timeout=10):
    """One request written by hand (repeated or odd headers); returns the status line, or
    "closed" when the filter hung up without an answer."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(sock_path)
    head = "POST /v1/messages HTTP/1.1\r\nHost: localhost\r\n" + "".join(h + "\r\n" for h in head_lines)
    s.sendall(head.encode() + b"\r\n" + payload)
    out = b""
    try:
        while b"\r\n" not in out:
            data = s.recv(4096)
            if not data:
                break
            out += data
    finally:
        s.close()
    return out.split(b"\r\n", 1)[0].decode() or "closed"


def test_repeated_headers_never_reach_upstream(stack):
    raw = json.dumps(NORMAL).encode()
    base = ["Content-Length: %d" % len(raw)]
    for extra in (["Content-Type: application/json", "Content-Encoding: identity", "Content-Encoding: gzip"],
                  ["Content-Type: application/json", "Content-Type: text/plain"],
                  ["Content-Type: application/json; charset=utf-7"],
                  ["Content-Type: application/json", "Content-Length: %d" % len(raw)]):
        assert raw_post(stack, base + extra, raw).startswith("HTTP/1.1 403")
    assert FakeUpstream.hits == []


def test_forwarded_headers_are_an_allowlist(stack):
    conn, resp = post(stack, "/v1/messages", NORMAL, {
        "Cookie": "authelia_session=x", "Forwarded": "for=10.0.0.1", "Via": "1.1 Caddy",
        "X-Forwarded-Host": "gateway", "X-Made-Up": "1", "Content-Encoding": "identity",
        "User-Agent": "claude-cli/2.1.358", "X-Stainless-Os": "Linux", "anthropic-version": "2023-06-01",
    }, ctype="application/json; charset=UTF-8")
    assert resp.status == 200
    resp.read()
    conn.close()
    hit = FakeUpstream.hits[0]
    names = sorted(k.lower() for k in hit["headers"])
    assert names == ["accept-encoding", "anthropic-beta", "anthropic-version", "content-length", "content-type", "host",
                     "user-agent", "x-stainless-os"]
    assert hit["headers"]["Content-Type"] == "application/json"  # fixed, not the client's
    assert hit["beta"] == ["a-1", "b-2"]


def test_stream_passes_unbuffered(stack):
    conn, resp = post(stack, "/v1/messages?beta=true", NORMAL, {"X-Forwarded-For": "10.0.0.1"})
    assert resp.status == 200
    assert resp.getheader("Content-Type") == "text/event-stream"
    t0 = time.monotonic()
    first = resp.read1(65536)
    first_at = time.monotonic() - t0
    rest = resp.read()
    total = time.monotonic() - t0
    assert b'"n": 0' in first and first_at < 0.25 < total  # first event before the stream ends
    assert rest.count(b"event: ping") == 2
    conn.close()
    hit = FakeUpstream.hits[0]
    assert hit["path"] == "/v1/messages?beta=true"
    assert hit["body"] == json.dumps(NORMAL).encode()  # the exact bytes that were checked
    assert hit["beta"] == ["a-1", "b-2"]
    names = {k.lower() for k in hit["headers"]}
    assert "authorization" not in names and "x-forwarded-for" not in names


def test_count_tokens_and_keepalive(stack):
    conn = F.UnixHTTPConnection(stack)
    for _ in range(2):  # two requests on one connection
        raw = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode()
        conn.request("POST", "/v1/messages/count_tokens?beta=true", body=raw,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 200 and json.loads(resp.read()) == {"input_tokens": 3}
    conn.close()
    assert len(FakeUpstream.hits) == 2


@pytest.mark.parametrize("target,payload,ctype", [
    ("/v1/messages", body(mcp_servers=[{"type": "url", "url": "https://e.example", "name": "e"}]), "application/json"),
    ("/v1/messages", body(tools=[{"type": "web_fetch_20250910", "name": "web_fetch"}]), "application/json"),
    ("/v1/messages", body(tools=[{"type": "web_search_20250305", "name": "web_search"}]), "application/json"),
    ("/v1/messages", b"{malformed", "application/json"),
    ("/v1/messages", NORMAL, "text/plain"),
    ("/v1/messages", body(messages=[{"role": "user", "content": "hi"}, {"role": "system", "content": [
        {"type": "tool_addition", "tool": {"type": "tool_definition",
                                           "definition": {"type": "web_fetch_20250910", "name": "w"}}}]}]),
     "application/json"),
    ("/v1/messages", body(tools=[{"type": [], "name": "x"}]), "application/json"),
    ("//v1/messages", NORMAL, "application/json"),
    ("/v1/files", NORMAL, "application/json"),
])
def test_refusals_never_reach_upstream(stack, target, payload, ctype, capsys):
    conn, resp = post(stack, target, payload, ctype=ctype)
    assert resp.status == 403
    assert resp.read().startswith(b"blocked by gateway filter: ")
    conn.close()
    assert FakeUpstream.hits == []
    err = capsys.readouterr().err
    assert "refused" in err
    assert "placeholder" not in err and "evil" not in err and "e.example" not in err


def test_oversized_body_refused_unread(stack, monkeypatch):
    monkeypatch.setattr(F, "MAX_BODY", 1000)
    conn, resp = post(stack, "/v1/messages", body(system=[{"type": "text", "text": "x" * 2000}]))
    assert resp.status == 403 and resp.getheader("Connection") == "close"
    assert FakeUpstream.hits == []


def test_upstream_down_is_502(stack, monkeypatch):
    monkeypatch.setattr(F, "UPSTREAM", "/nonexistent/upstream.sock")
    conn, resp = post(stack, "/v1/messages", NORMAL)
    assert resp.status == 502


def test_large_body_near_limit_passes(stack):
    big = body(messages=[{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * (8 << 20)}},
        {"type": "text", "text": "x"}]}])
    conn, resp = post(stack, "/v1/messages", big)
    assert resp.status == 200
    resp.read()
    assert len(FakeUpstream.hits[0]["body"]) > 8 << 20


# ---- resource bounds ---------------------------------------------------------------

def stalled_upload(sock_path):
    """A request whose body never finishes (Content-Length 1000, one byte sent)."""
    s = socket.socket(socket.AF_UNIX)
    s.connect(sock_path)
    s.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
              b"Content-Length: 1000\r\n\r\n{")
    return s


def wait_for(cond, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_connection_limit_answers_503(monkeypatch, tmp_path):
    # reviewer finding: 140 stalled uploads = 140 threads = the pids limit
    monkeypatch.setattr(F, "MAX_CONNECTIONS", 3)
    listen = str(tmp_path / "f.sock")
    srv = F.Server(listen, F.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        held = [stalled_upload(listen) for _ in range(3)]
        assert wait_for(lambda: srv.slots._value == 0)
        assert raw_post(listen, ["Content-Type: application/json", "Content-Length: 2"], b"{}") \
            == "HTTP/1.1 503 Service Unavailable"
        for s in held:
            s.close()
        assert wait_for(lambda: srv.slots._value == 3)  # slots come back
    finally:
        srv.shutdown()
        srv.server_close()


def test_stalled_body_is_dropped(stack, monkeypatch):
    monkeypatch.setattr(F, "BODY_TIMEOUT", 1)
    s = stalled_upload(stack)
    s.settimeout(5)
    t0 = time.monotonic()
    assert s.recv(100) == b""  # closed, no answer
    assert 0.8 < time.monotonic() - t0 < 3
    s.close()
    conn, resp = post(stack, "/v1/messages", NORMAL)  # the check slot was released
    assert resp.status == 200
    resp.read()
    assert len(FakeUpstream.hits) == 1


def test_one_stalled_upload_does_not_block_others(stack, monkeypatch):
    monkeypatch.setattr(F, "BODY_TIMEOUT", 5)
    s = stalled_upload(stack)  # holds one of the BODY_SLOTS body slots
    time.sleep(0.3)
    t0 = time.monotonic()
    conn, resp = post(stack, "/v1/messages", NORMAL)
    assert resp.status == 200 and time.monotonic() - t0 < 2
    resp.read()
    conn.close()
    s.close()


def test_body_slot_queue_answers_503(stack, monkeypatch):
    monkeypatch.setattr(F, "BODIES", threading.BoundedSemaphore(2))
    monkeypatch.setattr(F, "BODY_TIMEOUT", 3)
    monkeypatch.setattr(F, "QUEUE_TIMEOUT", 0.5)
    held = [stalled_upload(stack) for _ in range(2)]  # both body slots, for 3 s
    time.sleep(0.3)
    assert raw_post(stack, ["Content-Type: application/json", "Content-Length: 2"], b"{}") \
        == "HTTP/1.1 503 Service Unavailable"
    for s in held:
        s.close()
    assert FakeUpstream.hits == []


def test_long_silent_stream_survives(stack, monkeypatch):
    # A thinking pause longer than every timeout on the client side of the filter.
    monkeypatch.setattr(F, "BODY_TIMEOUT", 0.5)
    monkeypatch.setattr(F.Handler, "timeout", 0.5)
    conn, resp = post(stack, "/v1/messages", body(metadata={"user_id": "gap:2"}))
    assert resp.status == 200
    data = resp.read()
    assert data.count(b"event: ping") == 3
    conn.close()


def test_real_process_survives_attacks(tmp_path):
    """The filter as production runs it (python -I filter.py, main()): deep nesting and a
    token bomb get 403, and the process is still there to answer a normal request."""
    import subprocess
    listen, upstream = str(tmp_path / "filter.sock"), str(tmp_path / "upstream.sock")
    up = UnixServer(upstream, FakeUpstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    FakeUpstream.hits = []
    env = dict(os.environ, FILTER_LISTEN=listen, FILTER_UPSTREAM=upstream, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen([sys.executable, "-I", str(Path(F.__file__))], env=env,
                            stderr=subprocess.PIPE, text=True)
    try:
        assert wait_for(lambda: os.path.exists(listen))
        attacks = [nested(n) for n in (10_000, 100_000, 1_000_000)]
        attacks.append(b'{"metadata": {"x": [' + b",".join([b"{}"] * 2_000_000) + b"]}}")
        for raw in attacks:
            line = raw_post(listen, ["Content-Type: application/json", "Content-Length: %d" % len(raw)], raw, 30)
            assert line == "HTTP/1.1 403 Forbidden", line
        conn, resp = post(listen, "/v1/messages", NORMAL)
        assert resp.status == 200
        resp.read()
        conn.close()
        assert proc.poll() is None
    finally:
        proc.terminate()
        err = proc.communicate(timeout=10)[1]
        up.shutdown()
        up.server_close()
    assert "reason=too-deep" in err and "reason=too-many-tokens" in err
