"""Messages-body filter for the hermes stack (service filter; docs/services/hermes.md).

Sits between the gateway's two Caddy sites, on unix sockets only (no network):

    hermes --TLS--> gateway :8443 --unix filter.sock--> THIS --unix upstream.sock-->
    gateway token site (adds the real token) --TLS--> api.anthropic.com

It holds no secret. It passes a request on only when the body is a plain Messages
request that cannot make Anthropic fetch a URL, run code, or use files, containers,
skills, MCP servers or stored threads. Every object it walks is checked against a list
of allowed keys: the top level, each message, each content block and source, each tool
definition, context_management edits and metadata. Values that only shape the
model call (thinking, output_config, tool_choice, a tool's input_schema, a tool_use's
input, citations) are not walked. Anything else gets 403 with a short reason, before the
token is added. Refusals are logged with a reason code and a sanitised key or type name,
never the body, headers or query string. Streaming responses are relayed as they arrive.

Resource bounds (the agent is the caller, so it may try to crash this): at most
MAX_CONNECTIONS connections, BODY_SLOTS bodies in memory and one parsed at a time, each
body received within BODY_TIMEOUT, and a byte pre-scan caps nesting depth and token
count before json.loads builds anything.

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
import time
from http.server import BaseHTTPRequestHandler

LISTEN = os.environ.get("FILTER_LISTEN", "/run/kdk-filter/filter.sock")
UPSTREAM = os.environ.get("FILTER_UPSTREAM", "/run/kdk-filter/upstream.sock")
# 32 MiB. The API itself takes up to 128 MB, but a Claude Code request is the whole
# conversation as JSON: a full 1M-token context is about 4 MB of text, and each image is
# at most 10 MB of base64. Checking one body takes up to about 10x its size in memory
# (the bytes, the decoded text and the parsed copy; one character outside the BMP makes
# text 4 bytes per character), so BODY_SLOTS bodies are held and one is checked at a
# time (CHECKING). Measured worst case at 32 MiB with 4 bodies held (32 sent at once to a
# slow upstream): 459 MiB peak; mem_limit is 768m. Raise both together if a real chat
# ever hits the limit.
MAX_BODY = int(os.environ.get("FILTER_MAX_BODY", str(32 * 1024 * 1024)))
# Pre-scan caps (bytes only, before json.loads). Claude Code 2.1.358 sends depth 12 and
# about 2,000 tokens per 50 kB; a 4 MB conversation is about 160,000 tokens.
MAX_DEPTH = 64
MAX_TOKENS = 1_000_000  # strings, brackets and commas
MAX_CONNECTIONS = 32  # one thread each; pids_limit is 128
BODY_SLOTS = 4  # request bodies held in memory at once
BODY_TIMEOUT = 30  # seconds to receive a whole request body
QUEUE_TIMEOUT = 60  # seconds a request waits for a body slot or its check, then 503
# Idle keep-alive between requests. Longer than Caddy's 2-minute upstream keepalive, so
# Caddy always closes an idle connection first and never reuses one closed here.
IDLE_TIMEOUT = 150
# Thread stacks. musl's default (128 KiB) overflows inside json.loads long before
# Python's recursion limit, and the process dies with SIGSEGV instead of RecursionError.
STACK_SIZE = 16 * 1024 * 1024

# The exact request targets Claude Code sends (2.1.358 sends `?beta=true`).
PATHS = {"/v1/messages", "/v1/messages/count_tokens"}
QUERIES = {"", "beta=true"}

# Top-level body fields. Seen from Claude Code 2.1.358 through the plugin:
# context_management, max_tokens, messages, metadata, model, output_config, stream,
# system, thinking, tools. The rest are documented Messages fields that make Anthropic
# reach nothing. Not here, so refused: mcp_servers (MCP connector), container (code
# execution container and skills), thread (server-held conversation, whose tools the
# filter never sees), compaction, resumption, fallbacks (a fallback answer comes back
# with a `fallback` block that would then have to be replayed), and anything new.
TOP_LEVEL = {
    "cache_control", "context_management", "diagnostics", "inference_geo", "max_tokens",
    "messages", "metadata", "model", "output_config", "service_tier", "speed",
    "stop_sequences", "stream", "system", "temperature", "thinking", "tool_choice",
    "tools", "top_k", "top_p",
}
METADATA_KEYS = {"user_id"}
# context_management edits that only drop content from what the model sees and return
# nothing to replay. compact_* is refused: it returns a compaction block (refused here
# on replay) that can carry tool changes.
CONTEXT_EDITS = {
    "clear_thinking_20251015": {"type", "keep"},
    "clear_tool_uses_20250919": {
        "type", "trigger", "keep", "clear_at_least", "exclude_tools", "clear_tool_inputs"},
}

# Tool definitions (each `tools` entry, and each definition inside a mid-conversation
# tool_addition block): only tools the client runs. Claude Code 2.1.358 through the
# plugin sends only plain tools (Hermes's own, as mcp__hermes__*: name, description,
# input_schema, eager_input_streaming). `type` may be absent or "custom"; every
# Anthropic-defined type is refused (web_search_*, web_fetch_*, code_execution_*,
# advisor_*, tool_search_tool_*, mcp_toolset, bash_*, text_editor_*, ...). Not allowed:
# allowed_callers (lets code execution call the tool) and defer_loading (tool search).
TOOL_KEYS = {
    "type", "name", "description", "input_schema", "cache_control",
    "eager_input_streaming", "strict", "input_examples",
}

# Allowed keys per content block type. A block type missing here is refused:
# server-tool history (server_tool_use, web_fetch_tool_result, ...), compaction,
# container_upload, browser_state, mcp_*, fallback, and any new type.
BLOCK_KEYS = {
    "text": {"type", "text", "cache_control", "citations"},
    "image": {"type", "source", "cache_control"},
    "document": {"type", "source", "cache_control", "citations", "context", "title"},
    # Its `source` is a plain string (a label for citations), never fetched.
    "search_result": {"type", "source", "title", "content", "cache_control", "citations"},
    "thinking": {"type", "thinking", "signature"},
    "redacted_thinking": {"type", "data"},
    # Keys as the API returns them, since Claude Code replays its answers. caller must be
    # direct and toolset_name null (see _check_blocks).
    "tool_use": {"type", "id", "name", "input", "cache_control", "caller", "toolset_name"},
    "tool_result": {"type", "tool_use_id", "content", "is_error", "cache_control"},
    "tool_reference": {"type", "tool_name", "cache_control"},
    "tool_addition": {"type", "tool", "cache_control"},
    "tool_removal": {"type", "tool", "cache_control"},
}
#   messages[].content: what a conversation replays (Hermes's history, thinking
#   included) plus the mid-conversation tool changes, whose `tool` is checked below.
MESSAGE_BLOCKS = {
    "text", "image", "document", "search_result", "thinking", "redacted_thinking",
    "tool_use", "tool_result", "tool_addition", "tool_removal",
}
SYSTEM_MESSAGE_BLOCKS = {"text", "tool_addition", "tool_removal"}  # a role "system" message
TOOL_RESULT_BLOCKS = {"text", "image", "document", "search_result", "tool_reference"}
DOCUMENT_BLOCKS = {"text", "image"}  # a document's "content" source
SEARCH_RESULT_BLOCKS = {"text"}
SYSTEM_BLOCKS = {"text"}  # the top-level `system` array
# Sources carried in the request itself, per block type. "url" (Anthropic downloads it)
# and "file" (Files API) are refused, and so is anything unknown.
SOURCES = {
    "image": {"base64": {"type", "media_type", "data"}},
    "document": {
        "base64": {"type", "media_type", "data"},
        "text": {"type", "media_type", "data"},
        "content": {"type", "content"},
    },
}
# The only tool_use caller allowed: the model called the tool itself. The other forms
# name a code execution tool that called it inside Anthropic's container.
DIRECT_CALLER = {"type": "direct"}
# Block and source fields that must be strings (or, for the second set, null) when
# present: a label is never an object Anthropic could act on.
STRING_FIELDS = {
    "text", "thinking", "signature", "data", "media_type", "id", "name", "tool_use_id",
    "tool_name", "source",  # `source` here: search_result's label (sources are checked apart)
}
OPTIONAL_STRING_FIELDS = {"title", "context"}
# Message fields. A role "system" message (mid-conversation instructions) may also carry
# output_config (Claude Code's per-turn effort, which 2.1.358 sends) and clear_at
# (render for the current turn only).
ROLES = {"user", "assistant", "system"}
MESSAGE_KEYS = {"role", "content"}
SYSTEM_MESSAGE_KEYS = MESSAGE_KEYS | {"output_config", "clear_at"}
CLEAR_AT = {None, "never", "next_user_message"}
MESSAGE_OUTPUT_CONFIG_KEYS = {"effort"}

# Request headers that must appear at most once (a second copy could change how the
# body is read further on).
SINGLE_HEADERS = ("Content-Type", "Content-Encoding", "Content-Length", "Transfer-Encoding")
# Request headers passed on: what Claude Code 2.1.358 sends, minus Authorization (the
# token site sets it), Content-Type (sent fixed), Content-Length (recomputed) and the
# connection headers. Everything else is dropped: Cookie, Forwarded, Via, Expect, the
# X-Forwarded-* set Caddy adds, and any header a client invents.
FORWARD_HEADERS = {
    "accept", "accept-encoding", "anthropic-beta", "anthropic-version",
    "anthropic-dangerous-direct-browser-access", "user-agent", "x-app",
    "x-claude-code-session-id", "x-stainless-arch", "x-stainless-lang", "x-stainless-os",
    "x-stainless-package-version", "x-stainless-retry-count", "x-stainless-runtime",
    "x-stainless-runtime-version", "x-stainless-timeout",
}
# Response headers not relayed back (this hop sets its own framing).
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailer", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
}

_SAFE = re.compile(r"[^A-Za-z0-9_.:/-]")
# One JSON string, or one structural character. A string runs to its closing quote, or
# to the end of the body when it is unterminated. Possessive quantifiers: nothing is
# ever given back, so the scan keeps no backtracking state (the plain form used about
# 1.3 GiB for one string of 8 million escapes).
_TOKEN = re.compile(rb'"[^"\\]*+(?:\\.?+[^"\\]*+)*+(?:"|\Z)|[][{},]', re.DOTALL)
_OPEN = frozenset(b"[{")
_CLOSE = frozenset(b"]}")

# Memory (see MAX_BODY): at most BODY_SLOTS request bodies are held at once (read,
# checked, sent upstream), and one of them is parsed and checked at a time.
BODIES = threading.BoundedSemaphore(BODY_SLOTS)
CHECKING = threading.BoundedSemaphore(1)


def safe(value, limit=64):
    """A log-safe, short rendering of an attacker-controlled name."""
    text = value if isinstance(value, str) else type(value).__name__
    return _SAFE.sub("?", text)[:limit] or "-"


class Refused(Exception):
    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def prescan(raw):
    """Nesting depth and token count from the bytes, before json.loads builds anything."""
    depth = count = 0
    for match in _TOKEN.finditer(raw):
        count += 1
        if count > MAX_TOKENS:
            raise Refused("too-many-tokens")
        char = raw[match.start()]
        if char in _OPEN:
            depth += 1
            if depth > MAX_DEPTH:
                raise Refused("too-deep")
        elif char in _CLOSE:
            depth -= 1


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
    except MemoryError:
        raise Refused("too-large")
    if not isinstance(body, dict):
        raise Refused("bad-json", "root")
    return body


def _kind(obj):
    """An object's `type`: a string, or None when absent. Anything else is refused."""
    kind = obj.get("type")
    if kind is not None and not isinstance(kind, str):
        raise Refused("bad-type", kind)
    return kind


def _keys(obj, allowed, reason):
    for key in obj:
        if key not in allowed:
            raise Refused(reason, key)


def _scalars(obj, reason, skip=()):
    for key in obj:
        if key in skip:
            continue
        value = obj[key]
        if key in STRING_FIELDS and not isinstance(value, str):
            raise Refused(reason, key)
        if key in OPTIONAL_STRING_FIELDS and not (value is None or isinstance(value, str)):
            raise Refused(reason, key)


def check_tool(tool):
    """One tool definition (a `tools` entry or a tool_addition definition)."""
    if not isinstance(tool, dict):
        raise Refused("tool", "not-an-object")
    if "type" in tool and tool["type"] != "custom":  # an explicit null too
        raise Refused("tool-type", _kind(tool) or "null")
    _keys(tool, TOOL_KEYS, "tool-field")
    if not isinstance(tool.get("name"), str):
        raise Refused("tool", "name")
    if not isinstance(tool.get("input_schema"), dict):
        raise Refused("tool", "input_schema")


def _check_tool_change(block):
    """tool_addition / tool_removal: a reference to a declared tool, or a definition."""
    ref = block.get("tool")
    if not isinstance(ref, dict):
        raise Refused("tool-change", "not-an-object")
    kind = _kind(ref)
    if kind == "tool_reference":
        _keys(ref, {"type", "name"}, "tool-change-field")
        return  # names a tool from `tools`, which was checked
    if kind == "tool_definition" and block.get("type") == "tool_addition":
        _keys(ref, {"type", "definition"}, "tool-change-field")
        return check_tool(ref.get("definition"))
    raise Refused("tool-change", kind)  # mcp_tool_reference, mcp_toolset_reference, ...


def _check_source(kind, source):
    if not isinstance(source, dict):
        raise Refused("source-type", "%s/missing" % kind)
    skind = _kind(source)
    allowed = SOURCES[kind].get(skind)
    if allowed is None:
        raise Refused("source-type", "%s/%s" % (kind, safe(skind)))
    _keys(source, allowed, "source-field")
    _scalars(source, "source-field")
    if skind == "content":
        _check_blocks(source.get("content"), DOCUMENT_BLOCKS, 1)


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
        _keys(block, BLOCK_KEYS[kind], "block-field")
        _scalars(block, "block-field", skip=("source",) if kind in SOURCES else ())
        if kind in SOURCES:
            _check_source(kind, block.get("source"))
        elif kind == "tool_result":
            _check_blocks(block.get("content"), TOOL_RESULT_BLOCKS, depth + 1)
        elif kind == "search_result":
            _check_blocks(block.get("content"), SEARCH_RESULT_BLOCKS, depth + 1)
        elif kind in ("tool_addition", "tool_removal"):
            _check_tool_change(block)
        elif kind == "tool_use":
            caller = block.get("caller", DIRECT_CALLER)
            if caller != DIRECT_CALLER:
                raise Refused("caller", _kind(caller) if isinstance(caller, dict) else caller)
            if block.get("toolset_name") is not None:  # a toolset member call
                raise Refused("block-field", "toolset_name")


def _check_message(message):
    if not isinstance(message, dict):
        raise Refused("message", "not-an-object")
    role = message.get("role")
    if not isinstance(role, str) or role not in ROLES:
        raise Refused("role", role)
    _keys(message, SYSTEM_MESSAGE_KEYS if role == "system" else MESSAGE_KEYS, "message-field")
    clear_at = message.get("clear_at")
    if not (clear_at is None or isinstance(clear_at, str)) or clear_at not in CLEAR_AT:
        raise Refused("clear-at", clear_at)
    config = message.get("output_config", {})
    if not isinstance(config, dict):
        raise Refused("message-field", "output_config")
    _keys(config, MESSAGE_OUTPUT_CONFIG_KEYS, "message-field")
    _check_blocks(message.get("content"),
                  SYSTEM_MESSAGE_BLOCKS if role == "system" else MESSAGE_BLOCKS)


def _check_context_management(cm):
    if not isinstance(cm, dict):
        raise Refused("context-management", "not-an-object")
    _keys(cm, {"edits"}, "context-management")
    edits = cm.get("edits", [])
    if not isinstance(edits, list):
        raise Refused("context-management", "edits")
    for edit in edits:
        if not isinstance(edit, dict):
            raise Refused("context-edit", "not-an-object")
        kind = _kind(edit)
        if kind not in CONTEXT_EDITS:
            raise Refused("context-edit", kind)
        _keys(edit, CONTEXT_EDITS[kind], "context-edit-field")


def check_body(body):
    _keys(body, TOP_LEVEL, "field")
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
            _check_message(message)
    _check_blocks(body.get("system"), SYSTEM_BLOCKS)
    metadata = body.get("metadata", {})
    if not isinstance(metadata, dict):
        raise Refused("metadata", "not-an-object")
    _keys(metadata, METADATA_KEYS, "metadata")
    if "context_management" in body:
        _check_context_management(body["context_management"])


def check_raw_body(raw):
    """The whole body check: byte pre-scan, strict parse, then the field lists."""
    prescan(raw)
    check_body(parse_body(raw))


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
    """headers: the request's http.client.HTTPMessage (repeated headers kept)."""
    for name in SINGLE_HEADERS:
        if len(headers.get_all(name) or ()) > 1:
            raise Refused("repeated-header", name.lower())
    ctype, *params = (headers.get("Content-Type") or "").split(";")
    ctype = ctype.strip().lower()
    if ctype != "application/json":
        raise Refused("content-type", ctype)
    for param in params:
        key, _, value = param.partition("=")
        if key.strip().lower() != "charset" or value.strip().strip('"').lower() != "utf-8":
            raise Refused("content-type", "parameter")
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
        # No timeout by default: a streamed answer can stay silent for minutes while the
        # model thinks.
        super().__init__("localhost", timeout=None)
        self.unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.unix_path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


def log(*parts):
    print("[hermes-filter]", *parts, file=sys.stderr, flush=True)


def plain_response(status, reason, text):
    msg = text.encode()
    return (b"HTTP/1.1 %d %s\r\nContent-Type: text/plain; charset=utf-8\r\n"
            b"Content-Length: %d\r\nConnection: close\r\n\r\n%s"
            % (status, reason.encode(), len(msg), msg))


BUSY = plain_response(503, "Service Unavailable", "gateway filter: busy, retry\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hermes-filter"
    sys_version = ""
    timeout = IDLE_TIMEOUT  # the client socket's timeout outside a body read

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

    def answer_and_close(self, raw_response):
        self.close_connection = True
        self.wfile.write(raw_response)

    def raw_target(self):
        # The request-target exactly as sent. self.path is not: http.server folds a
        # leading "//" into "/".
        parts = self.requestline.split()
        return parts[1] if len(parts) == 3 else ""

    def read_body(self, length):
        """The whole body within BODY_TIMEOUT seconds, or None (stalled or cut short)."""
        buf = bytearray(length)
        got = 0
        deadline = time.monotonic() + BODY_TIMEOUT
        try:
            with memoryview(buf) as view:
                while got < length:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise TimeoutError
                    self.connection.settimeout(left)
                    n = self.rfile.readinto1(view[got:])
                    if not n:
                        break
                    got += n
        except OSError as exc:  # TimeoutError included
            log("body not received:", type(exc).__name__, "bytes=%d/%d" % (got, length))
            return None
        finally:
            self.connection.settimeout(self.timeout)
        return buf if got == length else None

    def handle_any(self):
        try:
            path, query = check_target(self.command, self.raw_target())
            length = check_headers(self.headers)
        except Refused as err:
            # The body (if any) was not read: do not reuse this connection.
            return self.refuse(err, body_read=False)
        conn = self.check_and_send(path, query, length)
        if conn is None:
            return
        try:
            try:
                resp = conn.getresponse()
            except (http.client.HTTPException, OSError) as exc:
                log("upstream unavailable:", type(exc).__name__)
                return self.answer_and_close(BAD_GATEWAY)
            self.relay(resp)
        finally:
            conn.close()

    def check_and_send(self, path, query, length):
        """Read, check and pass on the body. Returns the upstream connection, or None when
        this request was already answered. The body lives only in this frame, inside a
        BODIES slot, so it is not held while the response streams."""
        if not BODIES.acquire(timeout=QUEUE_TIMEOUT):
            log("busy: no body slot in %ds" % QUEUE_TIMEOUT)
            self.answer_and_close(BUSY)
            return None
        try:
            raw = self.read_body(length)
            if raw is None:
                self.close_connection = True
                return None
            if not CHECKING.acquire(timeout=QUEUE_TIMEOUT):
                log("busy: no check slot in %ds" % QUEUE_TIMEOUT)
                self.answer_and_close(BUSY)
                return None
            try:
                check_raw_body(raw)
            except Refused as err:
                self.refuse(err, length)
                return None
            finally:
                CHECKING.release()
            return self.send_upstream(path, query, raw)
        finally:
            BODIES.release()

    def send_upstream(self, path, query, raw):
        # Rebuilt from the checked parts only: a fixed path, a known query, a fixed
        # Content-Type, the allowed headers, the bytes that were parsed. Repeated headers
        # (anthropic-beta) stay repeated.
        target = path + ("?" + query if query else "")
        conn = UnixHTTPConnection(UPSTREAM)
        conn.timeout = BODY_TIMEOUT  # for connecting and sending the body only
        try:
            conn.putrequest("POST", target, skip_accept_encoding=True)
            for key, value in self.headers.items():
                if key.lower() in FORWARD_HEADERS:
                    conn.putheader(key, value)
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(raw)))
            conn.endheaders(raw)
            conn.sock.settimeout(None)  # the answer: as long as the model thinks
        except OSError as exc:
            conn.close()
            log("upstream unavailable:", type(exc).__name__)
            self.answer_and_close(BAD_GATEWAY)
            return None
        return conn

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
            log("stream broke:", type(exc).__name__)
            self.close_connection = True


BAD_GATEWAY = plain_response(502, "Bad Gateway", "gateway filter: upstream unavailable\n")


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(*args, **kwargs)

    def get_request(self):
        # BaseHTTPRequestHandler wants a client address; a unix peer has none.
        sock, _ = super().get_request()
        return sock, ("unix", 0)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            log("busy: connection limit", MAX_CONNECTIONS)
            try:
                request.settimeout(1)
                request.sendall(BUSY)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()  # the thread did not start
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    threading.stack_size(STACK_SIZE)  # before any handler thread starts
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
