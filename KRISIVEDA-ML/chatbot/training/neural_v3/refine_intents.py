import csv
import re

from collections import Counter, defaultdict

from .dataset import (
    BASE_DIR,
    DATA_DIR,
    load_jsonl
)


OUTPUT_DIR = (
    BASE_DIR / "data/datasets/v3"
)


def suggest_intent(question, old_intent):

    question = question.casefold()

    if old_intent != "rice_variety":
        return old_intent

    maturity_patterns = (
        r"\bmatur\w*",
        r"\bduration\b",
        r"\bhow long\b",
        r"\bhow many days\b"
    )

    yield_patterns = (
        r"\byield\b",
        r"\bproductivity\b",
        r"\bgrain production\b"
    )

    maturity = any(
        re.search(pattern, question)
        for pattern in maturity_patterns
    )

    rice_yield = any(
        re.search(pattern, question)
        for pattern in yield_patterns
    )

    if maturity and rice_yield:
        return "needs_review"

    if maturity:
        return "maturity_duration"

    if rice_yield:
        return "rice_yield"

    return old_intent


def refine_dataset(split):

    records = load_jsonl(
        DATA_DIR / f"{split}.jsonl"
    )

    pairs = defaultdict(dict)

    for row in records:

        pair_id, suffix = row["id"].rsplit("_", 1)

        if suffix != row["language"]:
            raise ValueError(
                f"Unexpected ID format: {row['id']}"
            )

        if suffix in pairs[pair_id]:
            raise ValueError(
                f"Duplicate language: {pair_id}"
            )

        pairs[pair_id][suffix] = row

    output = []
    distribution = Counter()

    for pair_id, pair in pairs.items():

        if set(pair) != {"en", "bn"}:
            raise ValueError(
                f"Incomplete bilingual pair: {pair_id}"
            )

        english = pair["en"]
        bengali = pair["bn"]

        if english["intent"] != bengali["intent"]:
            raise ValueError(
                f"Intent mismatch: {pair_id}"
            )

        suggested = suggest_intent(
            english["question"],
            english["intent"]
        )

        output.append({
            "pair_id": pair_id,
            "question_en": english["question"],
            "question_bn": bengali["question"],
            "old_intent": english["intent"],
            "suggested_intent": suggested,
            "final_intent": "",
            "review_status": "pending"
        })

        distribution[suggested] += 2

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    output_file = (
        OUTPUT_DIR / f"{split}_intent_review.csv"
    )

    # Do not overwrite existing manual reviews
    if output_file.exists():
        raise FileExistsError(output_file)

    with output_file.open(
        "w",
        encoding="utf-8-sig",
        newline=""
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=list(output[0].keys())
        )

        writer.writeheader()
        writer.writerows(output)

    print(f"\n===== {split.upper()} =====")
    print("Original samples:", len(records))
    print("Bilingual pairs:", len(pairs))

    print("\nSuggested intent distribution:")

    for intent, count in distribution.most_common():
        print(f"{intent}: {count}")

    print("\nSaved:", output_file)


if __name__ == "__main__":

    print("===== KRISIVEDA V3 INTENT REFINEMENT =====")

    refine_dataset("train")
    refine_dataset("validation")

    print("\nIntent refinement completed.")
    print("Labels are suggestions, not verified labels.")
