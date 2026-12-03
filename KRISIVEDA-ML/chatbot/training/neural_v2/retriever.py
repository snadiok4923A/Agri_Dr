import json
import math

from pathlib import Path
from collections import Counter

from .features import normalize


BASE_DIR = Path(__file__).resolve().parents[2]

DATA_FILE = (
    BASE_DIR / "data/datasets/knowledge_chunks.jsonl"
)


def tokenize(text):
    text = normalize(text)
    tokens = []

    for n in (2, 3, 4):
        for i in range(len(text) - n + 1):
            tokens.append(text[i:i + n])

    return tokens


class TFIDFRetriever:

    def __init__(self, chunks):
        self.chunks = chunks
        self.idf = {}
        self.vectors = []

        self.fit()

    def fit(self):
        document_frequency = Counter()

        for chunk in self.chunks:
            tokens = set(tokenize(chunk["text"]))
            document_frequency.update(tokens)

        total_docs = len(self.chunks)

        self.idf = {
            token: math.log(
                (total_docs + 1) / (frequency + 1)
            ) + 1
            for token, frequency
            in document_frequency.items()
        }

        self.vectors = [
            self.vectorize(chunk["text"])
            for chunk in self.chunks
        ]

    def vectorize(self, text):
        counts = Counter(tokenize(text))

        vector = {
            token: count * self.idf[token]
            for token, count in counts.items()
            if token in self.idf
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

    def search(self, question, top_k=20):
        query_vector = self.vectorize(question)

        if not query_vector:
            return []

        results = []

        for chunk, vector in zip(
            self.chunks, self.vectors
        ):
            score = sum(
                value * vector.get(token, 0.0)
                for token, value in query_vector.items()
            )

            if score > 0:
                results.append({
                    "chunk": chunk,
                    "score": score
                })

        results.sort(
            key=lambda item: item["score"],
            reverse=True
        )

        return results[:top_k]


def load_chunks():
    with DATA_FILE.open(
        "r", encoding="utf-8-sig"
    ) as file:
        return [
            json.loads(line)
            for line in file
            if line.strip()
        ]


if __name__ == "__main__":
    chunks = load_chunks()

    print("===== KRISIVEDA RETRIEVER V2 =====")
    print("Knowledge chunks:", len(chunks))

    retriever = TFIDFRetriever(chunks)

    print("Vocabulary size:", len(retriever.idf))
    print("Index created successfully.")
    print("Type exit to close.")

    while True:
        question = input("\nYou: ").strip()

        if question.lower() == "exit":
            break

        if not question:
            continue

        results = retriever.search(question, top_k=20)

        if not results:
            print("No matching passages found.")
            continue

        for rank, result in enumerate(results[:3], 1):
            chunk = result["chunk"]

            print(f"\n--- Result {rank} ---")
            print("Score:", round(result["score"], 4))
            print("Source:", chunk["source"])
            print("Page:", chunk["page"])
            print("Text:", chunk["text"][:500])
