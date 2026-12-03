
import json
import re
from pathlib import Path
from collections import Counter

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT_FILE = (
    BASE_DIR / "data" / "audit" /
    "recovered_knowledge.jsonl"
)

OUTPUT_DIR = BASE_DIR / "data" / "datasets"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

CHUNK_SIZE = 180
OVERLAP = 35

if not 0 <= OVERLAP < CHUNK_SIZE:
    raise ValueError("Invalid chunk configuration")

if not INPUT_FILE.exists():
    raise SystemExit("Recovered knowledge not found!")


def create_chunks(text):
    # Locate words without destroying original line breaks.
    words = list(re.finditer(r"\S+", text))

    if not words:
        return

    start = 0

    while start < len(words):

        end = min(start + CHUNK_SIZE, len(words))

        char_start = words[start].start()
        char_end = words[end - 1].end()

        chunk_text = text[char_start:char_end]

        yield {
            "text": chunk_text,
            "word_count": end - start,
            "word_start": start,
            "word_end": end,
            "char_start": char_start,
            "char_end": char_end
        }

        if end == len(words):
            break

        start = end - OVERLAP


records = []
source_counts = Counter()
status_counts = Counter()
seen_ids = set()
total_pages = 0

with INPUT_FILE.open("r", encoding="utf-8") as file:

    for line in file:

        if not line.strip():
            continue

        page = json.loads(line)
        total_pages += 1

        source = page["source"]
        page_number = page["page"]

        for index, chunk in enumerate(
            create_chunks(page["text"]), start=1
        ):

            chunk_id = (
                f"{Path(source).stem}"
                f"_p{page_number:03d}"
                f"_c{index:03d}"
            )

            if chunk_id in seen_ids:
                raise ValueError(
                    f"Duplicate chunk ID: {chunk_id}"
                )

            seen_ids.add(chunk_id)

            record = {
                "chunk_id": chunk_id,
                "source": source,
                "page": page_number,
                "chunk_index": index,
                **chunk,
                "crop": "rice",
                "language": "en",
                "audit_status": page["audit_status"],
                "needs_review": page["needs_review"],
                "content_verified": False,
                "extraction_method": page.get(
                    "extraction_method", "pdf_text"
                )
            }

            records.append(record)
            source_counts[source] += 1
            status_counts[page["audit_status"]] += 1


if not records:
    raise SystemExit("No chunks generated!")


output_file = OUTPUT_DIR / "knowledge_chunks.jsonl"

with output_file.open("w", encoding="utf-8") as file:

    for record in records:

        file.write(
            json.dumps(record, ensure_ascii=False)
            + "\n"
        )


lengths = [r["word_count"] for r in records]

report = {
    "source_documents": len(source_counts),
    "input_pages": total_pages,
    "total_chunks": len(records),
    "chunk_size": CHUNK_SIZE,
    "overlap": OVERLAP,
    "minimum_words": min(lengths),
    "maximum_words": max(lengths),
    "average_words": round(
        sum(lengths) / len(lengths), 2
    ),
    "total_chunk_words": sum(lengths),
    "chunks_per_source": dict(source_counts),
    "chunks_by_audit_status": dict(status_counts)
}


with (OUTPUT_DIR / "chunking_report.json").open(
    "w", encoding="utf-8"
) as file:

    json.dump(report, file, indent=4)


print("\n===== KRISIVEDA KNOWLEDGE CHUNKING =====")

for key, value in report.items():

    if not isinstance(value, dict):
        print(f"{key}: {value}")

print("\n===== CHUNKS PER DOCUMENT =====")

for source, count in source_counts.items():
    print(f"{source}: {count}")

print(f"\nSaved to: {output_file}")
print("Knowledge chunking completed successfully!")
