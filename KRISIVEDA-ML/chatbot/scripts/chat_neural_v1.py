"""Interactive terminal probe for KRISIVEDA Neural Retriever V1.

    python scripts/chat_neural_v1.py                       # interactive prompt
    python scripts/chat_neural_v1.py --query "..."          # one-shot
    python scripts/chat_neural_v1.py --query "..." --top-k 3 --show-text

The tool retrieves passages. It does not generate answers, dosages, yield
rankings or diagnoses. Scores printed are cosine similarities in the learned
embedding space, not calibrated confidence probabilities.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import torch

BASE_DIR = Path(__file__).resolve().parents[1]  # .../KRISIVEDA-ML/chatbot
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from training.neural_v1.dataset import ChunkCorpus, collate_queries, encode_corpus, load_jsonl  # noqa: E402
from training.neural_v1.tokenizer import HashingTokenizer  # noqa: E402
from training.neural_v1.train import load_checkpoint  # noqa: E402

LOW_SCORE_NOTE = (
    "Retrieval score is low: no passage in the index is close to this question. "
    "KRISIVEDA cannot establish a reliable answer from the available documents. "
    "Please rephrase, or consult an extension officer / the source PDFs directly."
)
DISCLAIMER = (
    "Passages only - no generated answer. Scores are cosine similarities between learned "
    "embeddings (range -1..1), not probabilities. Verify any dosage, variety or diagnosis "
    "in the cited PDF page before acting on it."
)


def preview(text: str, limit: int = 420) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checkpoint", default=str(BASE_DIR / "models" / "neural_retriever_v1" / "best.pt"))
    parser.add_argument("--query", default=None, help="one-shot query instead of an interactive loop")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--show-text", action="store_true", help="print a passage preview")
    parser.add_argument("--low-score-threshold", type=float, default=0.35)
    args = parser.parse_args(argv)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    checkpoint_path = Path(args.checkpoint)
    if not checkpoint_path.exists():
        print(f"No checkpoint at {checkpoint_path}. Train the model first:")
        print("  python training/neural_v1/train.py")
        return 1

    model, payload = load_checkpoint(checkpoint_path, device)
    model.eval()
    config = payload["config"]
    tokenizer_cfg = config["tokenizer"]
    tokenizer = HashingTokenizer(
        ngram_range=tuple(tokenizer_cfg["ngram_range"]),
        num_buckets=int(tokenizer_cfg["num_buckets"]),
        max_tokens=int(tokenizer_cfg["max_chunk_tokens"]),
    )
    corpus = ChunkCorpus(load_jsonl(BASE_DIR / config["data"]["chunks"]), tokenizer)
    with torch.no_grad():
        chunk_embeddings = encode_corpus(model, corpus, device=device)

    print(f"KRISIVEDA Neural Retriever V1 - epoch {payload['epoch']} - "
          f"{payload.get('parameter_count', '?'):,} params - {len(corpus)} chunks indexed - {device}")
    print(DISCLAIMER)
    print()

    def answer(question: str) -> None:
        question = question.strip()
        if not question:
            return
        example_ids = tokenizer.cap(
            tokenizer.encode(question), int(tokenizer_cfg["max_query_tokens"])
        )
        if not example_ids:
            print("Empty feature set for that input (too short after normalisation).")
            return
        with torch.no_grad():
            ids = torch.zeros((1, len(example_ids)), dtype=torch.long, device=device)
            ids[0] = torch.tensor(example_ids, dtype=torch.long, device=device)
            mask = torch.ones((1, len(example_ids)), dtype=torch.float, device=device)
            query = model(ids, mask)
            scores = (query @ chunk_embeddings.T).squeeze(0)
        top = torch.topk(scores, k=min(args.top_k, len(corpus)))
        print(f"query: {question}")
        for rank, (score, index) in enumerate(zip(top.values.tolist(), top.indices.tolist()), 1):
            row = corpus.rows[index]
            print(
                f"  {rank}. score {score:+.4f} | {row['source']} p.{row['page']} | "
                f"{row['chunk_id']}"
            )
            if args.show_text:
                print(f"     {preview(row['text'])}")
        if top.values[0].item() < args.low_score_threshold:
            print()
            print(f"  ! {LOW_SCORE_NOTE}")
        print()

    if args.query:
        answer(args.query)
        return 0

    print("Type a question (empty line or Ctrl+C to quit).")
    while True:
        try:
            question = input("> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question.strip():
            break
        answer(question)
    return 0


if __name__ == "__main__":
    sys.exit(main())
