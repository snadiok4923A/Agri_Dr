import json
from pathlib import Path
from collections import Counter


BASE_DIR = Path(__file__).resolve().parents[2]

DATA_DIR = BASE_DIR / "data/datasets/v1"


def load_jsonl(path):

    with path.open(
        "r", encoding="utf-8-sig"
    ) as file:

        return [
            json.loads(line)
            for line in file
            if line.strip()
        ]


def inspect_dataset(records, name):

    print(f"\n===== {name.upper()} =====")

    print("Total samples:", len(records))

    intents = Counter(
        row["intent"]
        for row in records
    )

    languages = Counter(
        row["language"]
        for row in records
    )

    print("\nIntent distribution:")

    for intent, count in intents.most_common():

        percentage = count / len(records) * 100

        print(
            f"{intent}: {count} "
            f"({percentage:.2f}%)"
        )

    print("\nLanguage distribution:")

    for language, count in languages.items():

        print(f"{language}: {count}")

    return intents


def main():

    train = load_jsonl(
        DATA_DIR / "train.jsonl"
    )

    validation = load_jsonl(
        DATA_DIR / "validation.jsonl"
    )

    print("===== KRISIVEDA V3 DATA AUDIT =====")

    train_intents = inspect_dataset(
        train, "training"
    )

    val_intents = inspect_dataset(
        validation, "validation"
    )

    print("\n===== CLASS COVERAGE =====")

    for intent in sorted(
        train_intents.keys() | val_intents.keys()
    ):

        print(
            f"{intent}: "
            f"Train={train_intents[intent]}, "
            f"Validation={val_intents[intent]}"
        )

    print("\n===== TRAINING QUESTION EXAMPLES =====")

    for intent in train_intents:

        print(f"\n--- {intent} ---")

        examples = [
            row["question"]
            for row in train
            if row["intent"] == intent
        ]

        for question in examples[:4]:
            print(question)

    print("\nDataset inspection completed.")


if __name__ == "__main__":
    main()
