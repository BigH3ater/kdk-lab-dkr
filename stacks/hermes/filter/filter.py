"""Messages-body filter for the hermes stack (service filter; docs/services/hermes.md).

Sits between the gateway's two Caddy sites, on unix sockets only (no network):

    hermes --TLS--> gateway :8443 --unix filter.sock--> THIS --unix upstream.sock-->
    gateway token site (adds the real token) --TLS--> api.anthropic.com

It holds no secret. It passes a request on only when the body is a plain Messages
request: no MCP connector, no Anthropic-run (server) tool, no URL source that would make
Anthropic fetch a URL. Anything else gets 403 with a short reason, before the token is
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

# Tool entries: only tools the client runs. A plain tool has no `type` (or "custom").
# Claude Code 2.1.358 through the plugin sends only plain tools (Hermes's own, as
# mcp__hermes__*), so no Anthropic-defined type is allowed. Every dated type is
# refused: web_search_*, web_fetch_*, code_execution_*, advisor_*, tool_search_tool_*,
# mcp_toolset, and the client-schema ones (bash_*, text_editor_*, ...) too.
CLIENT_TOOL_TYPES = {None, "custom"}

# Content block sources Anthropic does not fetch. "url" (image or PDF by URL) is the
# one that does; anything unknown is refused as well.
SOURCE_TYPES = {"base64", "text", "content", "file"}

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


def _check_blocks(content, depth=0):
    """Walk content blocks (messages, system, tool_result and document content)."""
    if depth > 8:
        raise Refused("too-deep")
    if not isinstance(content, list):
        return  # a plain string, or absent
    for block in content:
        if not isinstance(block, dict):
            continue
        source = block.get("source")
        if isinstance(source, dict):  # search_result's source is a plain string
            kind = source.get("type")
            if kind not in SOURCE_TYPES:
                raise Refused("source-type", "%s/%s" % (safe(block.get("type")), safe(kind)))
            _check_blocks(source.get("content"), depth + 1)
        # Nested blocks: tool_result content (and anything shaped like it). tool_use
        # input and tool input_schema are arbitrary JSON and are not walked.
        if block.get("type") != "tool_use":
            _check_blocks(block.get("content"), depth + 1)


def check_body(body):
    for key in body:
        if key not in TOP_LEVEL:
            raise Refused("field", key)
    tools = body.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise Refused("tools", "not-a-list")
        for tool in tools:
            if not isinstance(tool, dict):
                raise Refused("tool", "not-an-object")
            kind = tool.get("type")
            if kind not in CLIENT_TOOL_TYPES:
                raise Refused("tool-type", kind)
    messages = body.get("messages")
    if messages is not None:
        if not isinstance(messages, list):
            raise Refused("messages", "not-a-list")
        for message in messages:
            if isinstance(message, dict):
                _check_blocks(message.get("content"))
    _check_blocks(body.get("system"))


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
