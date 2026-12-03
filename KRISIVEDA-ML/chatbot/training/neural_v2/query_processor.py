import re

from .features import normalize, get_words


AGRI_VOCABULARY = {
    "ধান": "rice",
    "ধানের": "rice",
    "জাত": "variety",
    "জাতের": "variety",
    "রোগ": "disease",
    "রোগের": "disease",
    "ব্লাস্ট": "blast",
    "লক্ষণ": "symptoms",
    "চিহ্নিত": "symptoms identification",
    "পোকা": "insect pest",
    "পোকার": "insect pest",
    "দমন": "control management",
    "প্রতিরোধ": "resistance prevention",
    "ফলন": "yield",
    "উৎপাদন": "production",
    "পরিপক্ব": "maturity",
    "পরিপক্বতার": "maturity duration",
    "দিন": "days",
    "সময়": "duration",
    "সার": "fertilizer",
    "ইউরিয়া": "urea",
    "নাইট্রোজেন": "nitrogen",
    "মাটি": "soil",
    "মাটির": "soil",
    "জল": "water",
    "পানি": "water",
    "সেচ": "irrigation",
    "খরা": "drought",
    "বন্যা": "flood submergence",
    "লবণাক্ত": "saline",
    "লবণাক্ততা": "salinity",
    "বীজ": "seed",
    "চারা": "seedling",
    "বপন": "sowing",
    "রোপণ": "transplanting",
    "নার্সারি": "nursery",
    "চাষ": "cultivation",
    "জমি": "land field",
    "আগাছা": "weed",
    "হেক্টর": "hectare",
    "টন": "tonne",
    "কেজি": "kg"
}


def contains_bengali(text):
    return any(
        "\u0980" <= ch <= "\u09FF"
        for ch in text
    )


def process_query(question):

    question = normalize(question)

    if not contains_bengali(question):
        return question

    words = get_words(question)

    keywords = []

    for bengali, english in AGRI_VOCABULARY.items():

        if bengali in words:
            keywords.extend(english.split())

    # Preserve English variety names and numbers
    english_tokens = re.findall(
        r"[a-z]+|\d+(?:\.\d+)?",
        question
    )

    keywords.extend(english_tokens)

    # Remove duplicates while preserving order
    keywords = list(dict.fromkeys(keywords))

    return " ".join(keywords)


if __name__ == "__main__":

    questions = [
        "ধানের রোগ কীভাবে চিহ্নিত করব?",
        "CR Dhan ১০৩ কত দিনে পরিপক্ব হয়?",
        "ধানের ফলন কত?",
        "ধান চাষে সেচ",
        "What are the symptoms of rice blast?"
    ]

    for question in questions:

        print("Original:", question)
        print("Processed:", process_query(question))
        print()
