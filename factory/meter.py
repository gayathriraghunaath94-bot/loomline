"""The meter: a tiny local proxy between the agent harness and the model provider.

Every LLM call passes through it, so token counts on the big screen come from the
provider's own `usage` numbers, not from guesses. It works with any harness that
accepts an OpenAI-compatible base URL, and makes swapping provider a one-line change
(LLM_BASE_URL in .env).
"""
from __future__ import annotations

import json
import time
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .state import State

HOP_HEADERS = {"host", "content-length", "connection", "accept-encoding", "transfer-encoding"}


def _read_usage(payload: dict):
    u = payload.get("usage") or {}
    if not u:
        return None
    details = u.get("prompt_tokens_details") or {}
    return (int(u.get("prompt_tokens") or u.get("input_tokens") or 0),
            int(u.get("completion_tokens") or u.get("output_tokens") or 0),
            int(details.get("cached_tokens") or 0))


_last_activity = [time.time()]


def touch():
    _last_activity[0] = time.time()


def idle_seconds(since: float = 0.0) -> float:
    """Seconds since any data moved between an agent and the model (or since `since`, if later)."""
    return time.time() - max(_last_activity[0], since)


RETRY_CODES = (429, 502, 503, 504)  # the event's model server: "a GPU is restarting or busy, wait 10-20 s"
RETRY_WAIT = [10, 20, 30, 45]
RETRIES = len(RETRY_WAIT)
# The organisers' guide, "If something goes wrong": what each answer means, in plain words.
MODEL_ERRORS = {
    401: "Model token wrong or missing (401). Check LLM_API_KEY in .env is the whole team token, starting with llm_",
    404: "Model URL wrong (404). LLM_BASE_URL in .env must be the base URL from the organisers' email, ending in /v1",
}


def make_handler(upstream: str, api_key: str, state: State):
    upstream = upstream.rstrip("/")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep the terminal quiet
            pass

        def _forward(self, method: str):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            touch()
            model, streaming = "unknown", False
            if body:
                try:
                    req_json = json.loads(body)
                    model = req_json.get("model", model)
                    streaming = bool(req_json.get("stream"))
                    if streaming:
                        req_json.setdefault("stream_options", {})["include_usage"] = True
                        body = json.dumps(req_json).encode()
                except ValueError:
                    pass
            path = self.path
            if path.startswith("/v1") and upstream.endswith("/v1"):
                path = path[3:]
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            headers["User-Agent"] = "loomline-factory/1.0"
            req = urllib.request.Request(upstream + path, data=body, method=method, headers=headers)
            try:
                for attempt in range(RETRIES + 1):
                    try:
                        resp = urllib.request.urlopen(req, timeout=600)
                        break
                    except urllib.error.HTTPError as e:
                        resp = e
                        if e.code in MODEL_ERRORS:
                            state.log(MODEL_ERRORS[e.code])
                        if e.code not in RETRY_CODES or attempt == RETRIES:
                            break
                        state.log(f"Model server busy ({e.code}), retrying in {RETRY_WAIT[attempt]} s")
                        time.sleep(RETRY_WAIT[attempt])
            except Exception as e:  # noqa: BLE001
                msg = json.dumps({"error": {"message": f"meter could not reach provider: {e}"}}).encode()
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return

            self.send_response(resp.status if hasattr(resp, "status") else resp.code)
            ctype = resp.headers.get("Content-Type", "application/json")
            self.send_header("Content-Type", ctype)
            is_stream = "event-stream" in ctype
            if is_stream:
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                usage, buf = None, b""
                while True:
                    try:
                        chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
                    except Exception as e:  # noqa: BLE001 - the model server cut the reply off mid-stream
                        # End the reply cleanly so the agent sees it finish and can ask again,
                        # instead of waiting forever on a reply that will never complete.
                        state.log(f"Model reply cut off ({type(e).__name__}); ending it so the agent can retry")
                        break
                    if not chunk:
                        break
                    touch()  # words are still arriving: the agent is alive
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    for line in lines:
                        line = line.strip()
                        if line.startswith(b"data:") and b"usage" in line:
                            try:
                                found = _read_usage(json.loads(line[5:].strip()))
                                usage = found or usage
                            except ValueError:
                                pass
                try:
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    pass  # the agent already went away
                touch()
                if usage:
                    state.add_usage(model, *usage)
                elif "chat/completions" in path or "responses" in path:
                    state.add_usage(model, 0, 0)
            else:
                data = resp.read()
                touch()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                try:
                    found = _read_usage(json.loads(data))
                    if found:
                        state.add_usage(model, *found)
                except ValueError:
                    pass

        def do_POST(self):
            self._forward("POST")

        def do_GET(self):
            self._forward("GET")

    return Handler


def start(upstream: str, api_key: str, state: State, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(upstream, api_key, state))
    threading.Thread(target=server.serve_forever, daemon=True, name="meter").start()
    return server
