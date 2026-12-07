# M3 LoRA setup: MLX Qwen3-8B on this Mac

Date: 2026-12-05. Machine: Apple Silicon, 32 GB RAM. Offline except PyPI/Hugging Face downloads. No Docker, WebArena, or benchmark processes were touched.

## Result

Verified end-to-end:

1. A separate `.venv-mlx` Python 3.12 environment runs `mlx-lm`.
2. `mlx-community/Qwen3-8B-4bit` downloads, loads, and generates on this Mac.
3. `mlx_lm.lora` completes a 10-step QLoRA-style smoke fine-tune on a synthetic Qwen3 tool-calling dataset.
4. The smoke adapter loads with the base model in MLX.
5. The smoke adapter fuses into the quantized base.
6. Current Ollama 0.40.21 imports the fused MLX safetensors model and serves it through both `/api/generate` and `/api/chat` after one quantization-metadata patch.
7. `ADAPTER` in an Ollama Modelfile is not a viable path in this Ollama version: it exits with `Error: LoRA adapters are no longer supported`.

The temporary Ollama smoke model was removed after verification. The fused smoke directory remains at `runs/local-agent/m3-smoke-fused` and consumes 4.3 GB; delete it if space is needed. The adapter and dataset are small and remain in `runs/local-agent/m3-smoke-adapter` and `runs/local-agent/m3-smoke-data`.

## Disk and versions

Initial `df -h /`: 31 GiB available. Final after verification and after removing the temporary Ollama model: 18 GiB available, with the 4.3 GB fused smoke artifact still present.

Download/install budget:

| artifact | disk size |
|---|---:|
| `.venv-mlx` | 407 MB |
| Qwen3-8B 4-bit model blob | 4.3 GiB |
| total new downloads/installs | about 4.7 GiB, under the 10 GiB budget |
| smoke adapter directory | 19 MB |
| fused smoke model directory | 4.3 GB generated locally, not a download |

The Hugging Face model repo metadata total is 4.306 GiB. `du` on the model cache directory itself is misleading because the large blob is stored in the shared cache blob store.

Installed/verified versions:

| component | version |
|---|---|
| uv | 0.13.5 |
| Python in `.venv-mlx` | 3.12.13 |
| mlx | 0.32.5 |
| mlx-metal | 0.32.5 |
| mlx-lm | 0.32.2 |
| transformers | 5.26.0 |
| huggingface-hub | 2.6.0 |
| safetensors | 0.8.0 |
| tokenizers | 0.23.3 |
| Ollama | 0.40.21 |

## Exact environment setup

`.venv-mlx/` was added to `.gitignore`.

```bash
uv venv --python 3.12 .venv-mlx
uv pip install --python .venv-mlx/bin/python 'mlx-lm>=0.24,<1'
```

## Base model generation check

Model: `mlx-community/Qwen3-8B-4bit`, revision observed `545dc425...`.

Smoke script used:

```python
import time, resource, json
from mlx_lm import load, generate

mid = "mlx-community/Qwen3-8B-4bit"
t0 = time.time()
model, tokenizer = load(mid)
t1 = time.time()
messages = [{"role": "user", "content": "Reply with exactly: MLX Qwen3 load OK"}]
prompt = tokenizer.apply_chat_template(
    messages, tokenize=False, add_generation_prompt=True
)
out = generate(model, tokenizer, prompt=prompt, max_tokens=32, verbose=False)
t2 = time.time()
print(json.dumps({
    "load_seconds": round(t1 - t0, 2),
    "generate_seconds": round(t2 - t1, 2),
    "output": out,
    "peak_rss_gb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**30, 2),
}, indent=2))
```

Run:

```bash
.venv-mlx/bin/python /tmp/test_qwen_mlx.py
```

Measured:

| run | load s | generation s | peak RSS |
|---|---:|---:|---:|
| cold, including model download | 43.81 | 2.71 | 6.13 GiB |
| warm cache | 1.38 | 1.98 | 4.34 GiB |

The first 32 output tokens were Qwen3 thinking tokens, not the exact requested final string. That is expected for this model when thinking is enabled; it verifies generation rather than instruction quality.

## Synthetic smoke SFT dataset

Location: `runs/local-agent/m3-smoke-data`.

- `train.jsonl`: 10 records
- `valid.jsonl`: 2 records
- size: 20 KB
- sample record token length: about 400 Qwen3 tokens
- masked target length in the inspected records: about 43 tokens

### Required record shape

MLX accepts OpenAI-style chat records. For tool-calling SFT, use this shape:

```json
{
  "tools": [
    {
      "type": "function",
      "function": {
        "name": "snapshot",
        "description": "Capture current page state.",
        "parameters": {
          "type": "object",
          "properties": {
            "budget": {"type": "integer", "default": 500}
          }
        }
      }
    }
  ],
  "messages": [
    {"role": "system", "content": "You are a web agent. Orient before acting."},
    {"role": "user", "content": "Find a record in a grid."},
    {
      "role": "assistant",
      "content": "",
      "tool_calls": [
        {
          "id": "call_prior",
          "type": "function",
          "function": {
            "name": "snapshot",
            "arguments": {"budget": 500}
          }
        }
      ]
    },
    {
      "role": "tool",
      "tool_call_id": "call_prior",
      "name": "snapshot",
      "content": "{\"collections\":[{\"name\":\"Records\",\"ready\":true}]}"
    },
    {
      "role": "assistant",
      "content": "",
      "reasoning_content": "The collection is ready, so the next step is to query the exact observed collection.",
      "tool_calls": [
        {
          "id": "call_target",
          "type": "function",
          "function": {
            "name": "read_rows",
            "arguments": {"collection": "Records", "limit": 20}
          }
        }
      ]
    }
  ]
}
```

Format details verified against the Qwen3 chat template:

- `tools` is a top-level sibling of `messages`; `mlx_lm.tuner.datasets.ChatDataset` passes it to `apply_chat_template`.
- Assistant `content` should be an empty string, not `null`; `null` caused a template error in this environment.
- Tool arguments may be objects or JSON strings. Objects are cleaner and template correctly.
- Tool results use `role: "tool"`; Qwen3 renders them inside a user-turn `<tool_response>` block.
- Put concise reasoning in `reasoning_content` on the final assistant message when training with thinking on. Qwen3 renders it as `<think>...</think>` before the target tool call.
- Make the target assistant tool call the final message and train with `--mask-prompt`. The loader computes the loss offset by rendering all prior messages with `add_generation_prompt=True`, so the loss is focused on the target assistant tool-call span.
- Do not train on literal pre-rendered `<tool_call>` text unless deliberately bypassing structured `tool_calls`. Structured `tool_calls` are the cleaner canonical form.

## 10-step LoRA smoke run

Exact command:

```bash
.venv-mlx/bin/mlx_lm.lora \
  --model mlx-community/Qwen3-8B-4bit \
  --train \
  --data runs/local-agent/m3-smoke-data \
  --fine-tune-type lora \
  --num-layers 4 \
  --batch-size 1 \
  --iters 10 \
  --learning-rate 1e-5 \
  --steps-per-report 1 \
  --steps-per-eval 10 \
  --val-batches 1 \
  --max-seq-length 1024 \
  --grad-checkpoint \
  --mask-prompt \
  --adapter-path runs/local-agent/m3-smoke-adapter \
  --save-every 10
```

Measured result:

| metric | value |
|---|---:|
| wall time | 17.62 s |
| peak RSS | about 4.64 GiB |
| peak memory footprint | about 6.12 GiB |
| trainable parameters | 2.425M / 8190.735M (0.030%) |
| train loss | 4.915 at iter 1 → 2.046 at iter 10 |
| validation loss | 4.205 at iter 1 → 2.054 at iter 10 |
| steady-state throughput | roughly 48–62 tokens/s after warmup |
| adapter output | `adapters.safetensors`, 9.3 MB, plus numbered checkpoint duplicate |

This was a smoke test of the training path only. Ten steps on ten synthetic records are not expected to change behavior reliably, and the adapter generation check indeed still sounded like the base model.

## Adapter loading check in MLX

The adapter was loaded with:

```python
from mlx_lm import load, generate
model, tok = load(
    "mlx-community/Qwen3-8B-4bit",
    adapter_path="runs/local-agent/m3-smoke-adapter",
)
```

Measured warm adapter load: 0.72 s; 96-token generation: 3.64 s; peak RSS 4.63 GiB. The load path works.

## Ollama conversion/use paths

### Path A — verified: fuse, then import fused MLX safetensors into current Ollama

This is the only end-to-end Ollama path verified within the disk budget.

#### 1. Fuse without dequantizing

```bash
.venv-mlx/bin/mlx_lm.fuse \
  --model mlx-community/Qwen3-8B-4bit \
  --adapter-path runs/local-agent/m3-smoke-adapter \
  --save-path runs/local-agent/m3-smoke-fused
```

Measured: 3.62 s wall, peak RSS about 4.63 GiB, output 4.3 GB.

The output remains MLX-quantized safetensors: 907 tensors, affine 4-bit group-size-64 quantization.

#### 2. Patch explicit affine quantization mode

The fused config initially contained:

```json
"quantization": {"group_size": 64, "bits": 4}
```

Ollama 0.40.21 imported it but its MLX runner crashed with:

```text
mlx: [dequantize] Invalid quantization mode ''
```

The fix is to make the implicit MLX default explicit in both quantization objects:

```bash
python3 - <<'PY'
import json
p = 'runs/local-agent/m3-smoke-fused/config.json'
c = json.load(open(p))
for key in ('quantization', 'quantization_config'):
    if isinstance(c.get(key), dict):
        c[key].setdefault('mode', 'affine')
open(p, 'w').write(json.dumps(c, indent=2))
PY
```

After the patch:

```json
{"bits": 4, "group_size": 64, "mode": "affine"}
```

#### 3. Import into Ollama

```bash
cat > /tmp/Modelfile.m3 <<'EOF'
FROM runs/local-agent/m3-smoke-fused
EOF

ollama create tiny-grounder-qwen3-m3-smoke:latest -f /tmp/Modelfile.m3
```

Measured import: 4.54 s. Ollama reported:

```text
importing ... (907 tensors, preserving source quantization)
successfully imported ... with 402 layers
```

Imported model size: 4.6 GB in `ollama list`.

#### 4. Verify generation/chat

Capped `/api/generate` verification succeeded in 2.69 s end-to-end, with 32 generated tokens and 1.16 s eval duration. Capped `/api/chat` verification succeeded in 1.6 s with 40 generated tokens. Responses began with Qwen3 `<think>` content, as expected.

Example chat check:

```bash
curl -s http://localhost:11434/api/chat \
  -H 'Content-Type: application/json' \
  -d '{
    "model":"tiny-grounder-qwen3-m3-smoke:latest",
    "messages":[{"role":"user","content":"What is 2+2? Reply briefly."}],
    "stream":false,
    "options":{"num_predict":40,"temperature":0}
  }'
```

#### 5. Cleanup

The smoke model was removed with:

```bash
ollama rm tiny-grounder-qwen3-m3-smoke:latest
```

### Path B — not viable: Ollama `ADAPTER`

Tested Modelfile:

```dockerfile
FROM qwen3:8b
ADAPTER runs/local-agent/m3-smoke-adapter/adapters.safetensors
```

`ollama create` exited 1 immediately with:

```text
Error: LoRA adapters are no longer supported
```

So do not plan around Ollama `ADAPTER` on this machine/version.

### Path C — theoretical but not verified within disk budget: dequantize, convert GGUF, quantize, import

The standard GGUF route is:

```bash
# 1. Produce a full-precision fused model.
.venv-mlx/bin/mlx_lm.fuse \
  --model mlx-community/Qwen3-8B-4bit \
  --adapter-path runs/local-agent/m3-smoke-adapter \
  --save-path runs/local-agent/m3-fused-bf16 \
  --dequantize

# 2. Convert with llama.cpp tooling, not mlx_lm.fuse --export-gguf.
python convert_hf_to_gguf.py runs/local-agent/m3-fused-bf16 \
  --outfile runs/local-agent/m3-fused-f16.gguf

# 3. Quantize with llama.cpp.
llama-quantize \
  runs/local-agent/m3-fused-f16.gguf \
  runs/local-agent/m3-fused-q4_K_M.gguf \
  q4_K_M

# 4. Import the quantized GGUF.
cat > /tmp/Modelfile.m3gguf <<'EOF'
FROM runs/local-agent/m3-fused-q4_K_M.gguf
EOF
ollama create tiny-grounder-qwen3-m3-gguf:latest -f /tmp/Modelfile.m3gguf
```

Important caveats:

- `mlx_lm.fuse --export-gguf` is **not** sufficient here. In mlx-lm 0.32.2 it rejects quantized models and only supports `llama`, `mixtral`, and `mistral` model types. Qwen3 reports `model_type: qwen3`.
- The dequantized fused model is about 16 GB for an 8B bf16 model. An f16 GGUF is another roughly 16 GB before quantization. Even allowing intermediate cleanup, the conversion peak is around 32 GB plus overhead. That was not feasible with 18–31 GB free on this machine.
- Therefore the GGUF route is documented but intentionally not end-to-end verified here. The direct fused-MLX Ollama import is the practical path on this Mac.

## Recommended M3 workflow

1. Train with the quantized MLX model and `--mask-prompt`.
2. Validate the adapter in MLX first: load with `adapter_path`, render the exact harness system/tool schema, and inspect that the next output is a structured tool call.
3. Fuse quantized for evaluation.
4. Patch `mode: "affine"` in the fused config.
5. Import the fused directory into Ollama with `FROM <dir>`.
6. Run the existing Ollama-based dev evaluation against that model name.

For a real M3 run, increase `num-layers` only after measuring memory. The 4-layer smoke run peaked under 7 GB memory footprint, but full-layer LoRA, longer sequences, larger batches, and real teacher traces will be substantially heavier. Keep `--grad-checkpoint`, batch size 1, and a bounded `--max-seq-length` as the default starting point on this 32 GB machine.
