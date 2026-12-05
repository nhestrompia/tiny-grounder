"""A small class-agnostic UI element detector (CenterNet-style, ~3M params, trained from scratch on GroundCUA boxes).

Its job is proposing candidates where accessibility data is missing: AgentNet screenshots only have OCR text lines,
so clicks on bare icons had no candidate. Detected boxes that do not overlap a text line become extra candidates.

    uv run python tools/ui_detector.py prep   --pages data/groundcua/pages --raw data/groundcua/raw --out data/detector
    uv run python tools/ui_detector.py train  --data data/detector --epochs 12
    uv run python tools/ui_detector.py eval   --data data/detector --ckpt data/detector/model.pt

Images are letterboxed to SIZE x SIZE (long side scaled to SIZE, padded bottom/right); the output grid has stride 4.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SIZE = 1024
STRIDE = 4
DEV_FRACTION = 0.1
MAX_BOX_AREA = 0.25  # whole panels and windows are not click candidates
MIN_BOX_PX = 4


# ---- data -----------------------------------------------------------------------------------------------------
def is_dev(app: str) -> bool:
    return int(hashlib.sha1(app.casefold().encode()).hexdigest()[:8], 16) % 1000 < DEV_FRACTION * 1000


def letterbox(img: Image.Image, size: int = SIZE) -> tuple[Image.Image, float]:
    scale = size / max(img.size)
    w, h = max(1, round(img.width * scale)), max(1, round(img.height * scale))
    canvas = Image.new("RGB", (size, size), (0, 0, 0))
    canvas.paste(img.convert("RGB").resize((w, h), Image.BILINEAR), (0, 0))
    return canvas, scale


def target_boxes(page: dict[str, Any], scale: float) -> list[list[float]]:
    """Element boxes in letterboxed pixels [x1, y1, x2, y2], without huge containers and specks."""
    out = []
    for el in page["elements"]:
        x, y, w, h = el["abs_box"]
        if w * h > MAX_BOX_AREA * page["viewport"][0] * page["viewport"][1]:
            continue
        x1, y1, x2, y2 = x * scale, y * scale, (x + w) * scale, (y + h) * scale
        if x2 - x1 >= MIN_BOX_PX and y2 - y1 >= MIN_BOX_PX:
            out.append([round(v, 1) for v in (x1, y1, x2, y2)])
    return out


def _prep_one(args: tuple[str, str, str]) -> dict[str, Any] | None:
    page_path, raw_dir, out_dir = args
    page = json.load(gzip.open(page_path, "rt"))
    app, image_hash = page["url"][len("groundcua://"):].rsplit("/", 1)
    src = Path(raw_dir) / "images" / app / image_hash
    if not src.exists():
        return None
    img, scale = letterbox(Image.open(src))
    dest = Path(out_dir) / "images" / f"{page['page_id']}.jpg"
    if not dest.exists():
        img.save(dest, "JPEG", quality=88)
    return {"page_id": page["page_id"], "app": page["title"], "image": dest.name, "boxes": target_boxes(page, scale)}


def prep(pages: Path, raw: Path, out: Path, workers: int) -> None:
    (out / "images").mkdir(parents=True, exist_ok=True)
    paths = sorted(str(p) for p in pages.glob("*/*.json.gz"))
    splits = {"train": [], "dev": []}
    with ProcessPoolExecutor(workers) as pool:
        for n, rec in enumerate(pool.map(_prep_one, [(p, str(raw), str(out)) for p in paths], chunksize=32), 1):
            if rec and rec["boxes"]:
                splits["dev" if is_dev(rec["app"]) else "train"].append(rec)
            if n % 5000 == 0:
                print(f"[detector] prep {n}/{len(paths)}", flush=True)
    for split, recs in splits.items():
        (out / f"{split}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    print(f"[detector] prep done: train {len(splits['train'])}, dev {len(splits['dev'])}", flush=True)


class BoxDataset(torch.utils.data.Dataset):
    def __init__(self, root: Path, split: str, train: bool) -> None:
        self.root, self.train = root, train
        self.recs = [json.loads(l) for l in (root / f"{split}.jsonl").open()]

    def __len__(self) -> int:
        return len(self.recs)

    def __getitem__(self, i: int) -> tuple[torch.Tensor, dict[str, torch.Tensor]]:
        rec = self.recs[i]
        img = np.asarray(Image.open(self.root / "images" / rec["image"]).convert("RGB"), dtype=np.uint8)
        boxes = np.asarray(rec["boxes"], dtype=np.float32).reshape(-1, 4)
        if self.train and random.random() < 0.5:  # brightness/contrast jitter; UI themes vary a lot
            a, b = random.uniform(0.7, 1.3), random.uniform(-30, 30)
            img = np.clip(img.astype(np.float32) * a + b, 0, 255).astype(np.uint8)
        if self.train and random.random() < 0.3:  # dark mode-ish inversion
            img = 255 - img
        x = torch.from_numpy(img).permute(2, 0, 1).float().div(255.0)
        return x, encode_targets(boxes)


def gaussian_radius(w: float, h: float) -> float:
    return max(0.0, min(w, h) / 6.0)


def encode_targets(boxes: np.ndarray, size: int = SIZE) -> dict[str, torch.Tensor]:
    g = size // STRIDE
    heat = np.zeros((g, g), np.float32)
    wh = np.zeros((2, g, g), np.float32)
    off = np.zeros((2, g, g), np.float32)
    mask = np.zeros((g, g), np.float32)
    ys, xs = np.mgrid[0:g, 0:g]
    for x1, y1, x2, y2 in boxes:
        cx, cy, w, h = (x1 + x2) / 2 / STRIDE, (y1 + y2) / 2 / STRIDE, (x2 - x1) / STRIDE, (y2 - y1) / STRIDE
        ix, iy = min(g - 1, int(cx)), min(g - 1, int(cy))
        sx, sy = max(0.8, w / 6.0), max(0.8, h / 6.0)  # anisotropic: UI boxes are often wide and short
        x0, x1_, y0, y1_ = max(0, ix - 3 * int(sx) - 1), min(g, ix + 3 * int(sx) + 2), max(0, iy - 3 * int(sy) - 1), min(g, iy + 3 * int(sy) + 2)
        patch = np.exp(-((xs[y0:y1_, x0:x1_] - ix) ** 2 / (2 * sx * sx) + (ys[y0:y1_, x0:x1_] - iy) ** 2 / (2 * sy * sy)))
        heat[y0:y1_, x0:x1_] = np.maximum(heat[y0:y1_, x0:x1_], patch)
        heat[iy, ix] = 1.0
        wh[:, iy, ix] = (math.log(max(w, 0.25)), math.log(max(h, 0.25)))
        off[:, iy, ix] = (cx - ix, cy - iy)
        mask[iy, ix] = 1.0
    return {"heat": torch.from_numpy(heat), "wh": torch.from_numpy(wh), "off": torch.from_numpy(off),
            "mask": torch.from_numpy(mask)}


# ---- model ----------------------------------------------------------------------------------------------------
def conv_bn(cin: int, cout: int, stride: int = 1, groups: int = 1) -> nn.Sequential:
    return nn.Sequential(nn.Conv2d(cin, cout, 3, stride, 1, groups=groups, bias=False), nn.BatchNorm2d(cout), nn.ReLU(inplace=True))


class Block(nn.Module):
    """Depthwise-separable residual block."""

    def __init__(self, c: int) -> None:
        super().__init__()
        self.dw = conv_bn(c, c, groups=c)
        self.pw = nn.Sequential(nn.Conv2d(c, c, 1, bias=False), nn.BatchNorm2d(c))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return F.relu(x + self.pw(self.dw(x)))


class Detector(nn.Module):
    """Stride-32 encoder, FPN-style top-down path back to stride 4, three heads (heatmap, log size, offset)."""

    def __init__(self, widths: tuple[int, ...] = (32, 64, 128, 192, 256), depth: tuple[int, ...] = (1, 2, 3, 4, 2)) -> None:
        super().__init__()
        self.stem = conv_bn(3, widths[0], stride=2)
        stages, cin = [], widths[0]
        for c, d in zip(widths, depth):
            stages.append(nn.Sequential(conv_bn(cin, c, stride=2), *[Block(c) for _ in range(d)]))
            cin = c
        self.stages = nn.ModuleList(stages)  # strides 4, 8, 16, 32, 64
        lat = 96
        self.lateral = nn.ModuleList(nn.Conv2d(c, lat, 1) for c in widths)
        self.smooth = conv_bn(lat, lat)
        self.heat = nn.Sequential(conv_bn(lat, lat), nn.Conv2d(lat, 1, 1))
        self.wh = nn.Sequential(conv_bn(lat, lat), nn.Conv2d(lat, 2, 1))
        self.off = nn.Sequential(conv_bn(lat, lat), nn.Conv2d(lat, 2, 1))
        nn.init.constant_(self.heat[-1].bias, -4.6)  # prior 0.01

    def forward(self, x: torch.Tensor) -> dict[str, torch.Tensor]:
        x = self.stem(x)
        feats = []
        for stage in self.stages:
            x = stage(x)
            feats.append(x)
        y = self.lateral[-1](feats[-1])
        for f, lat in zip(reversed(feats[:-1]), reversed(self.lateral[:-1])):
            y = F.interpolate(y, size=f.shape[-2:], mode="nearest") + lat(f)
        y = self.smooth(y)  # stride 4
        return {"heat": self.heat(y).squeeze(1), "wh": self.wh(y), "off": self.off(y)}


def focal_loss(logits: torch.Tensor, gt: torch.Tensor) -> torch.Tensor:
    p = torch.sigmoid(logits).clamp(1e-4, 1 - 1e-4)
    pos = gt.eq(1).float()
    neg = 1 - pos
    pos_loss = torch.log(p) * (1 - p) ** 2 * pos
    neg_loss = torch.log(1 - p) * p ** 2 * (1 - gt) ** 4 * neg
    return -(pos_loss.sum() + neg_loss.sum()) / pos.sum().clamp(min=1)


def losses(out: dict[str, torch.Tensor], tgt: dict[str, torch.Tensor]) -> dict[str, torch.Tensor]:
    m = tgt["mask"].unsqueeze(1)
    n = m.sum().clamp(min=1)
    return {"heat": focal_loss(out["heat"], tgt["heat"]),
            "wh": (F.l1_loss(out["wh"], tgt["wh"], reduction="none") * m).sum() / n * 0.5,
            "off": (F.l1_loss(out["off"], tgt["off"], reduction="none") * m).sum() / n}


@torch.no_grad()
def decode(out: dict[str, torch.Tensor], k: int = 200, thresh: float = 0.05) -> list[list[tuple[float, float, float, float, float]]]:
    """Per image: (x1, y1, x2, y2, score) in letterboxed pixels, top-k peaks above thresh."""
    heat = torch.sigmoid(out["heat"])
    peaks = (heat == F.max_pool2d(heat.unsqueeze(1), 3, 1, 1).squeeze(1)).float() * heat
    b, g, _ = heat.shape
    scores, idx = peaks.view(b, -1).topk(min(k, g * g))
    res = []
    for i in range(b):
        boxes = []
        for s, j in zip(scores[i].tolist(), idx[i].tolist()):
            if s < thresh:
                break
            iy, ix = divmod(j, g)
            w, h = out["wh"][i, :, iy, ix].exp().tolist()
            ox, oy = out["off"][i, :, iy, ix].tolist()
            cx, cy = (ix + ox) * STRIDE, (iy + oy) * STRIDE
            w, h = w * STRIDE, h * STRIDE
            boxes.append((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, s))
        res.append(boxes)
    return res


def iou(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def device() -> torch.device:
    return torch.device("mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu")


def stack_targets(batch: list[tuple[torch.Tensor, dict[str, torch.Tensor]]]) -> tuple[torch.Tensor, dict[str, torch.Tensor]]:
    xs = torch.stack([b[0] for b in batch])
    return xs, {k: torch.stack([b[1][k] for b in batch]) for k in batch[0][1]}


def evaluate(model: Detector, data: Path, limit: int, dev: torch.device) -> dict[str, float]:
    """Recall at IoU 0.5 of ground-truth boxes among the top-100 detections, and centre-hit recall (a GT box's
    centre falls inside some detection) — the latter is what candidate generation needs."""
    ds = BoxDataset(data, "dev", train=False)
    model.eval()
    hit50 = hitc = total = 0
    for i in range(min(limit, len(ds))):
        x, _ = ds[i]
        dets = decode(model(x.unsqueeze(0).to(dev)), k=100)[0]
        for gt in ds.recs[i]["boxes"]:
            total += 1
            hit50 += any(iou(gt, d[:4]) >= 0.5 for d in dets)
            cx, cy = (gt[0] + gt[2]) / 2, (gt[1] + gt[3]) / 2
            hitc += any(d[0] <= cx <= d[2] and d[1] <= cy <= d[3] for d in dets)
    model.train()
    return {"recall_iou50": hit50 / max(total, 1), "recall_center": hitc / max(total, 1), "gt_boxes": total}


def train(data: Path, epochs: int, batch: int, lr: float, workers: int) -> None:
    dev = device()
    model = Detector().to(dev)
    print(f"[detector] params {sum(p.numel() for p in model.parameters()) / 1e6:.2f}M on {dev}", flush=True)
    ds = BoxDataset(data, "train", train=True)
    loader = torch.utils.data.DataLoader(ds, batch_size=batch, shuffle=True, num_workers=workers,
                                         collate_fn=stack_targets, drop_last=True, persistent_workers=workers > 0)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    steps = epochs * len(loader)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=steps, pct_start=0.05)
    ckpt = data / "model.pt"
    step, t0 = 0, time.time()
    for epoch in range(epochs):
        for x, tgt in loader:
            x = x.to(dev, non_blocking=True)
            tgt = {k: v.to(dev, non_blocking=True) for k, v in tgt.items()}
            parts = losses(model(x), tgt)
            loss = sum(parts.values())
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            opt.step()
            sched.step()
            step += 1
            if step % 100 == 0:
                print(f"[detector] ep {epoch} step {step}/{steps} loss {loss.item():.3f} "
                      + " ".join(f"{k} {v.item():.3f}" for k, v in parts.items())
                      + f" {(time.time() - t0) / step:.2f}s/step", flush=True)
        torch.save({"model": model.state_dict(), "epoch": epoch}, ckpt)
        print(f"[detector] epoch {epoch} saved; dev {evaluate(model, data, 300, dev)}", flush=True)


def load(ckpt: Path) -> Detector:
    model = Detector()
    model.load_state_dict(torch.load(ckpt, map_location="cpu")["model"])
    return model.eval()


@torch.no_grad()
def detect(model: Detector, img: Image.Image, dev: torch.device | None = None, k: int = 200,
           thresh: float = 0.1) -> list[tuple[float, float, float, float, float]]:
    """Boxes in the original image's pixels."""
    dev = dev or next(model.parameters()).device
    box_img, scale = letterbox(img)
    x = torch.from_numpy(np.asarray(box_img, dtype=np.uint8)).permute(2, 0, 1).float().div(255.0).unsqueeze(0)
    return [(x1 / scale, y1 / scale, x2 / scale, y2 / scale, s) for x1, y1, x2, y2, s in decode(model(x.to(dev)), k, thresh)[0]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prep")
    p.add_argument("--pages", type=Path, default=Path("data/groundcua/pages"))
    p.add_argument("--raw", type=Path, default=Path("data/groundcua/raw"))
    p.add_argument("--out", type=Path, default=Path("data/detector"))
    p.add_argument("--workers", type=int, default=8)
    t = sub.add_parser("train")
    t.add_argument("--data", type=Path, default=Path("data/detector"))
    t.add_argument("--epochs", type=int, default=12)
    t.add_argument("--batch", type=int, default=16)
    t.add_argument("--lr", type=float, default=2e-3)
    t.add_argument("--workers", type=int, default=6)
    e = sub.add_parser("eval")
    e.add_argument("--data", type=Path, default=Path("data/detector"))
    e.add_argument("--ckpt", type=Path, default=Path("data/detector/model.pt"))
    e.add_argument("--limit", type=int, default=1000)
    args = ap.parse_args(argv)
    if args.cmd == "prep":
        prep(args.pages, args.raw, args.out, args.workers)
    elif args.cmd == "train":
        train(args.data, args.epochs, args.batch, args.lr, args.workers)
    else:
        dev = device()
        print(json.dumps(evaluate(load(args.ckpt).to(dev), args.data, args.limit, dev)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
