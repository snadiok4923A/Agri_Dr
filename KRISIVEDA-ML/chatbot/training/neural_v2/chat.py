import torch

from .answer import answer_question
from .model import NeuralReranker, feature_vector
from .retriever import load_chunks
from .bilingual_retriever import BilingualRetriever
from .query_processor import process_query
from .features import extract_features
from .train import MODEL_DIR, TOP_K


class KrisivedaChatbot:

    def __init__(self):

        self.device = torch.device(
            "cuda" if torch.cuda.is_available()
            else "cpu"
        )

        self.chunks = load_chunks()

        self.retriever = BilingualRetriever(
            self.chunks
        )

        self.model = NeuralReranker().to(
            self.device
        )

        checkpoint = torch.load(
            MODEL_DIR / "best.pt",
            map_location=self.device,
            weights_only=True
        )

        self.model.load_state_dict(
            checkpoint["model_state_dict"]
        )

        self.model.eval()

        self.epoch = checkpoint["epoch"]

    @torch.inference_mode()
    def search(self, question):

        processed = process_query(question)

        if not processed:
            return []

        candidates = self.retriever.search(
            question,
            top_k=TOP_K
        )

        if not candidates:
            return []

        vectors = []

        for candidate in candidates:

            chunk = candidate["chunk"]

            features = extract_features(
                processed,
                chunk["text"]
            )

            features["tfidf_score"] = (
                candidate["score"]
            )

            vectors.append(
                feature_vector(features)
            )

        inputs = torch.tensor(
            vectors,
            dtype=torch.float32,
            device=self.device
        )

        scores = self.model(inputs)
        scores = scores.cpu().tolist()

        results = []

        for candidate, score in zip(
            candidates, scores
        ):

            results.append({
                "chunk": candidate["chunk"],
                "tfidf_score": candidate["score"],
                "neural_score": score
            })

        results.sort(
            key=lambda x: x["neural_score"],
            reverse=True
        )

        return results


def main():

    print("=" * 50)
    print("       KRISIVEDA AI - NEURAL V2")
    print("=" * 50)

    chatbot = KrisivedaChatbot()

    print("Device:", chatbot.device)
    print("Model epoch:", chatbot.epoch)
    print("Knowledge chunks:", len(chatbot.chunks))
    print("Model loaded successfully.")
    print("Mode: Retrieval and Answer Extraction")
    print("Type 'exit' to quit.")

    while True:

        question = input("\nYou: ").strip()

        if question.lower() in (
            "exit", "quit", "q"
        ):
            print("KRISIVEDA: Goodbye!")
            break

        if not question:
            continue

        response = answer_question(
            question,
            chatbot.search
        )

        print("\nKRISIVEDA:", response)


if __name__ == "__main__":
    main()
