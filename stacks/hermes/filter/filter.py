"""Messages-body filter for the hermes stack (service filter; docs/services/hermes.md).

Sits between the gateway's two Caddy sites, on unix sockets only (no network):

    hermes --TLS--> gateway :8443 --unix filter.sock--> THIS --unix upstream.sock-->
    gateway token site (adds the real token) --TLS--> api.anthropic.com

It holds no secret. It passes a request on only when the body is a plain Messages
request: no MCP connector, no Anthropic-run (server) tool (in `tools` or added in a
message), no URL source that would make Anthropic fetch a URL, and only known fields and
block types. Anything else gets 403 with a short reason, before the token is
added. Refusals are logged with a reason code and a sanitised key or type name, never
the body, headers or query string. Streaming responses are relayed as they arrive.

Python standard library only (python -I, read-only mount, no pip).
"""

import http.client
import json
import os
import re
import socket
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler

LISTEN = os.environ.get("FILTER_LISTEN", "/run/kdk-filter/filter.sock")
UPSTREAM = os.environ.get("FILTER_UPSTREAM", "/run/kdk-filter/upstream.sock")
# 32 MiB. The API itself takes up to 128 MB, but a Claude Code request is the whole
# conversation as JSON: a full 1M-token context is about 4 MB of text, and each image is
# at most 10 MB of base64. Raise it with FILTER_MAX_BODY (and the container's mem_limit,
# about 8x the body for the parsed copy) if a real chat ever hits it.
MAX_BODY = int(os.environ.get("FILTER_MAX_BODY", str(32 * 1024 * 1024)))

# The exact request targets Claude Code sends (2.1.358 sends `?beta=true`).
PATHS = {"/v1/messages", "/v1/messages/count_tokens"}
QUERIES = {"", "beta=true"}

# Top-level body fields that only shape the model call. Seen from Claude Code 2.1.358
# through the plugin: context_management, max_tokens, messages, metadata, model,
# output_config, stream, system, thinking, tools. The rest are documented Messages
# fields that make Anthropic reach nothing. Not here, so refused: mcp_servers (MCP
# connector), container (code execution container and skills), and anything new.
TOP_LEVEL = {
    "cache_control", "context_management", "diagnostics", "inference_geo", "max_tokens",
    "messages", "metadata", "model", "output_config", "service_tier", "speed",
    "stop_sequences", "stream", "system", "temperature", "thinking", "tool_choice",
    "tools", "top_k", "top_p",
}

# Tool definitions (each `tools` entry, and each definition inside a mid-conversation
# tool_addition block): only tools the client runs. A plain tool has no `type` (or "custom").
# Claude Code 2.1.358 through the plugin sends only plain tools (Hermes's own, as
# mcp__hermes__*), so no Anthropic-defined type is allowed. Every dated type is
# refused: web_search_*, web_fetch_*, code_execution_*, advisor_*, tool_search_tool_*,
# mcp_toolset, and the client-schema ones (bash_*, text_editor_*, ...) too.
CLIENT_TOOL_TYPES = {None, "custom"}

# Content block sources carried in the request itself. "url" (an image or PDF that
# Anthropic downloads) is refused, and so are "file" (Files API) and anything unknown.
SOURCE_TYPES = {"base64", "text", "content"}

# Block types allowed in each place, from the Messages reference. Everything else is
# refused: server-tool history blocks (server_tool_use, web_fetch_tool_result, ...),
# container_upload, browser_state, and any new type.
#   messages[].content: what a conversation replays (Hermes's history, thinking
#   included) plus the mid-conversation tool changes (tool_addition, tool_removal),
#   whose `tool` is checked like a `tools` entry.
MESSAGE_BLOCKS = {
    "text", "image", "document", "search_result", "thinking", "redacted_thinking",
    "tool_use", "tool_result", "tool_addition", "tool_removal",
}
TOOL_RESULT_BLOCKS = {"text", "image", "document", "search_result", "tool_reference"}
DOCUMENT_BLOCKS = {"text", "image"}  # a document's "content" source
SEARCH_RESULT_BLOCKS = {"text"}
SYSTEM_BLOCKS = {"text"}  # the top-level `system` array
# Message fields. output_config on a message is the per-turn effort change
# (mid-conversation-output-config beta), which Claude Code 2.1.358 sends.
MESSAGE_KEYS = {"role", "content", "output_config"}

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailer", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
}
# Request headers not passed on: the token site sets Authorization itself; the
# forwarding headers would only tell Anthropic internal addresses.
DROP_REQUEST = HOP_BY_HOP | {
    "authorization", "x-api-key", "x-forwarded-for", "x-forwarded-host",
    "x-forwarded-proto", "forwarded", "via", "expect",
}

_SAFE = re.compile(r"[^A-Za-z0-9_.:/-]")


def safe(value, limit=64):
    """A log-safe, short rendering of an attacker-controlled name."""
    text = value if isinstance(value, str) else type(value).__name__
    return _SAFE.sub("?", text)[:limit] or "-"


class Refused(Exception):
    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise Refused("duplicate-key", key)
        out[key] = value
    return out


def _no_constant(name):
    raise Refused("bad-json", name)


def parse_body(raw):
    """Strict JSON: UTF-8 only, no duplicate keys, no NaN/Infinity, object at the root."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("bad-encoding")
    try:
        body = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except Refused:
        raise
    except (ValueError, RecursionError):
        raise Refused("bad-json")
    if not isinstance(body, dict):
        raise Refused("bad-json", "root")
    return body


def _kind(obj):
    """An object's `type`: a string, or None when absent. Anything else is refused."""
    kind = obj.get("type")
    if kind is not None and not isinstance(kind, str):
        raise Refused("bad-type", kind)
    return kind


def check_tool(tool):
    """One tool definition (a `tools` entry or a tool_addition definition)."""
    if not isinstance(tool, dict):
        raise Refused("tool", "not-an-object")
    kind = _kind(tool)
    if kind not in CLIENT_TOOL_TYPES:
        raise Refused("tool-type", kind)


def _check_tool_change(block):
    """tool_addition / tool_removal: a reference to a declared tool, or a definition."""
    ref = block.get("tool")
    if not isinstance(ref, dict):
        raise Refused("tool-change", "not-an-object")
    kind = _kind(ref)
    if kind == "tool_reference":
        return  # names a tool from `tools`, which was checked
    if kind == "tool_definition" and block.get("type") == "tool_addition":
        return check_tool(ref.get("definition"))
    raise Refused("tool-change", kind)  # mcp_tool_reference, mcp_toolset_reference, ...


def _check_blocks(content, allowed, depth=0):
    """Content blocks: a string, or a list of objects whose type is in `allowed`."""
    if depth > 6:
        raise Refused("too-deep")
    if content is None or isinstance(content, str):
        return
    if not isinstance(content, list):
        raise Refused("content", type(content).__name__)
    for block in content:
        if not isinstance(block, dict):
            raise Refused("block", "not-an-object")
        kind = _kind(block)
        if kind not in allowed:
            raise Refused("block-type", kind)
        source = block.get("source")
        if kind in ("image", "document"):
            if not isinstance(source, dict):
                raise Refused("source-type", "%s/missing" % kind)
            skind = _kind(source)
            if skind not in SOURCE_TYPES:
                raise Refused("source-type", "%s/%s" % (kind, safe(skind)))
            if skind == "content":
                _check_blocks(source.get("content"), DOCUMENT_BLOCKS, depth + 1)
        elif kind == "tool_result":
            _check_blocks(block.get("content"), TOOL_RESULT_BLOCKS, depth + 1)
        elif kind == "search_result":
            # Its `source` is a plain string (a label for citations), never fetched.
            _check_blocks(block.get("content"), SEARCH_RESULT_BLOCKS, depth + 1)
        elif kind in ("tool_addition", "tool_removal"):
            _check_tool_change(block)
        # tool_use input and tool input_schema are arbitrary JSON: not walked.


def check_body(body):
    for key in body:
        if key not in TOP_LEVEL:
            raise Refused("field", key)
    tools = body.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise Refused("tools", "not-a-list")
        for tool in tools:
            check_tool(tool)
    messages = body.get("messages")
    if messages is not None:
        if not isinstance(messages, list):
            raise Refused("messages", "not-a-list")
        for message in messages:
            if not isinstance(message, dict):
                raise Refused("message", "not-an-object")
            for key in message:
                if key not in MESSAGE_KEYS:
                    raise Refused("message-field", key)
            _check_blocks(message.get("content"), MESSAGE_BLOCKS)
    _check_blocks(body.get("system"), SYSTEM_BLOCKS)


def check_target(method, target):
    if method != "POST":
        raise Refused("method", method)
    path, _, query = target.partition("?")
    if path not in PATHS:
        raise Refused("path", path)
    if query not in QUERIES:
        raise Refused("query")
    return path, query


def check_headers(headers):
    ctype = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        raise Refused("content-type", ctype)
    encoding = (headers.get("Content-Encoding") or "identity").strip().lower()
    if encoding != "identity":
        raise Refused("content-encoding", encoding)
    if headers.get("Transfer-Encoding"):
        raise Refused("transfer-encoding")
    length = headers.get("Content-Length")
    if length is None or not length.isdigit():
        raise Refused("content-length")
    length = int(length)
    if length > MAX_BODY:
        raise Refused("too-large", str(length))
    return length


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=None)
        self.unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(self.unix_path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


def log(*parts):
    print("[hermes-filter]", *parts, file=sys.stderr, flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hermes-filter"
    sys_version = ""
    # Idle keep-alive connections from Caddy; also bounds a stalled body upload.
    timeout = 600

    def log_message(self, fmt, *args):  # no default access log (Caddy has one)
        pass

    def log_error(self, fmt, *args):
        log("error", safe(fmt % args if args else fmt, 120))

    def do_POST(self):
        self.handle_any()

    def do_GET(self):
        self.handle_any()

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_GET

    def refuse(self, err, length=None, body_read=True):
        detail = (" detail=" + safe(err.detail)) if err.detail else ""
        size = (" bytes=%d" % length) if length is not None else ""
        log("refused", safe(self.command, 10), safe(self.raw_target().partition("?")[0], 80),
            "reason=" + err.reason + detail + size)
        msg = ("blocked by gateway filter: %s\n" % err.reason).encode()
        if not body_read:
            self.close_connection = True
        self.send_response(403)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(msg)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(msg)

    def raw_target(self):
        # The request-target exactly as sent. self.path is not: http.server folds a
        # leading "//" into "/".
        parts = self.requestline.split()
        return parts[1] if len(parts) == 3 else ""

    def handle_any(self):
        try:
            path, query = check_target(self.command, self.raw_target())
            length = check_headers(self.headers)
        except Refused as err:
            # The body (if any) was not read: do not reuse this connection.
            return self.refuse(err, body_read=False)
        raw = self.rfile.read(length)
        if len(raw) != length:
            self.close_connection = True
            return
        try:
            check_body(parse_body(raw))
        except Refused as err:
            return self.refuse(err, length)
        self.forward(path, query, raw)

    def forward(self, path, query, raw):
        # Rebuilt from the checked parts only: a fixed path, a known query, the bytes
        # that were parsed. Repeated headers (anthropic-beta) stay repeated.
        target = path + ("?" + query if query else "")
        conn = UnixHTTPConnection(UPSTREAM)
        try:
            try:
                conn.putrequest("POST", target, skip_accept_encoding=True)
                for key, value in self.headers.items():
                    if key.lower() not in DROP_REQUEST:
                        conn.putheader(key, value)
                conn.putheader("Content-Length", str(len(raw)))
                conn.endheaders(raw)
                resp = conn.getresponse()
            except OSError as exc:
                log("upstream unavailable:", type(exc).__name__)
                msg = b"gateway filter: upstream unavailable\n"
                self.send_response(502)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return
            self.relay(resp)
        finally:
            conn.close()

    def relay(self, resp):
        self.send_response_only(resp.status, resp.reason)
        length = resp.getheader("Content-Length")
        for key, value in resp.getheaders():
            if key.lower() not in HOP_BY_HOP:
                self.send_header(key, value)
        chunked = length is None
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", length)
        self.end_headers()
        try:
            while True:
                # read1: whatever has arrived (one SSE event or more), without waiting
                # to fill the buffer, so the stream is not held back.
                data = resp.read1(65536)
                if not data:
                    break
                if chunked:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                else:
                    self.wfile.write(data)
                self.wfile.flush()
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # Caddy (or Claude Code) went away mid-stream: drop the upstream too.
            self.close_connection = True
        except (http.client.HTTPException, OSError) as exc:
            log("upstream stream broke:", type(exc).__name__)
            self.close_connection = True


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    # BaseHTTPRequestHandler wants a client address; a unix peer has none.

    def get_request(self):
        sock, _ = super().get_request()
        return sock, ("unix", 0)


def main():
    try:
        os.unlink(LISTEN)  # a stale socket from the last run
    except FileNotFoundError:
        pass
    old = os.umask(0o077)  # only uid 1000 (the gateway's Caddy) may connect
    try:
        server = Server(LISTEN, Handler)
    finally:
        os.umask(old)
    log("listening on", LISTEN, "upstream", UPSTREAM, "max body", MAX_BODY)
    threading.current_thread().name = "main"
    server.serve_forever()


if __name__ == "__main__":
    main()
