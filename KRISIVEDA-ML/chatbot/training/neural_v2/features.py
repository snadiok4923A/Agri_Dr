import re
import math
import unicodedata


def normalize(text):
    text = unicodedata.normalize("NFC", text)
    text = text.casefold()

    # Convert Bengali and other decimal digits to English digits
    text = "".join(
        str(unicodedata.decimal(ch)) if ch.isdecimal() else ch
        for ch in text
    )

    return " ".join(text.split())


def get_words(text):
    text = normalize(text)

    # Preserve Bengali letters and combining marks
    text = "".join(
        ch if unicodedata.category(ch)[0] in "LMN" else " "
        for ch in text
    )

    return set(text.split())


def get_ngrams(text, n=3):
    text = normalize(text)

    return {
        text[i:i + n]
        for i in range(len(text) - n + 1)
    }


def get_numbers(text):
    return set(re.findall(r"\d+(?:\.\d+)?", normalize(text)))


def coverage(query_set, passage_set):
    if not query_set:
        return 0.0

    return len(query_set & passage_set) / len(query_set)


def cosine_overlap(set_a, set_b):
    if not set_a or not set_b:
        return 0.0

    return len(set_a & set_b) / math.sqrt(
        len(set_a) * len(set_b)
    )


def extract_features(question, passage):
    q_words = get_words(question)
    p_words = get_words(passage)

    q_grams = get_ngrams(question)
    p_grams = get_ngrams(passage)

    q_numbers = get_numbers(question)
    p_numbers = get_numbers(passage)

    return {
        "word_overlap": coverage(q_words, p_words),

        "ngram_overlap": coverage(q_grams, p_grams),

        "ngram_cosine": cosine_overlap(q_grams, p_grams),

        "number_match": coverage(q_numbers, p_numbers),

        "number_mismatch": float(
            bool(q_numbers - p_numbers)
        )
    }


if __name__ == "__main__":
    question = "How long does CR Dhan 103 take to mature?"

    passage_a = "CR Dhan 103 matures in 95-100 days."
    passage_b = "CR Dhan 304 matures in 130 days."

    print("Passage A:")
    print(extract_features(question, passage_a))

    print("\nPassage B:")
    print(extract_features(question, passage_b))

    assert normalize("ধান ১০৩") == "ধান 103"

    print("\nBasic test passed.")
