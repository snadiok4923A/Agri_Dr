"""Train KRISIVEDA Neural Retriever V1 from random initialisation.

    # smoke test: 2 steps, gradient/CUDA/checkpoint round-trip assertions
    python training/neural_v1/train.py --smoke

    # full experiment (30 epochs max, early stopping on validation MRR)
    python training/neural_v1/train.py

Only the training split drives gradients. Validation is used exclusively for
checkpoint selection; the test split is not touched here.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import platform
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch
from torch.utils.data import DataLoader

BASE_DIR = Path(__file__).resolve().parents[2]  # .../KRISIVEDA-ML/chatbot
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from training.neural_v1.dataset import (  # noqa: E402
    ChunkCorpus,
    QADataset,
    collate_queries,
    collate_train,
    encode_corpus,
    load_jsonl,
    verify_split_integrity,
)
from training.neural_v1.loss import multi_positive_infonce  # noqa: E402
from training.neural_v1.model import DualEncoder, ModelConfig, count_trainable_parameters  # noqa: E402
from training.neural_v1.tokenizer import HashingTokenizer  # noqa: E402

DEFAULT_CONFIG = BASE_DIR / "training" / "neural_v1" / "config.json"


# --------------------------------------------------------------------------- #
# Utilities
# --------------------------------------------------------------------------- #
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Logger:
    """Append to training.log and echo to stdout."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")

    def __call__(self, message: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        print(line, flush=True)
        if self.path:
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def resolve_device(preference: str) -> torch.device:
    if preference == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA requested in config but torch.cuda.is_available() is False")
    return torch.device(preference if preference == "cuda" else "cpu")


def load_config(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


# --------------------------------------------------------------------------- #
# Retrieval metrics (shared with the evaluation script)
# --------------------------------------------------------------------------- #
def _metric_block(scores: np.ndarray, indices: list[int], targets: np.ndarray, pages: list[tuple[str, int]], ks: list[int]) -> dict:
    """Recall@k, MRR on exact chunk id, plus the same on the source page."""
    subset = scores[indices]
    subset_targets = targets[indices]
    order = np.argsort(-subset, axis=1, kind="stable")

    exact_ranks = np.empty(len(indices), dtype=np.int64)
    page_ranks = np.empty(len(indices), dtype=np.int64)
    page_ok = np.zeros(len(indices), dtype=bool)

    for row in range(len(indices)):
        ranked = order[row]
        hit = np.flatnonzero(ranked == subset_targets[row])
        exact_ranks[row] = int(hit[0]) + 1 if len(hit) else len(ranked) + 1

        target_page = pages[int(subset_targets[row])]
        page_hits = np.flatnonzero(
            np.array([pages[int(c)] == target_page for c in ranked])
        )
        if len(page_hits):
            page_ranks[row] = int(page_hits[0]) + 1
            page_ok[row] = True
        else:  # pragma: no cover - the target page always contains its chunk
            page_ranks[row] = len(ranked) + 1

    metrics = {"samples": len(indices)}
    for k in ks:
        metrics[f"recall@{k}"] = round(float((exact_ranks <= k).mean()), 4)
        metrics[f"page_recall@{k}"] = round(float((page_ranks <= k).mean()), 4)
    metrics["mrr"] = round(float((1.0 / exact_ranks).mean()), 4)
    metrics["page_mrr"] = round(float((1.0 / page_ranks).mean()), 4)
    metrics["median_rank"] = int(np.median(exact_ranks))
    metrics["mean_rank"] = round(float(exact_ranks.mean()), 3)
    return metrics


def retrieval_metrics(
    scores: torch.Tensor | np.ndarray,
    examples,
    corpus: ChunkCorpus,
    ks: list[int] | tuple[int, ...] = (1, 3, 5, 10),
    min_group_size: int = 4,
) -> dict:
    """Overall, per-language and per-intent retrieval metrics."""
    scores_np = scores.detach().cpu().numpy() if isinstance(scores, torch.Tensor) else scores
    ks = list(ks)
    targets = np.array([example.target_index for example in examples])
    pages = corpus.page_keys
    all_indices = list(range(len(examples)))

    result = {"overall": _metric_block(scores_np, all_indices, targets, pages, ks)}

    by_language: dict[str, dict] = {}
    for language in sorted({example.language for example in examples}):
        indices = [i for i, example in enumerate(examples) if example.language == language]
        by_language[language] = _metric_block(scores_np, indices, targets, pages, ks)
    result["by_language"] = by_language

    by_intent: dict[str, dict] = {}
    small: list[str] = []
    for intent in sorted({example.intent for example in examples}):
        indices = [i for i, example in enumerate(examples) if example.intent == intent]
        if len(indices) < min_group_size:
            small.append(intent)
            by_intent[intent] = {
                "samples": len(indices),
                "insufficient_samples": True,
                "note": f"fewer than {min_group_size} samples; metrics are not meaningful",
            }
            continue
        by_intent[intent] = _metric_block(scores_np, indices, targets, pages, ks)
    result["by_intent"] = by_intent
    result["intents_with_insufficient_samples"] = small
    return result


def evaluate_split(
    model: DualEncoder,
    dataset: QADataset,
    corpus: ChunkCorpus,
    device: torch.device,
    ks: list[int],
    batch_size: int = 64,
) -> tuple[dict, torch.Tensor]:
    """Embed all queries, score against the full corpus, return metrics + scores."""
    model.eval()
    with torch.no_grad():
        chunk_embeddings = encode_corpus(model, corpus, device=device)
        query_embeddings = []
        for start in range(0, len(dataset), batch_size):
            batch = dataset.examples[start : start + batch_size]
            ids, mask, _ = collate_queries(batch, device=str(device))
            query_embeddings.append(model(ids, mask))
        query_embeddings = torch.cat(query_embeddings, dim=0)
        scores = query_embeddings @ chunk_embeddings.T
    return retrieval_metrics(scores, dataset.examples, corpus, ks=ks), scores


# --------------------------------------------------------------------------- #
# Artifact helpers
# --------------------------------------------------------------------------- #
def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def write_svg_line_chart(
    path: Path,
    series: list[tuple[str, list[float]]],
    title: str,
    y_label: str,
    x_label: str = "epoch",
    width: int = 720,
    height: int = 400,
) -> None:
    """Minimal dependency-free SVG line chart (matplotlib is not installed)."""
    pad_left, pad_right, pad_top, pad_bottom = 70, 20, 50, 50
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    colours = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd"]
    all_y = [v for _, values in series for v in values] or [0.0]
    y_min, y_max = min(all_y), max(all_y)
    if math.isclose(y_min, y_max):
        y_min, y_max = y_min - 0.5, y_max + 0.5
    max_x = max(len(values) for _, values in series) or 1

    def sx(x: float) -> float:
        return pad_left + (x / max(1, max_x - 1)) * plot_w

    def sy(y: float) -> float:
        return pad_top + plot_h - ((y - y_min) / (y_max - y_min)) * plot_h

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Segoe UI, Arial, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{pad_left}" y="28" font-size="16" font-weight="600" fill="#222">{title}</text>',
        f'<line x1="{pad_left}" y1="{pad_top + plot_h}" x2="{pad_left + plot_w}" '
        f'y2="{pad_top + plot_h}" stroke="#888"/>',
        f'<line x1="{pad_left}" y1="{pad_top}" x2="{pad_left}" y2="{pad_top + plot_h}" stroke="#888"/>',
    ]
    for tick in range(5):
        value = y_min + (y_max - y_min) * tick / 4
        y = sy(value)
        parts.append(
            f'<line x1="{pad_left}" y1="{y:.1f}" x2="{pad_left + plot_w}" y2="{y:.1f}" '
            f'stroke="#eee"/>'
        )
        parts.append(
            f'<text x="{pad_left - 8}" y="{y + 4:.1f}" font-size="11" fill="#555" '
            f'text-anchor="end">{value:.3f}</text>'
        )
    parts.append(
        f'<text x="{pad_left + plot_w / 2}" y="{height - 12}" font-size="12" fill="#555" '
        f'text-anchor="middle">{x_label}</text>'
    )
    parts.append(
        f'<text x="16" y="{pad_top + plot_h / 2}" font-size="12" fill="#555" '
        f'transform="rotate(-90 16 {pad_top + plot_h / 2})" text-anchor="middle">{y_label}</text>'
    )
    for index, (label, values) in enumerate(series):
        colour = colours[index % len(colours)]
        points = " ".join(f"{sx(i):.1f},{sy(v):.1f}" for i, v in enumerate(values))
        if points:
            parts.append(f'<polyline points="{points}" fill="none" stroke="{colour}" stroke-width="2"/>')
        for i, v in enumerate(values):
            parts.append(f'<circle cx="{sx(i):.1f}" cy="{sy(v):.1f}" r="2.5" fill="{colour}"/>')
        legend_y = pad_top + 14 + index * 18
        parts.append(f'<rect x="{pad_left + plot_w - 150}" y="{legend_y - 9}" width="10" height="10" fill="{colour}"/>')
        parts.append(
            f'<text x="{pad_left + plot_w - 134}" y="{legend_y}" font-size="11" fill="#333">{label}</text>'
        )
    parts.append("</svg>")
    path.write_text("\n".join(parts), encoding="utf-8", newline="\n")


def checkpoint_payload(
    model: DualEncoder,
    optimizer: torch.optim.Optimizer,
    config: dict,
    tokenizer: HashingTokenizer,
    epoch: int,
    metrics: dict,
    seed: int,
) -> dict:
    return {
        "format": "krisiveda-neural-retriever-v1",
        "model_state_dict": model.state_dict(),
        "optimizer_state_dict": optimizer.state_dict(),
        "epoch": epoch,
        "model_config": model.config.to_dict(),
        "tokenizer": tokenizer.config(),
        "config": config,
        "metrics": metrics,
        "seed": seed,
        "parameter_count": count_trainable_parameters(model),
        "torch_version": torch.__version__,
    }


def load_checkpoint(path: Path, device: torch.device) -> tuple[DualEncoder, dict]:
    payload = torch.load(path, map_location=device, weights_only=False)
    model_config = payload["model_config"]
    model = DualEncoder(
        ModelConfig(
            num_buckets=int(model_config["num_buckets"]),
            embedding_dim=int(model_config["embedding_dim"]),
            hidden_dim=int(model_config["hidden_dim"]),
            dropout=float(model_config["dropout"]),
            padding_idx=int(model_config["padding_idx"]),
        )
    )
    model.load_state_dict(payload["model_state_dict"])
    model.to(device)
    return model, payload


# --------------------------------------------------------------------------- #
# Data assembly
# --------------------------------------------------------------------------- #
def build_data(config: dict, device: torch.device, log: Logger):
    data_cfg = config["data"]
    splits = {
        "train": load_jsonl(BASE_DIR / data_cfg["train"]),
        "validation": load_jsonl(BASE_DIR / data_cfg["validation"]),
        "test": load_jsonl(BASE_DIR / data_cfg["test"]),
    }
    chunk_rows = load_jsonl(BASE_DIR / data_cfg["chunks"])
    chunk_ids = [row["chunk_id"] for row in chunk_rows]

    integrity = verify_split_integrity(splits, chunk_ids)
    log(
        "split integrity: "
        + ("OK" if integrity["ok"] else "FAILED -> " + "; ".join(integrity["problems"]))
    )
    if not integrity["ok"]:
        raise SystemExit("refusing to train on inconsistent splits")

    tokenizer_cfg = config["tokenizer"]
    tokenizer = HashingTokenizer(
        ngram_range=tuple(tokenizer_cfg["ngram_range"]),
        num_buckets=int(tokenizer_cfg["num_buckets"]),
        max_tokens=int(tokenizer_cfg["max_chunk_tokens"]),
    )
    corpus = ChunkCorpus(chunk_rows, tokenizer)

    query_cap = int(tokenizer_cfg["max_query_tokens"])
    train_ds = QADataset(splits["train"], corpus, tokenizer, split="train", max_query_tokens=query_cap)
    validation_ds = QADataset(
        splits["validation"], corpus, tokenizer, split="validation",
        with_positives=False, max_query_tokens=query_cap,
    )
    test_ds = QADataset(
        splits["test"], corpus, tokenizer, split="test",
        with_positives=False, max_query_tokens=query_cap,
    )

    positives = [len(ex.positive_indices) for ex in train_ds.examples]
    log(
        f"corpus: {len(corpus)} chunks / {len(set(corpus.page_keys))} pages | "
        f"train {len(train_ds)} | validation {len(validation_ds)} | test {len(test_ds)}"
    )
    log(
        f"known positives per training query: min {min(positives)} max {max(positives)} "
        f"mean {sum(positives) / len(positives):.2f}"
    )
    return {
        "splits": splits,
        "integrity": integrity,
        "tokenizer": tokenizer,
        "corpus": corpus,
        "train": train_ds,
        "validation": validation_ds,
        "test": test_ds,
    }


# --------------------------------------------------------------------------- #
# Smoke test
# --------------------------------------------------------------------------- #
def run_smoke_test(config: dict, data: dict, device: torch.device, log: Logger) -> int:
    log(f"smoke test on {device} ({torch.cuda.get_device_name(0) if device.type == 'cuda' else 'cpu'})")
    set_seed(int(config["seed"]))
    model = DualEncoder(
        ModelConfig(
            num_buckets=int(config["tokenizer"]["num_buckets"]),
            embedding_dim=int(config["model"]["embedding_dim"]),
            hidden_dim=int(config["model"]["hidden_dim"]),
            dropout=float(config["model"]["dropout"]),
        )
    ).to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=float(config["training"]["learning_rate"]),
        weight_decay=float(config["training"]["weight_decay"]),
    )

    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats()

    batch = data["train"].examples[:8]
    ids, mask, positive_mask = collate_train(batch, len(data["corpus"]), device=str(device))
    start = time.perf_counter()
    queries = model(ids, mask)
    chunks = encode_corpus(model, data["corpus"], device=str(device), batch_size=64, gradients=True)
    out = multi_positive_infonce(queries, chunks, positive_mask, temperature=float(config["training"]["temperature"]))
    out.loss.backward()
    grad_norms = [p.grad.norm().item() for p in model.parameters() if p.grad is not None]
    torch.nn.utils.clip_grad_norm_(model.parameters(), float(config["training"]["grad_clip"]))
    optimizer.step()
    elapsed = time.perf_counter() - start

    checks = {
        "loss_is_finite": math.isfinite(float(out.loss.detach())),
        "loss_positive": float(out.loss.detach()) > 0.0,
        "gradients_present": len(grad_norms) > 0,
        "gradients_finite": all(math.isfinite(g) for g in grad_norms),
        "query_embeddings_unit_norm": bool(
            torch.allclose(queries.norm(dim=-1), torch.ones(queries.shape[0], device=device), atol=1e-4)
        ),
        "chunk_embeddings_unit_norm": bool(
            torch.allclose(chunks.norm(dim=-1), torch.ones(chunks.shape[0], device=device), atol=1e-4)
        ),
        "cuda_used": device.type != "cuda" or queries.is_cuda,
    }

    # Checkpoint round-trip.
    ckpt_path = Path(BASE_DIR) / "models" / "neural_retriever_v1" / "_smoke_test.pt"
    ckpt_path.parent.mkdir(parents=True, exist_ok=True)
    metrics = {"overall": {"mrr": 0.0}}
    torch.save(
        checkpoint_payload(model, optimizer, config, data["tokenizer"], 0, metrics, int(config["seed"])),
        ckpt_path,
    )
    reloaded, _payload = load_checkpoint(ckpt_path, device)
    reloaded.eval()
    with torch.no_grad():
        before = model.eval()(ids, mask)
        after = reloaded(ids, mask)
    checks["checkpoint_roundtrip_identical"] = bool(torch.allclose(before, after, atol=1e-6))
    checks["checkpoint_reloadable"] = True
    ckpt_path.unlink(missing_ok=True)

    peak_mb = torch.cuda.max_memory_allocated() / 1024**2 if device.type == "cuda" else 0.0

    log(
        f"smoke step: loss {float(out.loss.detach()):.4f} "
        f"(q->c {float(out.query_to_chunk):.4f}, c->q {float(out.chunk_to_query):.4f}), "
        f"{len(positive_mask[0].nonzero())} positives in row 0, {elapsed:.2f}s"
    )
    log(f"smoke peak GPU memory: {peak_mb:.1f} MB")
    for name, passed in checks.items():
        log(f"  [{'PASS' if passed else 'FAIL'}] {name}")
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        log(f"SMOKE TEST FAILED: {failed}")
        return 1
    log("smoke test PASSED (loss, gradients, CUDA, checkpoint save/load)")
    return 0


# --------------------------------------------------------------------------- #
# Training
# --------------------------------------------------------------------------- #
def run_training(config: dict, data: dict, device: torch.device, log: Logger) -> dict:
    out_dir = Path(BASE_DIR) / config["output_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    seed = int(config["seed"])
    set_seed(seed)

    tokenizer_cfg = config["tokenizer"]
    model_cfg = config["model"]
    training_cfg = config["training"]

    model = DualEncoder(
        ModelConfig(
            num_buckets=int(tokenizer_cfg["num_buckets"]),
            embedding_dim=int(model_cfg["embedding_dim"]),
            hidden_dim=int(model_cfg["hidden_dim"]),
            dropout=float(model_cfg["dropout"]),
            padding_idx=0,
        )
    ).to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=float(training_cfg["learning_rate"]),
        weight_decay=float(training_cfg["weight_decay"]),
    )

    params = model.parameter_breakdown()
    log(
        f"model: shared dual encoder, {params['total_trainable']:,} trainable parameters "
        f"(embedding {params['embedding']:,}, linear_1 {params['linear_1']:,}, "
        f"layer_norm {params['layer_norm']:,}, linear_2 {params['linear_2']:,})"
    )
    log(f"device: {device} | torch {torch.__version__} | cuda {torch.version.cuda}")

    batch_size = int(training_cfg["batch_size"])
    epochs = int(training_cfg["max_epochs"])
    temperature = float(training_cfg["temperature"])
    grad_clip = float(training_cfg["grad_clip"])
    patience = int(training_cfg["early_stopping_patience"])
    ks = list(training_cfg["eval_k"])

    generator = torch.Generator().manual_seed(int(training_cfg["shuffle_seed"]))
    corpus = data["corpus"]
    train_examples = data["train"].examples

    history: list[dict] = []
    best_mrr = -1.0
    best_epoch = 0
    patience_used = 0

    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats()
    training_start = time.perf_counter()

    for epoch in range(1, epochs + 1):
        model.train()
        epoch_start = time.perf_counter()
        permutation = torch.randperm(len(train_examples), generator=generator).tolist()
        losses: list[float] = []
        q2c: list[float] = []
        c2q: list[float] = []

        for start in range(0, len(permutation), batch_size):
            batch = [train_examples[i] for i in permutation[start : start + batch_size]]
            if len(batch) < 2:
                continue
            ids, mask, positive_mask = collate_train(batch, len(corpus), device=str(device))
            optimizer.zero_grad(set_to_none=True)
            queries = model(ids, mask)
            chunks = encode_corpus(model, corpus, device=str(device), batch_size=128, gradients=True)
            out = multi_positive_infonce(queries, chunks, positive_mask, temperature=temperature)
            out.loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), grad_clip)
            optimizer.step()
            losses.append(float(out.loss.detach()))
            q2c.append(float(out.query_to_chunk))
            c2q.append(float(out.chunk_to_query))

        train_loss = sum(losses) / max(1, len(losses))
        validation, _scores = evaluate_split(
            model, data["validation"], corpus, device, ks=ks
        )
        epoch_seconds = time.perf_counter() - epoch_start
        monitor = validation["overall"]["mrr"]
        improved = monitor > best_mrr

        if improved:
            best_mrr = monitor
            best_epoch = epoch
            patience_used = 0
            torch.save(
                checkpoint_payload(model, optimizer, config, data["tokenizer"], epoch, validation, seed),
                out_dir / "best.pt",
            )
        else:
            patience_used += 1

        torch.save(
            checkpoint_payload(model, optimizer, config, data["tokenizer"], epoch, validation, seed),
            out_dir / "last.pt",
        )

        peak_mb = torch.cuda.max_memory_allocated() / 1024**2 if device.type == "cuda" else 0.0
        record = {
            "epoch": epoch,
            "train_loss": round(train_loss, 6),
            "train_loss_q2c": round(sum(q2c) / max(1, len(q2c)), 6),
            "train_loss_c2q": round(sum(c2q) / max(1, len(c2q)), 6),
            "validation_mrr": validation["overall"]["mrr"],
            "validation_recall@1": validation["overall"]["recall@1"],
            "validation_recall@3": validation["overall"]["recall@3"],
            "validation_recall@5": validation["overall"]["recall@5"],
            "validation_recall@10": validation["overall"]["recall@10"],
            "validation_page_mrr": validation["overall"]["page_mrr"],
            "epoch_seconds": round(epoch_seconds, 2),
            "peak_gpu_mb": round(peak_mb, 1),
            "is_best": improved,
            "patience_used": patience_used,
        }
        history.append(record)
        log(
            f"epoch {epoch:2d}/{epochs} | loss {train_loss:.4f} | val MRR {monitor:.4f} "
            f"| R@1 {validation['overall']['recall@1']:.3f} | R@10 {validation['overall']['recall@10']:.3f} "
            f"| {epoch_seconds:.1f}s | peak {peak_mb:.0f} MB"
            + (" | best" if improved else "")
        )

        if patience_used >= patience:
            log(f"early stopping at epoch {epoch} (no validation MRR improvement for {patience} epochs)")
            break

    total_seconds = time.perf_counter() - training_start
    peak_gpu_mb = torch.cuda.max_memory_allocated() / 1024**2 if device.type == "cuda" else 0.0

    # History artifacts.
    fieldnames = list(history[0].keys())
    with (out_dir / "training_history.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(history)
    write_json(out_dir / "training_history.json", {"history": history})

    write_svg_line_chart(
        out_dir / "training_loss.svg",
        [("train loss", [row["train_loss"] for row in history])],
        "KRISIVEDA Neural Retriever V1 - training loss",
        "loss",
    )
    write_svg_line_chart(
        out_dir / "validation_metrics.svg",
        [
            ("val MRR", [row["validation_mrr"] for row in history]),
            ("val R@1", [row["validation_recall@1"] for row in history]),
            ("val R@10", [row["validation_recall@10"] for row in history]),
        ],
        "KRISIVEDA Neural Retriever V1 - validation retrieval",
        "score",
    )

    # Config actually used, and metadata.
    training_config = dict(config)
    training_config["resolved"] = {
        "device": str(device),
        "torch_version": torch.__version__,
        "cuda_version": torch.version.cuda,
        "gpu_name": torch.cuda.get_device_name(0) if device.type == "cuda" else None,
        "python_version": platform.python_version(),
        "base_dir": str(BASE_DIR),
        "epochs_completed": len(history),
        "best_epoch": best_epoch,
    }
    write_json(out_dir / "training_config.json", training_config)

    tokenizer_stats = data["tokenizer"].stats([c["text"] for c in corpus.rows])
    query_stats = data["tokenizer"].stats(
        [row["question"] for row in data["splits"]["train"]]
    )
    metadata = {
        "experiment": config["experiment"],
        "created_at_utc": now_iso(),
        "dataset": {
            "train_samples": len(data["train"]),
            "validation_samples": len(data["validation"]),
            "test_samples": len(data["test"]),
            "corpus_chunks": len(corpus),
            "corpus_pages": len(set(corpus.page_keys)),
            "train_groups": len({example.target_index for example in data["train"].examples}),
        },
        "tokenizer": {**data["tokenizer"].config(), "corpus_stats": tokenizer_stats, "train_query_stats": query_stats},
        "model": {**model.config.to_dict(), "parameter_breakdown": params},
        "training": {
            "epochs_completed": len(history),
            "best_epoch": best_epoch,
            "best_validation_mrr": best_mrr,
            "final_train_loss": history[-1]["train_loss"],
            "total_seconds": round(total_seconds, 2),
            "mean_epoch_seconds": round(sum(r["epoch_seconds"] for r in history) / len(history), 2),
            "peak_gpu_memory_mb": round(peak_gpu_mb, 1),
            "early_stopped": len(history) < epochs,
            "selection_metric": "validation MRR (test split untouched)",
        },
        "environment": {
            "torch": torch.__version__,
            "cuda_runtime": torch.version.cuda,
            "cudnn": torch.backends.cudnn.version() if device.type == "cuda" else None,
            "gpu": torch.cuda.get_device_name(0) if device.type == "cuda" else None,
            "python": platform.python_version(),
            "device": str(device),
        },
        "artifacts": {
            "best_checkpoint": "models/neural_retriever_v1/best.pt",
            "last_checkpoint": "models/neural_retriever_v1/last.pt",
            "history_csv": "models/neural_retriever_v1/training_history.csv",
            "history_json": "models/neural_retriever_v1/training_history.json",
        },
        "limitations": [
            "Trained from random initialisation on 176 bilingual rows: the 4096-bucket embedding has "
            "many buckets that never receive a gradient, so unseen character n-grams are effectively random.",
            "Bengali queries are matched to English chunk text without any cross-lingual pretraining; "
            "alignment can only come from the parallel en/bn training pairs.",
            "Chunk features are capped at 512 distinct n-grams, truncating the longest chunks.",
            "Evaluation uses a 547-chunk corpus; a production corpus would be larger and harder.",
        ],
    }
    write_json(out_dir / "model_metadata.json", metadata)

    log(
        f"training finished: {len(history)} epochs in {total_seconds:.1f}s, best epoch {best_epoch} "
        f"with validation MRR {best_mrr:.4f}, peak GPU {peak_gpu_mb:.0f} MB"
    )
    return {"history": history, "best_epoch": best_epoch, "best_mrr": best_mrr, "metadata": metadata}


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--smoke", action="store_true", help="run the smoke test only")
    parser.add_argument("--max-epochs", type=int, default=None, help="override config max_epochs")
    parser.add_argument("--device", default=None, choices=["cuda", "cpu"], help="override config device")
    args = parser.parse_args(argv)

    config = load_config(Path(args.config))
    if args.max_epochs is not None:
        config["training"]["max_epochs"] = args.max_epochs
    if args.device is not None:
        config["device"] = args.device

    out_dir = Path(BASE_DIR) / config["output_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    log = Logger(out_dir / ("smoke_test.log" if args.smoke else "training.log"))

    log(f"config: {Path(args.config).name} | seed {config['seed']}")
    log(f"experiment: {config['experiment']}")
    device = resolve_device(config["device"])
    data = build_data(config, device, log)

    if args.smoke:
        return run_smoke_test(config, data, device, log)

    run_training(config, data, device, log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
