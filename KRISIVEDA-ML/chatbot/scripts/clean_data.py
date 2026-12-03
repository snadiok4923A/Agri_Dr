
import json
import re
import hashlib
from pathlib import Path
from collections import Counter

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT_FILE = (
    BASE_DIR / "data" / "extracted" /
    "agricultural_knowledge.jsonl"
)

OUTPUT_DIR = BASE_DIR / "data" / "cleaned"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

if not INPUT_FILE.exists():
    raise SystemExit("Extracted dataset not found!")


def clean_text(text):
    # Normalize line endings
    text = text.replace("\r\n", "\n")
    text = text.replace("\r", "\n")

    # Remove invisible formatting characters
    text = text.replace("\x00", "")
    text = text.replace("\ufeff", "")
    text = text.replace("\u200b", "")

    # Remove extra horizontal spaces
    text = re.sub(r"[ \t]+", " ", text)

    # Preserve paragraphs and table line breaks
    text = re.sub(r"\n{3,}", "\n\n", text)

    return "\n".join(
        line.strip() for line in text.splitlines()
    ).strip()


def get_hash(text):
    normalized = re.sub(r"\s+", " ", text).strip()
    return hashlib.sha256(
        normalized.encode("utf-8")
    ).hexdigest()


records = []
review_records = []
seen_hashes = set()
stats = Counter()

with INPUT_FILE.open("r", encoding="utf-8") as file:

    for line in file:
        if not line.strip():
            continue

        record = json.loads(line)

        text = clean_text(record["text"])
        word_count = len(text.split())

        reasons = []

        stats["total_pages"] += 1
        stats["original_words"] += record["word_count"]

        if not text:
            reasons.append("empty_page")

        elif word_count < 30:
            reasons.append("low_text_content")

        if "\ufffd" in text:
            reasons.append("possible_encoding_problem")

        if text:
            content_hash = get_hash(text)

            if content_hash in seen_hashes:
                reasons.append("duplicate_content")

            seen_hashes.add(content_hash)

        cleaned_record = {
            **record,
            "text": text,
            "word_count": word_count,
            "needs_review": bool(reasons),
            "review_reasons": reasons
        }

        records.append(cleaned_record)

        if reasons:
            review_records.append(cleaned_record)
            stats["review_pages"] += 1
        else:
            stats["passed_pages"] += 1

        stats["cleaned_words"] += word_count


def save_jsonl(path, data):
    with path.open("w", encoding="utf-8") as file:
        for record in data:
            file.write(
                json.dumps(record, ensure_ascii=False)
                + "\n"
            )


save_jsonl(
    OUTPUT_DIR / "cleaned_knowledge.jsonl",
    records
)

save_jsonl(
    OUTPUT_DIR / "review_required.jsonl",
    review_records
)

report = {
    "total_pages": stats["total_pages"],
    "passed_pages": stats["passed_pages"],
    "review_pages": stats["review_pages"],
    "original_words": stats["original_words"],
    "cleaned_words": stats["cleaned_words"],
    "review_reasons": dict(Counter(
        reason
        for record in review_records
        for reason in record["review_reasons"]
    ))
}

with (OUTPUT_DIR / "cleaning_report.json").open(
    "w", encoding="utf-8"
) as file:
    json.dump(report, file, indent=4)


print("\n===== KRISIVEDA DATA CLEANING REPORT =====")

for key, value in report.items():
    print(f"{key}: {value}")

print("\n===== PAGES REQUIRING REVIEW =====")

for record in review_records:
    print(
        f"{record['source']} | "
        f"Page {record['page']} | "
        f"{', '.join(record['review_reasons'])}"
    )

print("\nData cleaning completed successfully!")
print(f"Saved to: {OUTPUT_DIR}")
