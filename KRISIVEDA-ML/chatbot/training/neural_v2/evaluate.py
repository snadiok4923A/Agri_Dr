import json
import torch

from .model import NeuralReranker, feature_vector
from .dataset import load_jsonl
from .features import extract_features
from .query_processor import process_query
from .retriever import BASE_DIR, load_chunks
from .bilingual_retriever import BilingualRetriever
from .train import MODEL_DIR, TOP_K, evaluate


TEST_FILE = (
    BASE_DIR / "data/datasets/v1/test.jsonl"
)


def prepare_test_data(device):

    records = load_jsonl(TEST_FILE)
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
            "target": record["group_id"],
            "language": record["language"]
        })

    tensor = torch.tensor(
        vectors,
        dtype=torch.float32,
        device=device
    ).reshape(-1, 6)

    return tensor, groups


def print_metrics(name, metrics):

    print(f"\n--- {name} ---")

    print(
        "MRR@20:",
        round(metrics["mrr_at_20"], 4)
    )

    print(
        "Recall@1:",
        f"{metrics['recall_at_1']:.2%}"
    )

    print(
        "Recall@5:",
        f"{metrics['recall_at_5']:.2%}"
    )

    print(
        "Recall@20:",
        f"{metrics['recall_at_20']:.2%}"
    )


def main():

    device = torch.device(
        "cuda" if torch.cuda.is_available()
        else "cpu"
    )

    model = NeuralReranker().to(device)

    checkpoint = torch.load(
        MODEL_DIR / "best.pt",
        map_location=device,
        weights_only=True
    )

    model.load_state_dict(
        checkpoint["model_state_dict"]
    )

    model.eval()

    vectors, groups = prepare_test_data(device)

    print("===== KRISIVEDA V2 EVALUATION =====")
    print("Device:", device)
    print("Checkpoint epoch:", checkpoint["epoch"])
    print("Test questions:", len(groups))

    report = {
        "checkpoint_epoch": checkpoint["epoch"],
        "test_questions": len(groups),
        "evaluation_type": "exploratory_legacy_test",
        "results": {}
    }

    subsets = {
        "ALL": groups,

        "ENGLISH": [
            group for group in groups
            if group["language"] == "en"
        ],

        "BENGALI": [
            group for group in groups
            if group["language"] == "bn"
        ]
    }

    for language, subset in subsets.items():

        if not subset:
            continue

        print(f"\n===== {language} =====")
        print("Questions:", len(subset))

        baseline = evaluate(
            None, vectors, subset
        )

        neural = evaluate(
            model, vectors, subset
        )

        print_metrics("TF-IDF BASELINE", baseline)
        print_metrics("NEURAL V2", neural)

        delta = (
            neural["mrr_at_20"]
            - baseline["mrr_at_20"]
        )

        print("\nMRR improvement:", round(delta, 4))

        report["results"][language] = {
            "questions": len(subset),
            "baseline": baseline,
            "neural_v2": neural,
            "mrr_improvement": delta
        }

    output_file = (
        MODEL_DIR / "test_evaluation.json"
    )

    with output_file.open(
        "w", encoding="utf-8"
    ) as file:

        json.dump(report, file, indent=2)

    print("\nEvaluation completed.")
    print("Saved:", output_file)


if __name__ == "__main__":
    main()
