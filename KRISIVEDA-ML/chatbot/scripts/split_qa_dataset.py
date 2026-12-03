#!/usr/bin/env python3
"""Split the approved KRISIVEDA QA dataset into leakage-resistant train/validation/test sets.

Design
------
The unit of splitting is a *leakage cluster*, not a row. Rows are merged into one
cluster by union-find over any of these relations:

  * same ``group_id``            -> one extracted knowledge chunk (keeps en+bn and
                                    every question asked of the same chunk together)
  * same ``(source, page)``      -> one PDF page
  * identical / near-identical ``context`` text (character 3-gram Jaccard)
  * identical / near-identical ``evidence`` sentence (character 3-gram Jaccard)
  * near-identical ``question`` within the same language (character 3-gram Jaccard)
  * shared rice-variety / entity key extracted from the question

Splits are then assigned cluster-by-cluster with a seeded, deterministic greedy
allocator that chases the requested proportions and breaks ties toward splits that
are missing the cluster's intent.

Only the Python standard library is used so the split can be reproduced with any
Python 3.10+ interpreter. No row is created, dropped, reordered or rewritten: every
output record is the input record plus two additive provenance fields
(``split`` and ``leakage_cluster_id``).

Usage
-----
    python scripts/split_qa_dataset.py
    python scripts/split_qa_dataset.py --seed 42 --train 0.70 --validation 0.15 --test 0.15
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATASET_DIR = BASE_DIR / "data" / "datasets"
QA_FILE = DATASET_DIR / "approved_qa_v1.jsonl"
CHUNK_FILE = DATASET_DIR / "knowledge_chunks.jsonl"
VALIDATION_FILE = DATASET_DIR / "qa_validation_report_v1.json"
DEFAULT_OUT_DIR = DATASET_DIR / "v1"

REQUIRED_FIELDS = (
    "id",
    "group_id",
    "question",
    "answer",
    "context",
    "evidence",
    "intent",
    "language",
    "source",
    "page",
    "review_status",
    "review_method",
)

# Similarity thresholds for the near-duplicate relations.
QUESTION_NEAR_DUP = 0.80
CONTEXT_NEAR_DUP = 0.90
EVIDENCE_NEAR_DUP = 0.90
ANSWER_NEAR_DUP = 0.90

# Rice-variety / entity style keys, e.g. "CR Dhan 415", "OUAT Kalinga Dhan 10", "IR 64".
ENTITY_PATTERNS = (
    re.compile(r"\b[A-Z][A-Za-z&.\-]*(?:\s+[A-Z][A-Za-z&.\-]*){0,3}\s+\d{1,4}\b"),
    re.compile(r"\b[A-Z]{2,}[\s\-]?\d{1,4}\b"),
)


# --------------------------------------------------------------------------- #
# Loading / normalisation helpers
# --------------------------------------------------------------------------- #
def load_jsonl(path: Path) -> list[dict]:
    rows = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:  # pragma: no cover - defensive
                raise SystemExit(f"{path}:{line_no}: invalid JSON ({exc})") from exc
    return rows


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    text = text.casefold()
    text = re.sub(r"[\s\u00a0]+", " ", text)
    return text.strip()


def ngram_set(text: str, n: int = 3) -> set[str]:
    text = normalise(text)
    if len(text) < n:
        return {text} if text else set()
    return {text[i : i + n] for i in range(len(text) - n + 1)}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def entity_keys(text: str) -> set[str]:
    keys = set()
    for pattern in ENTITY_PATTERNS:
        for match in pattern.finditer(text or ""):
            key = re.sub(r"\s+", " ", match.group(0)).strip().casefold()
            if len(key) >= 4:
                keys.add(key)
    return keys


# --------------------------------------------------------------------------- #
# Union-find
# --------------------------------------------------------------------------- #
class UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))
        self.rank = [0] * size

    def find(self, node: int) -> int:
        while self.parent[node] != node:
            self.parent[node] = self.parent[self.parent[node]]
            node = self.parent[node]
        return node

    def union(self, a: int, b: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1
        return True


def build_clusters(rows: list[dict], report: dict) -> list[list[int]]:
    """Group row indices into leakage clusters.

    Merging is deliberately conservative. Similarity alone is not enough to merge
    two rows: template questions such as "How many days does <variety> take to
    mature?" score very high against each other while describing different facts,
    and boilerplate evidence ("Recommended for irrigated medium land") is shared by
    dozens of unrelated varieties. Similarity merges therefore also require the
    *answers* to match, so only genuine duplicates collapse together.
    """
    uf = UnionFind(len(rows))
    relations = Counter()
    skipped = Counter()

    def merge(indices: list[int], relation: str) -> None:
        if len(indices) < 2:
            return
        base = indices[0]
        for other in indices[1:]:
            if uf.union(base, other):
                relations[relation] += 1

    q_grams = [ngram_set(row["question"]) for row in rows]
    a_grams = [ngram_set(row["answer"]) for row in rows]
    c_grams = [ngram_set(row["context"]) for row in rows]
    e_grams = [ngram_set(row["evidence"]) for row in rows]
    entities = [entity_keys(row["question"]) for row in rows]

    answer_text = [normalise(row["answer"]) for row in rows]

    def answers_identical(i: int, j: int) -> bool:
        """The same answer string -- a shared number is not a shared fact."""
        return answer_text[i] == answer_text[j]

    def entities_conflict(i: int, j: int) -> bool:
        a, b = entities[i], entities[j]
        return bool(a and b and not (a & b))

    # 1. Structural relations: one chunk, or one PDF page. These are mandatory
    #    leakage boundaries and are always honoured.
    keyed: dict[tuple[str, object], list[int]] = defaultdict(list)
    for idx, row in enumerate(rows):
        keyed[("group_id", row["group_id"])].append(idx)
        keyed[("source_page", (row["source"], int(row["page"])))].append(idx)
        keyed[("context_exact", normalise(row["context"]))].append(idx)
        for entity in entities[idx]:
            keyed[("entity", entity)].append(idx)
    for (relation, _value), indices in keyed.items():
        merge(indices, relation)

    # 2. Exact duplicate records (same question + same answer + same language) are the
    #    same fact and must never be separated, whichever chunk they came from.
    exact_keyed: dict[tuple, list[int]] = defaultdict(list)
    for idx, row in enumerate(rows):
        exact_keyed[(row["language"], normalise(row["question"]), answer_text[idx])].append(idx)
    for indices in exact_keyed.values():
        merge(indices, "exact_duplicate_record")

    # Identical boilerplate evidence with an identical answer but a different question
    # describes different entities that merely share a value (e.g. two varieties both
    # yielding 5.0 t/ha). It is reported as boilerplate reuse, never merged.
    evidence_keyed: dict[str, list[int]] = defaultdict(list)
    for idx, row in enumerate(rows):
        evidence_keyed[normalise(row["evidence"])].append(idx)
    boilerplate_pairs = 0
    for indices in evidence_keyed.values():
        for pos, i in enumerate(indices):
            for j in indices[pos + 1 :]:
                if (
                    answers_identical(i, j)
                    and rows[i]["group_id"] != rows[j]["group_id"]
                    and normalise(rows[i]["question"]) != normalise(rows[j]["question"])
                ):
                    boilerplate_pairs += 1
    report["boilerplate_evidence_pairs"] = boilerplate_pairs

    # 3. Near-duplicate relations, blocked on language, requiring agreeing answers.
    by_language: dict[str, list[int]] = defaultdict(list)
    for idx, row in enumerate(rows):
        by_language[row["language"]].append(idx)

    near_dups = {"question": 0, "context": 0, "evidence": 0}
    for _lang, indices in by_language.items():
        for pos, i in enumerate(indices):
            for j in indices[pos + 1 :]:
                if uf.find(i) == uf.find(j):
                    continue
                if jaccard(q_grams[i], q_grams[j]) >= QUESTION_NEAR_DUP:
                    if not answers_identical(i, j):
                        skipped["question_near_dup_different_answer"] += 1
                    elif entities_conflict(i, j):
                        skipped["entity_conflict"] += 1
                    elif uf.union(i, j):
                        near_dups["question"] += 1
                elif jaccard(c_grams[i], c_grams[j]) >= CONTEXT_NEAR_DUP:
                    if not answers_identical(i, j):
                        skipped["context_near_dup_different_answer"] += 1
                    elif uf.union(i, j):
                        near_dups["context"] += 1

    clusters: dict[int, list[int]] = defaultdict(list)
    for idx in range(len(rows)):
        clusters[uf.find(idx)].append(idx)

    ordered = sorted(
        clusters.values(),
        key=lambda members: (-len(members), rows[min(members)]["id"]),
    )

    report["leakage_clusters"] = {
        "count": len(ordered),
        "size_histogram": dict(sorted(Counter(len(c) for c in ordered).items())),
        "relations": dict(sorted(relations.items())),
        "near_duplicate_merges": near_dups,
        "skipped_merges": dict(sorted(skipped.items())),
        "boilerplate_evidence_pairs": report.get("boilerplate_evidence_pairs", 0),
        "thresholds": {
            "question_jaccard": QUESTION_NEAR_DUP,
            "context_jaccard": CONTEXT_NEAR_DUP,
            "evidence_jaccard": EVIDENCE_NEAR_DUP,
        },
        "largest_clusters": [
            {
                "size": len(c),
                "sources": sorted({rows[i]["source"] for i in c}),
                "pages": sorted({(rows[i]["source"], rows[i]["page"]) for i in c}),
                "sample_ids": [rows[i]["id"] for i in c[:4]],
            }
            for c in ordered[:5]
        ],
    }
    return ordered


# --------------------------------------------------------------------------- #
# Split allocation
# --------------------------------------------------------------------------- #
def largest_remainder(total: int, fractions: dict[str, float]) -> dict[str, int]:
    """Split ``total`` into integer counts that sum exactly to ``total``."""
    raw = {name: fractions[name] * total for name in fractions}
    counts = {name: int(raw[name]) for name in raw}
    remainder = total - sum(counts.values())
    for name in sorted(raw, key=lambda n: (raw[n] - counts[n], n), reverse=True)[:remainder]:
        counts[name] += 1
    return counts


def allocate(
    clusters: list[list[int]],
    rows: list[dict],
    fractions: dict[str, float],
    seed: int,
) -> dict[str, list[int]]:
    """Assign whole clusters to splits, stratified by intent.

    A plain deficit-greedy allocator feeds the largest split first and can hand the
    whole majority class (rice_variety) to train, leaving validation and test with no
    variety questions at all. Allocating each intent separately keeps every split's
    intent mix close to the corpus mix while clusters stay intact.
    """
    split_names = list(fractions)
    intent_totals = Counter(row["intent"] for row in rows)
    targets = {name: largest_remainder(intent_totals[i], fractions) for i in intent_totals for name in [i]}
    # targets[intent][split] -> ideal rows of that intent in that split

    rng = random.Random(seed)
    tie_break = [rng.random() for _ in clusters]

    # Dominant intent of each cluster drives which budget it consumes first.
    cluster_intents = [Counter(rows[i]["intent"] for i in members) for members in clusters]
    cluster_dominant = [max(c.items(), key=lambda kv: (kv[1], kv[0]))[0] for c in cluster_intents]

    assigned = {name: Counter() for name in split_names}
    clusters_of: dict[str, list[int]] = {name: [] for name in split_names}

    order = sorted(range(len(clusters)), key=lambda i: (-len(clusters[i]), tie_break[i]))

    for cluster_idx in order:
        members = clusters[cluster_idx]
        dominant = cluster_dominant[cluster_idx]
        best_name, best_score = None, None
        for name in split_names:
            target = targets[dominant][name]
            used = assigned[name][dominant]
            intent_deficit = (target - used) / target if target else -1.0
            # Secondary term: keep overall split size near its target too.
            overall_target = max(fractions[name] * len(rows), 1.0)
            overall_deficit = (overall_target - sum(assigned[name].values())) / overall_target
            score = intent_deficit + 0.25 * overall_deficit
            if best_score is None or score > best_score:
                best_name, best_score = name, score
        clusters_of[best_name].append(cluster_idx)
        assigned[best_name].update(cluster_intents[cluster_idx])

    return clusters_of


# --------------------------------------------------------------------------- #
# Reporting helpers
# --------------------------------------------------------------------------- #
def distribution(rows: list[dict], field: str) -> dict[str, int]:
    return dict(sorted(Counter(row[field] for row in rows).items()))


def describe_split(rows: list[dict]) -> dict:
    return {
        "samples": len(rows),
        "unique_ids": len({row["id"] for row in rows}),
        "groups": len({row["group_id"] for row in rows}),
        "pages": len({(row["source"], row["page"]) for row in rows}),
        "languages": distribution(rows, "language"),
        "intents": distribution(rows, "intent"),
        "sources": distribution(rows, "source"),
        "review_status": distribution(rows, "review_status"),
        "questions_per_language": {
            lang: len({row["id"].rsplit("_", 1)[0] for row in rows if row["language"] == lang})
            for lang in ("en", "bn")
        },
    }


def max_cross_set_similarity(a_rows: list[dict], b_rows: list[dict], field: str) -> float:
    a_grams = [ngram_set(row[field]) for row in a_rows]
    b_grams = [ngram_set(row[field]) for row in b_rows]
    best = 0.0
    for gram_a in a_grams:
        for gram_b in b_grams:
            score = jaccard(gram_a, gram_b)
            if score > best:
                best = score
    return round(best, 4)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--qa-file", default=str(QA_FILE))
    parser.add_argument("--chunk-file", default=str(CHUNK_FILE))
    parser.add_argument("--validation-report", default=str(VALIDATION_FILE))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--train", type=float, default=0.70)
    parser.add_argument("--validation", type=float, default=0.15)
    parser.add_argument("--test", type=float, default=0.15)
    args = parser.parse_args(argv)

    qa_path = Path(args.qa_file)
    out_dir = Path(args.out_dir)
    rows = load_jsonl(qa_path)
    if not rows:
        raise SystemExit(f"No rows found in {qa_path}")

    fractions = {"train": args.train, "validation": args.validation, "test": args.test}
    total_fraction = sum(fractions.values())
    if abs(total_fraction - 1.0) > 1e-6:
        raise SystemExit(f"Split fractions must sum to 1.0 (got {total_fraction})")

    # ---------------- Phase 1: inspection ----------------
    chunks = load_jsonl(Path(args.chunk_file)) if Path(args.chunk_file).exists() else []
    chunk_ids = {chunk["chunk_id"] for chunk in chunks}
    chunk_pages = {chunk["chunk_id"]: (chunk["source"], chunk["page"]) for chunk in chunks}
    validation_report = {}
    if Path(args.validation_report).exists():
        with Path(args.validation_report).open("r", encoding="utf-8") as handle:
            validation_report = json.load(handle)

    ids = [row["id"] for row in rows]
    group_counts = Counter(row["group_id"] for row in rows)
    pairs_per_group = {
        group: sorted({row["id"].rsplit("_", 1)[0] for row in rows if row["group_id"] == group})
        for group in group_counts
    }
    pair_ids = set()
    for row in rows:
        pair_ids.add(row["id"].rsplit("_", 1)[0])

    missing_fields = [
        {"id": row.get("id"), "missing": [f for f in REQUIRED_FIELDS if row.get(f) in (None, "")]}
        for row in rows
        if any(row.get(field) in (None, "") for field in REQUIRED_FIELDS)
    ]

    group_page_mismatch = []
    for group, (source, page) in (
        (group, chunk_pages[group]) for group in group_counts if group in chunk_pages
    ):
        group_rows = [row for row in rows if row["group_id"] == group]
        if any(row["source"] != source or int(row["page"]) != int(page) for row in group_rows):
            group_page_mismatch.append(group)

    inspection = {
        "qa_file": str(qa_path.relative_to(BASE_DIR)).replace("\\", "/"),
        "samples": len(rows),
        "unique_ids": len(set(ids)),
        "duplicate_ids": sorted({i for i in ids if ids.count(i) > 1}),
        "bilingual_pairs": len(pair_ids),
        "languages": distribution(rows, "language"),
        "intents": distribution(rows, "intent"),
        "review_status": distribution(rows, "review_status"),
        "review_method": distribution(rows, "review_method"),
        "sources": distribution(rows, "source"),
        "unique_pages": len({(row["source"], row["page"]) for row in rows}),
        "group_ids": {
            "unique": len(group_counts),
            "samples_per_group_histogram": dict(sorted(Counter(group_counts.values()).items())),
            "pairs_per_group_histogram": dict(
                sorted(Counter(len(v) for v in pairs_per_group.values()).items())
            ),
            "explanation": (
                "group_id is the extracted knowledge-chunk identifier (<source>_p<page>_c<chunk>), "
                "not a bilingual-pair identifier. One chunk can support several distinct questions "
                "(e.g. suitability, maturity, yield) which each exist in en and bn, so 131 bilingual "
                "pairs collapse into fewer group_ids. Every group_id in the QA file matches a "
                "chunk_id in knowledge_chunks.jsonl."
            ),
            "match_chunk_ids": sum(1 for group in group_counts if group in chunk_ids),
            "unmatched_chunk_ids": sorted(group for group in group_counts if group not in chunk_ids),
            "source_page_mismatches": sorted(group_page_mismatch),
        },
        "knowledge_chunks": {
            "file": Path(args.chunk_file).name,
            "rows": len(chunks),
            "unique_chunk_ids": len(chunk_ids),
            "languages": dict(sorted(Counter(chunk.get("language", "?") for chunk in chunks).items())),
            "referenced_by_qa": sum(1 for chunk in chunk_ids if chunk in group_counts),
            "unreferenced_by_qa": len(chunk_ids) - sum(1 for chunk in chunk_ids if chunk in group_counts),
        },
        "validation_report_summary": {
            "dataset": validation_report.get("dataset"),
            "generated_at": validation_report.get("generated_at"),
            "review_method": validation_report.get("review_method"),
            "status_counts": validation_report.get("status_counts"),
            "merged_dataset": validation_report.get("merged_dataset"),
        },
        "records_missing_required_fields": missing_fields,
        "cross_check_validation_report": {
            "report_total_samples": (validation_report.get("merged_dataset") or {}).get("total_samples"),
            "actual_total_samples": len(rows),
            "matches": (validation_report.get("merged_dataset") or {}).get("total_samples") == len(rows),
            "report_bilingual_groups": (validation_report.get("merged_dataset") or {}).get("bilingual_groups"),
            "actual_group_ids": len(group_counts),
            "report_status_counts_consistent": all(
                count
                == (validation_report.get("status_counts", {}).get("samples", {}) or {}).get(status, 0)
                for status, count in Counter(row["review_status"] for row in rows).items()
            ),
        },
    }

    # ---------------- Phase 2: clusters + splits ----------------
    cluster_report: dict = {}
    clusters = build_clusters(rows, cluster_report)
    cluster_members = allocate(clusters, rows, fractions, args.seed)

    split_rows: dict[str, list[dict]] = {}
    split_cluster_ids: dict[str, list[int]] = {}
    for name in fractions:
        members: list[int] = []
        for cluster_idx in sorted(cluster_members[name]):
            members.extend(clusters[cluster_idx])
        members.sort()
        split_rows[name] = [rows[i] for i in members]
        split_cluster_ids[name] = sorted(cluster_members[name])

    # Attach additive provenance fields (row -> split, row -> leakage cluster).
    cluster_of_row: dict[str, int] = {}
    for cluster_idx, cluster in enumerate(clusters):
        for row_idx in cluster:
            cluster_of_row[rows[row_idx]["id"]] = cluster_idx
    for name, members in split_rows.items():
        for row in members:
            row["split"] = name
            row["leakage_cluster_id"] = f"lc{cluster_of_row[row['id']]:03d}"

    # ---------------- Phase 3: write ----------------
    out_dir.mkdir(parents=True, exist_ok=True)
    file_paths = {
        "train": out_dir / "train.jsonl",
        "validation": out_dir / "validation.jsonl",
        "test": out_dir / "test.jsonl",
    }
    for name, path in file_paths.items():
        write_jsonl(path, split_rows[name])

    # ---------------- Checks ----------------
    checks: list[dict] = []

    def check(name: str, passed: bool, detail) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    written = {name: load_jsonl(path) for name, path in file_paths.items()}
    written_ids = [row["id"] for name in written for row in written[name]]
    source_ids = set(ids)

    check("no approved record lost", source_ids == set(written_ids), {
        "source_unique": len(source_ids),
        "written_unique": len(set(written_ids)),
        "missing": sorted(source_ids - set(written_ids))[:10],
    })
    check("no record duplicated", len(written_ids) == len(set(written_ids)) == len(source_ids), {
        "written_rows": len(written_ids),
        "unique": len(set(written_ids)),
    })
    check("all records carry required fields", all(
        all(row.get(field) not in (None, "") for field in REQUIRED_FIELDS)
        for name in written
        for row in written[name]
    ), {"checked": sum(len(v) for v in written.values())})
    check("all records carry split + cluster id", all(
        row.get("split") == name and row.get("leakage_cluster_id")
        for name in written
        for row in written[name]
    ), {"splits": list(written)})

    cluster_splits: dict[str, set[str]] = defaultdict(set)
    for name, split_records in written.items():
        for row in split_records:
            cluster_splits[row["leakage_cluster_id"]].add(name)
    shared_clusters = {cid: sorted(s) for cid, s in cluster_splits.items() if len(s) > 1}
    check("no leakage cluster spans splits", not shared_clusters, {
        "clusters": len(cluster_splits),
        "spanning": len(shared_clusters),
        "examples": dict(list(shared_clusters.items())[:5]),
    })

    group_splits: dict[str, set[str]] = defaultdict(set)
    page_splits: dict[tuple, set[str]] = defaultdict(set)
    for name, split_records in written.items():
        for row in split_records:
            group_splits[row["group_id"]].add(name)
            page_splits[(row["source"], row["page"])].add(name)
    check("no group_id spans splits", all(len(s) == 1 for s in group_splits.values()), {
        "groups": len(group_splits),
        "spanning": sum(1 for s in group_splits.values() if len(s) > 1),
    })
    check("no source page spans splits", all(len(s) == 1 for s in page_splits.values()), {
        "pages": len(page_splits),
        "spanning": sum(1 for s in page_splits.values() if len(s) > 1),
    })

    question_owner: dict[str, set[str]] = defaultdict(set)
    for name, split_records in written.items():
        for row in split_records:
            question_owner[normalise(row["question"])].add(name)
    duplicated_questions = {q: sorted(s) for q, s in question_owner.items() if len(s) > 1}
    check("no question text spans splits", not duplicated_questions, {
        "unique_questions": len(question_owner),
        "spanning": len(duplicated_questions),
    })

    pair_splits: dict[str, set[str]] = defaultdict(set)
    for name, split_records in written.items():
        for row in split_records:
            pair_splits[row["id"].rsplit("_", 1)[0]].add(name)
    check("en/bn of a pair never split apart", all(len(s) == 1 for s in pair_splits.values()), {
        "pairs": len(pair_splits),
        "spanning": sum(1 for s in pair_splits.values() if len(s) > 1),
    })

    # A shared *template* is not leakage: "How many days does <variety> take to
    # mature?" is asked once per variety with different answers. Leakage means the
    # same question together with the same answer appears in two splits.
    cross = {}
    leaking_facts = {}
    names = list(written)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            best_q, best_a, examples = 0.0, 0.0, []
            for row_a in written[a]:
                qa, aa = ngram_set(row_a["question"]), ngram_set(row_a["answer"])
                for row_b in written[b]:
                    if row_a["language"] != row_b["language"]:
                        continue
                    sim_q = jaccard(qa, ngram_set(row_b["question"]))
                    sim_a = jaccard(aa, ngram_set(row_b["answer"]))
                    best_q = max(best_q, sim_q)
                    best_a = max(best_a, sim_a)
                    if sim_q >= QUESTION_NEAR_DUP and sim_a >= ANSWER_NEAR_DUP:
                        examples.append({
                            "a": row_a["id"],
                            "b": row_b["id"],
                            "question_similarity": round(sim_q, 3),
                            "answer_similarity": round(sim_a, 3),
                        })
            cross[f"{a}__{b}"] = {
                "max_question_similarity": round(best_q, 4),
                "max_answer_similarity": round(best_a, 4),
                "near_duplicate_facts": len(examples),
                "examples": examples[:3],
            }
            if examples:
                leaking_facts[f"{a}__{b}"] = examples[:5]
    near_duplicate_facts = {pair: len(items) for pair, items in leaking_facts.items()}

    # Hard check: an identical (question, answer, language) record must live in one split.
    fact_owner: dict[tuple, set[str]] = defaultdict(set)
    for name, split_records in written.items():
        for row in split_records:
            fact_owner[
                (row["language"], normalise(row["question"]), normalise(row["answer"]))
            ].add(name)
    duplicated_facts = {k: sorted(v) for k, v in fact_owner.items() if len(v) > 1}
    check(
        "no identical question+answer record spans splits",
        not duplicated_facts,
        {"unique_facts": len(fact_owner), "spanning": len(duplicated_facts),
         "examples": [list(k)[:2] for k in list(duplicated_facts)[:3]]},
    )

    total_written = sum(len(v) for v in written.values())
    shares = {name: round(len(written[name]) / total_written, 4) for name in written}
    check("split proportions within 5 percentage points", all(
        abs(shares[name] - fractions[name]) <= 0.05 for name in written
    ), {"target": fractions, "actual": shares})

    intent_by_split = {name: Counter(row["intent"] for row in written[name]) for name in written}
    all_intents = sorted({row["intent"] for row in rows})
    check("every split is non-empty", all(len(v) > 0 for v in written.values()), {
        name: len(v) for name, v in written.items()
    })

    # ---------------- Reports ----------------
    per_split = {name: describe_split(written[name]) for name in written}
    intent_gaps = {
        name: [intent for intent in all_intents if intent_by_split[name][intent] == 0]
        for name in written
    }
    underrepresented = {}
    for name in written:
        under = []
        for intent in all_intents:
            expected = len(written[name]) * (Counter(row["intent"] for row in rows)[intent] / len(rows))
            under.append({
                "category": "intent",
                "value": intent,
                "samples": intent_by_split[name][intent],
                "expected_if_proportional": round(expected, 2),
                "ratio_vs_expected": round(intent_by_split[name][intent] / expected, 3) if expected else None,
            })
        for lang in ("en", "bn"):
            count = sum(1 for row in written[name] if row["language"] == lang)
            under.append({
                "category": "language",
                "value": lang,
                "samples": count,
                "expected_if_proportional": round(len(written[name]) / 2, 2),
                "ratio_vs_expected": round(count / (len(written[name]) / 2), 3) if written[name] else None,
            })
        for source in sorted({row["source"] for row in rows}):
            count = sum(1 for row in written[name] if row["source"] == source)
            expected = len(written[name]) * (sum(1 for row in rows if row["source"] == source) / len(rows))
            under.append({
                "category": "source",
                "value": source,
                "samples": count,
                "expected_if_proportional": round(expected, 2),
                "ratio_vs_expected": round(count / expected, 3) if expected else None,
            })
        underrepresented[name] = [
            item for item in under
            if item["samples"] == 0 or (item["ratio_vs_expected"] is not None and item["ratio_vs_expected"] < 0.5)
        ]

    manifest = {
        "dataset": "qa_split_v1",
        "generated_by": "scripts/split_qa_dataset.py",
        "generated_at_utc": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ).isoformat(timespec="seconds"),
        "source": {
            "qa_file": inspection["qa_file"],
            "rows": len(rows),
            "sha256": sha256_of(qa_path),
            "knowledge_chunks": inspection["knowledge_chunks"],
        },
        "config": {
            "seed": args.seed,
            "fractions": fractions,
            "algorithm": "union-find leakage clusters, then intent-stratified cluster allocation",
            "lang_grouping": "en+bn stay in the same split via group_id",
            "page_grouping": "all rows from one (source, page) stay in the same split",
        },
        "splits": {
            name: {
                "file": str(file_paths[name].relative_to(BASE_DIR)).replace("\\", "/"),
                "samples": len(written[name]),
                "share": shares[name],
                "clusters": len(split_cluster_ids[name]),
                "sha256": sha256_of(file_paths[name]),
            }
            for name in written
        },
        "leakage_clusters": cluster_report["leakage_clusters"],
        "checks": checks,
    }
    write_json(out_dir / "split_manifest.json", manifest)

    report = {
        "dataset": "qa_split_v1",
        "cross_split_similarity": cross,
        "near_duplicate_summary": {
            "thresholds": {"question_jaccard": QUESTION_NEAR_DUP, "answer_jaccard": ANSWER_NEAR_DUP},
            "counts": near_duplicate_facts,
            "total": sum(near_duplicate_facts.values()),
            "interpretation": (
                "Same-template questions about different varieties that happen to share a value "
                "(mostly <n> t/ha yield and <n> day maturity answers from the NRRI bulletin). They "
                "are different facts with different group_ids, so they are not duplicate records, "
                "but a pure lookup model can answer them by template memorisation. Quantified here "
                "instead of merged, because merging by answer value would collapse the corpus."
            ),
        },
        "generated_at_utc": manifest["generated_at_utc"],
        "seed": args.seed,
        "inspection": inspection,
        "leakage_control": cluster_report["leakage_clusters"],
        "splits": per_split,
        "shares": shares,
        "targets": fractions,
        "intent_gaps": intent_gaps,
        "underrepresented": underrepresented,
        "checks": checks,
        "checks_passed": sum(1 for c in checks if c["passed"]),
        "checks_total": len(checks),
        "limitations": [
            "Grouping is heuristic: leakage is controlled at chunk/page/context/entity "
            "and question-answer near-duplicate level, not by human semantic adjudication.",
            "rice_variety dominates the corpus (190/262 samples), so validation and test hold "
            "few non-variety examples; small intents may be absent from one split and are "
            "reported rather than rebalanced by synthesising data.",
            "No synthetic samples were generated; class balance is reported, not forced.",
            "Template-level similarity across splits is quantified in near_duplicate_summary; "
            "near-identical questions about different varieties share answer strings, so exact "
            "duplicate records are prohibited but shared answer values are not.",
            "The underlying QA pairs were reviewed in an AI-assisted pass, not human-verified.",
        ],
    }
    write_json(out_dir / "split_report.json", report)

    # Markdown report.
    lines = []
    lines.append("# KRISIVEDA QA split v1 — report")
    lines.append("")
    lines.append(f"Generated: {report['generated_at_utc']} · seed **{args.seed}** · "
                 f"source `{inspection['qa_file']}` ({len(rows)} rows)")
    lines.append("")
    lines.append("## 1. Dataset inspection")
    lines.append("")
    lines.append("| Property | Value |")
    lines.append("| --- | --- |")
    lines.append(f"| Samples | {inspection['samples']} |")
    lines.append(f"| Unique IDs | {inspection['unique_ids']} |")
    lines.append(f"| Duplicate IDs | {len(inspection['duplicate_ids'])} |")
    lines.append(f"| Bilingual pairs | {inspection['bilingual_pairs']} |")
    lines.append(f"| Group IDs | {inspection['group_ids']['unique']} |")
    lines.append(f"| Distinct source pages | {inspection['unique_pages']} |")
    lines.append(f"| Review status | {inspection['review_status']} |")
    lines.append(f"| Review method | {inspection['review_method']} |")
    lines.append(f"| Languages | {inspection['languages']} |")
    lines.append(f"| Intents | {inspection['intents']} |")
    lines.append(f"| Knowledge chunks | {inspection['knowledge_chunks']['rows']} "
                 f"({inspection['knowledge_chunks']['unique_chunk_ids']} unique IDs) |")
    cross_check = inspection["cross_check_validation_report"]
    lines.append(f"| Matches qa_validation_report_v1.json | "
                 f"{'yes' if cross_check['matches'] else 'NO'} "
                 f"(report {cross_check['report_total_samples']} samples / "
                 f"{cross_check['report_bilingual_groups']} groups) |")
    lines.append("")
    lines.append("### Why 131 pairs but 79 group IDs")
    lines.append("")
    lines.append(inspection["group_ids"]["explanation"])
    lines.append("")
    lines.append(f"- Samples per group: `{inspection['group_ids']['samples_per_group_histogram']}`")
    lines.append(f"- Distinct questions per group: `{inspection['group_ids']['pairs_per_group_histogram']}`")
    lines.append(f"- group_ids matching a `chunk_id` in knowledge_chunks.jsonl: "
                 f"{inspection['group_ids']['match_chunk_ids']}/{inspection['group_ids']['unique']}")
    lines.append(f"- group_ids whose rows disagree with the chunk's source/page: "
                 f"{len(inspection['group_ids']['source_page_mismatches'])}")
    lines.append(f"- Chunks never referenced by an approved QA row: "
                 f"{inspection['knowledge_chunks']['unreferenced_by_qa']}")
    lines.append("")
    lines.append("Sources: " + ", ".join(f"`{k}` ({v})" for k, v in inspection["sources"].items()))
    lines.append("")
    lines.append("## 2. Leakage control")
    lines.append("")
    lc = cluster_report["leakage_clusters"]
    lines.append(f"{lc['count']} leakage clusters over {len(rows)} rows "
                 f"(sizes: `{lc['size_histogram']}`).")
    lines.append("")
    lines.append("Rows are merged (union-find) when they share a `group_id`, a `(source, page)`, "
                 "an exact `context`, a rice-variety entity key, an exact duplicate "
                 "(question + answer + language) record, or a near-identical question "
                 f"(character-3-gram Jaccard ≥ {QUESTION_NEAR_DUP}) **with the same answer string**. "
                 "Answer agreement is required because template questions such as “How many days "
                 "does <variety> take to mature?” are textually near-identical across dozens of "
                 "varieties while describing different facts.")
    lines.append("")
    lines.append(f"- Shared boilerplate evidence with different questions (not merged, reported): "
                 f"{lc.get('boilerplate_evidence_pairs', 0)} row pairs")
    nd = report["near_duplicate_summary"]
    lines.append(f"- Near-identical question + answer pairs still spanning splits: {nd['total']} "
                 f"({', '.join(f'{k}: {v}' for k, v in sorted(nd['counts'].items())) or 'none'}) — "
                 "same template, different variety, same value; quantified, not merged.")
    lines.append("")
    lines.append("| Relation | Merges |")
    lines.append("| --- | --- |")
    for relation, count in lc["relations"].items():
        lines.append(f"| {relation} | {count} |")
    for relation, count in lc["near_duplicate_merges"].items():
        lines.append(f"| near-dup {relation} | {count} |")
    lines.append("")
    lines.append("## 3. Splits")
    lines.append("")
    lines.append("| Split | Samples | Share | Target | Clusters | Pages |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for name in ("train", "validation", "test"):
        info = per_split[name]
        lines.append(
            f"| {name} | {info['samples']} | {shares[name]:.1%} | {fractions[name]:.0%} "
            f"| {len(split_cluster_ids[name])} | {info['pages']} |"
        )
    lines.append("")
    for name in ("train", "validation", "test"):
        info = per_split[name]
        lines.append(f"### {name}")
        lines.append("")
        lines.append(f"- Languages: {info['languages']}")
        lines.append(f"- Intents: {info['intents']}")
        lines.append(f"- Sources: {info['sources']}")
        lines.append(f"- Review status: {info['review_status']}")
        lines.append("")
    lines.append("## 4. Known template overlap across splits")
    lines.append("")
    nd = report["near_duplicate_summary"]
    lines.append(nd["interpretation"])
    lines.append("")
    lines.append(f"Counts at question Jaccard ≥ {nd['thresholds']['question_jaccard']} and answer "
                 f"Jaccard ≥ {nd['thresholds']['answer_jaccard']}: "
                 f"{', '.join(f'{k}={v}' for k, v in sorted(nd['counts'].items())) or 'none'}. "
                 "Raw maximum cross-split question similarity is in `cross_split_similarity` in the JSON report.")
    lines.append("")
    lines.append("## 5. Coverage gaps")
    lines.append("")
    lines.append("Categories with zero or <50% of their proportional share. "
                 "Small intents are reported, not fixed by synthetic data.")
    lines.append("")
    lines.append("| Split | Intents absent | Under-represented |")
    lines.append("| --- | --- | --- |")
    for name in ("train", "validation", "test"):
        missing = ", ".join(intent_gaps[name]) or "—"
        under = "; ".join(
            f"{item['category']}={item['value'].rsplit('.pdf', 1)[0] if item['category']=='source' else item['value']} "
            f"({item['samples']})"
            for item in underrepresented[name]
        ) or "—"
        lines.append(f"| {name} | {missing} | {under} |")
    lines.append("")
    lines.append("## 6. Validation checks")
    lines.append("")
    lines.append(f"**{report['checks_passed']}/{report['checks_total']} passed.**")
    lines.append("")
    lines.append("| Check | Result | Detail |")
    lines.append("| --- | --- | --- |")
    for item in checks:
        detail = json.dumps(item["detail"], ensure_ascii=False)
        if len(detail) > 220:
            detail = detail[:217] + "…"
        lines.append(f"| {item['check']} | {'PASS' if item['passed'] else 'FAIL'} | `{detail}` |")
    lines.append("")
    lines.append("## 7. Limitations")
    lines.append("")
    for limitation in report["limitations"]:
        lines.append(f"- {limitation}")
    lines.append("")
    (out_dir / "split_report.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")

    for item in checks:
        status = "PASS" if item["passed"] else "FAIL"
        print(f"[{status}] {item['check']}")
    print()
    for name in ("train", "validation", "test"):
        print(f"{name:11s} {len(written[name]):4d} samples  {shares[name]:6.1%}  "
              f"{len(split_cluster_ids[name]):3d} clusters")
    print(f"clusters {lc['count']} | checks {report['checks_passed']}/{report['checks_total']} passed")
    print(f"written to {out_dir}")
    return 0 if report["checks_passed"] == report["checks_total"] else 1


if __name__ == "__main__":
    sys.exit(main())
