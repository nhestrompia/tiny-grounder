"""Minimal local chat server for a computer-use VLM on Apple silicon (mlx-vlm), with the model's own chat template.

Runs in its own environment (mlx-vlm is not a planner dependency):

    python -m grounder_planner.cua.mlx_server --model ~/.cache/tg-cua-models/mlx-mage-4bit --port 8095

POST /v1/chat/completions takes OpenAI-shaped `messages` (images as data-URL `image_url` parts), optional `tools`
(rendered by the chat template, as vLLM does), `max_tokens`, `temperature`, `chat_template_kwargs`. The reply is the
raw model text plus timings: prompt tokens, prefill and decode tokens/s, peak memory and the load time. GET /health
answers when the model is loaded. Local only: it binds 127.0.0.1.

`--prefix-cache` (experimental, not yet measured; Qwen3.5-family models: Fara1.5, ScaleCUA) keeps the KV/recurrent
state of the prompt up to the first image token, which is the system prompt plus tools and identical at every step.
A request with the same prefix restores that snapshot and prefills only the image and the text after it. mlx-vlm's
own automatic prefix caching cannot do this: it only reuses a prefix when the rest of the prompt is text. The
positions stay exact because the full prompt's multimodal RoPE positions are computed up front and sliced at the
cache offset; mlx-vlm's own generate_step then runs the vision encoder, the rest of the prefill and the greedy
decode. Temperature 0 only.

`think_budget` in the request caps a `<think>` block at that many tokens and then closes it (Mage), through
mlx-vlm's thinking budget. (Mage is not a Qwen3.5 model, so the cached path never needs it.)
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


def common_prefix(a: list[int], b: list[int]) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def first_media(ids: list[int], media: set[int]) -> int:
    """Index of the first image/video token (the cacheable prefix ends there), or -1."""
    return next((i for i, t in enumerate(ids) if t in media), -1)


class Engine:
    def __init__(self, path: str, prefix_cache: bool = False) -> None:
        from mlx_vlm import load

        t0 = time.time()
        self.model, self.processor = load(path, trust_remote_code=True)
        self.load_s = time.time() - t0
        self.path = path
        self.lock = Lock()
        cfg = self.model.config
        self.model_type = getattr(cfg, "model_type", "")
        self.prefix_cache = prefix_cache and self.model_type in ("qwen3_5", "qwen3_5_moe")
        self.media = {t for t in (getattr(cfg, "image_token_index", None), getattr(cfg, "video_token_index", None))
                      if t is not None}
        self.snapshot: tuple[list[int], list[Any]] | None = None
        self.hits = self.misses = 0

    def chat(self, body: dict) -> dict:
        import mlx.core as mx
        from mlx_vlm import generate
        from mlx_vlm.prompt_utils import get_chat_template

        messages, images = _to_hf(body["messages"])
        kwargs = dict(body.get("chat_template_kwargs") or {})
        if body.get("tools"):
            kwargs["tools"] = body["tools"]
        prompt = get_chat_template(self.processor, messages, add_generation_prompt=True, **kwargs)
        max_tokens = int(body.get("max_tokens", 1024))
        temperature = float(body.get("temperature", 0.0))
        think = body.get("think_budget")
        with self.lock:
            mx.reset_peak_memory()
            t0 = time.time()
            if self.prefix_cache and images and temperature == 0.0:
                res = self._cached(prompt, images, max_tokens, think)
            else:
                extra = ({"thinking_budget": int(think), "thinking_start_token": "<think>",
                          "thinking_end_token": "</think>"} if think is not None else {})
                res = generate(self.model, self.processor, prompt, image=images or None, max_tokens=max_tokens,
                               temperature=temperature, verbose=False, **extra)
            wall = time.time() - t0
        return {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": res.text},
                         "finish_reason": res.finish_reason or "stop"}],
            "usage": {"prompt_tokens": res.prompt_tokens, "completion_tokens": res.generation_tokens},
            "timings": {"wall_s": round(wall, 3), "prompt_tps": round(res.prompt_tps, 1),
                        "generation_tps": round(res.generation_tps, 1),
                        "peak_memory_gb": round(res.peak_memory, 2), "load_s": round(self.load_s, 1),
                        "cached_prefix_tokens": int(getattr(res, "cached_prefix_tokens", 0)),
                        "prefix_cache_hits": self.hits, "prefix_cache_misses": self.misses},
        }

    def _cached(self, prompt: str, images: list[Any], max_tokens: int, think: Any) -> Any:
        """Restore the cached text prefix, then let mlx-vlm's generate_step run the vision encoder, the prefill of the
        rest and the greedy decode on top of it (Qwen3.5 family; Mage, the think-budget user, is not in it)."""
        from types import SimpleNamespace

        import mlx.core as mx
        from mlx.utils import tree_map
        from mlx_vlm.generate.ar import generate_step
        from mlx_vlm.models.cache import make_prompt_cache
        from mlx_vlm.utils import prepare_inputs, should_add_special_tokens

        del think
        m, lm = self.model, self.model.language_model
        tok = getattr(self.processor, "tokenizer", self.processor)
        inputs = prepare_inputs(self.processor, images=images, prompts=prompt,
                                image_token_index=getattr(m.config, "image_token_index", None),
                                add_special_tokens=should_add_special_tokens(self.model_type, self.processor))
        ids = inputs["input_ids"]
        extra = {k: v for k, v in inputs.items() if k not in ("input_ids", "pixel_values", "attention_mask")}
        t0 = time.perf_counter()
        # Positions of the full prompt (text and image grid), so the cached prefix and the suffix line up exactly.
        pos, deltas = lm.get_rope_index(ids, extra.get("image_grid_thw"), extra.get("video_grid_thw"), None)
        id_list = ids[0].tolist()
        cut = first_media(id_list, self.media)
        cache = make_prompt_cache(lm)
        start = 0
        if cut > 0:
            if self.snapshot is not None and common_prefix(self.snapshot[0], id_list) >= len(self.snapshot[0]) == cut:
                for c, snap in zip(cache, self.snapshot[1]):
                    c.prefix_cache_restore(tree_map(lambda x: mx.array(x) if isinstance(x, mx.array) else x, snap))
                self.hits += 1
            else:
                prefix = ids[:, :cut]
                lm(prefix, inputs_embeds=lm.model.embed_tokens(prefix), cache=cache, position_ids=pos,
                   rope_deltas=deltas, logits_to_keep=1)
                snaps = [c.prefix_cache_snapshot() for c in cache]
                snaps = tree_map(lambda x: mx.array(x) if isinstance(x, mx.array) else x, snaps)
                mx.eval(snaps)
                self.snapshot = (id_list[:cut], snaps)
                self.misses += 1
            start = cut
        stop = {t for t in (tok.eos_token_id, tok.convert_tokens_to_ids("<|im_end|>"),
                            tok.convert_tokens_to_ids("<|endoftext|>")) if isinstance(t, int) and t >= 0}
        gen: list[int] = []
        finish = "length"
        t1 = None
        steps = generate_step(ids[:, start:], m, inputs.get("pixel_values"), None, max_tokens=max_tokens,
                              temperature=0.0, prompt_cache=cache, position_ids=pos, rope_deltas=deltas, **extra)
        for token, _ in steps:
            if t1 is None:
                t1 = time.perf_counter()  # the first token arrives when the prefill is done
            if int(token) in stop:
                finish = "stop"
                break
            gen.append(int(token))
        t2 = time.perf_counter()
        t1 = t1 or t2
        return SimpleNamespace(
            text=tok.decode(gen, skip_special_tokens=False), finish_reason=finish, prompt_tokens=len(id_list),
            generation_tokens=len(gen), prompt_tps=(len(id_list) - start) / max(t1 - t0, 1e-6),
            generation_tps=max(len(gen) - 1, 0) / max(t2 - t1, 1e-6), peak_memory=mx.get_peak_memory() / 1e9,
            cached_prefix_tokens=start)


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
                self._send(200, {"status": "ok", "model": engine.path, "load_s": engine.load_s,
                                 "prefix_cache": engine.prefix_cache})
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
    ap.add_argument("--prefix-cache", action="store_true",
                    help="EXPERIMENTAL, unmeasured: reuse the system-prompt prefix (Qwen3.5 family)")
    a = ap.parse_args()
    engine = Engine(a.model, prefix_cache=a.prefix_cache)
    print(json.dumps({"ready": True, "load_s": round(engine.load_s, 1), "prefix_cache": engine.prefix_cache}),
          flush=True)
    serve(engine, a.port)


if __name__ == "__main__":
    main()
