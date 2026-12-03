
import json
from pathlib import Path
from collections import Counter

import pymupdf


BASE_DIR = Path(__file__).resolve().parent.parent

PDF_DIR = BASE_DIR / "data" / "raw_pdfs"
CLEANED_DIR = BASE_DIR / "data" / "cleaned"
AUDIT_DIR = BASE_DIR / "data" / "audit"
IMAGE_DIR = AUDIT_DIR / "recovery_images"

IMAGE_DIR.mkdir(parents=True, exist_ok=True)

INPUT_FILE = CLEANED_DIR / "cleaned_knowledge.jsonl"


# Manually verified pages containing useful information
RECOVERY_PAGES = {
    "Quarter-3-RTIReport6.pdf": {15, 16, 17},
    "Rice.pdf": {46}
}

# Manually verified non-essential pages
EXCLUDED_PAGES = {
    "2014-15-Adoption-of-Recommended-Doses-of-Fertilizers-on-Soil-Test-Basis-by-Farmers-for-Wheat-and-Rice-in-Punjab.pdf": {2},
    "3.-leaflet_nrrivariety_final.pdf": {1},
    "NRRI_Research-Bulletin-No-55.pdf": {1, 2, 64},
    "Quarter-3-RTIReport6.pdf": {1},
    "Rice.pdf": {1, 4, 5, 7, 53}
}

records = []
usable_records = []
recovery_records = []
stats = Counter()


with INPUT_FILE.open("r", encoding="utf-8") as file:

    for line in file:
        if not line.strip():
            continue

        record = json.loads(line)

        source = record["source"]
        page = record["page"]

        if page in RECOVERY_PAGES.get(source, set()):

            status = "recovery_required"

            with pymupdf.open(PDF_DIR / source) as doc:

                pdf_page = doc[page - 1]

                image_path = IMAGE_DIR / (
                    f"{Path(source).stem}_page_{page}.png"
                )

                pixmap = pdf_page.get_pixmap(
                    dpi=300,
                    alpha=False
                )

                pixmap.save(str(image_path))

            record["recovery_image"] = str(
                image_path.relative_to(BASE_DIR)
            )

            recovery_records.append(record)

        elif page in EXCLUDED_PAGES.get(source, set()):

            status = "excluded_nonessential"

        elif record["needs_review"]:

            status = "manual_review_required"

        else:

            status = "provisional_pass"
            usable_records.append(record)

        record["audit_status"] = status

        records.append(record)
        stats[status] += 1


def save_jsonl(path, data):

    with path.open("w", encoding="utf-8") as file:

        for record in data:

            file.write(
                json.dumps(record, ensure_ascii=False)
                + "\n"
            )


save_jsonl(
    AUDIT_DIR / "audited_knowledge.jsonl",
    records
)

save_jsonl(
    AUDIT_DIR / "provisional_knowledge.jsonl",
    usable_records
)

save_jsonl(
    AUDIT_DIR / "recovery_required.jsonl",
    recovery_records
)

report = {
    "total_pages": len(records),
    "provisional_pass": stats["provisional_pass"],
    "excluded_nonessential": stats["excluded_nonessential"],
    "recovery_required": stats["recovery_required"],
    "manual_review_required": stats["manual_review_required"]
}

with (AUDIT_DIR / "audit_report.json").open(
    "w", encoding="utf-8"
) as file:

    json.dump(report, file, indent=4)


print("\n===== KRISIVEDA DATA AUDIT REPORT =====")

for key, value in report.items():
    print(f"{key}: {value}")

print("\nAudit completed successfully!")
print(f"Saved to: {AUDIT_DIR}")
