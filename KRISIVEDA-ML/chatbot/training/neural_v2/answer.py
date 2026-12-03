import re

from .features import normalize
from .query_processor import contains_bengali


def answer_question(question, search):

    q = normalize(question)
    bn = contains_bengali(question)

    # Chatbot identity
    if q.rstrip("?.!।") in {
        "what is your name",
        "who are you",
        "তোমার নাম কি",
        "তোমার নাম কী",
        "তুমি কে"
    }:
        if bn:
            return "আমি KRISIVEDA, একটি কৃষি বিষয়ক AI সহকারী."

        return (
            "I am KRISIVEDA, "
            "an experimental agricultural AI assistant."
        )

    # Greetings
    if q.rstrip("!.") in {
        "hi", "hello", "hey",
        "হ্যালো", "নমস্কার"
    }:
        if bn:
            return "নমস্কার! কৃষি বিষয়ে আপনার প্রশ্ন করুন।"

        return "Hello! Ask me a question about rice farming."

    # Detect a specific CR Dhan variety
    variety_match = re.search(
        r"\bcr\s+dhan\s+(\d+)\b",
        q
    )

    maturity_question = any(
        word in q for word in (
            "matur",
            "how long",
            "duration",
            "পরিপক্ব",
            "কত দিনে",
            "কত দিন"
        )
    )

    yield_question = any(
        word in q for word in (
            "yield",
            "ফলন"
        )
    )

    # Only answer supported question types
    if variety_match and (
        maturity_question != yield_question
    ):

        variety_number = variety_match.group(1)

        results = search(question)

        for result in results:

            chunk = result["chunk"]
            text = chunk["text"]

            # Initially use structured NRRI variety pages
            if chunk["source"] != (
                "NRRI_Research-Bulletin-No-55.pdf"
            ):
                continue

            # Verify the actual variety heading
            headings = re.findall(
                r"^\s*CR\s+Dhan\s+(\d+)\b[^\n]*",
                text,
                flags=re.IGNORECASE | re.MULTILINE
            )

            if headings != [variety_number]:
                continue

            if maturity_question:

                match = re.search(
                    r"^\s*Maturity duration\s+"
                    r"(\d+(?:\s*[-–]\s*\d+)?)\s*days\b",
                    text,
                    flags=re.IGNORECASE | re.MULTILINE
                )

                if not match:
                    continue

                value = match.group(1)

                if bn:
                    answer = (
                        f"CR Dhan {variety_number} ধান "
                        f"পরিপক্ব হতে প্রায় {value} দিন লাগে।"
                    )
                else:
                    answer = (
                        f"CR Dhan {variety_number} takes "
                        f"approximately {value} days to mature."
                    )

            else:

                match = re.search(
                    r"^\s*Average grain yield\s+"
                    r"(\d+(?:\.\d+)?)\s*"
                    r"(kg/ha|t/ha)",
                    text,
                    flags=re.IGNORECASE | re.MULTILINE
                )

                if not match:
                    continue

                value = match.group(1)
                unit = match.group(2)

                if bn:
                    answer = (
                        f"প্রকাশিত তথ্য অনুযায়ী CR Dhan "
                        f"{variety_number}-এর গড় ফলন "
                        f"{value} {unit}। বাস্তব ফলন ভিন্ন হতে পারে।"
                    )
                else:
                    answer = (
                        f"The reported average yield of "
                        f"CR Dhan {variety_number} is "
                        f"{value} {unit}. "
                        "Actual farm yield may vary."
                    )

            return (
                answer
                + f"\nSource: {chunk['source']}"
                + f"\nPDF page: {chunk['page']}"
            )

    # Clarify location-specific variety recommendations
    if (
        "best" in q
        or "ভালো" in q
        or "সেরা" in q
    ) and (
        "rice" in q
        or "ধান" in q
    ):
        if bn:
            return (
                "আপনি কোন জেলায় চাষ করবেন? "
                "জমি উঁচু না নিচু এবং আমন, আউশ "
                "না বোরো ধান চাষ করতে চান?"
            )

        return (
            "Please specify your district, "
            "land type and growing season."
        )

    # Safe fallback
    if bn:
        return (
            "এই প্রশ্নের নির্ভরযোগ্য উত্তর দেওয়ার "
            "ক্ষমতা আমার বর্তমান মডেলে নেই।"
        )

    return (
        "I cannot establish a reliable answer "
        "to this question with my current model."
    )
