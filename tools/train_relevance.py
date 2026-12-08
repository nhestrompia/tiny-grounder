"""Fine-tune pretrained Ettin-17M with shared-encoder InfoNCE and export CPU ONNX."""

from __future__ import annotations

import argparse
import random
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from grounder_tool.relevance import (
    RELEVANCE_MAX_LENGTH,
    RELEVANCE_TOP_K,
    RelevanceCandidate,
    RelevanceQuery,
    relevance_passage,
)
from tools.relevance_data import CLAUDE_MODEL, SEED, candidate_key, read_json, source_manifest, write_json

MODEL_ID = "jhu-clsp/ettin-encoder-17m"
MODEL_REVISION = "987607455c61e7a5bbc85f7758e0512ea6d0ae4c"
BATCH_SIZE = 32
TEMPERATURE = 0.07


def load_labels(directory: Path, *, protocol: str = "v1") -> tuple[list[dict], list[dict]]:
    partitions: dict[str, list[dict]] = {"train": [], "validation": []}
    if protocol == "v2":
        from tools.label_relevance_v2 import WRITERS, label_manifest

        sources = label_manifest()
        writers = set(WRITERS)
    else:
        sources = {source: (split, urlsplit(source).hostname, page_id)
                   for source, (split, page_id) in source_manifest().items()}
        writers = {CLAUDE_MODEL}
    seen = set()
    for path in sorted(directory.glob("*.json")):
        page = read_json(path)
        split = page["split"]
        if (split not in partitions
                or sources.get(page["source"]) != (split, page["site"], page["page_id"])
                or page["model"] not in writers
                or page["page_id"] in seen):
            raise ValueError(f"Invalid site split or query writer in {path.name}.")
        seen.add(page["page_id"])
        pool = {item["id"]: item for item in page["pool"]}
        for row in page["queries"]:
            if row["id"] is None:
                if split != "validation" or row["negatives"]:
                    raise ValueError("Only validation may have absent queries.")
            elif row["id"] not in pool or not set(row["negatives"]) <= pool.keys() - {row["id"]}:
                raise ValueError(f"Unknown or conflicting candidate IDs in {path.name}.")
            elif protocol == "v2" and (
                len(set(row["negatives"])) != 2
                or any(candidate_key(pool[i]) == candidate_key(pool[row["id"]]) for i in row["negatives"])
            ):
                raise ValueError(f"V2 needs two distinct same-page hard negatives in {path.name}.")
        partitions[split].append(page)
    if len({p["site"] for p in partitions["train"]}) < 2 or not partitions["validation"]:
        raise ValueError("Training needs at least two training sites and a separate validation site.")
    if not any(row["id"] is None for page in partitions["validation"] for row in page["queries"]):
        raise ValueError("Validation needs absent queries.")
    if protocol == "v2" and {p["model"] for p in partitions["train"] if p["queries"]} != writers:
        raise ValueError("V2 training requires queries from both requested model families.")
    return partitions["train"], partitions["validation"]


def passage(item: dict) -> str:
    return relevance_passage(RelevanceCandidate(item["label"], item["role"], item["context"]))


def training_rows(pages: list[dict]) -> list[tuple[str, dict, list[dict]]]:
    rows = []
    for page in pages:
        pool = {item["id"]: item for item in page["pool"]}
        rows.extend((row["query"], pool[row["id"]], [pool[item] for item in row["negatives"]])
                    for row in page["queries"])
    return rows


def batches(rows: list, size: int, seed: int, epoch: int):
    indices = list(range(len(rows)))
    random.Random(seed + epoch).shuffle(indices)
    for start in range(0, len(indices), size):
        yield [rows[i] for i in indices[start:start + size]]


def contrastive_inputs(batch: list[tuple[str, dict, list[dict]]]) -> tuple[list[str], list[int], list[list[bool]]]:
    # Passages with the same label are not safe negatives, even on another page.
    items = list({passage(item): item for _, positive, hard in batch for item in (positive, *hard)}.items())
    index = {text: i for i, (text, _) in enumerate(items)}
    keys = [candidate_key(item) for _, item in items]
    targets = [index[passage(positive)] for _, positive, _ in batch]
    mask = [[i != target and key == keys[target] for i, key in enumerate(keys)] for target in targets]
    return [text for text, _ in items], targets, mask


def shortlist(query: str, pool: list[dict]) -> list[int]:
    scores = RelevanceQuery(query).score([(item["label"], item["context"]) for item in pool])
    return sorted(range(len(pool)), key=lambda i: (scores[i].tier, scores[i].bm25), reverse=True)[:RELEVANCE_TOP_K]


def encoder_from_checkpoint(model_path: Path):
    import torch
    from transformers import AutoModel

    class Encoder(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.model = AutoModel.from_pretrained(model_path, local_files_only=True, attn_implementation="eager")

        def forward(self, ids, mask):
            hidden = self.model(input_ids=ids, attention_mask=mask).last_hidden_state
            weights = mask.unsqueeze(-1).to(hidden.dtype)
            return torch.nn.functional.normalize((hidden * weights).sum(1) / weights.sum(1), dim=1)

    return Encoder()


def torch_tokenizer(path: Path, device: str):
    import torch
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(path))
    tok.enable_truncation(max_length=RELEVANCE_MAX_LENGTH)
    tok.enable_padding(pad_id=50283, pad_token="<pad>", length=RELEVANCE_MAX_LENGTH)

    def encode(texts):
        records = tok.encode_batch(texts)
        return (torch.tensor([r.ids for r in records], dtype=torch.long, device=device),
                torch.tensor([r.attention_mask for r in records], dtype=torch.long, device=device))

    return encode


def validation_mrr(model, encode, pages) -> float:
    import torch

    ranks = []
    model.eval()
    with torch.no_grad():
        for page in pages:
            pool = page["pool"]
            rows = [row for row in page["queries"] if row["style"] in {"paraphrase", "goal"}]
            orders = [shortlist(row["query"], pool) for row in rows]
            selected = sorted(set(i for order in orders for i in order))
            if not selected:
                continue
            loc = {index: i for i, index in enumerate(selected)}
            vectors = torch.cat([model(*encode([passage(pool[i]) for i in selected[start:start + 32]]))
                                 for start in range(0, len(selected), 32)])
            scores = (model(*encode([row["query"] for row in rows])) @ vectors.T).cpu().numpy()
            for row, order, values in zip(rows, orders, scores):
                ranked = sorted(order, key=lambda i: -values[loc[i]])
                ranks.append(next((1 / rank for rank, i in enumerate(ranked, 1) if pool[i]["id"] == row["id"]), 0))
    if not ranks:
        raise ValueError("Validation needs answerable nonliteral queries.")
    return sum(ranks) / len(ranks)


def calibration(samples: list[tuple[bool, float, float | None]]) -> dict:
    """Choose a threshold on validation only. Reward a hit in the top five and reject nulls."""
    positives = sum(present for present, _, _ in samples)
    negatives = len(samples) - positives
    if not positives or not negatives:
        raise ValueError("Calibration needs positive and absent queries.")
    thresholds = {1.001, *(score for _, score, _ in samples if -1.0 <= score <= 1.001),
                  *(hit for _, _, hit in samples if hit is not None)}
    scored = []
    for threshold in thresholds:
        hits = sum(present and hit is not None and hit >= threshold for present, _, hit in samples) / positives
        rejected = sum(not present and top < threshold for present, top, _ in samples) / negatives
        scored.append(((hits + rejected) / 2, threshold, hits, rejected))
    accuracy, threshold, hits, rejected = max(scored)
    return {"threshold": threshold, "balanced_accuracy": accuracy, "positive_recall5": hits,
            "absent_rejected": rejected, "positives": positives, "absent": negatives}


def calibrate(model_path: Path, tokenizer: Path, pages: list[dict]) -> dict:
    from grounder_tool.relevance_model import RelevanceEncoder

    model = RelevanceEncoder(model_path, tokenizer)
    samples = []
    for page in pages:
        pool = page["pool"]
        candidates = [RelevanceCandidate(item["label"], item["role"], item["context"]) for item in pool]
        for row in page["queries"]:
            if row["style"] == "literal":
                continue
            query = row["query"]
            ranked = model.score(query, candidates, shortlist(query, pool), (page["page_id"], 0))
            samples.append((row["id"] is not None, ranked[0][1] if ranked else -2.0,
                            next((score for i, score in ranked[:5] if pool[i]["id"] == row["id"]), None)))
    return calibration(samples)


def export(model, tokenizer_path: Path, directory: Path, validation: list[dict]) -> dict:
    import numpy as np
    import onnxruntime as ort
    import torch
    from onnxruntime.quantization import QuantType, quantize_dynamic

    directory.mkdir(parents=True, exist_ok=True)
    tokenizer = directory / "tokenizer.json"
    shutil.copyfile(tokenizer_path, tokenizer)
    model = model.to("cpu").eval()
    fp32 = directory / "model.fp32.onnx"
    int8 = directory / "model.int8.onnx"
    dummy = torch.arange(30, dtype=torch.long).reshape(3, 10)
    inputs = ("ids", "mask")
    with torch.inference_mode():
        torch.onnx.export(
            model, (dummy, torch.ones_like(dummy)), str(fp32), dynamo=False, opset_version=17,
            input_names=list(inputs), output_names=["scores"],
            dynamic_axes={name: {0: "batch", 1: "length"} for name in inputs} | {"scores": {0: "batch"}},
        )
    quantize_dynamic(str(fp32), str(int8), op_types_to_quantize=["MatMul", "Gather"], weight_type=QuantType.QInt8)
    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(fp32), sess_options=options, providers=["CPUExecutionProvider"])
    encode = torch_tokenizer(tokenizer, "cpu")
    ids, mask = encode(["go to general preferences", "button | Confirm | update account information", "dismiss"])
    with torch.inference_mode():
        expected = model(ids, mask).numpy()
    np.testing.assert_allclose(session.run(None, {"ids": ids.numpy(), "mask": mask.numpy()})[0],
                               expected, atol=3e-4, rtol=5e-4)
    result = {}
    for name, path in (("fp32", fp32), ("int8", int8)):
        result[name] = calibrate(path, tokenizer, validation)
        result[name]["bundle_bytes"] = path.stat().st_size + tokenizer.stat().st_size
    write_json(directory / "relevance.json", result["int8"])
    result["int8"]["bundle_bytes"] += (directory / "relevance.json").stat().st_size
    return result


def main():
    import torch
    from huggingface_hub import snapshot_download

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=Path("runs/relevance-finetune"))
    parser.add_argument("--protocol", choices=("v1", "v2"), default="v1")
    parser.add_argument("--checkpoint", type=Path, help="Local copy of the pinned pretrained Ettin checkpoint.")
    parser.add_argument("--device", choices=("mps", "cpu"), default="mps" if torch.backends.mps.is_available() else "cpu")
    parser.add_argument("--epochs", type=int, default=3)
    args = parser.parse_args()
    if args.epochs < 1:
        parser.error("--epochs must be positive")
    train, validation = load_labels(args.work / "labels", protocol=args.protocol)
    src = args.checkpoint or Path(snapshot_download(
        MODEL_ID, revision=MODEL_REVISION, local_files_only=True,
    ))
    torch.manual_seed(SEED)
    torch.set_num_threads(4)
    model = encoder_from_checkpoint(src).to(args.device)
    encode = torch_tokenizer(src / "tokenizer.json", args.device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=3e-5, weight_decay=0.01)
    rows = training_rows(train)
    history = []
    best = -1.0
    best_path = args.work / "best.pt"
    for epoch in range(args.epochs):
        model.train()
        loss_sum = 0.0
        for batch in batches(rows, BATCH_SIZE, SEED, epoch):
            passages, targets, mask = contrastive_inputs(batch)
            queries = model(*encode([query for query, _, _ in batch]))
            candidates = model(*encode(passages))
            logits = queries @ candidates.T / TEMPERATURE
            logits = logits.masked_fill(torch.tensor(mask, device=args.device), float("-inf"))
            loss = torch.nn.functional.cross_entropy(logits, torch.tensor(targets, device=args.device))
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            loss_sum += loss.detach().item() * len(batch)
        score = validation_mrr(model, encode, validation)
        entry = {"epoch": epoch + 1, "loss": loss_sum / len(rows), "validation_nonliteral_mrr": score}
        history.append(entry)
        print(entry, flush=True)
        if score > best:
            best = score
            torch.save({key: value.cpu() for key, value in model.state_dict().items()}, best_path)
    model.load_state_dict(torch.load(best_path, map_location="cpu", weights_only=True))
    exports = export(model, src / "tokenizer.json", args.work / "model", validation)
    write_json(args.work / "training.json", {"history": history, "selected_epoch": max(history, key=lambda e: e["validation_nonliteral_mrr"])["epoch"],
                                             "seed": SEED, "device": args.device, "checkpoint": MODEL_REVISION,
                                             "exports": exports})


if __name__ == "__main__":
    main()
