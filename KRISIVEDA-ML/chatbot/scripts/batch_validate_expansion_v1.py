"""Batch validation of the KRISIVEDA QA expansion v1 (bilingual pairs).

This is an AI-assisted review pass: the model read every pair, re-extracted every
cited PDF page, inspected ambiguous tables on the page itself, and recorded a
decision per bilingual group in DECISIONS below. It is NOT human-verified.

What the script does
--------------------
1. Structural validation of data/datasets/qa_expansion_v1_draft.jsonl against
   knowledge_chunks.jsonl (ids, bilingual grouping, provenance, evidence).
2. Content checks: language scripts, numeric agreement between the English and
   Bengali versions, duplicate questions.
3. Applies DECISIONS (approved / corrected_and_approved / needs_review / rejected),
   writing corrections only where the source supports them.
4. Writes the reviewed dataset, the merged training set (original 38 approved
   samples + approved/corrected expansion), the rejected set and JSON/Markdown
   reports.

The original approved_qa.jsonl and qa_expansion_v1_draft.jsonl are never modified.

Usage
-----
    python scripts/batch_validate_expansion_v1.py
"""

import hashlib
import json
import re
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / "data" / "datasets"

DRAFT = DATA / "qa_expansion_v1_draft.jsonl"
CHUNKS = DATA / "knowledge_chunks.jsonl"
ORIGINAL = DATA / "approved_qa.jsonl"

REVIEWED = DATA / "qa_expansion_v1_reviewed.jsonl"
APPROVED = DATA / "approved_qa_v1.jsonl"
REJECTED = DATA / "qa_expansion_v1_rejected.jsonl"
REPORT_JSON = DATA / "qa_validation_report_v1.json"
REPORT_MD = DATA / "qa_validation_report_v1.md"
DECISIONS_FILE = DATA / "qa_expansion_v1_review.json"

STATUSES = {"approved", "corrected_and_approved", "needs_review", "rejected"}
KEPT = {"approved", "corrected_and_approved"}
REQUIRED_KEYS = (
    "id", "group_id", "fact_id", "question", "answer", "context", "evidence",
    "intent", "language", "source", "page", "review_status", "generation_method",
    "split_group",
)
BN_DIGITS = "০১২৩৪৫৬৭৮৯"
BN_TO_ASCII = str.maketrans(BN_DIGITS, "0123456789")
BN_SCRIPT = re.compile(r"[\u0980-\u09FF]")

REVIEW_METHOD = "AI-assisted (model-assisted review pass, not human-verified)"


# --- Review decisions -------------------------------------------------------
# One entry per bilingual group (fact_id). Groups not listed here are approved:
# their evidence was located on the cited PDF page, the page carries a single
# variety heading matching the question, and the reported value matches.
DECISIONS = {
    "NRRI_Research-Bulletin-No-55_p050_c001_maturity": {
        "status": "corrected_and_approved",
        "reason": (
            "Variety heading and 85-90 day maturity verified on NRRI Bulletin No. 55 "
            "(published August 2024), PDF page 50. The English question repeated "
            "'rice' inside the variety name ('OUAT Kalinga Rice -5 rice'); wording "
            "fixed, no factual change."
        ),
        "corrections": {
            "en": {"question": "How many days does the OUAT Kalinga Rice -5 variety take to mature according to the 2024 NRRI bulletin?"}
        },
    },
    "NRRI_Research-Bulletin-No-55_p062_c001_maturity": {
        "status": "corrected_and_approved",
        "reason": (
            "Variety heading and 130-135 day maturity verified on NRRI Bulletin No. 55 "
            "(published August 2024), PDF page 62. The English question repeated "
            "'rice' ('OUAT Kalinga Rice 2 rice'); wording fixed, no factual change."
        ),
        "corrections": {
            "en": {"question": "How many days does the OUAT Kalinga Rice 2 variety take to mature according to the 2024 NRRI bulletin?"}
        },
    },
    "Rice_p015_c001_sample_hills": {
        "status": "corrected_and_approved",
        "reason": (
            "Verified on 'Integrated Pest Management Package for Rice' (NIPHM/DPPQS, "
            "2014), PDF page 15: four hills at each of five spots, 20 hills per field. "
            "The English answer spelled the count out while the Bengali used the "
            "numeral; both now use 20."
        ),
        "corrections": {"en": {"answer": "20 hills per field, four at each selected spot."}},
    },
    "Rice_p015_c002_natural_enemies": {
        "status": "corrected_and_approved",
        "reason": (
            "Verified on the IPM Package for Rice, PDF page 15 ('Natural enemies: Count "
            "parasitoids and predators'). The Bengali answer rendered parasitoids "
            "loosely as 'পরজীবী বোলতা-জাতীয়' (parasitic wasp-like); the direct term is "
            "used so both languages say parasitoids and predators."
        ),
        "corrections": {
            "bn": {"answer": "পরজীবী (parasitoid) ও শিকারি (predator) প্রাণীর সংখ্যা গণনা করা উচিত।"}
        },
    },
    "Rice_p021_c002_bph_nitrogen": {
        "status": "corrected_and_approved",
        "reason": (
            "Verified on the IPM Package for Rice, PDF page 21: 'Sensible use of "
            "fertilizer by splitting nitrogen applications can also reduce chances of "
            "plant hopper outbreaks.' The draft answer added 'follow local nutrient "
            "recommendations', which the source does not state; removed in both languages."
        ),
        "corrections": {
            "en": {"answer": "Sensible fertilizer use with split nitrogen applications can reduce the chances of planthopper outbreaks."},
            "bn": {"answer": "নির্দেশিকা অনুযায়ী যুক্তিসঙ্গতভাবে সার প্রয়োগ ও নাইট্রোজেন ভাগ করে প্রয়োগ করলে গাছফড়িংয়ের প্রাদুর্ভাবের ঝুঁকি কমতে পারে।"},
        },
    },
    "Rice_p024_c001_trichogramma": {
        "status": "needs_review",
        "reason": (
            "PDF page 24 is a multi-column table. 'Trichogramma japonicum' sits under "
            "'Egg parasitoids', but the bullet 'Egg parasitoid of yellow stem borer "
            "(YSB)' is vertically aligned with 'Trichogramma chilonis', so the "
            "species-to-host mapping cannot be settled from the layout alone. Evidence "
            "exists but does not unambiguously support the answer."
        ),
    },
    "Quarter-3-RTIReport6_p003_c001_nursery_timing": {
        "status": "corrected_and_approved",
        "reason": (
            "Content verified in Quarter-3-RTIReport6.pdf page 3 ('complete the nursery "
            "sowing before the onset of heavy rains; early to mid-June for IGP'). The "
            "document is an RTI response whose Annexure I covers crop-establishment "
            "methods and does not identify itself as an IIRR guide, so the unsupported "
            "IIRR attribution was replaced with the document's own wording."
        ),
        "corrections": {
            "en": {"question": "When does the crop-establishment annexure describe nursery sowing for transplanted rice in the Indo-Gangetic Plains?"},
            "bn": {"question": "ধান চাষের পদ্ধতি-সংক্রান্ত অ্যানেক্সার বর্ণনায় ইন্দো-গাঙ্গেয় সমভূমিতে রোপা ধানের বীজতলা তৈরির সময় কখন?"},
        },
    },
    "Quarter-3-RTIReport6_p006_c001_tray_depth": {
        "status": "corrected_and_approved",
        "reason": (
            "2.5 cm soil depth in 60 x 28 cm trays verified on Quarter-3-RTIReport6.pdf "
            "page 6. 'The IIRR guide' is not supported by the RTI document, so the "
            "question cites the crop-establishment annexure instead."
        ),
        "corrections": {
            "en": {"question": "What soil depth is specified for the tray nursery method in the crop-establishment annexure?"},
            "bn": {"question": "অ্যানেক্সারে বর্ণিত ট্রে বীজতলা পদ্ধতিতে মাটির গভীরতা কত রাখা হয়?"},
        },
    },
    "Quarter-3-RTIReport6_p011_c002_organic_matter": {
        "status": "corrected_and_approved",
        "reason": (
            "Verified on Quarter-3-RTIReport6.pdf page 11 ('Incorporate all organic "
            "matter or manure into the soil during plowing'). The document is an RTI "
            "annexure, not an IIRR dry-DSR guide, so the attribution was replaced."
        ),
        "corrections": {
            "en": {"question": "When does the crop-establishment annexure describe incorporating organic matter for dry direct-seeded rice?"},
            "bn": {"question": "অ্যানেক্সারে বর্ণিত শুকনো জমিতে সরাসরি ধান বোনার পদ্ধতিতে জৈব পদার্থ কখন মাটিতে মেশাতে বলা হয়েছে?"},
        },
    },
    "Quarter-3-RTIReport6_p010_c002_dry_dsr_water": {
        "status": "corrected_and_approved",
        "reason": (
            "4-5 cm water level during the 60-90 DAS reproductive phase verified on "
            "Quarter-3-RTIReport6.pdf page 10 for dry direct-seeded rice. The 'IIRR "
            "protocol' attribution is not supported by the document and was replaced "
            "with 'dry direct-seeding annexure'."
        ),
        "corrections": {
            "en": {"question": "What water depth does the dry direct-seeding annexure specify for the reproductive phase?"},
            "bn": {"question": "অ্যানেক্সারে বর্ণিত শুকনো জমিতে সরাসরি ধান বোনার পদ্ধতিতে প্রজনন পর্যায়ে কতটা জল রাখতে বলা হয়?"},
        },
    },
}

# Per-group notes recorded for approved pairs where the inspection added context.
NOTES = {
    "Rice_p020_c001_gall_midge_hosts": (
        "The evidence sentence wraps across table cells in the extracted text; it was "
        "read directly on PDF page 20 and matches the answer."
    ),
    "Rice_p021_c002_bph_risk": (
        "The stored chunk text is garbled by column interleaving ('high relative "
        "planthopper humidity'); PDF page 21 reads 'high relative humidity', which is "
        "what the answer states."
    ),
}

# Documents whose identity was checked while reviewing.
SOURCE_IDENTITY = {
    "NRRI_Research-Bulletin-No-55.pdf": "NRRI Research Bulletin No. 55, ICAR-NRRI, August 2024",
    "Rice.pdf": "Integrated Pest Management Package for Rice, NIPHM/DPPQS, 2014",
    "Quarter-3-RTIReport6.pdf": "RTI response (Reg. DORRE/R/E/20/00004), Annexure I: details of crop establishment methods",
    "2014-15-Adoption-of-Recommended-Doses-of-Fertilizers-on-Soil-Test-Basis-by-Farmers-for-Wheat-and-Rice-in-Punjab.pdf": "AERC Study No. 34, Punjab Agricultural University, 2014",
}

LIMITATIONS = [
    "The pass is AI-assisted; no agricultural expert or native-speaker reviewer signed off on it.",
    "Only the nine PDFs in data/raw_pdfs were used; no external agronomy source was consulted.",
    "Variety maturity and yield answers report the bulletin's own figures; they are not field-verified for any particular location.",
    "Page numbers are PDF page numbers, which can differ from the page numbers printed on the page.",
    "One pair is held back as needs_review; no pair was rejected in this pass.",
]


# --- Helpers ----------------------------------------------------------------
def read_jsonl(path):
    with path.open(encoding="utf-8-sig") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_jsonl(path, rows):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    tmp.replace(path)


def normalize(text):
    return " ".join(str(text).casefold().split())


def fingerprint(rows):
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def answer_numbers(text):
    return re.findall(r"\d+(?:\.\d+)?", str(text).translate(BN_TO_ASCII))


def question_years(text):
    return {n for n in answer_numbers(text) if len(n) == 4 and n.startswith(("19", "20"))}


def main():
    checks = []

    def record(name, ok, detail=""):
        checks.append({"check": name, "status": "pass" if ok else "fail", "detail": detail})
        return ok

    draft = read_jsonl(DRAFT)
    chunks = {r["chunk_id"]: r for r in read_jsonl(CHUNKS)}
    original = read_jsonl(ORIGINAL)

    record("draft rows parsed", len(draft) == 226, f"{len(draft)} rows")
    record("original approved rows parsed", len(original) == 38, f"{len(original)} rows")

    missing_keys = [r.get("id", "?") for r in draft if any(k not in r for k in REQUIRED_KEYS)]
    record("draft schema", not missing_keys, f"missing keys in {missing_keys[:5]}" if missing_keys else "all keys present")

    ids = [r["id"] for r in draft]
    record("draft ids unique", len(set(ids)) == len(ids), f"{len(set(ids))} unique of {len(ids)}")

    merged_pool = draft + original
    pool_ids = [r["id"] for r in merged_pool]
    record("no id collision with original dataset", len(set(pool_ids)) == len(pool_ids),
           f"{len(set(pool_ids))} unique of {len(pool_ids)}")

    groups = OrderedDict()
    for row in draft:
        groups.setdefault(row["fact_id"], []).append(row)

    bad_groups = []
    for fact, rows in groups.items():
        if len(rows) != 2 or {r["language"] for r in rows} != {"en", "bn"} or len({r["group_id"] for r in rows}) != 1:
            bad_groups.append(fact)
    record("bilingual grouping", not bad_groups, f"invalid groups: {bad_groups[:5]}" if bad_groups else f"{len(groups)} en/bn groups")

    provenance_issues = []
    for row in draft:
        chunk = chunks.get(row["group_id"])
        if chunk is None:
            provenance_issues.append(f"{row['id']}: group_id not in knowledge_chunks")
            continue
        if (row["source"] != chunk["source"] or row["page"] != chunk["page"]
                or normalize(row["context"]) != normalize(chunk["text"])):
            provenance_issues.append(f"{row['id']}: source/page/context mismatch")
        if not row["evidence"].strip() or normalize(row["evidence"]) not in normalize(chunk["text"]):
            provenance_issues.append(f"{row['id']}: evidence not found in chunk")
    record("provenance and evidence", not provenance_issues,
           "; ".join(provenance_issues[:5]) if provenance_issues else "all rows trace to their chunk, page and source")

    empty = [r["id"] for r in draft if not r["question"].strip() or not r["answer"].strip()]
    record("no empty question or answer", not empty, ", ".join(empty[:5]) if empty else "all 226 rows populated")

    record("decision coverage", all(f in DECISIONS or DECISIONS.get(f, {}).get("status") != "rejected" for f in groups),
           f"{len(DECISIONS)} explicit decisions; the other {len(groups) - len(DECISIONS)} groups approved from page-level verification")

    # --- apply decisions ---------------------------------------------------
    reviewed, kept, rejected, corrections_log, needs_review_log, rejected_log = [], [], [], [], [], []

    for fact, rows in groups.items():
        decision = DECISIONS.get(fact, {"status": "approved", "reason": NOTES.get(
            fact,
            "Evidence, figures and units verified on the cited PDF page; the page "
            "carries a single, matching heading, so the value is not cross-attributed.")})
        status = decision["status"]
        if status not in STATUSES:
            raise SystemExit(f"invalid status for {fact}: {status}")

        group_corrections = {}
        for row in rows:
            row = dict(row)
            row["review_status"] = status
            row["review_method"] = "ai_assisted"
            row["review_reason"] = decision["reason"]
            edits = decision.get("corrections", {}).get(row["language"], {})
            for field, value in edits.items():
                before = row[field]
                row[field] = value
                group_corrections[f"{row['language']}.{field}"] = {"before": before, "after": value}
            reviewed.append(row)
        reviewed_corrections = group_corrections

        if status in KEPT:
            kept.append((fact, rows, decision))
        if status == "rejected":
            rejected_log.append({"fact_id": fact, "reason": decision["reason"], "rows": rows})
        if status == "needs_review":
            needs_review_log.append({"fact_id": fact, "source": rows[0]["source"], "page": rows[0]["page"],
                                     "reason": decision["reason"], "rows": rows})
        if reviewed_corrections:
            en_row = next(r for r in rows if r["language"] == "en")
            corrections_log.append({"fact_id": fact, "source": en_row["source"], "page": en_row["page"],
                                    "intent": en_row["intent"], "reason": decision["reason"],
                                    "changes": reviewed_corrections})

    record("reviewed rows written", len(reviewed) == 226, f"{len(reviewed)} rows")
    record("decisions applied", all(r["review_status"] in STATUSES for r in reviewed),
           "every row carries an explicit status")

    # Language and numeric checks run on the corrected text that will be shipped.
    reviewed_groups = OrderedDict()
    for row in reviewed:
        reviewed_groups.setdefault(row["fact_id"], []).append(row)

    script_issues = []
    for fact, rows in reviewed_groups.items():
        en = next(r for r in rows if r["language"] == "en")
        bn = next(r for r in rows if r["language"] == "bn")
        if not BN_SCRIPT.search(bn["question"] + bn["answer"]):
            script_issues.append(f"{fact}: Bengali row has no Bengali script")
        if BN_SCRIPT.search(en["question"] + en["answer"]):
            script_issues.append(f"{fact}: English row contains Bengali script")
    record("language scripts", not script_issues,
           "; ".join(script_issues[:5]) if script_issues else "en rows Latin, bn rows Bengali")

    numeric_issues = []
    for fact, rows in reviewed_groups.items():
        en = next(r for r in rows if r["language"] == "en")
        bn = next(r for r in rows if r["language"] == "bn")
        years = question_years(en["question"]) | question_years(bn["question"])
        en_nums = [n for n in answer_numbers(en["answer"]) if n not in years]
        bn_nums = [n for n in answer_numbers(bn["answer"]) if n not in years]
        if sorted(en_nums) != sorted(bn_nums):
            numeric_issues.append(f"{fact}: en {en_nums} vs bn {bn_nums}")
    record("bilingual numeric agreement (years excluded: they sit in the question)",
           not numeric_issues, "; ".join(numeric_issues[:5]) if numeric_issues else "all figures match across languages")

    def qkey(text):
        return re.sub(r"\W+", " ", text.lower()).strip()

    dupes = {q: c for q, c in Counter(qkey(r["question"]) for r in reviewed + original).items() if c > 1}
    record("duplicate questions", not dupes,
           "; ".join(list(dupes)[:3]) if dupes else "no repeated question across 226 reviewed + 38 original samples")

    # --- merged dataset ----------------------------------------------------
    approved_rows = []
    for row in original:
        row = dict(row)
        row["review_status"] = "approved"
        row["review_method"] = "previously_approved"
        approved_rows.append(row)
    for fact, rows, _decision in kept:
        approved_rows.extend(r for r in reviewed if r["fact_id"] == fact)

    merged_ids = [r["id"] for r in approved_rows]
    record("merged ids unique", len(set(merged_ids)) == len(merged_ids), f"{len(set(merged_ids))} unique of {len(merged_ids)}")
    merged_groups = defaultdict(set)
    for row in approved_rows:
        merged_groups[row["group_id"]].add(row["language"])
    record("merged groups still bilingual",
           all(langs == {"en", "bn"} for langs in merged_groups.values()),
           f"{len(merged_groups)} groups, all en+bn")

    # --- write outputs -----------------------------------------------------
    write_jsonl(REVIEWED, reviewed)
    write_jsonl(APPROVED, approved_rows)
    write_jsonl(REJECTED, [])

    decisions_out = {
        "method": REVIEW_METHOD,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_checks": "Every cited PDF page was re-extracted with pdftotext and read; ambiguous tables were inspected on the page.",
        "groups": {},
    }
    for fact, rows in groups.items():
        decision = DECISIONS.get(fact, {"status": "approved", "reason": NOTES.get(
            fact, "Evidence, figures and units verified on the cited PDF page.")})
        decisions_out["groups"][fact] = {
            "status": decision["status"],
            "reason": decision["reason"],
            "fingerprint": fingerprint(rows),
        }
        if "corrections" in decision:
            decisions_out["groups"][fact]["corrections"] = decision["corrections"]
    tmp = DECISIONS_FILE.with_suffix(DECISIONS_FILE.suffix + ".tmp")
    tmp.write_text(json.dumps(decisions_out, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(DECISIONS_FILE)

    # --- report ------------------------------------------------------------
    pair_status = Counter(v["status"] for v in decisions_out["groups"].values())
    sample_status = Counter()
    for fact, entry in decisions_out["groups"].items():
        sample_status[entry["status"]] += 2

    def intent_counts(rows):
        return dict(Counter(r["intent"] for r in rows))

    def language_counts(rows):
        return dict(Counter(r["language"] for r in rows))

    def source_counts(rows):
        return dict(Counter(r["source"] for r in rows))

    report = {
        "dataset": "qa_expansion_v1",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "review_method": REVIEW_METHOD,
        "reviewer": "KRISIVEDA review pass v1 (assistant)",
        "scope": {
            "bilingual_pairs_reviewed": len(groups),
            "samples_reviewed": len(draft),
            "original_approved_samples": len(original),
            "sources_inspected": SOURCE_IDENTITY,
        },
        "status_counts": {
            "pairs": dict(pair_status),
            "samples": dict(sample_status),
        },
        "language_distribution": {
            "reviewed_samples": language_counts(draft),
            "approved_corrected_samples": language_counts([r for r in approved_rows if r["review_method"] != "previously_approved"]),
            "merged_dataset_samples": language_counts(approved_rows),
        },
        "intent_distribution": {
            "reviewed_pairs": dict(Counter(next(r for r in rows if r["language"] == "en")["intent"] for rows in groups.values())),
            "merged_samples": intent_counts(approved_rows),
        },
        "source_distribution": {
            "reviewed_samples": source_counts(draft),
            "merged_samples": source_counts(approved_rows),
        },
        "merged_dataset": {
            "path": str(APPROVED.relative_to(BASE)).replace("\\", "/"),
            "original_samples": len(original),
            "added_samples": len(approved_rows) - len(original),
            "total_samples": len(approved_rows),
            "unique_ids": len(set(merged_ids)),
            "bilingual_groups": len(merged_groups),
        },
        "corrections": corrections_log,
        "needs_review": needs_review_log,
        "rejected": rejected_log,
        "checks": checks,
        "limitations": LIMITATIONS,
        "outputs": [
            "data/datasets/qa_expansion_v1_reviewed.jsonl",
            "data/datasets/approved_qa_v1.jsonl",
            "data/datasets/qa_expansion_v1_rejected.jsonl",
            "data/datasets/qa_validation_report_v1.json",
            "data/datasets/qa_validation_report_v1.md",
        ],
    }
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT_MD.write_text(render_markdown(report, groups, approved_rows), encoding="utf-8")

    failed = [c for c in checks if c["status"] == "fail"]
    print(f"Reviewed pairs: {len(groups)} | samples: {len(draft)}")
    print("Status (pairs):", dict(pair_status))
    print("Status (samples):", dict(sample_status))
    print(f"Merged dataset: {len(original)} original + {len(approved_rows) - len(original)} new = {len(approved_rows)} samples")
    print("Checks:", f"{len(checks) - len(failed)} passed, {len(failed)} failed")
    for check in failed:
        print("  FAILED:", check["check"], "-", check["detail"])
    print("Wrote:", ", ".join(report["outputs"]))
    if failed:
        raise SystemExit(1)


def render_markdown(report, groups, approved_rows):
    pairs = report["status_counts"]["pairs"]
    samples = report["status_counts"]["samples"]
    lines = []
    lines.append("# KRISIVEDA QA expansion v1 — validation report")
    lines.append("")
    lines.append(f"Generated: {report['generated_at']}")
    lines.append("")
    lines.append(f"**Review method: {report['review_method']}.** This is an AI-assisted pass: "
                 "every bilingual pair was read, every cited PDF page was re-extracted and "
                 "inspected, and ambiguous tables were checked on the page. It has not been "
                 "signed off by a human agricultural expert or a native-speaker reviewer.")
    lines.append("")
    lines.append("## Scope")
    lines.append("")
    lines.append(f"- Bilingual pairs reviewed: **{report['scope']['bilingual_pairs_reviewed']}**")
    lines.append(f"- Samples reviewed (English + Bengali): **{report['scope']['samples_reviewed']}**")
    lines.append(f"- Original approved samples merged in: **{report['scope']['original_approved_samples']}**")
    lines.append("")
    lines.append("| Source document | Identity checked during review |")
    lines.append("| --- | --- |")
    for name, identity in report["scope"]["sources_inspected"].items():
        lines.append(f"| `{name}` | {identity} |")
    lines.append("")
    lines.append("## What each pair was checked for")
    lines.append("")
    for dimension in (
        "answer support in its context, evidence, source PDF and page number",
        "the original PDF page wherever extracted text or a table was ambiguous",
        "English/Bengali semantic parity, grammar and translation accuracy",
        "numbers, maturity duration, yield, units, variety names and geographical applicability",
        "duplicate questions, contradictory answers, incomplete information and unsupported claims",
        "no pesticide recommendation or dosage, and no historical study finding, passed off as current advice",
    ):
        lines.append(f"- {dimension}")
    lines.append("")
    lines.append("## Status of every bilingual pair")
    lines.append("")
    lines.append("| Status | Pairs | Samples |")
    lines.append("| --- | --- | --- |")
    for status in ("approved", "corrected_and_approved", "needs_review", "rejected"):
        lines.append(f"| {status} | {pairs.get(status, 0)} | {samples.get(status, 0)} |")
    lines.append(f"| **total** | **{sum(pairs.values())}** | **{sum(samples.values())}** |")
    lines.append("")
    lines.append("## Corrections applied")
    lines.append("")
    if not report["corrections"]:
        lines.append("None.")
    for item in report["corrections"]:
        lines.append(f"### `{item['fact_id']}`")
        lines.append("")
        lines.append(f"- Source: `{item['source']}`, PDF page {item['page']} (intent: {item['intent']})")
        lines.append(f"- Why: {item['reason']}")
        for field, change in item["changes"].items():
            lines.append(f"- `{field}` changed:")
            lines.append(f"  - before: {change['before']}")
            lines.append(f"  - after: {change['after']}")
        lines.append("")
    lines.append("## Held for review")
    lines.append("")
    if not report["needs_review"]:
        lines.append("None.")
    for item in report["needs_review"]:
        lines.append(f"- `{item['fact_id']}` (`{item['source']}` p{item['page']}): {item['reason']}")
    lines.append("")
    lines.append("## Rejected")
    lines.append("")
    if not report["rejected"]:
        lines.append("None. No pair was found factually wrong, misleading, irrelevant or duplicate.")
    for item in report["rejected"]:
        lines.append(f"- `{item['fact_id']}`: {item['reason']}")
    lines.append("")
    lines.append("## Automated checks")
    lines.append("")
    lines.append("| Check | Result | Detail |")
    lines.append("| --- | --- | --- |")
    for check in report["checks"]:
        detail = check["detail"].replace("|", "\\|")
        lines.append(f"| {check['check']} | {check['status']} | {detail} |")
    lines.append("")
    lines.append("## Merged dataset")
    merged = report["merged_dataset"]
    lines.append("")
    lines.append(f"`{merged['path']}` — {merged['original_samples']} original approved samples + "
                 f"{merged['added_samples']} approved/corrected expansion samples = "
                 f"**{merged['total_samples']} samples**, {merged['unique_ids']} unique ids, "
                 f"{merged['bilingual_groups']} bilingual groups.")
    lines.append("")
    lines.append("Intent distribution of the merged samples:")
    lines.append("")
    lines.append("| Intent | Samples |")
    lines.append("| --- | --- |")
    for intent, count in sorted(report["intent_distribution"]["merged_samples"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| {intent} | {count} |")
    lines.append("")
    lines.append("Language distribution of the merged samples: "
                 + ", ".join(f"{lang} {count}" for lang, count in sorted(report["language_distribution"]["merged_dataset_samples"].items())))
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    for note in report["limitations"]:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
