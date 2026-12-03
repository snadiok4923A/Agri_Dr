"""Data loading, leakage-safe positive sets and batch construction.

Leakage rules enforced here
---------------------------
* Only the ``train`` split is iterated for gradient updates. Validation and test
  rows are read solely by the evaluation code, and never influence the
  tokenizer, the positive sets, the optimiser or the checkpoint choice.
* The retrieval corpus is the complete, label-free set of 547 knowledge chunks
  for every split. No chunk is dropped because a held-out question points at it.
* Bilingual pairs and multiple questions of one chunk are separate queries but
  map to the same chunk target; the loss pools them as positives rather than
  treating them as false negatives.
* A training query's *known positives* are: its own chunk, every chunk from the
  same (source, page) -- overlapping context -- and any chunk whose text
  contains the row's supporting evidence sentence. These sets are built from
  training metadata only.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

import torch
from torch.utils.data import Dataset

from .tokenizer import HashingTokenizer, normalize_text

PAD_ID = 0


# --------------------------------------------------------------------------- #
# Raw loading
# --------------------------------------------------------------------------- #
def load_jsonl(path: str | Path) -> list[dict]:
    rows: list[dict] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:  # pragma: no cover - defensive
                raise ValueError(f"{path}:{line_no}: invalid JSON ({exc})") from exc
    return rows


def verify_split_integrity(
    splits: dict[str, list[dict]], chunk_ids: Iterable[str]
) -> dict:
    """Fail loudly if the frozen split files are inconsistent or leaky."""
    chunk_id_set = set(chunk_ids)
    report: dict = {"splits": {}, "problems": []}

    seen: dict[str, str] = {}
    for name, rows in splits.items():
        ids = [row["id"] for row in rows]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            report["problems"].append(f"{name}: duplicate ids {duplicates[:3]}")
        for row_id in ids:
            if row_id in seen and seen[row_id] != name:
                report["problems"].append(f"{row_id} in both {seen[row_id]} and {name}")
            seen[row_id] = name
        missing_targets = sorted({r["group_id"] for r in rows} - chunk_id_set)
        if missing_targets:
            report["problems"].append(f"{name}: targets missing from corpus {missing_targets[:3]}")
        empty = [r["id"] for r in rows if not (r.get("question") or "").strip()]
        if empty:
            report["problems"].append(f"{name}: empty questions {empty[:3]}")
        report["splits"][name] = {
            "samples": len(rows),
            "unique_ids": len(set(ids)),
            "groups": len({r["group_id"] for r in rows}),
            "languages": _count(rows, "language"),
            "intents": _count(rows, "intent"),
        }

    train_groups = {r["group_id"] for r in splits.get("train", [])}
    held_out = set()
    for name in ("validation", "test"):
        held_out |= {r["group_id"] for r in splits.get(name, [])}
    leaked = sorted(train_groups & held_out)
    # Shared chunk ids across splits are allowed by the group-aware splitter only
    # when the page-level cluster boundary kept them together; the splitter
    # reports zero, so any overlap here is a real problem.
    if leaked:
        report["problems"].append(f"group ids in train and held-out splits: {leaked[:5]}")

    report["total_samples"] = sum(len(rows) for rows in splits.values())
    report["ok"] = not report["problems"]
    return report


def _count(rows: Sequence[dict], field: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row[field]] = counts.get(row[field], 0) + 1
    return dict(sorted(counts.items()))


# --------------------------------------------------------------------------- #
# Corpus
# --------------------------------------------------------------------------- #
@dataclass
class ChunkCorpus:
    rows: list[dict]
    tokenizer: HashingTokenizer
    features: list[list[int]] = field(init=False)
    normalized_text: list[str] = field(init=False)
    page_keys: list[tuple[str, int]] = field(init=False)

    def __post_init__(self) -> None:
        self.features = [self.tokenizer.encode(row["text"]) for row in self.rows]
        self.normalized_text = [normalize_text(row["text"]) for row in self.rows]
        self.page_keys = [(row["source"], int(row["page"])) for row in self.rows]
        self.ids = [row["chunk_id"] for row in self.rows]
        self.index = {chunk_id: i for i, chunk_id in enumerate(self.ids)}
        if len(self.index) != len(self.ids):
            raise ValueError("duplicate chunk_id in corpus")

    def __len__(self) -> int:
        return len(self.rows)

    def batch_tensors(self, indices: Sequence[int], device: str = "cpu") -> tuple[torch.Tensor, torch.Tensor]:
        encoded = [self.features[i] for i in indices]
        width = max(1, max((len(ids) for ids in encoded), default=1))
        ids = torch.zeros((len(encoded), width), dtype=torch.long)
        mask = torch.zeros((len(encoded), width), dtype=torch.float)
        for row, token_ids in enumerate(encoded):
            if not token_ids:
                continue
            ids[row, : len(token_ids)] = torch.tensor(token_ids, dtype=torch.long)
            mask[row, : len(token_ids)] = 1.0
        return ids.to(device), mask.to(device)

    def all_tensors(self, device: str = "cpu") -> tuple[torch.Tensor, torch.Tensor]:
        return self.batch_tensors(list(range(len(self))), device=device)

    def page_of(self, index: int) -> tuple[str, int]:
        return self.page_keys[index]


def encode_corpus(
    model,
    corpus: ChunkCorpus,
    device: str,
    batch_size: int = 64,
    gradients: bool = False,
) -> torch.Tensor:
    """Embed every chunk, in sub-batches to bound activation memory."""
    embeddings = []
    context = torch.enable_grad() if gradients else torch.no_grad()
    with context:
        for start in range(0, len(corpus), batch_size):
            indices = list(range(start, min(start + batch_size, len(corpus))))
            ids, mask = corpus.batch_tensors(indices, device=device)
            embeddings.append(model(ids, mask))
    return torch.cat(embeddings, dim=0)


# --------------------------------------------------------------------------- #
# Known-positive sets
# --------------------------------------------------------------------------- #
def build_known_positives(
    row: dict,
    corpus: ChunkCorpus,
    evidence_min_chars: int = 40,
) -> list[int]:
    """Chunk indices that must not be treated as negatives for this query."""
    positives: set[int] = set()

    target = corpus.index.get(row["group_id"])
    if target is None:
        raise KeyError(f"target chunk {row['group_id']} not in corpus")
    positives.add(target)

    page_key = (row["source"], int(row["page"]))
    for index, key in enumerate(corpus.page_keys):
        if key == page_key:
            positives.add(index)

    evidence = normalize_text(row.get("evidence", ""))
    if len(evidence) >= evidence_min_chars:
        for index, text in enumerate(corpus.normalized_text):
            if evidence in text:
                positives.add(index)

    return sorted(positives)


@dataclass
class QueryExample:
    row_id: str
    question_ids: list[int]
    positive_indices: list[int]
    target_index: int
    language: str
    intent: str
    source: str
    page: int
    split: str


class QADataset(Dataset):
    """Query examples with padded token ids and known-positive chunk indices."""

    def __init__(
        self,
        rows: Sequence[dict],
        corpus: ChunkCorpus,
        tokenizer: HashingTokenizer,
        split: str,
        with_positives: bool = True,
        max_query_tokens: int | None = None,
    ) -> None:
        self.examples: list[QueryExample] = []
        self.max_query_tokens = max_query_tokens
        for row in rows:
            target = corpus.index.get(row["group_id"])
            if target is None:
                raise KeyError(f"target chunk {row['group_id']} not in corpus")
            positives = (
                build_known_positives(row, corpus) if with_positives else [target]
            )
            self.examples.append(
                QueryExample(
                    row_id=row["id"],
                    question_ids=tokenizer.cap(
                        tokenizer.encode(row["question"]), max_query_tokens
                    ),
                    positive_indices=positives,
                    target_index=target,
                    language=row["language"],
                    intent=row["intent"],
                    source=row["source"],
                    page=int(row["page"]),
                    split=split,
                )
            )

    def __len__(self) -> int:
        return len(self.examples)

    def __getitem__(self, index: int) -> QueryExample:
        return self.examples[index]


def collate_queries(
    examples: Sequence[QueryExample], device: str = "cpu"
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Pad a batch and build its (B, num_chunks) positive mask."""
    width = max(1, max(len(ex.question_ids) for ex in examples))
    ids = torch.zeros((len(examples), width), dtype=torch.long)
    mask = torch.zeros((len(examples), width), dtype=torch.float)
    for row, example in enumerate(examples):
        if not example.question_ids:
            continue
        ids[row, : len(example.question_ids)] = torch.tensor(
            example.question_ids, dtype=torch.long
        )
        mask[row, : len(example.question_ids)] = 1.0
    positive_mask = torch.zeros((len(examples), 0), dtype=torch.bool)
    return ids.to(device), mask.to(device), positive_mask


def collate_train(
    examples: Sequence[QueryExample], num_chunks: int, device: str = "cpu"
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    ids, mask, _ = collate_queries(examples, device=device)
    positive_mask = torch.zeros((len(examples), num_chunks), dtype=torch.bool)
    for row, example in enumerate(examples):
        positive_mask[row, torch.tensor(example.positive_indices, dtype=torch.long)] = True
    if not bool(positive_mask.any(dim=1).all()):
        raise ValueError("a training query ended up with no positive chunk")
    return ids, mask, positive_mask.to(device)
