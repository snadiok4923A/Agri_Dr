"""Review expansion drafts in bilingual pairs; preserve original V0 data."""
import json
from pathlib import Path
from collections import defaultdict, Counter

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / "data" / "datasets"
DRAFT = DATA / "qa_expansion_v1_draft.jsonl"
CHUNKS = DATA / "knowledge_chunks.jsonl"
ORIGINAL = DATA / "approved_qa.jsonl"
DECISIONS = DATA / "qa_expansion_v1_review.json"
OUTPUT = DATA / "approved_qa_v1.jsonl"


def read_jsonl(path):
    with path.open(encoding="utf-8-sig") as f:
        return [json.loads(line) for line in f if line.strip()]


def normalize(s):
    return " ".join(s.casefold().split())


def write_atomic(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def main():
    chunks = {r["chunk_id"]: r for r in read_jsonl(CHUNKS)}
    original = read_jsonl(ORIGINAL)
    drafts = read_jsonl(DRAFT)
    all_rows = original + drafts
    if len({r["id"] for r in all_rows}) != len(all_rows):
        raise ValueError("Duplicate QA IDs")

    for r in all_rows:
        c = chunks[r["group_id"]]
        if (r["source"] != c["source"] or r["page"] != c["page"]
                or normalize(r["context"]) != normalize(c["text"])
                or not normalize(r["evidence"])
                or normalize(r["evidence"]) not in normalize(c["text"])):
            raise ValueError("Source/evidence mismatch: " + r["id"])
        if not r["question"].strip() or not r["answer"].strip():
            raise ValueError("Empty question/answer: " + r["id"])

    groups = defaultdict(list)
    for row in drafts:
        groups[row["fact_id"]].append(row)
    for key, rows in groups.items():
        if len(rows) != 2 or {r["language"] for r in rows} != {"en", "bn"}:
            raise ValueError("Invalid bilingual group: " + key)

    decisions = json.loads(DECISIONS.read_text(encoding="utf-8")) if DECISIONS.exists() else {}
    # A decision is tied to the exact draft content, not just its ID.
    import hashlib
    def fingerprint(rows):
        return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def state(key):
        d = decisions.get(key, {})
        return d.get("status", "pending") if d.get("fingerprint") == fingerprint(groups[key]) else "pending"

    def save():
        write_atomic(DECISIONS, json.dumps(decisions, ensure_ascii=False, indent=2))
        records = original + [
            {**row, "review_status": "approved"}
            for key, rows in groups.items() if state(key) == "approved"
            for row in rows
        ]
        write_atomic(OUTPUT, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
        return len(records)

    print(f"Original QA: {len(original)} | Draft QA: {len(drafts)} | Review groups: {len(groups)}")
    print("Structural validation passed. This does not verify factual accuracy.")
    try:
        for i, (key, rows) in enumerate(groups.items(), 1):
            if state(key) != "pending":
                continue
            print(f"\n[{i}/{len(groups)}] {rows[0]['source']} | PDF page {rows[0]['page']}")
            print("Evidence:", rows[0]["evidence"])
            for row in sorted(rows, key=lambda r: r["language"], reverse=True):
                print(f"{row['language']}: {row['question']}\nAnswer: {row['answer']}")
            print("Compare with original PDF and verify both languages.")
            while True:
                choice = input("[A]pprove / [R]eject / [S]kip / [Q]uit: ").strip().lower()
                if choice in {"a", "r", "s", "q"}:
                    break
            if choice == "q":
                break
            if choice in {"a", "r"}:
                decisions[key] = {"status": "approved" if choice == "a" else "rejected",
                                  "fingerprint": fingerprint(rows)}
                save()
    except (KeyboardInterrupt, EOFError):
        print("\nReview stopped.")
    finally:
        total = save()
        print("Review groups:", dict(Counter(state(key) for key in groups)))
        print("Combined approved QA:", total)
        print("Saved:", OUTPUT)
        print("Original V0 file unchanged.")


if __name__ == "__main__":
    main()
