#!/usr/bin/env python3
"""Local OpenAI-compatible HTTP bridge for BabelDOC Extract -> Agent Translate -> Replay.

Handles BOTH BabelDOC batch JSON format ('## Here is the input:') AND single-text fallback format
('Now translate the following text:') seamlessly.
"""
import argparse
import hashlib
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

JSON_MARKER = "## Here is the input:"
FB_MARKER = "Now translate the following text:"


def extract_msg_text(msg: dict) -> str:
    content = msg.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return str(content)


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def make_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def make_norm_key(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()[:24]


class BridgeState:
    def __init__(self, mode: str, out_path: Path | None, translations_path: Path | None, debug_log: Path | None, stats_path: Path | None):
        self.mode = mode
        self.out_path = out_path
        self.debug_log = debug_log
        self.stats_path = stats_path
        self.lock = threading.Lock()
        self.request_count = 0
        self.batch_requests = 0
        self.fallback_requests = 0
        self.debug_logged = 0
        self.extracted_by_key: dict[str, dict] = {}
        self.extracted_order: list[str] = []
        self.trans_by_key: dict[str, str] = {}
        self.trans_by_norm: dict[str, str] = {}
        self.hits = 0
        self.norm_hits = 0
        self.misses = 0
        self.missed_samples: list[dict] = []

        if self.mode == "replay" and translations_path:
            data = json.loads(translations_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for item in data:
                    t = item.get("translation") if "translation" in item else item.get("output")
                    inp = item.get("input") if "input" in item else item.get("user")
                    k = item.get("key") or (make_key(inp) if inp is not None else None)
                    if k and t is not None:
                        self.trans_by_key[k] = t
                    if inp is not None and t is not None:
                        self.trans_by_key[make_key(inp)] = t
                        nk = make_norm_key(inp)
                        if nk not in self.trans_by_norm:
                            self.trans_by_norm[nk] = t
            elif isinstance(data, dict):
                for k, t in data.items():
                    self.trans_by_key[k] = t
            print(f"[bridge] Loaded {len(self.trans_by_key)} exact keys, {len(self.trans_by_norm)} norm keys", flush=True)

    def _save_extracted_locked(self):
        if not self.out_path:
            return
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        items = [self.extracted_by_key[k] for k in self.extracted_order]
        tmp = self.out_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.out_path)

    def _save_stats_locked(self):
        if not self.stats_path:
            return
        self.stats_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "mode": self.mode,
            "total_requests": self.request_count,
            "batch_requests": self.batch_requests,
            "fallback_requests": self.fallback_requests,
            "unique_extracted": len(self.extracted_order),
            "hits": self.hits,
            "norm_hits": self.norm_hits,
            "misses": self.misses,
            "missed_samples": self.missed_samples[:30],
        }
        tmp = self.stats_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.stats_path)

    def _lookup_locked(self, text: str) -> str:
        k = make_key(text)
        nk = make_norm_key(text)
        if k in self.trans_by_key:
            self.hits += 1
            return self.trans_by_key[k]
        if nk in self.trans_by_norm:
            self.norm_hits += 1
            return self.trans_by_norm[nk]
        self.misses += 1
        self.missed_samples.append({"key": k, "norm_key": nk, "input_preview": text[:250]})
        return text

    def handle_chat(self, body: dict, headers: dict) -> tuple[str, str]:
        messages = body.get("messages", [])
        sys_parts, user_parts = [], []
        for m in messages:
            role = m.get("role", "")
            txt = extract_msg_text(m)
            if role == "system":
                sys_parts.append(txt)
            else:
                user_parts.append(txt)
        sys_text = "\n\n".join(sys_parts)
        user_text = "\n\n".join(user_parts)
        key = make_key(user_text)
        model = body.get("model", "agent-gastro-vi")

        with self.lock:
            self.request_count += 1
            if self.debug_log and self.debug_logged < 3:
                self.debug_logged += 1
                self.debug_log.parent.mkdir(parents=True, exist_ok=True)
                with self.debug_log.open("a", encoding="utf-8") as f:
                    f.write(f"\n=== REQUEST #{self.debug_logged} (mode={self.mode}, key={key}) ===\n")
                    f.write(json.dumps({"headers": dict(headers), "body": body}, ensure_ascii=False, indent=2))
                    f.write("\n")

            if self.mode == "extract":
                if key not in self.extracted_by_key:
                    idx = len(self.extracted_order) + 1
                    rec = {
                        "index": idx,
                        "key": key,
                        "norm_key": make_norm_key(user_text),
                        "model": model,
                        "system": sys_text,
                        "user": user_text,
                        "response_format": body.get("response_format"),
                        "count": 1,
                    }
                    self.extracted_by_key[key] = rec
                    self.extracted_order.append(key)
                    self._save_extracted_locked()
                else:
                    self.extracted_by_key[key]["count"] += 1
                self._save_stats_locked()
                # Return valid JSON array on batch prompts so BabelDOC skips individual fallbacks!
                if JSON_MARKER in user_text:
                    self.batch_requests += 1
                    pos = user_text.rfind(JSON_MARKER)
                    try:
                        arr = json.loads(user_text[pos + len(JSON_MARKER) :].strip())
                        out = [{"id": el["id"], "output": el["input"]} for el in arr]
                        return json.dumps(out, ensure_ascii=False), model
                    except Exception:
                        pass
                return user_text, model

            # replay mode: detect BabelDOC JSON batch vs fallback
            if JSON_MARKER in user_text:
                pos = user_text.rfind(JSON_MARKER)
                raw = user_text[pos + len(JSON_MARKER) :].strip()
                try:
                    arr = json.loads(raw)
                    self.batch_requests += 1
                    out = [{"id": el["id"], "output": self._lookup_locked(el["input"])} for el in arr]
                    self._save_stats_locked()
                    return json.dumps(out, ensure_ascii=False), model
                except Exception as e:
                    self.misses += 1
                    self.missed_samples.append({"error": f"JSON parse error: {e}", "raw_preview": raw[:250]})
                    self._save_stats_locked()
                    return raw, model

            if FB_MARKER in user_text:
                self.fallback_requests += 1
                pos = user_text.rfind(FB_MARKER)
                raw = user_text[pos + len(FB_MARKER) :].strip()
                reply = self._lookup_locked(raw)
                self._save_stats_locked()
                return reply, model

            # Generic fallback
            reply = self._lookup_locked(user_text)
            self._save_stats_locked()
            return reply, model


def build_handler(state: BridgeState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_json(self, code: int, payload: dict):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path.rstrip("/").endswith("/models"):
                self._send_json(
                    200,
                    {"object": "list", "data": [{"id": "agent-gastro-vi", "object": "model", "created": int(time.time()), "owned_by": "local-agent"}]},
                )
            elif self.path.startswith("/__stats__"):
                with state.lock:
                    self._send_json(
                        200,
                        {
                            "mode": state.mode,
                            "total_requests": state.request_count,
                            "batch_requests": state.batch_requests,
                            "fallback_requests": state.fallback_requests,
                            "unique_extracted": len(state.extracted_order),
                            "hits": state.hits,
                            "norm_hits": state.norm_hits,
                            "misses": state.misses,
                        },
                    )
            else:
                self._send_json(200, {"status": "ok", "mode": state.mode})

        def do_POST(self):
            if not self.path.rstrip("/").endswith("/chat/completions"):
                self._send_json(404, {"error": f"Unsupported path: {self.path}"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length).decode("utf-8")
            try:
                body = json.loads(raw_body)
            except Exception as e:
                self._send_json(400, {"error": f"Invalid JSON: {e}"})
                return

            reply_text, model = state.handle_chat(body, dict(self.headers))
            cid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
            now = int(time.time())

            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                c1 = {"id": cid, "object": "chat.completion.chunk", "created": now, "model": model, "choices": [{"index": 0, "delta": {"role": "assistant", "content": reply_text}, "finish_reason": None}]}
                c2 = {"id": cid, "object": "chat.completion.chunk", "created": now, "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                self.wfile.write(f"data: {json.dumps(c1, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.write(f"data: {json.dumps(c2, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            else:
                resp = {
                    "id": cid,
                    "object": "chat.completion",
                    "created": now,
                    "model": model,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": reply_text}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                }
                self._send_json(200, resp)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["extract", "replay"], required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--translations", type=Path, default=None)
    ap.add_argument("--debug-log", type=Path, default=None)
    ap.add_argument("--stats", type=Path, default=None)
    args = ap.parse_args()

    if args.mode == "extract" and args.out and args.out.exists():
        args.out.unlink()
    if args.debug_log and args.debug_log.exists():
        args.debug_log.unlink()

    state = BridgeState(args.mode, args.out, args.translations, args.debug_log, args.stats)
    server = ThreadingHTTPServer((args.host, args.port), build_handler(state))
    print(f"[bridge] Listening on http://{args.host}:{args.port}/v1 (mode={args.mode})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print(
            f"[bridge] Stopped. reqs={state.request_count}, batch={state.batch_requests}, fb={state.fallback_requests}, hits={state.hits}, norm_hits={state.norm_hits}, misses={state.misses}",
            flush=True,
        )


if __name__ == "__main__":
    main()
