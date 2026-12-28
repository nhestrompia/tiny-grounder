"""Minimal local chat server for a computer-use VLM on Apple silicon (mlx-vlm), with the model's own chat template.

Runs in its own environment (mlx-vlm is not a planner dependency):

    python -m grounder_planner.cua.mlx_server --model ~/.cache/tg-cua-models/mlx-mage-4bit --port 8095

POST /v1/chat/completions takes OpenAI-shaped `messages` (images as data-URL `image_url` parts), optional `tools`
(rendered by the chat template, as vLLM does), `max_tokens`, `temperature`, `chat_template_kwargs`. The reply is the
raw model text plus timings: prompt tokens, prefill and decode tokens/s, peak memory and the load time. GET /health
answers when the model is loaded. Local only: it binds 127.0.0.1.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import Any


def _to_hf(messages: list[dict]) -> tuple[list[dict], list[Any]]:
    from PIL import Image

    out, images = [], []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            parts = []
            for p in content:
                if p.get("type") == "image_url":
                    url = p["image_url"]["url"]
                    raw = base64.b64decode(url.split(",", 1)[1]) if url.startswith("data:") else open(url, "rb").read()
                    images.append(Image.open(io.BytesIO(raw)).convert("RGB"))
                    parts.append({"type": "image"})
                elif p.get("type") == "text":
                    parts.append({"type": "text", "text": p["text"]})
            out.append({"role": m["role"], "content": parts})
        else:
            out.append({"role": m["role"], "content": content or ""})
    return out, images


class Engine:
    def __init__(self, path: str) -> None:
        from mlx_vlm import load

        t0 = time.time()
        self.model, self.processor = load(path, trust_remote_code=True)
        self.load_s = time.time() - t0
        self.path = path
        self.lock = Lock()

    def chat(self, body: dict) -> dict:
        import mlx.core as mx
        from mlx_vlm import generate
        from mlx_vlm.prompt_utils import get_chat_template

        messages, images = _to_hf(body["messages"])
        kwargs = dict(body.get("chat_template_kwargs") or {})
        if body.get("tools"):
            kwargs["tools"] = body["tools"]
        prompt = get_chat_template(self.processor, messages, add_generation_prompt=True, **kwargs)
        with self.lock:
            mx.reset_peak_memory()
            t0 = time.time()
            res = generate(self.model, self.processor, prompt, image=images or None,
                           max_tokens=int(body.get("max_tokens", 1024)),
                           temperature=float(body.get("temperature", 0.0)), verbose=False)
            wall = time.time() - t0
        return {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": res.text},
                         "finish_reason": res.finish_reason or "stop"}],
            "usage": {"prompt_tokens": res.prompt_tokens, "completion_tokens": res.generation_tokens},
            "timings": {"wall_s": round(wall, 3), "prompt_tps": round(res.prompt_tps, 1),
                        "generation_tps": round(res.generation_tps, 1),
                        "peak_memory_gb": round(res.peak_memory, 2), "load_s": round(self.load_s, 1)},
        }


def serve(engine: Engine, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, obj: dict) -> None:
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/health"):
                self._send(200, {"status": "ok", "model": engine.path, "load_s": engine.load_s})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self.path.startswith("/v1/chat/completions"):
                self._send(404, {"error": "not found"})
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                self._send(200, engine.chat(body))
            except Exception as exc:  # noqa: BLE001 - report to the client
                self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

        def log_message(self, *args: Any) -> None:
            pass

    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--port", type=int, default=8095)
    a = ap.parse_args()
    engine = Engine(a.model)
    print(json.dumps({"ready": True, "load_s": round(engine.load_s, 1)}), flush=True)
    serve(engine, a.port)


if __name__ == "__main__":
    main()
