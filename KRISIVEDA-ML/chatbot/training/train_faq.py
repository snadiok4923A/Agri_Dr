
import json
import math
import sys
import unicodedata
from pathlib import Path
from collections import Counter

BASE_DIR = Path(__file__).resolve().parent.parent

DATA_FILE = BASE_DIR / "data/datasets/approved_qa.jsonl"
MODEL_DIR = BASE_DIR / "models/faq_v0"
MODEL_FILE = MODEL_DIR / "model.json"

MIN_SIMILARITY = 0.50


def normalize(text):
    text = unicodedata.normalize("NFC", text)
    return " ".join(text.casefold().split())


def tokenize(text):
    text = normalize(text)
    features = []

    # Character-level bi-grams and tri-grams
    for n in (2, 3):
        for i in range(len(text) - n + 1):
            features.append(text[i:i + n])

    return features


def vectorize(text, idf):
    counts = Counter(tokenize(text))

    vector = {
        token: count * idf[token]
        for token, count in counts.items()
        if token in idf
    }

    norm = math.sqrt(
        sum(value ** 2 for value in vector.values())
    )

    if norm == 0:
        return {}

    return {
        token: value / norm
        for token, value in vector.items()
    }


def cosine_similarity(a, b):
    return sum(
        value * b.get(token, 0)
        for token, value in a.items()
    )


def train():

    with DATA_FILE.open("r", encoding="utf-8") as file:
        records = [
            json.loads(line)
            for line in file
            if line.strip()
        ]

    if not records:
        raise SystemExit("No approved training samples!")

    document_frequency = Counter()

    for record in records:
        document_frequency.update(
            set(tokenize(record["question"]))
        )

    total = len(records)

    idf = {
        token: math.log(
            (1 + total) / (1 + frequency)
        ) + 1
        for token, frequency in document_frequency.items()
    }

    vectors = [
        vectorize(record["question"], idf)
        for record in records
    ]

    model = {
        "model_name": "KRISIVEDA FAQ V0",
        "architecture": "Custom TF-IDF",
        "training_samples": total,
        "idf": idf,
        "vectors": vectors,
        "records": records
    }

    MODEL_DIR.mkdir(parents=True, exist_ok=True)

    with MODEL_FILE.open("w", encoding="utf-8") as file:
        json.dump(model, file, ensure_ascii=False)

    print("\n===== KRISIVEDA NLP V0 =====")
    print("Architecture: Custom TF-IDF")
    print(f"Training samples: {total}")
    print(f"Vocabulary size: {len(idf)}")
    print("Languages: English, Bengali")
    print(f"Model saved: {MODEL_FILE}")
    print("Model fitting completed successfully!")


def chat():

    with MODEL_FILE.open("r", encoding="utf-8") as file:
        model = json.load(file)

    print("\n===== KRISIVEDA AI V0 =====")
    print("Experimental FAQ assistant")
    print("Type exit to close.\n")

    while True:

        question = input("You: ").strip()

        if question.lower() == "exit":
            break

        if not question:
            continue

        vector = vectorize(question, model["idf"])

        scores = [
            cosine_similarity(vector, item)
            for item in model["vectors"]
        ]

        best_index = max(
            range(len(scores)),
            key=lambda i: scores[i]
        )

        score = scores[best_index]
        record = model["records"][best_index]

        if score < MIN_SIMILARITY:

            print(
                "AI: I could not find a reliable "
                "matching question.\n"
            )
            continue

        print(f"Matched question: {record['question']}")
        print(f"AI: {record['answer']}")
        print(f"Similarity: {score:.4f}")
        print(f"Source: {record['source']}")
        print(f"Page: {record['page']}\n")


if __name__ == "__main__":

    if "--chat" in sys.argv:
        chat()
    else:
        train()
