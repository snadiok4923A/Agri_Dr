import gc
import time
import torch

from pathlib import Path
from transformers import AutoTokenizer, AutoModelForSeq2SeqLM

from IndicTransToolkit import IndicProcessor


MODEL_DIR = (
    Path(__file__).resolve().parent
    / "models"
    / "translation"
)

LANGUAGES = {
    "en": "eng_Latn",
    "bn": "ben_Beng",
    "hi": "hin_Deva",
    "ta": "tam_Taml",
    "te": "tel_Telu"
}

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"


class Translator:

    def __init__(self, direction):

        path = MODEL_DIR / direction

        self.tokenizer = AutoTokenizer.from_pretrained(
            str(path),
            trust_remote_code=True,
            local_files_only=True
        )

        self.model = AutoModelForSeq2SeqLM.from_pretrained(
            str(path),
            trust_remote_code=True,
            local_files_only=True,
            use_safetensors=True,
            torch_dtype=(
                torch.float16
                if DEVICE == "cuda"
                else torch.float32
            )
        ).to(DEVICE)

        self.model.eval()

        self.processor = IndicProcessor(
            inference=True
        )

    @torch.inference_mode()
    def translate(self, text, source, target):

        if source == target:
            return text

        batch = self.processor.preprocess_batch(
            [text],
            src_lang=LANGUAGES[source],
            tgt_lang=LANGUAGES[target]
        )

        inputs = self.tokenizer(
            batch,
            padding=True,
            return_tensors="pt",
            return_attention_mask=True
        ).to(DEVICE)

        generated = self.model.generate(
            **inputs,
            use_cache=False,
            max_length=256,
            num_beams=5
        )

        decoded = self.tokenizer.batch_decode(
            generated,
            skip_special_tokens=True,
            clean_up_tokenization_spaces=True
        )

        results = self.processor.postprocess_batch(
            decoded,
            lang=LANGUAGES[target]
        )

        return results[0]


def main():

    print("===== KRISIVEDA TRANSLATION TEST =====")
    print("Device:", DEVICE)

    if DEVICE == "cuda":
        print("GPU:", torch.cuda.get_device_name(0))

    text = (
        "Rice blast is a fungal disease. "
        "CR Dhan 103 takes about 95 to 100 days "
        "to mature."
    )

    print("\nOriginal:", text)

    print("\nLoading English to Indic model...")

    translator = Translator("en-indic")

    translations = {}

    for lang in ["bn", "hi", "ta", "te"]:

        start = time.perf_counter()

        result = translator.translate(
            text, "en", lang
        )

        translations[lang] = result

        print("\nLanguage:", lang)
        print("Translation:", result)
        print(
            "Time:",
            round(time.perf_counter() - start, 2),
            "seconds"
        )

    del translator
    gc.collect()

    if DEVICE == "cuda":
        torch.cuda.empty_cache()

    print("\nLoading Indic to English model...")

    translator = Translator("indic-en")

    for lang, text in translations.items():

        print("\nLanguage:", lang)
        print("Input:", text)

        print(
            "English:",
            translator.translate(text, lang, "en")
        )

    print("\nTranslation test completed.")


if __name__ == "__main__":
    main()
