
import csv
import json
from pathlib import Path
from collections import Counter

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "datasets"

DRAFT_FILE = DATA_DIR / "qa_annotation_draft.csv"
CHUNK_FILE = DATA_DIR / "knowledge_chunks.jsonl"

REVIEWED_FILE = DATA_DIR / "qa_annotation_reviewed.csv"
TRAINING_FILE = DATA_DIR / "approved_qa.jsonl"

# Resume previous review if available.
input_file = (
    REVIEWED_FILE
    if REVIEWED_FILE.exists()
    else DRAFT_FILE
)

with input_file.open(
    "r", encoding="utf-8-sig", newline=""
) as file:
    reader = csv.DictReader(file)
    rows = list(reader)
    fields = reader.fieldnames

with CHUNK_FILE.open("r", encoding="utf-8") as file:
    chunks = {
        record["chunk_id"]: record
        for line in file
        if line.strip()
        for record in [json.loads(line)]
    }


def normalize(text):
    return " ".join(text.casefold().split())


def validate(row):

    required = [
        "chunk_id", "source", "page",
        "suggested_intent", "evidence",
        "question_en", "answer_en",
        "question_bn", "answer_bn"
    ]

    for field in required:
        if not row.get(field, "").strip():
            return False, f"Missing field: {field}"

    chunk = chunks.get(row["chunk_id"])

    if chunk is None:
        return False, "Unknown chunk ID"

    if row["source"] != chunk["source"]:
        return False, "Source mismatch"

    if str(row["page"]) != str(chunk["page"]):
        return False, "Page mismatch"

    if normalize(row["context"]) != normalize(chunk["text"]):
        return False, "Context mismatch"

    if normalize(row["evidence"]) not in normalize(chunk["text"]):
        return False, "Evidence not found"

    return True, "Passed structural validation"


def save_review():

    with REVIEWED_FILE.open(
        "w", encoding="utf-8-sig", newline=""
    ) as file:

        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


print("\n===== KRISIVEDA QA VALIDATION =====")

for index, row in enumerate(rows, start=1):

    if row["review_status"] != "pending":
        continue

    valid, reason = validate(row)

    if not valid:
        row["review_status"] = "needs_review"
        row["review_notes"] = reason
        save_review()
        continue

    print("\n" + "=" * 65)
    print(f"Record: {index}/{len(rows)}")
    print(f"Source: {row['source']}")
    print(f"Page: {row['page']}")
    print(f"Intent: {row['suggested_intent']}")

    print("\nEVIDENCE:")
    print(row["evidence"])

    print("\nENGLISH:")
    print("Q:", row["question_en"])
    print("A:", row["answer_en"])

    print("\nBENGALI:")
    print("Q:", row["question_bn"])
    print("A:", row["answer_bn"])

    print("\nCheck against the original PDF.")

    while True:

        choice = input(
            "\n[A]pprove / [R]eject / [S]kip / [Q]uit: "
        ).strip().lower()

        if choice in {"a", "r", "s", "q"}:
            break

    if choice == "q":
        break

    if choice == "a":
        row["review_status"] = "approved"
        row["review_notes"] = "Manually reviewed"

    elif choice == "r":
        row["review_status"] = "needs_review"
        row["review_notes"] = input("Reason: ")

    save_review()


# Export only manually approved and valid records.
training_records = []

for row in rows:

    if row["review_status"] != "approved":
        continue

    valid, reason = validate(row)

    if not valid:
        row["review_status"] = "needs_review"
        row["review_notes"] = reason
        continue

    for language in ["en", "bn"]:

        training_records.append({
            "id": f"{row['chunk_id']}_{language}",
            "group_id": row["chunk_id"],
            "question": row[f"question_{language}"],
            "answer": row[f"answer_{language}"],
            "context": row["context"],
            "evidence": row["evidence"],
            "intent": row["suggested_intent"],
            "language": language,
            "source": row["source"],
            "page": int(row["page"])
        })

save_review()

with TRAINING_FILE.open("w", encoding="utf-8") as file:

    for record in training_records:
        file.write(
            json.dumps(record, ensure_ascii=False) + "\n"
        )


stats = Counter(row["review_status"] for row in rows)

print("\n===== KRISIVEDA VALIDATION REPORT =====")

for status, count in stats.items():
    print(f"{status}: {count}")

print(f"Approved QA samples: {len(training_records)}")
print(f"Saved to: {TRAINING_FILE}")
print("Validation session completed!")
