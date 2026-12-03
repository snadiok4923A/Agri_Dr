import json
import time
import random
from collections import defaultdict

import torch

from .model import (
    NeuralReranker,
    feature_vector,
    count_parameters
)

from .loss import pairwise_ranking_loss
from .dataset import load_jsonl
from .features import extract_features
from .query_processor import process_query
from .retriever import BASE_DIR, load_chunks
from .bilingual_retriever import BilingualRetriever


# ==============================
# Training configuration
# ==============================

SEED = 42
EPOCHS = 100
BATCH_SIZE = 32
LEARNING_RATE = 0.001
WEIGHT_DECAY = 0.0001
MARGIN = 0.5
PATIENCE = 15
TOP_K = 20

TRAIN_FILE = (
    BASE_DIR / "data/datasets/v2/train_pairs.jsonl"
)

VALIDATION_FILE = (
    BASE_DIR / "data/datasets/v1/validation.jsonl"
)

MODEL_DIR = (
    BASE_DIR / "models/neural_reranker_v2"
)


# ==============================
# Prepare training pairs
# ==============================

def prepare_training_data(device):

    records = load_jsonl(TRAIN_FILE)

    groups = defaultdict(list)

    for record in records:
        groups[record["question_id"]].append(record)

    positive_vectors = []
    negative_vectors = []

    for question_id, rows in groups.items():

        positives = [
            row for row in rows
            if row["label"] == 1
        ]

        negatives = [
            row for row in rows
            if row["label"] == 0
        ]

        assert len(positives) == 1
        assert len(negatives) > 0

        positive = feature_vector(
            positives[0]["features"]
        )

        for negative in negatives:

            positive_vectors.append(positive)

            negative_vectors.append(
                feature_vector(negative["features"])
            )

    return (
        torch.tensor(
            positive_vectors,
            dtype=torch.float32,
            device=device
        ),
        torch.tensor(
            negative_vectors,
            dtype=torch.float32,
            device=device
        )
    )


# ==============================
# Prepare validation candidates
# ==============================

def prepare_validation_data(device):

    records = load_jsonl(VALIDATION_FILE)
    retriever = BilingualRetriever(load_chunks())

    vectors = []
    groups = []

    for record in records:

        question = process_query(
            record["question"]
        )

        results = retriever.search(
            record["question"],
            top_k=TOP_K
        )

        start = len(vectors)
        chunk_ids = []

        for result in results:

            chunk = result["chunk"]

            features = extract_features(
                question,
                chunk["text"]
            )

            features["tfidf_score"] = result["score"]

            vectors.append(
                feature_vector(features)
            )

            chunk_ids.append(chunk["chunk_id"])

        groups.append({
            "start": start,
            "end": len(vectors),
            "chunk_ids": chunk_ids,
            "target": record["group_id"]
        })

    tensor = torch.tensor(
        vectors,
        dtype=torch.float32,
        device=device
    ).reshape(-1, 6)

    return tensor, groups


# ==============================
# Validation metrics
# ==============================

@torch.no_grad()
def evaluate(model, vectors, groups):

    if model is not None:
        model.eval()
        scores = model(vectors).cpu().tolist()
    else:
        scores = None

    recall_1 = 0
    recall_5 = 0
    recall_20 = 0
    reciprocal_rank = 0.0

    for group in groups:

        chunk_ids = group["chunk_ids"]
        target = group["target"]

        if scores is not None:

            local_scores = scores[
                group["start"]:group["end"]
            ]

            order = sorted(
                range(len(chunk_ids)),
                key=lambda i: local_scores[i],
                reverse=True
            )

            chunk_ids = [
                chunk_ids[i] for i in order
            ]

        if target not in chunk_ids:
            continue

        rank = chunk_ids.index(target) + 1

        reciprocal_rank += 1 / rank

        recall_1 += int(rank <= 1)
        recall_5 += int(rank <= 5)
        recall_20 += int(rank <= 20)

    total = len(groups)

    return {
        "mrr_at_20": reciprocal_rank / total,
        "recall_at_1": recall_1 / total,
        "recall_at_5": recall_5 / total,
        "recall_at_20": recall_20 / total
    }


# ==============================
# Main training function
# ==============================

def train():

    random.seed(SEED)
    torch.manual_seed(SEED)

    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(SEED)

    device = torch.device(
        "cuda" if torch.cuda.is_available()
        else "cpu"
    )

    MODEL_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    print("===== KRISIVEDA V2 TRAINING =====")
    print("Device:", device)

    if device.type == "cuda":
        print("GPU:", torch.cuda.get_device_name(0))

    model = NeuralReranker().to(device)

    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=LEARNING_RATE,
        weight_decay=WEIGHT_DECAY
    )

    positive, negative = prepare_training_data(
        device
    )

    val_vectors, val_groups = (
        prepare_validation_data(device)
    )

    baseline = evaluate(
        None, val_vectors, val_groups
    )

    print("Parameters:", count_parameters(model))
    print("Ranking pairs:", len(positive))
    print("Validation questions:", len(val_groups))
    print("Baseline MRR@20:", baseline["mrr_at_20"])
    print()

    best_mrr = -1.0
    best_epoch = 0
    patience_counter = 0
    history = []

    training_start = time.perf_counter()

    for epoch in range(1, EPOCHS + 1):

        model.train()

        indices = torch.randperm(
            len(positive),
            device=device
        )

        total_loss = 0.0

        for start in range(
            0, len(indices), BATCH_SIZE
        ):

            batch = indices[
                start:start + BATCH_SIZE
            ]

            positive_scores = model(
                positive[batch]
            )

            negative_scores = model(
                negative[batch]
            )

            loss = pairwise_ranking_loss(
                positive_scores,
                negative_scores,
                margin=MARGIN
            )

            if not torch.isfinite(loss).item():
                raise RuntimeError("Non-finite loss")

            optimizer.zero_grad()
            loss.backward()

            torch.nn.utils.clip_grad_norm_(
                model.parameters(),
                max_norm=1.0
            )

            optimizer.step()

            total_loss += (
                loss.item() * len(batch)
            )

        average_loss = total_loss / len(positive)

        metrics = evaluate(
            model, val_vectors, val_groups
        )

        mrr = metrics["mrr_at_20"]

        history.append({
            "epoch": epoch,
            "train_loss": average_loss,
            **metrics
        })

        print(
            f"Epoch {epoch:03d}/{EPOCHS} | "
            f"Loss: {average_loss:.4f} | "
            f"Val MRR@20: {mrr:.4f} | "
            f"R@1: {metrics['recall_at_1']:.2%}"
        )

        checkpoint = {
            "epoch": epoch,
            "model_state_dict": model.state_dict(),
            "optimizer_state_dict":
                optimizer.state_dict(),
            "validation_metrics": metrics
        }

        torch.save(
            checkpoint,
            MODEL_DIR / "last.pt"
        )

        if mrr > best_mrr:

            best_mrr = mrr
            best_epoch = epoch
            patience_counter = 0

            torch.save(
                checkpoint,
                MODEL_DIR / "best.pt"
            )

            print("  Best checkpoint saved.")

        else:
            patience_counter += 1

        if patience_counter >= PATIENCE:
            print("\nEarly stopping activated.")
            break

    duration = (
        time.perf_counter() - training_start
    )

    report = {
        "model": "KRISIVEDA Neural Reranker V2",
        "parameters": count_parameters(model),
        "device": str(device),
        "ranking_pairs": len(positive),
        "epochs_completed": len(history),
        "best_epoch": best_epoch,
        "best_validation_mrr_at_20": best_mrr,
        "baseline": baseline,
        "training_seconds": duration,
        "config": {
            "seed": SEED,
            "learning_rate": LEARNING_RATE,
            "batch_size": BATCH_SIZE,
            "margin": MARGIN,
            "weight_decay": WEIGHT_DECAY,
            "max_epochs": EPOCHS,
            "patience": PATIENCE,
            "top_k": TOP_K
        },
        "history": history
    }

    with (MODEL_DIR / "training_report.json").open(
        "w", encoding="utf-8"
    ) as file:
        json.dump(report, file, indent=2)

    print("\n===== TRAINING COMPLETE =====")
    print("Epochs completed:", len(history))
    print("Best epoch:", best_epoch)
    print("Initial loss:", history[0]["train_loss"])
    print("Final loss:", history[-1]["train_loss"])
    print("Best validation MRR@20:", best_mrr)
    print("Baseline MRR@20:", baseline["mrr_at_20"])
    print("Training seconds:", round(duration, 2))

    if device.type == "cuda":
        print(
            "Peak GPU memory (MB):",
            round(
                torch.cuda.max_memory_allocated()
                / 1024**2,
                2
            )
        )

    print("Model saved:", MODEL_DIR)


if __name__ == "__main__":
    train()
