"""TinyASR (Zipformer + TDT, ``en-ru-uk`` / ``en-es-it-pt`` packs) fine-tuning on a Mac CPU/MPS: no CUDA, no k2.

    python speech/asr_study/tinyasr_ft.py topt   --ckpt-dir CK --out init.pt
    python speech/asr_study/tinyasr_ft.py export --train-dir TRAIN --ckpt init.pt --ckpt-dir CK --out x.tzf
    python speech/asr_study/tinyasr_ft.py decode --train-dir TRAIN --ckpt init.pt --manifest M [--limit N]
    python speech/asr_study/tinyasr_ft.py train  --train-dir TRAIN --ckpt init.pt --train-manifest M1 \
        --replay-manifest M2 --out-dir OUT --steps N

``TRAIN`` is the ``train/`` folder of huggingface.co/TelegramMessenger/TinyASR (Apache-2.0) and ``CK`` its
``checkpoints/float32/<pack>/``; neither is copied into this repo. What replaces the CUDA/k2 parts:

* ``k2``: only its Swoosh activations are used by the model code; they get the pure-PyTorch formulas
  (``SwooshL(x) = log(1 + e^(x-4)) - 0.08x - 0.035``, ``SwooshR(x) = log(1 + e^(x-1)) - 0.08x - 0.313261687``).
  ``k2.RaggedTensor`` labels are replaced by padded tensors, and the k2 "simple" RNN-T regulariser is not
  used (the recipe weights it 0.2; here ``--simple-scale 0`` is the only option).
* TDT loss: the recipe's own pure-PyTorch recursion (``support/tdt/tdt_loss.py``, used there whenever
  the NeMo numba-CUDA kernel is missing) on CPU or MPS.
* ``icefall.utils`` / ``lhotse``: three small helpers and the fbank front end (``lhotse.Fbank`` defaults,
  reproduced with ``torchaudio.compliance.kaldi.fbank``; checked against the runtime by the ``decode``
  subcommand, whose transcripts must match the shipped .tzf on the same clips).
* QAT: ``support/fake_quant.py`` is pure PyTorch; ``train --qat`` runs the int4 group-64 phase.

Export is the recipe's ``support/export_tzf2.py`` (pure PyTorch) with the scheme the packs ship with.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import random
import subprocess
import sys
import time
import types
from pathlib import Path

import numpy as np
import torch

SCHEME = "all=4g64,join=8,dec=8,embed=8"
ARCH_KEYS = ("num_encoder_layers", "downsampling_factor", "feedforward_dim", "num_heads", "encoder_dim",
             "query_head_dim", "value_head_dim", "pos_head_dim", "cnn_module_kernel")


def runtime_config(ckpt_dir: Path) -> dict:
    return json.loads((ckpt_dir / "config.json").read_text())["runtime_config"]


def arch_from_config(rc: dict) -> dict:
    n = rc["n_stacks"]
    a = {k: ",".join(str(rc[f"{k}.{i}"]) for i in range(n)) for k in ARCH_KEYS}
    a.update(pos_dim=rc["pos_dim"], decoder_dim=rc["decoder_dim"], joiner_dim=rc["joiner_dim"],
             context_size=rc["context"], blank_id=rc["blank"], vocab_size=rc["vocab"])
    return a


def cmd_topt(a) -> int:
    from safetensors.torch import load_file

    sd = load_file(str(a.ckpt_dir / "model.safetensors"))
    ck = {"model": sd, **arch_from_config(runtime_config(a.ckpt_dir))}
    torch.save(ck, a.out)
    print(f"{a.out}: {len(sd)} tensors, {sum(v.numel() for v in sd.values()) / 1e6:.1f}M parameters")
    return 0


def langs_of(ckpt_dir: Path) -> str:
    tc = json.loads((ckpt_dir / "config.json").read_text())["text_config"]
    return ",".join(tc[f"lang.{i}"] for i in range(len([k for k in tc if k.count(".") == 1])))


def cmd_export(a) -> int:
    env = dict(os.environ, V5_LANGS=langs_of(a.ckpt_dir), PYTHONPATH=str(a.train_dir / "support"))
    head = a.out.with_suffix(".eou.pt")
    eou = a.ckpt_dir / "eou_head.dequantized.safetensors"
    if eou.exists():
        from safetensors.torch import load_file

        torch.save(load_file(str(eou)), head)
        env["HEAD"] = str(head)
    # support/export_tzf.py uses ``os`` without importing it (upstream, Dec 2026): provide it as a builtin.
    boot = ("import builtins, os, runpy, sys; builtins.os = os; sys.argv = sys.argv[1:]; "
            "runpy.run_path(sys.argv[0], run_name='__main__')")
    subprocess.run([sys.executable, "-c", boot, str(a.train_dir / "support/export_tzf2.py"), str(a.ckpt),
                    str(a.ckpt_dir / "tokenizer"), str(a.out), a.scheme], check=True, env=env)
    return 0


# ------------------------------------------------------------------------------------------------
# model code from the recipe, with the CUDA/k2 pieces replaced


def install_shims() -> None:
    torch.backends.mkldnn.enabled = False  # oneDNN's LSTM fails ("could not create a primitive") on this CPU build
    k2 = types.ModuleType("k2")

    def swoosh_l(x):
        return torch.logaddexp(torch.zeros_like(x), x - 4.0) - 0.08 * x - 0.035

    def swoosh_r(x):
        return torch.logaddexp(torch.zeros_like(x), x - 1.0) - 0.08 * x - 0.313261687

    k2.swoosh_l = k2.swoosh_l_forward = swoosh_l
    k2.swoosh_r = k2.swoosh_r_forward = swoosh_r
    k2.swoosh_l_forward_and_deriv = lambda x: (swoosh_l(x), torch.sigmoid(x - 4.0) - 0.08)
    k2.swoosh_r_forward_and_deriv = lambda x: (swoosh_r(x), torch.sigmoid(x - 1.0) - 0.08)

    class _Ragged:  # only constructed by code paths this script does not call
        def __init__(self, *a, **k):
            raise RuntimeError("k2.RaggedTensor is not available here")
    k2.RaggedTensor = _Ragged
    k2.ragged = types.SimpleNamespace(cat=None)
    sys.modules["k2"] = k2

    ic = types.ModuleType("icefall")
    icu = types.ModuleType("icefall.utils")

    def make_pad_mask(lengths, max_len: int = 0):
        n = max(max_len, int(lengths.max()))
        return torch.arange(n, device=lengths.device).expand(lengths.numel(), n) >= lengths.unsqueeze(-1)

    def add_sos(*a, **k):
        raise RuntimeError("add_sos(k2) not available")

    @contextlib.contextmanager
    def torch_autocast(device_type="cuda", **kw):
        yield

    def time_warp(*a, **k):
        raise RuntimeError("time_warp not available")
    icu.make_pad_mask, icu.add_sos, icu.torch_autocast, icu.time_warp = make_pad_mask, add_sos, torch_autocast, time_warp
    ic.utils = icu
    sys.modules["icefall"], sys.modules["icefall.utils"] = ic, icu
    lh = types.ModuleType("lhotse")
    lhd = types.ModuleType("lhotse.dataset")

    class SpecAugment:  # noqa: D401 - placeholder type
        pass
    lhd.SpecAugment = SpecAugment
    lh.dataset = lhd
    sys.modules["lhotse"], sys.modules["lhotse.dataset"] = lh, lhd


def build_model(train_dir: Path, ck: dict, recipe: str = "zipformer_v9a", lstm_hidden: int = 512):
    install_shims()
    rdir = train_dir / recipe
    for p in (str(rdir), str(train_dir / "support"), str(train_dir / "support/tdt")):
        if p not in sys.path:
            sys.path.insert(0, p)
    import warnings
    warnings.filterwarnings("ignore")
    from decoder import Decoder
    from joiner import Joiner
    from model import AsrModel
    from scaling import ScheduledFloat
    from subsampling import Conv2dSubsampling
    from zipformer import Zipformer2

    t = lambda s: tuple(int(x) for x in str(s).split(","))  # noqa: E731
    sd = ck["model"]
    enc_dim = t(ck["encoder_dim"])
    unmasked = getattr_unmasked(sd, enc_dim)
    embed = Conv2dSubsampling(in_channels=80, out_channels=enc_dim[0], dropout=ScheduledFloat((0.0, 0.3), (20000.0, 0.1)))
    encoder = Zipformer2(output_downsampling_factor=2, downsampling_factor=t(ck["downsampling_factor"]),
                         num_encoder_layers=t(ck["num_encoder_layers"]), encoder_dim=enc_dim, encoder_unmasked_dim=unmasked,
                         query_head_dim=t(ck["query_head_dim"]), pos_head_dim=t(ck["pos_head_dim"]),
                         value_head_dim=t(ck["value_head_dim"]), pos_dim=int(ck["pos_dim"]), num_heads=t(ck["num_heads"]),
                         feedforward_dim=t(ck["feedforward_dim"]), cnn_module_kernel=t(ck["cnn_module_kernel"]),
                         dropout=ScheduledFloat((0.0, 0.3), (20000.0, 0.1)), warmup_batches=4000.0, causal=True,
                         chunk_size=(16, 32, 64, -1), left_context_frames=(64, 128, 256, -1))
    V = int(ck.get("vocab_size") or sd["joiner.output_linear.weight"].shape[0])
    has_lstm = any(k.startswith("decoder.lstm") for k in sd)
    decoder = Decoder(vocab_size=V, decoder_dim=int(ck["decoder_dim"]), blank_id=int(ck["blank_id"]),
                      context_size=int(ck["context_size"]), lstm_hidden=lstm_hidden if has_lstm else 0)
    joiner = Joiner(encoder_dim=max(enc_dim), decoder_dim=int(ck["decoder_dim"]), joiner_dim=int(ck["joiner_dim"]),
                    vocab_size=V, num_durations=sd["joiner.duration_linear.weight"].shape[0])
    model = AsrModel(encoder_embed=embed, encoder=encoder, decoder=decoder, joiner=joiner, attention_decoder=None,
                     encoder_dim=max(enc_dim), decoder_dim=int(ck["decoder_dim"]), vocab_size=V, use_transducer=True,
                     use_ctc=False, use_attention_decoder=False)
    model.lang_embed = torch.nn.Embedding(sd["lang_embed.weight"].shape[0], enc_dim[0])
    res = model.load_state_dict(sd, strict=False)
    missing = [k for k in res.missing_keys if "bypass_scale_unused" not in k]
    if missing or res.unexpected_keys:
        raise SystemExit(f"state dict mismatch: missing {missing[:8]} unexpected {res.unexpected_keys[:8]}")
    model.tdt_durations = list(range(sd["joiner.duration_linear.weight"].shape[0]))
    return model


def getattr_unmasked(sd: dict, enc_dim: tuple) -> tuple:
    """encoder_unmasked_dim is not in the runtime config; icefall's default is min(dim, 256) per stack."""
    return tuple(min(d, 256) for d in enc_dim)


# ------------------------------------------------------------------------------------------------
# features and tokens


def fbank(x: np.ndarray) -> torch.Tensor:
    """lhotse ``Fbank()`` defaults (what the recipe's on-the-fly features use) -> (T, 80)."""
    import torchaudio

    w = torch.from_numpy(np.asarray(x, dtype=np.float32)).unsqueeze(0)
    return torchaudio.compliance.kaldi.fbank(w, sample_frequency=16000, frame_length=25.0, frame_shift=10.0,
                                             round_to_power_of_two=True, remove_dc_offset=True, preemphasis_coefficient=0.97,
                                             window_type="povey", dither=0.0, snip_edges=False, energy_floor=1e-10,
                                             raw_energy=True, use_energy=False, use_log_fbank=True, use_power=True,
                                             low_freq=20.0, high_freq=-400.0, num_mel_bins=80)


class Tok:
    def __init__(self, train_dir: Path, ckpt_dir: Path, lang: str = "en"):
        os.environ["V5_LANGS"] = langs_of(ckpt_dir)
        sys.path.insert(0, str(train_dir / "support"))
        from v5tok import LANGS, Tokenizer

        self.t = Tokenizer(str(ckpt_dir / "tokenizer"))
        self.lang = lang
        self.lid = LANGS.index(lang)
        a, b = self.t.range(lang)
        self.allowed = list(range(32)) + list(range(a, b))

    def encode(self, text: str) -> list[int]:
        return list(self.t.encode(text, self.lang))

    def decode(self, ids: list[int]) -> str:
        return self.t.decode(ids)


def mask_for(tok: Tok, V: int, device) -> torch.Tensor:
    m = torch.full((V,), -1.0e4, device=device)
    m[torch.tensor(tok.allowed, device=device)] = 0.0
    return m


@torch.inference_mode()
def greedy_tdt(model, feats: torch.Tensor, tok: Tok, max_sym: int = 6) -> list[int]:
    dev = next(model.parameters()).device
    x = feats.unsqueeze(0).to(dev)
    model._v5_lang = torch.tensor([tok.lid], device=dev)
    model.encoder.causal = True
    enc, enc_lens = model.forward_encoder(x, torch.tensor([x.shape[1]], device=dev))
    V = model.joiner.output_linear.weight.shape[0]
    mask = mask_for(tok, V, dev)
    blank, ctx = model.decoder.blank_id, model.decoder.context_size
    hyp: list[int] = []
    model.decoder._lstm_cache = None

    def dec_out():
        y = ([-1] * ctx + [blank] + hyp)[-ctx:]
        hist = [[blank] + hyp]
        return model.decoder(torch.tensor([y], device=dev), need_pad=False, hist=hist)

    d = dec_out()
    t, T, emitted = 0, int(enc_lens[0]), 0
    durs = model.tdt_durations
    while t < T:
        logits, dl = model.joiner.forward_tdt(enc[:, t:t + 1].unsqueeze(2), d.unsqueeze(1))
        logits = logits.reshape(-1).float() + mask
        k = int(logits.argmax())
        dur = durs[int(dl.reshape(-1).argmax())]
        if k != blank:
            hyp.append(k)
            emitted += 1
            d = dec_out()
            if dur == 0 and emitted >= max_sym:
                dur = 1
        else:
            dur = max(dur, 1)
        if dur > 0:
            emitted = 0
        t += dur
    return hyp


def load_ck(path: Path) -> dict:
    return torch.load(path, map_location="cpu", weights_only=False)


def cmd_decode(a) -> int:
    import soundfile as sf

    ck = load_ck(a.ckpt)
    model = build_model(a.train_dir, ck).eval()
    tok = Tok(a.train_dir, a.ckpt_dir)
    rows = [json.loads(l) for l in a.manifest.read_text().splitlines() if l.strip()]
    if a.limit:
        rows = rows[: a.limit]
    for r in rows:
        x, sr = sf.read(a.manifest.parent / r["clip"], dtype="float32")
        x = np.concatenate([np.zeros(int(0.3 * sr), np.float32), x, np.zeros(int(0.8 * sr), np.float32)])
        t0 = time.perf_counter()
        ids = greedy_tdt(model, fbank(x), tok)
        print(json.dumps({"clip": r["clip"], "text": tok.decode(ids), "decode_s": round(time.perf_counter() - t0, 4),
                          "audio_s": round(len(x) / sr, 3)}), flush=True)
    return 0


# ------------------------------------------------------------------------------------------------
# training


_QWORDS = ("what", "where", "which", "who", "how", "when", "why", "can", "could", "would", "is", "are", "do", "does")


def written(text: str) -> str:
    """The packs write sentence punctuation: a command without any gets "." (or "?" for a question)."""
    t = text.strip()
    if t and t[-1] not in ".?!":
        t += "?" if t.split()[0].lower() in _QWORDS else "."
    return t


def load_items(manifest: Path, limit: int = 0, punct: bool = True) -> list[tuple[Path, str]]:
    rows = [json.loads(l) for l in manifest.read_text().splitlines() if l.strip()]
    items = [(manifest.parent / r["clip"], written(r["text"]) if punct else r["text"]) for r in rows if r.get("text")]
    return items[:limit] if limit else items


def cmd_train(a) -> int:
    import soundfile as sf

    torch.manual_seed(a.seed)
    random.seed(a.seed)
    torch.set_num_threads(a.threads)
    dev = torch.device(a.device)
    ck = load_ck(a.ckpt)
    model = build_model(a.train_dir, ck)
    import tdt_loss as _tl  # recipe code, pure PyTorch
    from tdt_loss import tdt_joint_loss

    if dev.type == "mps":  # the recursion runs in float64, which MPS lacks: run it on the CPU, autograd crosses over
        _orig = _tl.tdt_loss
        _tl.tdt_loss = lambda lg, dl, lab, tl, ul, *r, **k: _orig(lg.cpu(), dl.cpu(), lab.cpu(), tl.cpu(), ul.cpu(), *r, **k).to(dev)

    if a.qat:
        import torch.nn.utils.parametrize as P
        from fake_quant import FakeQuant, parse, part  # noqa: F401
        sch = parse(SCHEME)
        n_q = 0
        for name, mod in model.named_modules():
            w = getattr(mod, "weight", None)
            if isinstance(w, torch.nn.Parameter) and w.dim() >= 2 and not name.startswith(("simple_", "lang_embed")):
                bits, group = sch.get(part(name + ".weight"), sch.get("rest", sch.get("all", (8, 0))))
                P.register_parametrization(mod, "weight", FakeQuant(bits, group))
                n_q += 1
        print(f"QAT: {n_q} weights fake-quantised ({SCHEME})", flush=True)
        for n_, p_ in model.named_parameters():  # the recipe's QAT freezes decoder and joiner
            if n_.startswith(("decoder.", "joiner.")):
                p_.requires_grad_(False)
    model.to(dev).train()
    # The recipe's trainer sets every module's batch_count (set_batch_count); left at 0, the ScheduledFloat
    # regularisers sit at their start-of-training values (dropout 0.3, high layer-skip and bypass rates, strong
    # balancers), which wrecks a converged checkpoint (pilot 1: Libri WER 4.7 -> 13.5 in 200 steps).
    n_bc = 0
    for mod in model.modules():
        if hasattr(mod, "batch_count"):
            mod.batch_count = a.batch_count
            n_bc += 1
    print(f"batch_count {a.batch_count} set on {n_bc} modules", flush=True)
    tok = Tok(a.train_dir, a.ckpt_dir)
    V = model.joiner.output_linear.weight.shape[0]
    mask = mask_for(tok, V, dev)
    allowed = (mask > -1.0)
    task = load_items(a.train_manifest)
    replay = load_items(a.replay_manifest) if a.replay_manifest else []
    print(f"train: {len(task)} task clips, {len(replay)} replay clips, replay share {a.replay_share}", flush=True)
    if a.train_only:  # freeze everything but these parameter-name prefixes (e.g. decoder.,joiner.,encoder.encoders.5.)
        keep = tuple(x for x in a.train_only.split(",") if x)
        for n_, p_ in model.named_parameters():
            if not n_.startswith(keep):
                p_.requires_grad_(False)
    teacher = None
    if a.distill > 0:  # the recipe's v5 distillation: encoder-output MSE to the frozen start model (anti-forgetting)
        import copy
        teacher = copy.deepcopy(model).eval()
        for p_ in teacher.parameters():
            p_.requires_grad_(False)
    params = [p for p in model.parameters() if p.requires_grad]
    print(f"trainable params: {sum(p.numel() for p in params) / 1e6:.2f}M of "
          f"{sum(p.numel() for p in model.parameters()) / 1e6:.2f}M; distill {a.distill}", flush=True)
    opt = torch.optim.AdamW(params, lr=a.lr, weight_decay=0.0)
    sched = lambda s: min(1.0, (s + 1) / a.warmup) * (0.5 * (1 + math.cos(math.pi * min(1.0, s / a.steps))) * 0.9 + 0.1)  # noqa: E731
    cache: dict[Path, torch.Tensor] = {}

    def feats(p: Path, augment: bool) -> torch.Tensor:
        if p not in cache:
            x, sr = sf.read(p, dtype="float32")
            cache[p] = torch.from_numpy(x)
        x = cache[p].numpy()
        if augment:  # speed-free light augmentation: gain and lead/tail silence
            x = x * random.uniform(0.5, 1.2)
            x = np.concatenate([np.zeros(int(random.uniform(0.05, 0.3) * 16000), np.float32), x,
                                np.zeros(int(random.uniform(0.2, 0.6) * 16000), np.float32)])
        return fbank(x)

    log = open(a.out_dir / "train.log", "a")
    t0 = time.perf_counter()
    model.decoder._lstm_cache = None
    for step in range(a.steps):
        batch, is_rep = [], []
        for _ in range(a.batch):
            r_ = bool(replay) and random.random() < a.replay_share
            batch.append(random.choice(replay if r_ else task))
            is_rep.append(r_)
        fs = [feats(p, True) for p, _ in batch]
        ys = [tok.encode(t) for _, t in batch]
        T = max(f.shape[0] for f in fs)
        x = torch.stack([torch.nn.functional.pad(f, (0, 0, 0, T - f.shape[0])) for f in fs]).to(dev)
        x_lens = torch.tensor([f.shape[0] for f in fs], device=dev)
        U = max(len(y) for y in ys)
        y_pad = torch.tensor([y + [0] * (U - len(y)) for y in ys], device=dev, dtype=torch.int64)
        y_lens = torch.tensor([len(y) for y in ys], device=dev)
        blank = model.decoder.blank_id
        sos = torch.tensor([[blank] + y + [blank] * (U - len(y)) for y in ys], device=dev, dtype=torch.int64)
        model._v5_lang = torch.full((len(batch),), tok.lid, device=dev, dtype=torch.long)
        enc, enc_lens = model.forward_encoder(x, x_lens)
        dec = model.decoder(sos)
        loss_vec = tdt_joint_loss(model.joiner, enc, enc_lens, dec, y_pad, y_lens,
                                  allowed.unsqueeze(0).expand(len(batch), -1), blank, model.tdt_durations, sigma=0.05)
        loss = loss_vec.sum() / max(1, int(y_lens.sum()))
        dist = None
        if teacher is not None:
            keep_b = torch.tensor([r_ or a.distill_all for r_ in is_rep], device=dev)
            if keep_b.any():
                with torch.no_grad():
                    teacher._v5_lang = model._v5_lang
                    teacher.encoder._force_chunk = getattr(model.encoder, "_last_chunk", None)
                    try:
                        t_enc, _ = teacher.forward_encoder(x, x_lens)
                    finally:
                        teacher.encoder._force_chunk = None
                n = min(enc.shape[1], t_enc.shape[1])
                valid = (torch.arange(n, device=dev)[None, :] < enc_lens[:, None]) & keep_b[:, None]
                d = ((enc[:, :n] - t_enc[:, :n]) ** 2).mean(-1)
                dist = (d * valid).sum() / max(1, int(valid.sum()))
                loss = loss + a.distill * dist
        for g in opt.param_groups:
            g["lr"] = a.lr * sched(step)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        gn = torch.nn.utils.clip_grad_norm_(params, a.clip)
        opt.step()
        if step % 10 == 0 or step == a.steps - 1:
            msg = (f"step {step} loss/token {loss.item():.4f} distill {float(dist) if dist is not None else 0:.4f} "
                   f"grad {float(gn):.2f} lr {a.lr * sched(step):.2e} "
                   f"elapsed {time.perf_counter() - t0:.0f}s load {os.getloadavg()[0]:.1f}")
            print(msg, flush=True)
            log.write(msg + "\n"); log.flush()
        if (step + 1) % a.save_every == 0 or step == a.steps - 1:
            save(model, ck, a.out_dir / f"step-{step + 1}.pt")
    return 0


def cmd_avg(a) -> int:
    """Uniform weight average of training checkpoints (float32; the recipe's checkpoint.py does the same)."""
    cks = [torch.load(p, map_location="cpu", weights_only=False) for p in a.ckpts]
    out = dict(cks[0])
    out["model"] = {k: (sum(c["model"][k].double() for c in cks) / len(cks)).to(v.dtype) if v.is_floating_point() else v
                    for k, v in cks[0]["model"].items()}
    torch.save(out, a.out)
    print(f"averaged {len(cks)} checkpoints -> {a.out}")
    return 0


def save(model, ck: dict, path: Path) -> None:
    sd = {k: v.detach().cpu() for k, v in model.state_dict().items()}
    out = dict(ck)
    out["model"] = sd
    torch.save(out, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("topt"); p.add_argument("--ckpt-dir", type=Path, required=True); p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("export")
    for k in ("train-dir", "ckpt", "ckpt-dir", "out"):
        p.add_argument("--" + k, type=Path, required=True)
    p.add_argument("--scheme", default=SCHEME)
    p = sub.add_parser("decode")
    for k in ("train-dir", "ckpt", "ckpt-dir", "manifest"):
        p.add_argument("--" + k, type=Path, required=True)
    p.add_argument("--limit", type=int, default=0)
    p = sub.add_parser("train")
    for k in ("train-dir", "ckpt", "ckpt-dir", "train-manifest", "out-dir"):
        p.add_argument("--" + k, type=Path, required=True)
    p.add_argument("--replay-manifest", type=Path)
    p.add_argument("--replay-share", type=float, default=0.5)
    p.add_argument("--steps", type=int, default=300)
    p.add_argument("--batch", type=int, default=8)
    p.add_argument("--lr", type=float, default=1e-4)
    p.add_argument("--warmup", type=int, default=20)
    p.add_argument("--clip", type=float, default=5.0)
    p.add_argument("--save-every", type=int, default=100)
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--device", default="cpu")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--qat", action="store_true")
    p.add_argument("--batch-count", type=float, default=200000.0, help="ScheduledFloat clock (end of training)")
    p.add_argument("--train-only", default="", help="comma-separated parameter-name prefixes to train; the rest frozen")
    p.add_argument("--distill", type=float, default=0.0, help="weight of the encoder-output MSE to the start model")
    p.add_argument("--distill-all", action="store_true", help="distil on task clips too, not only replay")
    p = sub.add_parser("avg")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("ckpts", type=Path, nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "train":
        a.out_dir.mkdir(parents=True, exist_ok=True)
    return {"topt": cmd_topt, "export": cmd_export, "decode": cmd_decode, "train": cmd_train, "avg": cmd_avg}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
