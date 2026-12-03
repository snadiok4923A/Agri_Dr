from .retriever import TFIDFRetriever, load_chunks
from .query_processor import process_query

from .evaluate_retriever import (
    load_validation,
    evaluate
)


class BilingualRetriever(TFIDFRetriever):

    def search(self, question, top_k=20):

        processed = process_query(question)

        if not processed:
            return []

        return super().search(processed, top_k)


if __name__ == "__main__":

    chunks = load_chunks()
    records = load_validation()

    retriever = BilingualRetriever(chunks)

    print("===== BILINGUAL RETRIEVER V2 =====")

    evaluate(retriever, records, "ALL")

    evaluate(
        retriever,
        [r for r in records if r["language"] == "en"],
        "ENGLISH"
    )

    evaluate(
        retriever,
        [r for r in records if r["language"] == "bn"],
        "BENGALI"
    )
