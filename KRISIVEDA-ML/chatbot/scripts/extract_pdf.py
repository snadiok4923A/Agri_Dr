
import json
from pathlib import Path

import pymupdf
from tqdm import tqdm


BASE_DIR = Path(__file__).resolve().parent.parent

PDF_DIR = BASE_DIR / "data" / "raw_pdfs"
OUTPUT_DIR = BASE_DIR / "data" / "extracted"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

pdf_files = sorted(PDF_DIR.glob("*.pdf"))

if not pdf_files:
    raise SystemExit("No PDF files found!")

records = []
total_pages = 0
total_words = 0
review_pages = 0

for pdf_path in tqdm(pdf_files, desc="Extracting PDFs"):

    with pymupdf.open(pdf_path) as document:

        for page_number, page in enumerate(document, start=1):

            text = page.get_text("text", sort=True).strip()
            word_count = len(text.split())
            needs_review = word_count < 30

            records.append({
                "id": f"{pdf_path.stem}_{page_number}",
                "source": pdf_path.name,
                "page": page_number,
                "text": text,
                "word_count": word_count,
                "needs_review": needs_review
            })

            total_pages += 1
            total_words += word_count
            review_pages += int(needs_review)


output_file = OUTPUT_DIR / "agricultural_knowledge.jsonl"

with output_file.open("w", encoding="utf-8") as file:
    for record in records:
        file.write(json.dumps(record, ensure_ascii=False) + "\n")


print("\n===== KRISIVEDA EXTRACTION REPORT =====")
print(f"PDF files: {len(pdf_files)}")
print(f"Total pages: {total_pages}")
print(f"Total words: {total_words}")
print(f"Pages requiring review: {review_pages}")
print(f"Saved to: {output_file}")
print("Extraction completed successfully!")
