import json

from .retriever import (
    TFIDFRetriever,
    load_chunks,
    BASE_DIR
)


VALIDATION_FILE = (
    BASE_DIR / "data/datasets/v1/validation.jsonl"
)


def load_validation():
    with VALIDATION_FILE.open(
        "r", encoding="utf-8-sig"
    ) as file:
        return [
            json.loads(line)
            for line in file
            if line.strip()
        ]


def evaluate(retriever, records, language):

    total = len(records)

    if total == 0:
        return

    hits = {1: 0, 5: 0, 10: 0, 20: 0}

    page_hits = 0
    reciprocal_rank = 0.0

    for record in records:

        results = retriever.search(
            record["question"],
            top_k=len(retriever.chunks)
        )

        target_id = record["group_id"]

        for rank, result in enumerate(results, 1):

            chunk = result["chunk"]

            if chunk["chunk_id"] == target_id:

                reciprocal_rank += 1 / rank

                for k in hits:
                    if rank <= k:
                        hits[k] += 1

                break

        if any(
            result["chunk"]["source"] == record["source"]
            and result["chunk"]["page"] == record["page"]
            for result in results[:20]
        ):
            page_hits += 1

    print(f"\n===== {language} =====")
    print("Questions:", total)

    for k, count in hits.items():
        print(
            f"Recall@{k}: "
            f"{count / total:.2%}"
            f" ({count}/{total})"
        )

    print(f"MRR: {reciprocal_rank / total:.4f}")

    print(
        f"Page Recall@20: "
        f"{page_hits / total:.2%}"
    )


if __name__ == "__main__":

    chunks = load_chunks()
    records = load_validation()

    retriever = TFIDFRetriever(chunks)

    print("===== RETRIEVER EVALUATION V2 =====")
    print("Knowledge chunks:", len(chunks))
    print("Validation samples:", len(records))

    evaluate(retriever, records, "ALL")

    english = [
        row for row in records
        if row["language"] == "en"
    ]

    bengali = [
        row for row in records
        if row["language"] == "bn"
    ]

    evaluate(retriever, english, "ENGLISH")
    evaluate(retriever, bengali, "BENGALI")

    print("\nEvaluation completed.")
