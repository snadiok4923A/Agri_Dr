import json

from .retriever import BASE_DIR, load_chunks
from .bilingual_retriever import BilingualRetriever
from .query_processor import process_query
from .features import extract_features


TRAIN_FILE = (
    BASE_DIR / "data/datasets/v1/train.jsonl"
)

OUTPUT_DIR = BASE_DIR / "data/datasets/v2"
OUTPUT_FILE = OUTPUT_DIR / "train_pairs.jsonl"

NEGATIVES_PER_QUESTION = 5


def load_jsonl(path):
    with path.open("r", encoding="utf-8-sig") as file:
        return [
            json.loads(line)
            for line in file
            if line.strip()
        ]


def create_sample(record, chunk, score, label):

    question = process_query(record["question"])

    features = extract_features(
        question,
        chunk["text"]
    )

    features["tfidf_score"] = float(score)

    return {
        "question_id": record["id"],
        "question": record["question"],
        "processed_question": question,
        "language": record["language"],
        "intent": record["intent"],
        "chunk_id": chunk["chunk_id"],
        "source": chunk["source"],
        "page": chunk["page"],
        "features": features,
        "label": label
    }


def build_dataset():

    records = load_jsonl(TRAIN_FILE)
    chunks = load_chunks()

    chunk_map = {
        chunk["chunk_id"]: chunk
        for chunk in chunks
    }

    train_chunk_ids = {
        record["group_id"]
        for record in records
    }

    cluster_map = {
        record["group_id"]:
        record["leakage_cluster_id"]
        for record in records
    }

    retriever = BilingualRetriever(chunks)

    samples = []
    positive_count = 0
    negative_count = 0
    skipped = 0

    for record in records:

        target_id = record["group_id"]

        if target_id not in chunk_map:
            raise ValueError(
                f"Missing target chunk: {target_id}"
            )

        target = chunk_map[target_id]

        results = retriever.search(
            record["question"],
            top_k=len(chunks)
        )

        score_map = {
            result["chunk"]["chunk_id"]:
            result["score"]
            for result in results
        }

        positive = create_sample(
            record,
            target,
            score_map.get(target_id, 0.0),
            label=1
        )

        negatives = []

        for result in results:

            chunk = result["chunk"]
            chunk_id = chunk["chunk_id"]

            # Only training-associated chunks
            if chunk_id not in train_chunk_ids:
                continue

            # Exclude the correct answer
            if chunk_id == target_id:
                continue

            # Avoid same-page false negatives
            if (
                chunk["source"] == record["source"]
                and chunk["page"] == record["page"]
            ):
                continue

            # Avoid related leakage clusters
            if (
                cluster_map[chunk_id]
                == cluster_map[target_id]
            ):
                continue

            negative = create_sample(
                record,
                chunk,
                result["score"],
                label=0
            )

            negatives.append(negative)

            if len(negatives) >= NEGATIVES_PER_QUESTION:
                break

        if not negatives:
            skipped += 1
            continue

        samples.append(positive)
        samples.extend(negatives)

        positive_count += 1
        negative_count += len(negatives)

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    with OUTPUT_FILE.open(
        "w", encoding="utf-8"
    ) as file:

        for sample in samples:
            file.write(
                json.dumps(
                    sample,
                    ensure_ascii=False
                ) + "\n"
            )

    print("===== KRISIVEDA V2 DATASET =====")
    print("Training questions:", len(records))
    print("Positive samples:", positive_count)
    print("Negative samples:", negative_count)
    print("Skipped questions:", skipped)
    print("Total samples:", len(samples))
    print("Features per sample: 6")
    print("Saved:", OUTPUT_FILE)


if __name__ == "__main__":
    build_dataset()
