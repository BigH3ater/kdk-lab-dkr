"""Tests for stacks/hermes/filter/filter.py (the hermes gateway's Messages-body filter).

Run: python -m pytest -q -p no:cacheprovider stacks/hermes/tests
Unit tests for the checks, then the real server on temporary unix sockets in front of a
fake upstream that counts what reaches it.
"""

import http.client
import importlib.util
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


def test_null_type_is_a_plain_tool():
    # JSON null for `type` is the same as no type: a client tool.
    F.check_body(body(tools=[{"type": None, "name": "t", "input_schema": {"type": "object"}}]))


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
    # in a system message; the top-level system array takes text blocks only
    msgs = NORMAL["messages"] + [{"role": "system", "content": [block]}]
    assert refused(body(messages=msgs)) == "source-type"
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


def headers(**h):
    base = {"Content-Type": "application/json", "Content-Length": "10"}
    base.update({k.replace("_", "-"): v for k, v in h.items()})
    return {k: v for k, v in base.items() if v is not None}


def test_headers_pass():
    assert F.check_headers(headers()) == 10
    assert F.check_headers(headers(Content_Type="application/json; charset=utf-8")) == 10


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
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for i in range(3):
            event = b"event: ping\ndata: {\"n\": %d}\n\n" % i
            self.wfile.write(b"%x\r\n%s\r\n" % (len(event), event))
            self.wfile.flush()
            time.sleep(0.3)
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
