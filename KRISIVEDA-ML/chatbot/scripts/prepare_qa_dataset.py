
import csv
import json
import random
from pathlib import Path
from collections import defaultdict, Counter

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "datasets"

INPUT_FILE = DATA_DIR / "knowledge_chunks.jsonl"
OUTPUT_FILE = DATA_DIR / "qa_annotation.csv"

SAMPLES_PER_SOURCE = 5
rng = random.Random(42)

# Initial sources for the pilot dataset.
SOURCE_INTENTS = {
    "Rice.pdf": "disease_pest_management",
    "CRRIs-varieties-1968-2024.pdf": "rice_variety",
    "NRRI_Research-Bulletin-No-55.pdf": "rice_variety",
    "3.-leaflet_nrrivariety_final.pdf": "rice_variety",
    "Quarter-3-RTIReport6.pdf": "cultivation",
    "Rice-based-cropping-systems.pdf": "crop_management"
}

SEEDS = [
    {
        "source": "CRRIs-varieties-1968-2024.pdf",
        "page": 1,
        "anchor": "80-110 days",
        "question_en": "How long do early-maturing upland rice varieties usually take to mature?",
        "answer_en": "About 80 to 110 days.",
        "question_bn": "আগাম জাতের উঁচু জমির ধান পরিপক্ব হতে কত দিন লাগে?",
        "answer_bn": "প্রায় ৮০ থেকে ১১০ দিন।"
    },
    {
        "source": "NRRI_Research-Bulletin-No-55.pdf",
        "page": 7,
        "anchor": "32 innovative rice varieties",
        "question_en": "How many innovative rice varieties did NRRI notify during 2022-23 and 2023-24?",
        "answer_en": "32 rice varieties.",
        "question_bn": "২০২২-২৩ এবং ২০২৩-২৪ সময়ে NRRI কতটি নতুন ধানের জাত নোটিফাই করেছিল?",
        "answer_bn": "৩২টি ধানের জাত।"
    },
    {
        "source": "3.-leaflet_nrrivariety_final.pdf",
        "page": 2,
        "anchor": "133 varieties including hybrids",
        "question_en": "How many rice varieties had NRRI released according to this leaflet?",
        "answer_en": "133 varieties, including hybrids, at the time of publication.",
        "question_bn": "এই প্রকাশনা অনুযায়ী NRRI কতটি ধানের জাত প্রকাশ করেছিল?",
        "answer_bn": "প্রকাশনার সময় পর্যন্ত হাইব্রিডসহ ১৩৩টি জাত।"
    }
]


def normalize(text):
    return " ".join(text.lower().split())


with INPUT_FILE.open("r", encoding="utf-8") as file:
    chunks = [
        json.loads(line)
        for line in file
        if line.strip()
    ]


eligible = [
    chunk for chunk in chunks
    if chunk["source"] in SOURCE_INTENTS
    and not chunk["needs_review"]
]


def make_row(chunk):
    return {
        "chunk_id": chunk["chunk_id"],
        "source": chunk["source"],
        "page": chunk["page"],
        "suggested_intent": SOURCE_INTENTS[chunk["source"]],
        "context": chunk["text"],
        "evidence": "",
        "question_en": "",
        "answer_en": "",
        "question_bn": "",
        "answer_bn": "",
        "review_status": "pending",
        "review_notes": ""
    }


rows = []
used_pages = set()
seed_count = 0

# Add starter questions only when the matching
# source passage exists in the extracted chunks.
for seed in SEEDS:

    matches = [
        chunk for chunk in eligible
        if chunk["source"] == seed["source"]
        and chunk["page"] == seed["page"]
        and normalize(seed["anchor"])
        in normalize(chunk["text"])
    ]

    if not matches:
        print("Seed needs manual review:", seed["source"])
        continue

    chunk = matches[0]
    row = make_row(chunk)

    for field in [
        "question_en", "answer_en",
        "question_bn", "answer_bn"
    ]:
        row[field] = seed[field]

    row["review_notes"] = "Starter QA: verify against source"

    rows.append(row)

    used_pages.add((chunk["source"], chunk["page"]))
    seed_count += 1


# Select diverse pages from each document.
grouped = defaultdict(list)

for chunk in eligible:
    grouped[chunk["source"]].append(chunk)


for source, source_chunks in sorted(grouped.items()):

    rng.shuffle(source_chunks)

    selected = 0

    for chunk in source_chunks:

        page_key = (source, chunk["page"])

        if page_key in used_pages:
            continue

        rows.append(make_row(chunk))
        used_pages.add(page_key)

        selected += 1

        if selected >= SAMPLES_PER_SOURCE:
            break


if not rows:
    raise SystemExit("No eligible samples found!")


# Protect existing manual annotations.
if OUTPUT_FILE.exists():
    raise SystemExit(
        "Annotation file already exists. "
        "It has not been overwritten."
    )


with OUTPUT_FILE.open(
    "w", encoding="utf-8-sig", newline=""
) as file:

    writer = csv.DictWriter(
        file,
        fieldnames=list(rows[0].keys())
    )

    writer.writeheader()
    writer.writerows(rows)


print("\n===== KRISIVEDA QA DATASET REPORT =====")
print(f"Total knowledge chunks: {len(chunks)}")
print(f"Starter questions: {seed_count}")
print(f"Annotation samples: {len(rows)}")

print("\n===== SAMPLES PER SOURCE =====")

for source, count in Counter(
    row["source"] for row in rows
).items():
    print(f"{source}: {count}")

print(f"\nSaved to: {OUTPUT_FILE}")
print("QA annotation dataset created!")
