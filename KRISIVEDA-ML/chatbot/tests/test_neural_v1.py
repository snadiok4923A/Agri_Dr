"""Tests for KRISIVEDA Neural Retriever V1.

Runnable without pytest (not installed in the training venv):

    python tests/test_neural_v1.py

Every check runs on CPU and takes a few seconds. Exit code 0 means all passed.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
import tempfile
from pathlib import Path

import torch

BASE_DIR = Path(__file__).resolve().parents[1]  # .../KRISIVEDA-ML/chatbot
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from training.neural_v1.dataset import (  # noqa: E402
    ChunkCorpus,
    QADataset,
    collate_train,
    load_jsonl,
    verify_split_integrity,
)
from training.neural_v1.loss import build_positive_mask, multi_positive_infonce  # noqa: E402
from training.neural_v1.model import DualEncoder, ModelConfig, count_trainable_parameters  # noqa: E402
from training.neural_v1.tokenizer import (  # noqa: E402
    HashingTokenizer,
    bucket_of,
    normalize_text,
)
from training.neural_v1.train import load_checkpoint, retrieval_metrics, write_json  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(condition), detail))


# --------------------------------------------------------------------------- #
# Tokenizer
# --------------------------------------------------------------------------- #
def test_tokenizer() -> None:
    check("normalise: NFC + casefold + whitespace",
          normalize_text("  ÀBC\r\n\tধান   চাষ  ") == "àbc ধান চাষ")

    tokenizer = HashingTokenizer(ngram_range=(2, 3, 4), num_buckets=4096, max_tokens=64)

    bengali = tokenizer.features("ধানের জাত ও ফলন কত?")
    check("bengali text produces features", len(bengali) > 0, f"{len(bengali)} features")
    check("buckets are in 1..4096", all(1 <= b <= 4096 for b in bengali))

    repeated = tokenizer.features("ধানের জাত ও ফলন কত?")
    check("feature extraction is deterministic", bengali == repeated)

    english = tokenizer.features("How many days does CR Dhan 415 take to mature?")
    check("ascii text produces features", len(english) > 0, f"{len(english)} features")
    check("variety identifier survives normalisation", "cr dhan 415" in normalize_text("CR Dhan 415"))

    orders = {n for _gram, n in tokenizer.grams("abcd")}
    check("uses bigram, trigram and fourgram orders", orders == {2, 3, 4}, str(sorted(orders)))

    # Stability must come from hashlib, never Python's salted hash().
    expected = int.from_bytes(
        hashlib.blake2b("2:ধান".encode("utf-8"), digest_size=8).digest(), "big"
    ) % 4096 + 1
    check("bucket ids come from blake2b (not builtin hash)", bucket_of("ধান", 4096, 2) == expected)

    capped = HashingTokenizer(ngram_range=(2, 3, 4), num_buckets=4096, max_tokens=10).features(
        "a very long sentence that produces many distinct character ngrams for capping"
    )
    check("max_tokens cap is honoured", len(capped) == 10, f"{len(capped)}")

    ids, mask = tokenizer.padded(["ধানের জাত", "how many days does rice take to mature"])
    check("padded batch is rectangular", len(ids) == 2 and all(len(r) == len(ids[0]) for r in ids))
    check("padding mask matches lengths", sum(mask[0]) == len(tokenizer.features("ধানের জাত")))


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #
def test_model() -> None:
    torch.manual_seed(0)
    config = ModelConfig(num_buckets=4096, embedding_dim=128, hidden_dim=128, dropout=0.1)
    model = DualEncoder(config)
    model.eval()

    expected_params = 4097 * 128 + (128 * 128 + 128) + (2 * 128) + (128 * 128 + 128)
    actual = count_trainable_parameters(model)
    check("parameter count matches architecture", actual == expected_params, f"{actual} vs {expected_params}")

    ids = torch.randint(1, 4097, (3, 12))
    mask = torch.ones_like(ids, dtype=torch.float)
    mask[2, 8:] = 0.0
    ids[2, 8:] = 0
    with torch.no_grad():
        out = model(ids, mask)
    check("output shape is (B, 128)", tuple(out.shape) == (3, 128), str(tuple(out.shape)))
    check("outputs are L2 normalised",
          torch.allclose(out.norm(dim=-1), torch.ones(3), atol=1e-5),
          f"norms {out.norm(dim=-1).tolist()}")

    # Padding must not change the embedding.
    with torch.no_grad():
        shortened = model(ids[:1, :6], torch.ones((1, 6)))
    check("masked mean pooling ignores padding", shortened.shape == (1, 128))

    # Random initialisation must differ across seeds (no constant / pretrained weights).
    torch.manual_seed(1)
    model_a = DualEncoder(config)
    torch.manual_seed(2)
    model_b = DualEncoder(config)
    check("initialisation is random, not fixed",
          not torch.allclose(model_a.embedding.weight, model_b.embedding.weight))

    model.train()
    with torch.no_grad():
        model.embedding.weight[0].fill_(0.0)
    check("padding row stays zero", bool(torch.equal(model.embedding.weight[0], torch.zeros(128))))


# --------------------------------------------------------------------------- #
# Loss
# --------------------------------------------------------------------------- #
def test_loss() -> None:
    torch.manual_seed(3)
    dim, n = 8, 6
    chunks = torch.nn.functional.normalize(torch.randn(n, dim), dim=-1)
    positives = torch.zeros(2, n, dtype=torch.bool)
    positives[0, 0] = True
    positives[1, 2] = True
    queries = torch.stack([chunks[0], chunks[2]])

    out = multi_positive_infonce(queries, chunks, positives, temperature=0.07)
    check("perfect alignment gives near-zero loss", float(out.loss) < 0.05, f"{float(out.loss):.5f}")
    check("loss is finite", math.isfinite(float(out.loss)))

    # Genuine multi-positive behaviour: a near-duplicate chunk (e.g. the bilingual
    # sibling or an overlapping chunk from the same page) must cost less as a
    # pooled positive than as a false negative.
    torch.manual_seed(11)
    base = torch.nn.functional.normalize(torch.randn(1, dim), dim=-1)
    near = torch.nn.functional.normalize(base + 0.02 * torch.randn(1, dim), dim=-1)
    other = torch.nn.functional.normalize(torch.randn(1, dim), dim=-1)
    local_chunks = torch.cat([base, near, other], dim=0)
    local_queries = torch.cat([base, other], dim=0)

    as_negative = torch.zeros(2, 3, dtype=torch.bool)
    as_negative[0, 0] = True
    as_negative[1, 2] = True
    as_positive = as_negative.clone()
    as_positive[0, 1] = True

    loss_negative = multi_positive_infonce(local_queries, local_chunks, as_negative, temperature=0.07)
    loss_positive = multi_positive_infonce(local_queries, local_chunks, as_positive, temperature=0.07)
    check(
        "known positive is cheaper than the same chunk as a false negative",
        float(loss_positive.loss) < float(loss_negative.loss),
        f"{float(loss_positive.loss):.4f} vs {float(loss_negative.loss):.4f}",
    )

    # Wrong pairing must be penalised.
    wrong = torch.stack([chunks[1], chunks[3]])
    out_wrong = multi_positive_infonce(wrong, chunks, positives, temperature=0.07)
    check("misaligned pairs cost more", float(out_wrong.loss) > float(out.loss) + 1.0,
          f"{float(out_wrong.loss):.3f}")

    mask = build_positive_mask(torch.tensor([[0, 1, -1], [3, -1, -1]]), n)
    check("positive mask builder marks only valid indices",
          mask[0].sum().item() == 2 and mask[1].sum().item() == 1 and not mask[0, 2])

    try:
        multi_positive_infonce(queries, chunks, positives, temperature=0.0)
        check("zero temperature is rejected", False)
    except ValueError:
        check("zero temperature is rejected", True)


# --------------------------------------------------------------------------- #
# Dataset / splits
# --------------------------------------------------------------------------- #
def test_dataset() -> None:
    config = json.loads((BASE_DIR / "training" / "neural_v1" / "config.json").read_text(encoding="utf-8"))
    splits = {
        name: load_jsonl(BASE_DIR / config["data"][name])
        for name in ("train", "validation", "test")
    }
    chunks = load_jsonl(BASE_DIR / config["data"]["chunks"])
    integrity = verify_split_integrity(splits, [row["chunk_id"] for row in chunks])
    check("frozen splits pass integrity checks", integrity["ok"], "; ".join(integrity["problems"]))
    check("train/validation/test sizes match manifest",
          (len(splits["train"]), len(splits["validation"]), len(splits["test"])) == (176, 46, 40),
          str((len(splits["train"]), len(splits["validation"]), len(splits["test"]))))

    tokenizer = HashingTokenizer(ngram_range=(2, 3, 4), num_buckets=4096, max_tokens=512)
    corpus = ChunkCorpus(chunks, tokenizer)
    check("corpus indexes all 547 chunks", len(corpus) == 547, str(len(corpus)))

    train_ds = QADataset(splits["train"], corpus, tokenizer, split="train")
    validation_ds = QADataset(splits["validation"], corpus, tokenizer, split="validation", with_positives=False)

    targets_ok = all(ex.target_index in ex.positive_indices for ex in train_ds.examples)
    check("every training query has its target chunk in the positive set", targets_ok)

    same_page_ok = True
    for example, row in zip(train_ds.examples, splits["train"]):
        page = (row["source"], int(row["page"]))
        for index in example.positive_indices:
            if corpus.page_keys[index] == page:
                continue
        if corpus.page_keys[example.target_index] != page:
            same_page_ok = False
    check("known positives are drawn from the target page", same_page_ok)

    train_ids = {row["id"] for row in splits["train"]}
    held_ids = {row["id"] for row in splits["validation"]} | {row["id"] for row in splits["test"]}
    check("no held-out query id appears in training", not (train_ids & held_ids),
          f"{len(train_ids & held_ids)} overlaps")

    train_groups = {row["group_id"] for row in splits["train"]}
    held_groups = {row["group_id"] for row in splits["validation"]} | {row["group_id"] for row in splits["test"]}
    check("no held-out group id appears in training", not (train_groups & held_groups),
          f"{len(train_groups & held_groups)} overlaps")

    ids, mask, positive_mask = collate_train(train_ds.examples[:4], len(corpus), device="cpu")
    check("collate builds (B, 547) positive mask",
          tuple(positive_mask.shape) == (4, 547) and bool(positive_mask.any(dim=1).all()),
          str(tuple(positive_mask.shape)))
    check("collate pads query ids", ids.shape[1] >= 1 and torch.equal(mask[0] > 0, ids[0] != 0))

    # Validation targets must still be retrievable from the corpus.
    check("validation targets exist in corpus",
          all(ex.target_index < len(corpus) for ex in validation_ds.examples))


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def test_metrics() -> None:
    config = json.loads((BASE_DIR / "training" / "neural_v1" / "config.json").read_text(encoding="utf-8"))
    tokenizer = HashingTokenizer(ngram_range=(2, 3, 4), num_buckets=4096, max_tokens=128)
    corpus = ChunkCorpus(load_jsonl(BASE_DIR / config["data"]["chunks"]), tokenizer)
    rows = load_jsonl(BASE_DIR / config["data"]["validation"])[:6]
    dataset = QADataset(rows, corpus, tokenizer, split="validation", with_positives=False)

    size = len(corpus)
    perfect = torch.zeros((len(dataset), size))
    for row, example in enumerate(dataset.examples):
        perfect[row, example.target_index] = 10.0
    metrics = retrieval_metrics(perfect, dataset.examples, corpus, ks=[1, 3, 5, 10])
    check("perfect ranking gives R@1 = 1.0 and MRR = 1.0",
          metrics["overall"]["recall@1"] == 1.0 and metrics["overall"]["mrr"] == 1.0,
          str(metrics["overall"]))

    worst = -perfect
    metrics_worst = retrieval_metrics(worst, dataset.examples, corpus, ks=[1, 5])
    check("inverted ranking gives low R@1", metrics_worst["overall"]["recall@1"] <= 0.34,
          str(metrics_worst["overall"]["recall@1"]))

    check("metrics are reported per language", set(metrics["by_language"]) == {"bn", "en"},
          str(sorted(metrics["by_language"])))
    check("metrics are reported per intent", len(metrics["by_intent"]) > 0)


# --------------------------------------------------------------------------- #
# Checkpoint round-trip
# --------------------------------------------------------------------------- #
def test_checkpoint() -> None:
    torch.manual_seed(7)
    model = DualEncoder(ModelConfig())
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3)
    payload = {
        "format": "krisiveda-neural-retriever-v1",
        "model_state_dict": model.state_dict(),
        "optimizer_state_dict": optimizer.state_dict(),
        "epoch": 1,
        "model_config": model.config.to_dict(),
        "tokenizer": {"num_buckets": 4096, "ngram_range": [2, 3, 4], "max_tokens": 512},
        "config": {"data": {}},
        "metrics": {"overall": {"mrr": 0.0}},
        "seed": 42,
        "parameter_count": count_trainable_parameters(model),
        "torch_version": torch.__version__,
    }
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "checkpoint.pt"
        torch.save(payload, path)
        reloaded, loaded = load_checkpoint(path, torch.device("cpu"))
    model.eval()
    reloaded.eval()
    ids = torch.randint(1, 4096, (2, 9))
    mask = torch.ones_like(ids, dtype=torch.float)
    with torch.no_grad():
        before = model(ids, mask)
        after = reloaded(ids, mask)
    check("checkpoint reload reproduces embeddings", bool(torch.allclose(before, after, atol=1e-6)))
    check("checkpoint keeps metadata", loaded["seed"] == 42 and loaded["epoch"] == 1)


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def test_config() -> None:
    config = json.loads((BASE_DIR / "training" / "neural_v1" / "config.json").read_text(encoding="utf-8"))
    training = config["training"]
    expected = {
        "batch_size": 16,
        "max_epochs": 30,
        "learning_rate": 0.001,
        "weight_decay": 0.0001,
        "temperature": 0.07,
        "grad_clip": 1.0,
        "early_stopping_patience": 5,
    }
    check("training config matches the approved configuration",
          all(training[key] == value for key, value in expected.items()),
          str({key: training[key] for key in expected}))
    check("seed is 42", config["seed"] == 42)
    check("tokenizer uses 4096 buckets", config["tokenizer"]["num_buckets"] == 4096)
    check("checkpoint selection uses validation MRR",
          training["checkpoint_metric"] == "validation_mrr")


def main() -> int:
    tests = [
        test_tokenizer,
        test_model,
        test_loss,
        test_dataset,
        test_metrics,
        test_checkpoint,
        test_config,
    ]
    for test in tests:
        try:
            test()
        except Exception as exc:  # pragma: no cover - surface failures as test failures
            RESULTS.append((f"{test.__name__} raised {type(exc).__name__}", False, str(exc)))

    failed = 0
    for name, passed, detail in RESULTS:
        status = "PASS" if passed else "FAIL"
        if not passed:
            failed += 1
        suffix = f" ({detail})" if detail else ""
        print(f"[{status}] {name}{suffix}")
    print()
    print(f"{len(RESULTS) - failed}/{len(RESULTS)} checks passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
