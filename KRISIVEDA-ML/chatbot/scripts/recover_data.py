
import json
from pathlib import Path
from collections import Counter

BASE_DIR = Path(__file__).resolve().parent.parent
AUDIT_DIR = BASE_DIR / "data" / "audit"

INPUT_FILE = AUDIT_DIR / "audited_knowledge.jsonl"
OUTPUT_FILE = AUDIT_DIR / "recovered_knowledge.jsonl"

# Manually extracted summaries from the original PDF pages.
RECOVERED_TEXT = {
    ("Quarter-3-RTIReport6.pdf", 15): (
        "Mechanical Rice Transplanting\n"
        "Manual rice transplanting involves nursery raising, "
        "uprooting seedlings, transportation and planting. "
        "The document reports a labour requirement of about "
        "280-350 man-hours per hectare.\n"
        "Mechanical transplanting can reduce labour requirements. "
        "Mat nursery techniques are suitable for certain "
        "mechanical transplanters.\n"
        "The described machine uses a 3-4 hp diesel engine "
        "and covers eight rows with 23 cm row spacing. "
        "Plant spacing can be adjusted to 10 or 12 cm.\n"
        "Mat nursery seed preparation involves soaking seeds "
        "for one day and incubating them for one day. "
        "The described method uses a seed rate of 50 kg/ha."
    ),

    ("Quarter-3-RTIReport6.pdf", 16): (
        "Mat Nursery Preparation\n"
        "Prepare raised and levelled nursery beds. "
        "Spread a plastic sheet over the beds. "
        "Mix soil, farmyard manure and water to prepare slurry. "
        "Spread the mixture inside the nursery mat frame. "
        "Distribute sprouted seeds evenly over the mats.\n"
        "The described method uses 100-110 g of sprouted "
        "seed per mat and approximately 500-600 mats "
        "per hectare of main field.\n"
        "Keep the nursery mats moist. Seedlings are described "
        "as suitable for transplanting after 15-20 days "
        "when they reach a height of 12-15 cm.\n"
        "Proper puddling and levelling of the main field "
        "are important for mechanical transplanting."
    ),

    ("Quarter-3-RTIReport6.pdf", 17): (
        "Paddy Transplanter Operation\n"
        "A thin film of water helps the movement of the "
        "transplanter and reduces soil adhesion.\n"
        "Check gearbox oil, fuel and specified lubrication "
        "points before operation. Monitor missing hills, "
        "planting depth, plant spacing and the number "
        "of seedlings per hill.\n"
        "Stones and foreign materials may obstruct "
        "seedling-picking mechanisms.\n"
        "The document reports that the described machine "
        "can transplant approximately one hectare in "
        "eight hours, with 2-3 percent missing hills "
        "and an estimated net saving of about 45 percent "
        "compared with manual transplanting.\n"
        "These figures refer to the machine and conditions "
        "described in the source, not all transplanters."
    )
}

records = []
pending = []
stats = Counter()

with INPUT_FILE.open("r", encoding="utf-8") as file:

    for line in file:

        if not line.strip():
            continue

        record = json.loads(line)

        key = (record["source"], record["page"])
        status = record["audit_status"]

        if key in RECOVERED_TEXT:

            record["original_extracted_text"] = record["text"]
            record["text"] = RECOVERED_TEXT[key]
            record["word_count"] = len(record["text"].split())

            record["audit_status"] = "partial_recovery"
            record["extraction_method"] = "manual_summary"
            record["needs_review"] = True

            records.append(record)
            stats["recovered_pages"] += 1

        elif status == "provisional_pass":

            records.append(record)
            stats["original_pages"] += 1

        elif status == "excluded_nonessential":

            stats["excluded_pages"] += 1

        else:

            pending.append(record)
            stats["pending_pages"] += 1


with OUTPUT_FILE.open("w", encoding="utf-8") as file:

    for record in records:
        file.write(
            json.dumps(record, ensure_ascii=False) + "\n"
        )


with (AUDIT_DIR / "pending_recovery.jsonl").open(
    "w", encoding="utf-8"
) as file:

    for record in pending:
        file.write(
            json.dumps(record, ensure_ascii=False) + "\n"
        )


print("\n===== KRISIVEDA RECOVERY REPORT =====")
print(f"Original pages: {stats['original_pages']}")
print(f"Recovered pages: {stats['recovered_pages']}")
print(f"Excluded pages: {stats['excluded_pages']}")
print(f"Pending pages: {stats['pending_pages']}")
print(f"Total candidate pages: {len(records)}")

print(f"Total words: {sum(r['word_count'] for r in records)}")

print(f"\nSaved to: {OUTPUT_FILE}")
print("Recovery completed successfully!")
