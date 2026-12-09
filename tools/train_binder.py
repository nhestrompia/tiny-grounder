"""Reproducible training, export, validation, and CPU benchmarking for binder v1."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import numpy as np

from grounder_tool.server.binder_render import binder_family, render_input, row_segment_token_types
from grounder_tool.server.model_binder import ModelBinder, STATE_TO_INDEX, softmax
from tools.binder_dataset import check_dataset_leakage, read_jsonl, validate_records

REPO = Path(__file__).resolve().parents[1]
DATASET_PATH = REPO / "runs" / "binder" / "dataset.jsonl"
MODEL_ROOT = REPO / "runs" / "binder" / "models"
INDEX_TO_STATE = {value: key for key, value in STATE_TO_INDEX.items()}
SOURCE_WEIGHTS = {
    ("synthetic", False): 1.0, ("synthetic", True): 1.0,
    ("llm", False): 1.0, ("llm", True): 1.0,
    ("silver", False): 1.0, ("silver", True): 1.0,
    ("teacher", False): 0.25, ("teacher", True): 0.5,
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_commit() -> str:
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def label_state(record: dict[str, Any]) -> str:
    label = record["label"]
    if label.get("abstain"):
        return "abstain"
    return "include" if label.get("include") else "exclude"


def collection_group(record: dict[str, Any]) -> str:
    group = str(record.get("group_id") or "")
    if record.get("source") in {"llm", "silver"}:
        return re.sub(r":[^:]+$", "", group)
    return group


def query_family(record: dict[str, Any]) -> str:
    if record.get("area") != "shop_search" or not record.get("url"):
        return ""
    query = parse_qs(urlparse(str(record["url"])).query).get("q", [""])[0]
    return re.sub(r"\s+", " ", query).strip().casefold()


def stable_fraction(seed: int, text: str) -> float:
    digest = hashlib.sha256(f"{seed}:{text}".encode("utf-8")).hexdigest()
    return int(digest[:12], 16) / float(0xFFFFFFFFFFFF)


def groups_by_key(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[collection_group(record)].append(record)
    return dict(groups)


def stratum(record: dict[str, Any]) -> str:
    source = str(record.get("source") or "unknown")
    if source == "synthetic":
        return "synthetic:" + str(record.get("near_miss_type") or record.get("family") or "plain")
    if source in {"llm", "silver"}:
        return source + ":" + str(record.get("area") or "unknown")
    return "teacher:" + str(record.get("family") or "unknown")


def forced_validation_groups(records: list[dict[str, Any]], seed: int) -> set[str]:
    forced = set()
    queries = set()
    for record in records:
        group = collection_group(record)
        if record.get("source") == "llm" and record.get("area") == "shop_category_filter":
            forced.add(group)
        family = query_family(record)
        if family:
            queries.add(family)
    held_queries = {query for query in queries if stable_fraction(seed, "query:" + query) < 0.10}
    for record in records:
        if query_family(record) in held_queries:
            forced.add(collection_group(record))
    return forced


def stratified_validation_groups(records: list[dict[str, Any]], seed: int, fraction: float) -> set[str]:
    groups = groups_by_key(records)
    forced = forced_validation_groups(records, seed)
    by_stratum: dict[str, list[str]] = defaultdict(list)
    for group, rows in groups.items():
        by_stratum[stratum(rows[0])].append(group)
    validation = set(forced)
    for key in sorted(by_stratum):
        candidates = sorted(by_stratum[key], key=lambda group: stable_fraction(seed, "group:" + group))
        wanted = max(1, round(len(candidates) * fraction)) if len(candidates) > 1 else 0
        validation.update(group for group in candidates[:wanted] if group not in validation)
    train_count = len(groups) - len(validation)
    if train_count < len(by_stratum):
        raise ValueError("validation split leaves too few training groups")
    return validation


def split_records(records: list[dict[str, Any]], seed: int, fraction: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    validation_groups = stratified_validation_groups(records, seed, fraction)
    train, validation = [], []
    for record in records:
        (validation if collection_group(record) in validation_groups else train).append(record)
    summary = {
        "method": "collection-group split; whole shop_category_filter area and hash-held search query families in validation",
        "seed": seed, "requested_fraction": fraction,
        "train_records": len(train), "validation_records": len(validation),
        "train_groups": len({collection_group(row) for row in train}),
        "validation_groups": len({collection_group(row) for row in validation}),
        "validation_group_ids": sorted(validation_groups),
    }
    return train, validation, summary


def source_weight(record: dict[str, Any], catalog_v2_weight: float = 1.0, llm_catalog_weight: float = 1.0,
                   silver_weight: float = 1.0) -> float:
    include = bool(record["label"].get("include"))
    weight = SOURCE_WEIGHTS.get((str(record.get("source")), include), 1.0)
    if record.get("source") == "teacher" and str(record.get("family")) == "364" and not include:
        weight *= 0.5
    if record.get("source") == "synthetic" and not include and record.get("near_miss_type"):
        weight *= 3.0
    if record.get("family") == "synthetic:catalog_v2":
        weight *= catalog_v2_weight
    if record.get("source") == "llm" and str(record.get("area") or "").startswith("shop_"):
        weight *= llm_catalog_weight
    if record.get("source") == "silver":
        weight *= silver_weight
    return weight


def class_weights(records: list[dict[str, Any]]) -> dict[str, float]:
    counts = Counter(label_state(record) for record in records)
    total = sum(counts.values())
    weights = {name: total / (len(counts) * max(counts.get(name, 1), 1)) for name in counts}
    mean = sum(weights.values()) / len(weights)
    return {name: min(3.0, weight / mean) for name, weight in weights.items()}


def sample_weights(records: list[dict[str, Any]], catalog_v2_weight: float = 1.0,
                   llm_catalog_weight: float = 1.0, silver_weight: float = 1.0) -> list[float]:
    weights = class_weights(records)
    out = [source_weight(record, catalog_v2_weight, llm_catalog_weight, silver_weight) * weights[label_state(record)] for record in records]
    mean = sum(out) / len(out)
    return [weight / mean for weight in out]


def reason_codes(records: list[dict[str, Any]]) -> list[str]:
    return sorted({str(record["label"].get("reason_code") or "unknown") for record in records})


def torch_modules():
    import torch
    from torch.utils.data import DataLoader, Dataset
    return torch, DataLoader, Dataset


def encode_records(records: list[dict[str, Any]], tokenizer: Any, max_length: int) -> list[dict[str, Any]]:
    texts = [render_input(record) for record in records]
    encoded = tokenizer(texts, truncation=True, max_length=max_length, padding=False)
    features = []
    sep_id = tokenizer.convert_tokens_to_ids("[SEP]")
    token_type_rows = encoded.get("token_type_ids") or [[0] * len(ids) for ids in encoded["input_ids"]]
    for index in range(len(records)):
        feature = {"input_ids": encoded["input_ids"][index], "attention_mask": encoded["attention_mask"][index],
                   "token_type_ids": token_type_rows[index]}
        feature["token_type_ids"] = row_segment_token_types(feature["input_ids"], sep_id)
        features.append(feature)
    return features


def train_scratch_tokenizer(records: list[dict[str, Any]], vocab_size: int, min_frequency: int):
    """Train a leakage-safe WordPiece tokenizer only on already-split training rows."""
    from tokenizers import Tokenizer, models, normalizers, pre_tokenizers, processors, trainers
    from transformers import PreTrainedTokenizerFast
    specials = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]"]
    backend = Tokenizer(models.WordPiece(unk_token="[UNK]"))
    backend.normalizer = normalizers.Sequence([normalizers.NFD(), normalizers.Lowercase(), normalizers.StripAccents()])
    backend.pre_tokenizer = pre_tokenizers.Whitespace()
    trainer = trainers.WordPieceTrainer(vocab_size=vocab_size, min_frequency=min_frequency, special_tokens=specials,
                                        continuing_subword_prefix="##", show_progress=False)
    backend.train_from_iterator((render_input(record) for record in records), trainer=trainer)
    cls_id = backend.token_to_id("[CLS]")
    sep_id = backend.token_to_id("[SEP]")
    backend.post_processor = processors.TemplateProcessing(
        single="[CLS] $A [SEP]", pair="[CLS] $A [SEP] $B:1 [SEP]:1",
        special_tokens=[("[CLS]", cls_id), ("[SEP]", sep_id)],
    )
    tokenizer = PreTrainedTokenizerFast(tokenizer_object=backend)
    tokenizer.pad_token, tokenizer.unk_token, tokenizer.cls_token = "[PAD]", "[UNK]", "[CLS]"
    tokenizer.sep_token, tokenizer.mask_token = "[SEP]", "[MASK]"
    return tokenizer


def scratch_bert_config(vocab_size: int, max_length: int):
    from transformers import BertConfig
    return BertConfig(
        vocab_size=vocab_size, hidden_size=128, num_hidden_layers=2, num_attention_heads=2,
        intermediate_size=512, max_position_embeddings=max_length, type_vocab_size=2, pad_token_id=0,
    )


def make_dataset_class():
    torch, _loader, dataset_base = torch_modules()

    class RowDataset(dataset_base):
        def __init__(self, records: list[dict[str, Any]], features: list[dict[str, Any]], reasons: list[str], weights: list[float]) -> None:
            self.records, self.features, self.weights = records, features, weights
            self.reason_index = {name: index for index, name in enumerate(reasons)}

        def __len__(self) -> int:
            return len(self.records)

        def __getitem__(self, index: int) -> dict[str, Any]:
            record = self.records[index]
            return {
                **self.features[index],
                "state_label": STATE_TO_INDEX[label_state(record)],
                "reason_label": self.reason_index[str(record["label"].get("reason_code") or "unknown")],
                "sample_weight": float(self.weights[index]),
                "group_key": str(record.get("group_id") or collection_group(record)),
            }

    return RowDataset


def collate(batch: list[dict[str, Any]], pad_id: int) -> dict[str, Any]:
    torch, _loader, _dataset = torch_modules()
    width = max(len(item["input_ids"]) for item in batch)
    input_ids = torch.full((len(batch), width), pad_id, dtype=torch.long)
    attention = torch.zeros((len(batch), width), dtype=torch.long)
    token_types = torch.zeros((len(batch), width), dtype=torch.long)
    for row, item in enumerate(batch):
        length = len(item["input_ids"])
        input_ids[row, :length] = torch.tensor(item["input_ids"], dtype=torch.long)
        attention[row, :length] = torch.tensor(item["attention_mask"], dtype=torch.long)
        token_types[row, :length] = torch.tensor(item.get("token_type_ids") or [0] * length, dtype=torch.long)
    return {
        "input_ids": input_ids, "attention_mask": attention, "token_type_ids": token_types,
        "state_label": torch.tensor([item["state_label"] for item in batch], dtype=torch.long),
        "reason_label": torch.tensor([item["reason_label"] for item in batch], dtype=torch.long),
        "sample_weight": torch.tensor([item["sample_weight"] for item in batch], dtype=torch.float32),
        "group_keys": [str(item["group_key"]) for item in batch],
    }


def make_model(model_name: str, reason_count: int, dropout: float, scratch_config: Any | None = None, attention: str = "sdpa"):
    torch, _loader, _dataset = torch_modules()
    from transformers import AutoModel, BertModel

    class BinderCrossEncoder(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            if scratch_config is None:
                self.encoder = AutoModel.from_pretrained(model_name, attn_implementation=attention)
            else:
                scratch_config._attn_implementation = attention
                self.encoder = BertModel(scratch_config)
            hidden = int(self.encoder.config.hidden_size)
            self.dropout = torch.nn.Dropout(dropout)
            self.state_head = torch.nn.Linear(hidden, len(STATE_TO_INDEX))
            self.reason_head = torch.nn.Linear(hidden, reason_count)

        def forward(self, input_ids, attention_mask, token_type_ids):
            output = self.encoder(input_ids=input_ids, attention_mask=attention_mask,
                                  token_type_ids=token_type_ids, return_dict=True)
            pooled = self.dropout(output.last_hidden_state[:, 0])
            return {"state_logits": self.state_head(pooled), "reason_logits": self.reason_head(pooled)}

    return BinderCrossEncoder()


def move_batch(batch: dict[str, Any], device: Any) -> dict[str, Any]:
    torch, _loader, _dataset = torch_modules()
    return {key: value.to(device) if torch.is_tensor(value) else value for key, value in batch.items()}


def group_ranking_loss(include_logits: Any, labels: Any, groups: list[str], margin: float) -> Any:
    torch, _loader, _dataset = torch_modules()
    import torch.nn.functional as F
    positive_index = STATE_TO_INDEX["include"]
    negative_index = STATE_TO_INDEX["exclude"]
    terms = []
    for group in sorted(set(groups)):
        indices = torch.tensor([i for i, item in enumerate(groups) if item == group], device=include_logits.device)
        if len(indices) < 2:
            continue
        group_logits = include_logits.index_select(0, indices)
        group_labels = labels.index_select(0, indices)
        pos = group_logits[group_labels == positive_index]
        neg = group_logits[group_labels == negative_index]
        if len(pos) and len(neg):
            terms.append(F.softplus(float(margin) - (pos[:, None] - neg[None, :])).mean())
    if not terms:
        return include_logits.sum() * 0.0
    return torch.stack(terms).mean()



def include_binary_loss(state_logits: Any, labels: Any, sample_weight: Any, positive_weight: float) -> Any:
    torch, _loader, _dataset = torch_modules()
    import torch.nn.functional as F
    include_index = STATE_TO_INDEX["include"]
    exclude_index = STATE_TO_INDEX["exclude"]
    mask = labels != STATE_TO_INDEX["abstain"]
    if not bool(mask.any()):
        return state_logits.sum() * 0.0
    binary_logits = (state_logits[:, include_index] - state_logits[:, exclude_index])[mask]
    targets = (labels[mask] == include_index).float()
    weights = sample_weight[mask]
    pos_weight = torch.tensor(float(positive_weight), device=state_logits.device)
    return F.binary_cross_entropy_with_logits(binary_logits, targets, weight=weights, pos_weight=pos_weight)

def loss_for_batch(model: Any, batch: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    torch, _loader, _dataset = torch_modules()
    import torch.nn.functional as F
    outputs = model(batch["input_ids"], batch["attention_mask"], batch["token_type_ids"])
    state_loss = F.cross_entropy(outputs["state_logits"], batch["state_label"], reduction="none")
    reason_loss = F.cross_entropy(outputs["reason_logits"], batch["reason_label"], reduction="none")
    classification = ((state_loss + 0.3 * reason_loss) * batch["sample_weight"]).mean()
    include_logits = outputs["state_logits"][:, STATE_TO_INDEX["include"]]
    ranking = group_ranking_loss(include_logits, batch["state_label"], batch.get("group_keys") or [], getattr(model, "ranking_margin", 1.0))
    binary = include_binary_loss(outputs["state_logits"], batch["state_label"], batch["sample_weight"],
                                 getattr(model, "include_positive_weight", 1.0))
    loss = (classification + float(getattr(model, "include_loss_weight", 0.7)) * binary
            + float(getattr(model, "ranking_loss_weight", 0.4)) * ranking)
    return loss, outputs


def run_epoch(model: Any, loader: Any, device: Any, optimizer: Any | None, scheduler: Any | None) -> dict[str, Any]:
    torch, _loader, _dataset = torch_modules()
    training = optimizer is not None
    model.train() if training else model.eval()
    total_loss, total_rows = 0.0, 0
    state_logits, reason_logits, state_labels, reason_labels = [], [], [], []
    context = torch.enable_grad() if training else torch.no_grad()
    with context:
        for raw in loader:
            batch = move_batch(raw, device)
            loss, outputs = loss_for_batch(model, batch)
            if training:
                optimizer.zero_grad(set_to_none=True)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                scheduler.step()
            rows = len(batch["state_label"])
            total_loss += float(loss.detach().cpu()) * rows
            total_rows += rows
            state_logits.append(outputs["state_logits"].detach().cpu().numpy())
            reason_logits.append(outputs["reason_logits"].detach().cpu().numpy())
            state_labels.append(batch["state_label"].detach().cpu().numpy())
            reason_labels.append(batch["reason_label"].detach().cpu().numpy())
    return {
        "loss": total_loss / max(total_rows, 1),
        "state_logits": np.concatenate(state_logits), "reason_logits": np.concatenate(reason_logits),
        "state_labels": np.concatenate(state_labels), "reason_labels": np.concatenate(reason_labels),
    }


def binary_prf(labels: np.ndarray, predictions: np.ndarray) -> dict[str, float]:
    positive = labels == STATE_TO_INDEX["include"]
    predicted = predictions == STATE_TO_INDEX["include"]
    tp = int(np.sum(positive & predicted))
    fp = int(np.sum(~positive & predicted))
    fn = int(np.sum(positive & ~predicted))
    precision = tp / max(tp + fp, 1)
    recall = tp / max(tp + fn, 1)
    return {"precision": precision, "recall": recall, "f1": 2 * precision * recall / max(precision + recall, 1e-12),
            "tp": tp, "fp": fp, "fn": fn}


def calibration_error(labels: np.ndarray, predictions: np.ndarray, confidence: np.ndarray, bins: int = 10) -> float:
    correct = (labels == predictions).astype(float)
    if len(labels) == 0:
        return 0.0
    ece = 0.0
    for index in range(bins):
        lo, hi = index / bins, (index + 1) / bins
        mask = (confidence >= lo) & (confidence < hi if index + 1 < bins else confidence <= hi)
        if np.any(mask):
            ece += float(np.sum(mask)) / len(labels) * abs(float(np.mean(confidence[mask])) - float(np.mean(correct[mask])))
    return ece


def classification_metrics(result: dict[str, Any], temperature: float = 1.0) -> dict[str, Any]:
    labels = result["state_labels"]
    predictions = np.argmax(result["state_logits"], axis=1)
    probabilities = softmax(result["state_logits"], temperature)
    confidence = probabilities[np.arange(len(labels)), predictions]
    include = binary_prf(labels, predictions)
    reason_accuracy = float(np.mean(np.argmax(result["reason_logits"], axis=1) == result["reason_labels"]))
    return {
        "row_accuracy": float(np.mean(labels == predictions)),
        "include_precision": include["precision"], "include_recall": include["recall"], "include_f1": include["f1"],
        "abstain_rate": float(np.mean(predictions == STATE_TO_INDEX["abstain"])),
        "true_abstain_rate": float(np.mean(labels == STATE_TO_INDEX["abstain"])),
        "reason_accuracy": reason_accuracy, "ece": calibration_error(labels, predictions, confidence),
    }


def best_temperature(logits: np.ndarray, labels: np.ndarray) -> float:
    best_temp, best_loss = 1.0, float("inf")
    for temp in np.linspace(0.5, 5.0, 91):
        probabilities = softmax(logits, float(temp))
        loss = -float(np.mean(np.log(np.maximum(probabilities[np.arange(len(labels)), labels], 1e-12))))
        if loss < best_loss:
            best_temp, best_loss = float(temp), loss
    return best_temp


def selective_metrics(logits: np.ndarray, labels: np.ndarray, temperature: float, threshold: float,
                      uncertainty_floor: float = 0.34) -> dict[str, float]:
    probabilities = softmax(logits, temperature)
    predictions = np.argmax(logits, axis=1)
    confidence = probabilities[np.arange(len(labels)), predictions]
    include = probabilities[:, STATE_TO_INDEX["include"]] >= threshold
    positive = labels == STATE_TO_INDEX["include"]
    tp, fp, fn = int(np.sum(include & positive)), int(np.sum(include & ~positive)), int(np.sum(~include & positive))
    precision, recall = tp / max(tp + fp, 1), tp / max(tp + fn, 1)
    weak_positive = (predictions == STATE_TO_INDEX["include"]) & ~include
    abstain = ~include & ((predictions == STATE_TO_INDEX["abstain"]) | weak_positive | (confidence < uncertainty_floor))
    return {"precision": precision, "recall": recall, "f1": 2 * precision * recall / max(precision + recall, 1e-12),
            "abstain_rate": float(np.mean(abstain)), "include_predictions": int(np.sum(include))}


def select_confidence_threshold(logits: np.ndarray, labels: np.ndarray, temperature: float,
                                min_precision: float = 0.0) -> dict[str, Any]:
    rows = []
    for threshold in np.linspace(0.20, 0.80, 61):
        rows.append({"threshold": round(float(threshold), 4), **selective_metrics(logits, labels, temperature, float(threshold))})
    eligible = [row for row in rows if row["precision"] >= min_precision] or rows
    best = max(eligible, key=lambda row: (row["f1"], row["precision"], -row["abstain_rate"]))
    return {"selected": best, "curve": rows, "minimum_include_precision": min_precision}


def select_family_thresholds(logits: np.ndarray, labels: np.ndarray, temperature: float,
                             records: list[dict[str, Any]], min_precision: float) -> dict[str, Any]:
    global_report = select_confidence_threshold(logits, labels, temperature, min_precision)
    by_family: dict[str, list[int]] = defaultdict(list)
    for index, record in enumerate(records):
        family = binder_family(record.get("goal"), record.get("collection"))
        by_family[family].append(index)
    reports = {}
    for family, indices in sorted(by_family.items()):
        if len(indices) < 30:
            continue
        picked = np.array(indices, dtype=int)
        reports[family] = select_confidence_threshold(logits[picked], labels[picked], temperature, min_precision)
    thresholds = {family: report["selected"]["threshold"] for family, report in reports.items()}
    return {"global": global_report, "families": reports, "family_thresholds": thresholds}


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch, _loader, _dataset = torch_modules()
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def select_device(name: str) -> Any:
    torch, _loader, _dataset = torch_modules()
    if name == "auto":
        return torch.device("mps") if torch.backends.mps.is_available() else torch.device("cpu")
    return torch.device(name)


def group_batch_indices(records: list[dict[str, Any]], batch_size: int, seed: int, shuffle: bool) -> list[list[int]]:
    grouped: dict[str, list[int]] = defaultdict(list)
    for index, record in enumerate(records):
        grouped[collection_group(record)].append(index)
    groups = list(grouped.values())
    rng = random.Random(seed)
    if shuffle:
        rng.shuffle(groups)
    batches, current = [], []
    for indices in groups:
        for index in indices:
            current.append(index)
            if len(current) >= batch_size:
                batches.append(current)
                current = []
    if current:
        batches.append(current)
    if shuffle:
        rng.shuffle(batches)
    return batches


def make_loader(records: list[dict[str, Any]], features: list[dict[str, Any]], reasons: list[str], weights: list[float], batch_size: int, shuffle: bool, pad_id: int):
    torch, data_loader, _dataset_base = torch_modules()
    dataset_class = make_dataset_class()
    dataset = dataset_class(records, features, reasons, weights)
    if shuffle:
        batches = group_batch_indices(records, batch_size, 20261207, True)
        return data_loader(dataset, batch_sampler=batches, collate_fn=lambda batch: collate(batch, pad_id))
    return data_loader(dataset, batch_size=batch_size, shuffle=False, collate_fn=lambda batch: collate(batch, pad_id))


def scheduler_factory(optimizer: Any, steps: int, warmup: int):
    torch, _loader, _dataset = torch_modules()

    def rate(step: int) -> float:
        if step < warmup:
            return (step + 1) / max(warmup, 1)
        progress = (step - warmup) / max(steps - warmup, 1)
        return max(0.05, 1.0 - progress)

    return torch.optim.lr_scheduler.LambdaLR(optimizer, rate)


def validation_curve_row(epoch: int, train: dict[str, Any], validation: dict[str, Any]) -> dict[str, Any]:
    metrics = classification_metrics(validation)
    return {"epoch": epoch, "train_loss": train["loss"], "validation_loss": validation["loss"],
            "validation_include_f1": metrics["include_f1"], "validation_accuracy": metrics["row_accuracy"],
            "validation_abstain_rate": metrics["abstain_rate"], "validation_reason_accuracy": metrics["reason_accuracy"]}


def train_model(args: argparse.Namespace, train: list[dict[str, Any]], validation: list[dict[str, Any]], reasons: list[str], out: Path) -> tuple[Any, Any, list[dict[str, Any]]]:
    torch, _loader, _dataset = torch_modules()
    from transformers import AutoTokenizer
    device = select_device(args.device)
    if args.scratch:
        tokenizer = train_scratch_tokenizer(train, args.scratch_vocab_size, args.scratch_min_frequency)
        scratch_config = scratch_bert_config(len(tokenizer), args.max_length)
    else:
        tokenizer = AutoTokenizer.from_pretrained(args.model_name)
        scratch_config = None
    model = make_model(args.model_name, len(reasons), args.dropout, scratch_config=scratch_config,
                   attention=args.attention_implementation).to(device)
    model.ranking_loss_weight = args.ranking_loss_weight
    model.ranking_margin = args.ranking_margin
    model.include_loss_weight = args.include_loss_weight
    model.include_positive_weight = args.include_positive_weight
    train_features = encode_records(train, tokenizer, args.max_length)
    validation_features = encode_records(validation, tokenizer, args.max_length)
    pad_id = int(tokenizer.pad_token_id or 0)
    train_loader = make_loader(train, train_features, reasons,
                               sample_weights(train, args.catalog_v2_weight, args.llm_catalog_weight, args.silver_weight),
                               args.batch_size, True, pad_id)
    validation_loader = make_loader(validation, validation_features, reasons, [1.0] * len(validation), args.batch_size, False, pad_id)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.learning_rate, weight_decay=args.weight_decay)
    steps = max(len(train_loader) * args.epochs, 1)
    scheduler = scheduler_factory(optimizer, steps, max(1, int(steps * args.warmup_fraction)))
    best = {"f1": -1.0, "epoch": 0}
    curve = []
    for epoch in range(1, args.epochs + 1):
        train_result = run_epoch(model, train_loader, device, optimizer, scheduler)
        validation_result = run_epoch(model, validation_loader, device, None, None)
        row = validation_curve_row(epoch, train_result, validation_result)
        curve.append(row)
        print(json.dumps({"epoch": row}), flush=True)
        if row["validation_include_f1"] > best["f1"]:
            best = {"f1": row["validation_include_f1"], "epoch": epoch}
            torch.save({"model_state": model.state_dict(), "epoch": epoch, "config": {key: value for key, value in vars(args).items() if key != "func"}}, out / "checkpoint-best.pt")
    checkpoint = torch.load(out / "checkpoint-best.pt", map_location=device, weights_only=False)
    model.load_state_dict(checkpoint["model_state"])
    return model, tokenizer, curve


def write_split(out: Path, summary: dict[str, Any]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "validation-split.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def export_onnx(model: Any, tokenizer: Any, out: Path, max_length: int) -> Path:
    torch, _loader, _dataset = torch_modules()
    model = model.cpu().eval()
    encoded = tokenizer(["goal: export probe [SEP] row key: r1 | title: probe"], return_tensors="pt",
                       truncation=True, max_length=max_length, padding="max_length")
    token_types = encoded.get("token_type_ids")
    if token_types is None:
        token_types = torch.zeros_like(encoded["input_ids"])
    inputs = (encoded["input_ids"], encoded["attention_mask"], token_types)
    path = out / "model.onnx"
    with torch.no_grad():
        torch.onnx.export(
            model, inputs, str(path), input_names=["input_ids", "attention_mask", "token_type_ids"],
            output_names=["state_logits", "reason_logits"], opset_version=18, dynamo=False,
            dynamic_axes={"input_ids": {0: "batch", 1: "sequence"}, "attention_mask": {0: "batch", 1: "sequence"},
                          "token_type_ids": {0: "batch", 1: "sequence"}, "state_logits": {0: "batch"},
                          "reason_logits": {0: "batch"}},
        )
    return path


def quantize_onnx(fp32_path: Path) -> Path:
    from onnxruntime.quantization import QuantType, quantize_dynamic
    out = fp32_path.with_name("model-int8.onnx")
    quantize_dynamic(str(fp32_path), str(out), weight_type=QuantType.QInt8)
    return out


def save_runtime_files(tokenizer: Any, out: Path, args: argparse.Namespace, reasons: list[str], temperature: float,
                       family_thresholds: dict[str, float] | None = None) -> None:
    backend = getattr(tokenizer, "backend_tokenizer", tokenizer)
    if hasattr(backend, "no_padding"):
        backend.no_padding()
    if hasattr(backend, "no_truncation"):
        backend.no_truncation()
    tokenizer.save_pretrained(out)
    config = {
        "format_version": 1, "base_model": args.model_name, "pretrained": not bool(getattr(args, "scratch", False)),
        "max_length": args.max_length,
        "state_labels": [INDEX_TO_STATE[index] for index in sorted(INDEX_TO_STATE)], "reason_codes": reasons,
        "temperature": temperature, "confidence_threshold": args.confidence_threshold,
        "include_threshold": float(getattr(args, "include_threshold", args.confidence_threshold)),
        "family_thresholds": family_thresholds or {},
        "onnx_model": "model-int8.onnx", "renderer": "grounder_tool.server.binder_render.render_input",
    }
    if getattr(args, "scratch", False):
        config["scratch"] = {"architecture": "bert_l2_h128_random_init", "vocab_size": len(tokenizer),
                             "tokenizer": "wordpiece_train_split_only"}
    (out / "binder-config.json").write_text(json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def latency_percentiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    pick = lambda q: ordered[min(len(ordered) - 1, int(q * (len(ordered) - 1)))]
    return {"mean_ms": sum(values) / len(values), "p50_ms": pick(0.5), "p90_ms": pick(0.9), "min_ms": ordered[0], "max_ms": ordered[-1]}


def benchmark_batch(texts: list[str], binder: ModelBinder, size: int, repeats: int) -> dict[str, Any]:
    batch = texts[:size]
    binder.predict_texts(batch) if hasattr(binder, "predict_texts") else binder._run(binder.encode(batch))
    timings = []
    for _repeat in range(repeats):
        start = time.perf_counter()
        encoded = binder.encode(batch)
        binder._run(encoded)
        timings.append((time.perf_counter() - start) * 1000)
    return {"rows": size, **latency_percentiles(timings)}


def benchmark_model(model_dir: Path, texts: list[str], repeats: int) -> dict[str, Any]:
    binder = ModelBinder(model_dir)
    rows = [benchmark_batch(texts, binder, size, repeats) for size in (1, 8, 32, 128, 256)]
    sizes = {path.name: path.stat().st_size for path in (model_dir / "model.onnx", model_dir / "model-int8.onnx") if path.exists()}
    return {"batch_latency": rows, "model_bytes": sizes, "provider": "CPUExecutionProvider", "repeats": repeats}


def validation_summary(result: dict[str, Any], validation: list[dict[str, Any]]) -> dict[str, Any]:
    by_source: dict[str, dict[str, list[int]]] = defaultdict(lambda: {"labels": [], "predictions": []})
    predictions = np.argmax(result["state_logits"], axis=1)
    for index, record in enumerate(validation):
        key = str(record.get("source"))
        by_source[key]["labels"].append(int(result["state_labels"][index]))
        by_source[key]["predictions"].append(int(predictions[index]))
    slices = {}
    for source, values in sorted(by_source.items()):
        labels = np.array(values["labels"], dtype=int)
        preds = np.array(values["predictions"], dtype=int)
        slices[source] = binary_prf(labels, preds)
        slices[source]["rows"] = len(labels)
        slices[source]["accuracy"] = float(np.mean(labels == preds))
    return {"overall": classification_metrics(result), "by_source": slices}


def write_metrics(out: Path, args: argparse.Namespace, dataset: Path, split: dict[str, Any], curve: list[dict[str, Any]], validation: dict[str, Any], benchmark: dict[str, Any]) -> None:
    payload = {
        "config": {**{key: value for key, value in vars(args).items() if key != "func"}, "dataset_sha256": sha256_file(dataset), "git_commit": git_commit()},
        "split": {key: value for key, value in split.items() if key != "validation_group_ids"},
        "validation_curve": curve, "validation": validation, "benchmark": benchmark,
    }
    (out / "training-metrics.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_checked_records(path: Path) -> list[dict[str, Any]]:
    records = read_jsonl(path)
    validate_records(records)
    check_dataset_leakage(records)
    if not records:
        raise ValueError(f"no binder training records in {path}")
    return records


def train_command(args: argparse.Namespace) -> int:
    seed_everything(args.seed)
    records = load_checked_records(Path(args.dataset))
    train, validation, split = split_records(records, args.seed, args.validation_fraction)
    reasons = reason_codes(records)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_split(out, split)
    model, tokenizer, curve = train_model(args, train, validation, reasons, out)
    device = select_device(args.device)
    validation_features = encode_records(validation, tokenizer, args.max_length)
    loader = make_loader(validation, validation_features, reasons, [1.0] * len(validation), args.batch_size, False, int(tokenizer.pad_token_id or 0))
    result = run_epoch(model, loader, device, None, None)
    temperature = best_temperature(result["state_logits"], result["state_labels"])
    final = validation_summary(result, validation)
    final["temperature"] = temperature
    final["calibrated"] = classification_metrics(result, temperature)
    threshold_report = select_family_thresholds(result["state_logits"], result["state_labels"], temperature,
                                                validation, args.minimum_include_precision)
    final["selective_validation"] = threshold_report
    args.include_threshold = float(threshold_report["global"]["selected"]["threshold"])
    if args.confidence_threshold <= 0:
        args.confidence_threshold = 0.34
    fp32 = export_onnx(model, tokenizer, out, args.max_length)
    quantize_onnx(fp32)
    save_runtime_files(tokenizer, out, args, reasons, temperature, threshold_report["family_thresholds"])
    texts = [render_input(record) for record in random.Random(args.seed).sample(records, min(256, len(records)))]
    benchmark = benchmark_model(out, texts, args.benchmark_repeats)
    write_metrics(out, args, Path(args.dataset), split, curve, final, benchmark)
    print(json.dumps({"out": str(out), "validation": final["overall"], "calibrated": final["calibrated"],
                      "latency_256_ms": benchmark["batch_latency"][-1], "model_bytes": benchmark["model_bytes"]}, indent=2))
    return 0


def tune_threshold_file(model_dir: Path, report: dict[str, Any]) -> None:
    config_path = model_dir / "binder-config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    selected = report.get("global", report)["selected"]
    config["include_threshold"] = selected["threshold"]
    config["family_thresholds"] = report.get("family_thresholds") or config.get("family_thresholds") or {}
    config_path.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    metrics_path = model_dir / "training-metrics.json"
    if metrics_path.exists():
        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        metrics.setdefault("validation", {})["selective_validation"] = report
        metrics.setdefault("config", {})["confidence_threshold"] = selected["threshold"]
        metrics.setdefault("config", {})["family_thresholds"] = config["family_thresholds"]
        metrics_path.write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def probe_command(args: argparse.Namespace) -> int:
    """Export an untrained candidate encoder head and measure its CPU cost."""
    seed_everything(args.seed)
    from transformers import AutoTokenizer
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tokenizer = AutoTokenizer.from_pretrained(args.model_name)
    model = make_model(args.model_name, 2, args.dropout)
    export_onnx(model, tokenizer, out, args.max_length)
    quantize_onnx(out / "model.onnx")
    runtime_args = argparse.Namespace(model_name=args.model_name, max_length=args.max_length, confidence_threshold=0.55)
    save_runtime_files(tokenizer, out, runtime_args, ["exclude_or_error", "constraint_satisfied"], 1.0)
    records = read_jsonl(Path(args.dataset))
    texts = [render_input(record) for record in random.Random(args.seed).sample(records, min(256, len(records)))]
    result = benchmark_model(out, texts, args.repeats)
    result["architecture_probe"] = "untrained_encoder_head_latency_only"
    (out / "latency-probe.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out), "latency_256_ms": result["batch_latency"][-1], "model_bytes": result["model_bytes"]}, indent=2))
    return 0



def onnx_validation_logits(model_dir: Path, records: list[dict[str, Any]], batch_size: int = 64) -> tuple[np.ndarray, np.ndarray, float]:
    binder = ModelBinder(model_dir)
    state_parts = []
    for start in range(0, len(records), batch_size):
        chunk = records[start:start + batch_size]
        texts = [render_input(record) for record in chunk]
        state, _reason = binder._run(binder.encode(texts))
        state_parts.append(np.asarray(state))
    state_logits = np.concatenate(state_parts, axis=0) if state_parts else np.zeros((0, 3))
    labels = np.array([STATE_TO_INDEX[label_state(record)] for record in records], dtype=int)
    return state_logits, labels, float(binder.temperature)

def threshold_command(args: argparse.Namespace) -> int:
    seed_everything(args.seed)
    model_dir = Path(args.model_dir)
    config = json.loads((model_dir / "binder-config.json").read_text(encoding="utf-8"))
    records = load_checked_records(Path(args.dataset))
    _train, validation, _split = split_records(records, args.seed, args.validation_fraction)
    state_logits, state_labels, temperature = onnx_validation_logits(model_dir, validation, args.batch_size)
    report = select_family_thresholds(state_logits, state_labels, temperature,
                                      validation, args.minimum_include_precision)
    tune_threshold_file(model_dir, report)
    print(json.dumps({"model_dir": str(model_dir), "selected": report["global"]["selected"],
                      "family_thresholds": report["family_thresholds"]}, indent=2))
    return 0


def load_trained_pytorch_model(model_dir: Path) -> tuple[Any, Any, dict[str, Any], dict[str, Any]]:
    config = json.loads((model_dir / "binder-config.json").read_text(encoding="utf-8"))
    checkpoint = torch_modules()[0].load(model_dir / "checkpoint-best.pt", map_location="cpu", weights_only=False)
    train_config = checkpoint.get("config") or {}
    if train_config.get("scratch"):
        from transformers import PreTrainedTokenizerFast
        tokenizer = PreTrainedTokenizerFast.from_pretrained(str(model_dir))
        scratch_config = scratch_bert_config(len(tokenizer), int(config["max_length"]))
    else:
        from transformers import AutoTokenizer
        tokenizer = AutoTokenizer.from_pretrained(str(config["base_model"]))
        scratch_config = None
    attention = str(train_config.get("attention_implementation") or "eager")
    model = make_model(str(config["base_model"]), len(config["reason_codes"]), 0.0, scratch_config=scratch_config,
                       attention=attention)
    model.load_state_dict(checkpoint["model_state"])
    return model.cpu().eval(), tokenizer, config, train_config


def parity_command(args: argparse.Namespace) -> int:
    seed_everything(args.seed)
    model_dir = Path(args.model_dir)
    model, tokenizer, config, _train_config = load_trained_pytorch_model(model_dir)
    records = load_checked_records(Path(args.dataset))
    _train, validation, _split = split_records(records, args.seed, args.validation_fraction)
    sample = random.Random(args.seed).sample(validation, min(args.rows, len(validation)))
    features = encode_records(sample, tokenizer, int(config["max_length"]))
    loader = make_loader(sample, features, list(config["reason_codes"]), [1.0] * len(sample),
                         len(sample), False, int(tokenizer.pad_token_id or 0))
    batch = next(iter(loader))
    torch, _loader, _dataset = torch_modules()
    with torch.no_grad():
        reference = model(batch["input_ids"], batch["attention_mask"], batch["token_type_ids"])["state_logits"].numpy()
    binder = ModelBinder(model_dir)
    texts = [render_input(record) for record in sample]
    exported, _reason = binder._run(binder.encode(texts))
    delta = np.abs(reference - exported)
    agreement = float(np.mean(np.argmax(reference, axis=1) == np.argmax(exported, axis=1)))
    payload = {"rows": len(sample), "mean_abs_diff": float(delta.mean()), "max_abs_diff": float(delta.max()),
               "argmax_agreement": agreement}
    print(json.dumps({"model_dir": str(model_dir), "parity": payload}, indent=2))
    return 0


def benchmark_command(args: argparse.Namespace) -> int:
    records = read_jsonl(Path(args.dataset))
    texts = [render_input(record) for record in random.Random(args.seed).sample(records, min(256, len(records)))]
    result = benchmark_model(Path(args.model_dir), texts, args.repeats)
    print(json.dumps(result, indent=2))
    return 0


def split_command(args: argparse.Namespace) -> int:
    records = load_checked_records(Path(args.dataset))
    train, validation, summary = split_records(records, args.seed, args.validation_fraction)
    summary["label_counts"] = {
        "train": dict(Counter(label_state(row) for row in train)),
        "validation": dict(Counter(label_state(row) for row in validation)),
    }
    print(json.dumps(summary, indent=2))
    return 0


def add_train_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dataset", default=str(DATASET_PATH))
    parser.add_argument("--out", default=str(MODEL_ROOT / "binder-v1"))
    parser.add_argument("--model-name", default="google/bert_uncased_L-2_H-128_A-2")
    parser.add_argument("--scratch", action="store_true", help="random-initialize BERT-L2/H128 and train the tokenizer on train-split rows only")
    parser.add_argument("--scratch-vocab-size", type=int, default=16000)
    parser.add_argument("--scratch-min-frequency", type=int, default=2)
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--validation-fraction", type=float, default=0.15)
    parser.add_argument("--max-length", type=int, default=384)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--learning-rate", type=float, default=5e-5)
    parser.add_argument("--weight-decay", type=float, default=0.01)
    parser.add_argument("--dropout", type=float, default=0.1)
    parser.add_argument("--attention-implementation", default="sdpa", choices=["sdpa", "eager"])
    parser.add_argument("--warmup-fraction", type=float, default=0.06)
    parser.add_argument("--confidence-threshold", type=float, default=0.0, help="selective-confidence floor; 0 tunes it on validation")
    parser.add_argument("--minimum-include-precision", type=float, default=0.5)
    parser.add_argument("--ranking-loss-weight", type=float, default=0.4)
    parser.add_argument("--ranking-margin", type=float, default=1.0)
    parser.add_argument("--include-loss-weight", type=float, default=0.7)
    parser.add_argument("--include-positive-weight", type=float, default=1.0)
    parser.add_argument("--catalog-v2-weight", type=float, default=1.0)
    parser.add_argument("--llm-catalog-weight", type=float, default=1.0)
    parser.add_argument("--silver-weight", type=float, default=1.2)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--benchmark-repeats", type=int, default=5)


def add_split_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("split")
    parser.add_argument("--dataset", default=str(DATASET_PATH))
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--validation-fraction", type=float, default=0.15)
    parser.set_defaults(func=split_command)


def add_benchmark_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("benchmark")
    parser.add_argument("--model-dir", default=str(MODEL_ROOT / "binder-v1"))
    parser.add_argument("--dataset", default=str(DATASET_PATH))
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--repeats", type=int, default=7)
    parser.set_defaults(func=benchmark_command)


def add_parity_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("parity")
    parser.add_argument("--model-dir", required=True)
    parser.add_argument("--dataset", default=str(DATASET_PATH))
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--validation-fraction", type=float, default=0.15)
    parser.add_argument("--rows", type=int, default=64)
    parser.set_defaults(func=parity_command)


def add_threshold_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("tune-threshold")
    parser.add_argument("--model-dir", default=str(MODEL_ROOT / "binder-v1"))
    parser.add_argument("--dataset", default=str(DATASET_PATH))
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--validation-fraction", type=float, default=0.15)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--dropout", type=float, default=0.1)
    parser.add_argument("--minimum-include-precision", type=float, default=0.5)
    parser.set_defaults(func=threshold_command)


def add_probe_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("probe-latency")
    parser.add_argument("--model-name", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--dataset", default=str(DATASET_PATH))
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--max-length", type=int, default=384)
    parser.add_argument("--dropout", type=float, default=0.1)
    parser.add_argument("--repeats", type=int, default=3)
    parser.set_defaults(func=probe_command)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    train_parser = sub.add_parser("train")
    add_train_arguments(train_parser)
    train_parser.set_defaults(func=train_command)
    add_split_parser(sub)
    add_benchmark_parser(sub)
    add_parity_parser(sub)
    add_threshold_parser(sub)
    add_probe_parser(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
