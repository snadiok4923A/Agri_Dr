"""Evaluate the frozen KRISIVEDA Neural Retriever V1 and a fair TF-IDF baseline.

    python evaluation/evaluate_neural_v1.py                       # validation + test
    python evaluation/evaluate_neural_v1.py --split test --skip-baseline

Fairness rules
--------------
* Both systems index exactly the same 547-chunk corpus and answer exactly the
  same frozen queries from ``data/datasets/v1``.
* The neural model is loaded from ``best.pt`` (selected on validation MRR only)
  and is never updated here. The test split is read once, after selection.
* The TF-IDF baseline is fitted on chunk text only (no QA labels, no held-out
  questions), which is the standard unsupervised IR configuration. The existing
  ``models/faq_v0`` model is *not* used as a benchmark because it was fitted on
  all original QA pairs and would leak.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

BASE_DIR = Path(__file__).resolve().parents[1]  # .../KRISIVEDA-ML/chatbot
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from sklearn.feature_extraction.text import TfidfVectorizer  # noqa: E402

from training.neural_v1.dataset import (  # noqa: E402
    ChunkCorpus,
    collate_queries,
    encode_corpus,
    load_jsonl,
    verify_split_integrity,
)
from training.neural_v1.tokenizer import HashingTokenizer  # noqa: E402
from training.neural_v1.train import (  # noqa: E402
    load_checkpoint,
    retrieval_metrics,
    write_json,
    write_svg_line_chart,
)


# --------------------------------------------------------------------------- #
# Baseline
# --------------------------------------------------------------------------- #
def tfidf_scores(
    corpus: ChunkCorpus,
    queries: list[str],
    ngram_range: tuple[int, int] = (2, 4),
) -> tuple[np.ndarray, float, dict]:
    """Character n-gram TF-IDF cosine similarity, fitted on corpus text only."""
    documents = [row["text"] for row in corpus.rows]
    vectorizer = TfidfVectorizer(
        analyzer="char",
        ngram_range=ngram_range,
        sublinear_tf=True,
        lowercase=True,
        norm="l2",
        dtype=np.float32,
    )
    document_matrix = vectorizer.fit_transform(documents)
    query_matrix = vectorizer.transform(queries)

    scores = (query_matrix @ document_matrix.T).toarray()

    # Per-query end-to-end latency: vectorise the query, then score the corpus.
    timings = []
    for question in queries:
        start = time.perf_counter()
        query_vector = vectorizer.transform([question])
        _ = query_vector @ document_matrix.T
        timings.append((time.perf_counter() - start) * 1000.0)
    latency_ms = float(np.mean(timings)) if timings else 0.0
    info = {
        "analyzer": f"char {ngram_range[0]}-{ngram_range[1]}-gram",
        "sublinear_tf": True,
        "fitted_on": "547 chunk texts only (no QA labels, no held-out questions)",
        "vocabulary_size": len(vectorizer.vocabulary_),
        "documents": document_matrix.shape[0],
        "latency_scope": "per query: TF-IDF vectorise + cosine score over 547 chunks (CPU)",
    }
    return scores, latency_ms, info


# --------------------------------------------------------------------------- #
# Neural helpers
# --------------------------------------------------------------------------- #
def neural_scores(model, dataset, corpus: ChunkCorpus, device: torch.device):
    model.eval()
    with torch.no_grad():
        chunk_embeddings = encode_corpus(model, corpus, device=device)
        embeddings = []
        batch_size = 64
        for start in range(0, len(dataset), batch_size):
            batch = dataset.examples[start : start + batch_size]
            ids, mask, _ = collate_queries(batch, device=str(device))
            embeddings.append(model(ids, mask))
        query_embeddings = torch.cat(embeddings, dim=0)
        scores = query_embeddings @ chunk_embeddings.T
    return scores.detach().cpu().numpy()


def measure_latency(model, dataset, corpus: ChunkCorpus, device: torch.device, repeats: int = 1) -> dict:
    """Batch-1 end-to-end query latency (encode query + score the corpus)."""
    model.eval()
    with torch.no_grad():
        chunk_embeddings = encode_corpus(model, corpus, device=device)
        # warm-up
        ids, mask, _ = collate_queries(dataset.examples[:1], device=str(device))
        model(ids, mask)
        if device.type == "cuda":
            torch.cuda.synchronize()
        timings = []
        for _ in range(repeats):
            for example in dataset.examples:
                ids, mask, _ = collate_queries([example], device=str(device))
                if device.type == "cuda":
                    torch.cuda.synchronize()
                start = time.perf_counter()
                embedding = model(ids, mask)
                scores = embedding @ chunk_embeddings.T
                if device.type == "cuda":
                    torch.cuda.synchronize()
                timings.append((time.perf_counter() - start) * 1000.0)
    timings_arr = np.array(timings)
    return {
        "mean_ms": round(float(timings_arr.mean()), 3),
        "median_ms": round(float(np.median(timings_arr)), 3),
        "p95_ms": round(float(np.percentile(timings_arr, 95)), 3),
        "queries": int(timings_arr.size),
        "device": str(device),
    }


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def flatten(metrics: dict, prefix: str = "") -> dict:
    flat = {}
    for key, value in metrics.items():
        if isinstance(value, dict):
            flat.update(flatten(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def compare(neural: dict, baseline: dict, ks: list[int]) -> dict:
    rows = {}
    for k in ks:
        key = f"recall@{k}"
        rows[key] = {
            "neural": neural["overall"].get(key),
            "tfidf": baseline["overall"].get(key),
            "delta": round(neural["overall"].get(key, 0.0) - baseline["overall"].get(key, 0.0), 4),
        }
    rows["mrr"] = {
        "neural": neural["overall"].get("mrr"),
        "tfidf": baseline["overall"].get("mrr"),
        "delta": round(neural["overall"].get("mrr", 0.0) - baseline["overall"].get("mrr", 0.0), 4),
    }
    rows["page_mrr"] = {
        "neural": neural["overall"].get("page_mrr"),
        "tfidf": baseline["overall"].get("page_mrr"),
        "delta": round(neural["overall"].get("page_mrr", 0.0) - baseline["overall"].get("page_mrr", 0.0), 4),
    }
    mrr_delta = rows["mrr"]["delta"]
    if mrr_delta > 0.01:
        verdict = "neural_better"
    elif mrr_delta < -0.01:
        verdict = "tfidf_better"
    else:
        verdict = "comparable"
    return {"metrics": rows, "verdict": verdict, "mrr_delta": mrr_delta}


def md_table(block: dict, ks: list[int]) -> str:
    if "recall@1" not in block:
        return "_insufficient samples_"
    parts = [f"| R@1 | R@3 | R@5 | R@10 | MRR | Page MRR | n |", "|---|---|---|---|---|---|---|"]
    parts.append(
        f"| {block['recall@1']:.3f} | {block['recall@3']:.3f} | {block['recall@5']:.3f} "
        f"| {block['recall@10']:.3f} | {block['mrr']:.3f} | {block['page_mrr']:.3f} | {block['samples']} |"
    )
    return "\n".join(parts)


def build_report(payload: dict) -> str:
    ks = payload["k_values"]
    lines = ["# KRISIVEDA Neural Retriever V1 - evaluation report", ""]
    meta = payload["model"]
    lines.append(
        f"Checkpoint: `{payload['checkpoint']}` (epoch {meta['epoch']}, selected on validation MRR "
        f"{meta['validation_mrr']:.4f}). Trained from random initialisation; no pretrained weights."
    )
    lines.append("")
    lines.append("## Setup")
    lines.append("")
    lines.append(f"- Corpus: {payload['corpus']['chunks']} knowledge chunks, {payload['corpus']['pages']} source pages")
    lines.append(f"- Validation queries: {payload['validation']['queries']} | Test queries: {payload['test']['queries']}")
    lines.append(f"- Metrics: Recall@{ks}, MRR on exact chunk id, plus the same on the source page")
    lines.append("- Neural: frozen `best.pt`, test split read once after model selection")
    lines.append("- Baseline: char 2-4 gram TF-IDF fitted on the 547 chunk texts only (no QA labels)")
    lines.append("")
    lines.append("## Test split: neural vs TF-IDF")
    lines.append("")
    lines.append("| Metric | Neural V1 | TF-IDF char 2-4g | Delta |")
    lines.append("|---|---|---|---|")
    for name, row in payload["comparison"]["test"]["metrics"].items():
        lines.append(f"| {name} | {row['neural']:.3f} | {row['tfidf']:.3f} | {row['delta']:+.3f} |")
    lines.append("")
    lines.append(f"Verdict (test MRR delta {payload['comparison']['test']['mrr_delta']:+.3f}): "
                 f"**{payload['comparison']['test']['verdict']}**")
    lines.append("")

    for split in ("validation", "test"):
        block = payload[split]
        lines.append(f"## {split.capitalize()} detail")
        lines.append("")
        lines.append("### Neural V1")
        lines.append("")
        lines.append(md_table(block["neural"]["overall"], ks))
        lines.append("")
        lines.append("### Neural V1 by language")
        lines.append("")
        lines.append("| Language | R@1 | R@3 | R@5 | R@10 | MRR | Page MRR | n |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for language, metrics in block["neural"]["by_language"].items():
            lines.append(
                f"| {language} | {metrics['recall@1']:.3f} | {metrics['recall@3']:.3f} "
                f"| {metrics['recall@5']:.3f} | {metrics['recall@10']:.3f} | {metrics['mrr']:.3f} "
                f"| {metrics['page_mrr']:.3f} | {metrics['samples']} |"
            )
        lines.append("")
        lines.append("### TF-IDF by language")
        lines.append("")
        lines.append("| Language | R@1 | R@3 | R@5 | R@10 | MRR | Page MRR | n |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for language, metrics in block["tfidf"]["by_language"].items():
            lines.append(
                f"| {language} | {metrics['recall@1']:.3f} | {metrics['recall@3']:.3f} "
                f"| {metrics['recall@5']:.3f} | {metrics['recall@10']:.3f} | {metrics['mrr']:.3f} "
                f"| {metrics['page_mrr']:.3f} | {metrics['samples']} |"
            )
        lines.append("")
        lines.append("### Neural V1 by intent")
        lines.append("")
        lines.append("| Intent | R@1 | R@5 | MRR | n | Note |")
        lines.append("|---|---|---|---|---|---|")
        for intent, metrics in block["neural"]["by_intent"].items():
            if metrics.get("insufficient_samples"):
                lines.append(f"| {intent} | - | - | - | {metrics['samples']} | insufficient samples |")
            else:
                lines.append(
                    f"| {intent} | {metrics['recall@1']:.3f} | {metrics['recall@5']:.3f} "
                    f"| {metrics['mrr']:.3f} | {metrics['samples']} | |"
                )
        lines.append("")
        lines.append(
            f"Latency: neural {block['latency']['neural']['mean_ms']:.2f} ms/query "
            f"({block['latency']['neural']['device']}), TF-IDF {block['latency']['tfidf_mean_ms']:.2f} ms/query (CPU)."
        )
        lines.append("")

    diagnostic = payload.get("train_diagnostic")
    if diagnostic:
        lines.append("## Diagnosis: memorisation vs generalisation")
        lines.append("")
        lines.append(
            f"On its own training split the same checkpoint reaches MRR {diagnostic['overall']['mrr']:.3f} "
            f"(R@1 {diagnostic['overall']['recall@1']:.3f}), while validation MRR is "
            f"{payload['validation']['neural']['overall']['mrr']:.3f} and test MRR is "
            f"{payload['test']['neural']['overall']['mrr']:.3f}. The pipeline can fit the training queries, "
            "so the low held-out score is a generalisation failure, not a broken evaluation."
        )
        lines.append("")

    lines.append("## Honest reading of these numbers")
    lines.append("")
    for line in payload["interpretation"]:
        lines.append(f"- {line}")
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    for line in payload["limitations"]:
        lines.append(f"- {line}")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checkpoint", default=str(BASE_DIR / "models" / "neural_retriever_v1" / "best.pt"))
    parser.add_argument("--split", default="both", choices=["both", "validation", "test"])
    parser.add_argument("--output-dir", default=str(BASE_DIR / "models" / "neural_retriever_v1"))
    parser.add_argument("--skip-baseline", action="store_true")
    parser.add_argument("--no-train-diagnostic", action="store_true",
                        help="skip the training-split memorisation check")
    args = parser.parse_args(argv)

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model, payload = load_checkpoint(Path(args.checkpoint), device)
    config = payload["config"]
    ks = list(config["training"]["eval_k"])

    tokenizer_cfg = config["tokenizer"]
    tokenizer = HashingTokenizer(
        ngram_range=tuple(tokenizer_cfg["ngram_range"]),
        num_buckets=int(tokenizer_cfg["num_buckets"]),
        max_tokens=int(tokenizer_cfg["max_chunk_tokens"]),
    )
    chunk_rows = load_jsonl(BASE_DIR / config["data"]["chunks"])
    corpus = ChunkCorpus(chunk_rows, tokenizer)

    splits = {
        name: load_jsonl(BASE_DIR / config["data"][name])
        for name in ("train", "validation", "test")
    }
    integrity = verify_split_integrity(splits, corpus.ids)
    if not integrity["ok"]:
        raise SystemExit(f"split integrity failed: {integrity['problems']}")

    from training.neural_v1.dataset import QADataset  # local import keeps CLI startup cheap

    query_cap = int(tokenizer_cfg["max_query_tokens"])
    datasets = {
        name: QADataset(
            splits[name], corpus, tokenizer, split=name,
            with_positives=False, max_query_tokens=query_cap,
        )
        for name in ("validation", "test")
    }

    print(f"checkpoint: {args.checkpoint} (epoch {payload['epoch']})")
    print(f"device: {device} | corpus {len(corpus)} chunks | k {ks}")

    train_diagnostic = None
    if not args.no_train_diagnostic:
        train_ds = QADataset(
            splits["train"], corpus, tokenizer, split="train",
            with_positives=False, max_query_tokens=query_cap,
        )
        train_scores = neural_scores(model, train_ds, corpus, device)
        train_metrics = retrieval_metrics(train_scores, train_ds.examples, corpus, ks=ks)
        train_diagnostic = {
            "split": "train",
            "queries": len(train_ds),
            "overall": train_metrics["overall"],
            "known_targets_seen_in_training": len(train_ds),
            "note": "memorisation check on the training split; never used for checkpoint selection",
        }
        print(
            f"train (diagnostic): neural MRR {train_metrics['overall']['mrr']:.4f} "
            f"| R@1 {train_metrics['overall']['recall@1']:.3f}"
        )

    results: dict = {"validation": {}, "test": {}}
    for name, dataset in datasets.items():
        queries = [row["question"] for row in splits[name]]
        neural = retrieval_metrics(neural_scores(model, dataset, corpus, device), dataset.examples, corpus, ks=ks)
        latency = measure_latency(model, dataset, corpus, device)
        results[name] = {"neural": neural, "latency": {"neural": latency}}
        print(
            f"{name}: neural MRR {neural['overall']['mrr']:.4f} | R@1 {neural['overall']['recall@1']:.3f} "
            f"| page MRR {neural['overall']['page_mrr']:.4f} | {latency['mean_ms']:.2f} ms/query"
        )
        if not args.skip_baseline:
            scores, tfidf_latency, info = tfidf_scores(corpus, queries)
            baseline = retrieval_metrics(scores, dataset.examples, corpus, ks=ks)
            results[name]["tfidf"] = baseline
            results[name]["tfidf_info"] = info
            results[name]["latency"]["tfidf_mean_ms"] = round(tfidf_latency, 3)
            print(
                f"{name}: tfidf  MRR {baseline['overall']['mrr']:.4f} | R@1 {baseline['overall']['recall@1']:.3f} "
                f"| page MRR {baseline['overall']['page_mrr']:.4f} | {tfidf_latency:.2f} ms/query"
            )

    comparison = {}
    if not args.skip_baseline:
        for name in ("validation", "test"):
            comparison[name] = compare(results[name]["neural"], results[name]["tfidf"], ks)

    write_json(out_dir / "validation_metrics.json", {
        "split": "validation",
        "checkpoint": str(Path(args.checkpoint).name),
        "epoch": payload["epoch"],
        "k_values": ks,
        "queries": len(datasets["validation"]),
        "neural": results["validation"]["neural"],
        "tfidf": results["validation"].get("tfidf"),
        "latency": results["validation"]["latency"],
    })
    write_json(out_dir / "test_metrics.json", {
        "split": "test",
        "checkpoint": str(Path(args.checkpoint).name),
        "epoch": payload["epoch"],
        "k_values": ks,
        "queries": len(datasets["test"]),
        "neural": results["test"]["neural"],
        "tfidf": results["test"].get("tfidf"),
        "latency": results["test"]["latency"],
        "note": "Test split was evaluated once, after the checkpoint was frozen using validation MRR.",
        "train_diagnostic": train_diagnostic,
    })

    if comparison:
        write_json(out_dir / "baseline_comparison.json", {
            "corpus": {"chunks": len(corpus), "pages": len(set(corpus.page_keys))},
            "baseline": results["test"].get("tfidf_info"),
            "comparison": comparison,
            "verdict": comparison["test"]["verdict"],
            "baseline_not_used": "models/faq_v0 was fitted on all original QA pairs and is not a leakage-free benchmark; it is preserved unchanged.",
        })

    neural_test = results["test"]["neural"]["overall"]
    baseline_test = results["test"].get("tfidf", {}).get("overall", {})
    interpretation = [
        f"Neural test MRR {neural_test['mrr']:.3f} vs TF-IDF {baseline_test.get('mrr', float('nan')):.3f}; "
        f"Recall@1 {neural_test['recall@1']:.3f} vs {baseline_test.get('recall@1', float('nan')):.3f}.",
    ]
    if baseline_test and neural_test["mrr"] < baseline_test["mrr"]:
        interpretation.append(
            "The neural retriever is WORSE than the lexical baseline at exact chunk retrieval. "
            "With 176 training rows and randomly initialised embeddings there is not enough signal "
            "to learn a better representation than character n-gram overlap; this is reported as a "
            "negative result, not hidden."
        )
    elif baseline_test:
        interpretation.append(
            "The neural retriever matches or beats the lexical baseline, but on 40 test queries the "
            "confidence interval is wide; treat the gap as provisional."
        )
    interpretation.append(
        "Page-level retrieval is easier than exact chunk retrieval because a page often holds several "
        "chunks, so page MRR is expected to be higher; it is not evidence of answering correctly."
    )
    interpretation.append(
        "Scores are cosine similarities in a learned space, not calibrated probabilities; a high score "
        "means 'close in this embedding', not 'the answer is correct'."
    )

    report_payload = {
        "k_values": ks,
        "train_diagnostic": train_diagnostic,
        "checkpoint": str(Path(args.checkpoint).name),
        "model": {
            "epoch": payload["epoch"],
            "validation_mrr": payload["metrics"]["overall"]["mrr"],
            "params": payload.get("parameter_count"),
        },
        "corpus": {"chunks": len(corpus), "pages": len(set(corpus.page_keys))},
        "validation": {
            "queries": len(datasets["validation"]),
            "neural": results["validation"]["neural"],
            "tfidf": results["validation"].get("tfidf"),
            "latency": results["validation"]["latency"],
        },
        "test": {
            "queries": len(datasets["test"]),
            "neural": results["test"]["neural"],
            "tfidf": results["test"].get("tfidf"),
            "latency": results["test"]["latency"],
        },
        "comparison": comparison,
        "interpretation": interpretation,
        "limitations": [
            "Corpus of 547 chunks from 7 PDFs; retrieval difficulty in a real deployment is higher.",
            "Bengali questions are matched against English chunk text with no pretrained cross-lingual alignment.",
            "40 test queries: single-digit differences in recall are within noise.",
            "Exact chunk id is a strict target: a neighbouring chunk on the same page can hold the answer, which the page metric captures separately.",
            "The corpus and queries come from the same 7 documents, so lexical overlap is unusually generous.",
        ],
    }
    (out_dir / "evaluation_report.md").write_text(build_report(report_payload), encoding="utf-8", newline="\n")

    if comparison:
        write_svg_line_chart(
            out_dir / "test_comparison.svg",
            [
                (
                    "neural",
                    [
                        neural_test.get(f"recall@{k}", 0.0) for k in ks
                    ] + [neural_test["mrr"]],
                ),
                (
                    "tfidf",
                    [
                        baseline_test.get(f"recall@{k}", 0.0) for k in ks
                    ] + [baseline_test.get("mrr", 0.0)],
                ),
            ],
            "Test retrieval: neural vs TF-IDF (R@k, then MRR)",
            "score",
            x_label=f"R@{ks[0]}..R@{ks[-1]}, MRR (not epochs)",
        )

    print(f"wrote metrics + report to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
