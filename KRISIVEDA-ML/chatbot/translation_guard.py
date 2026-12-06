"""Experimental terminology guard for KRISIVEDA's local IndicTrans2 wrapper.
Run from KRISIVEDA-ML with: python -m chatbot.translation_guard
No model files, existing chatbot modules or weights are modified.
"""
import gc
import re
import uuid
import unicodedata
from collections import Counter

# Starter glossary. Keep English labels where a local name has not been reviewed.
GLOSSARY = {
    'Rice blast': {'bn': 'ধানের ব্লাস্ট', 'hi': 'धान का ब्लास्ट'},
    'Leaf blast': {'bn': 'পাতার ব্লাস্ট', 'hi': 'पत्ती का ब्लास्ट'},
    'Brown spot': {},
    'Bacterial leaf blight': {},
    'Sheath blight': {},
    'Golden Rice': {},
    'Black rice': {},
    'Swarna Sub-1': {},
    'Magnaporthe oryzae': {},
    'Pyricularia oryzae': {},
    'Bipolaris oryzae': {},
    'Rhizoctonia solani': {},
}

# Build a two-way mapping so the selected localized terms can also be translated
# back to their canonical English names.
ALIASES = {}
for canonical, localized in GLOSSARY.items():
    for name in [canonical, *localized.values()]:
        ALIASES[name.casefold()] = canonical

TERM_PATTERN = '|'.join(re.escape(s) for s in sorted(ALIASES, key=len, reverse=True))
PATTERN = re.compile(
    r'(?<!\w)(?:' + TERM_PATTERN + r')(?!\w)'
    r'|(?<!\w)(?:CR\s+Dhan\s+\d+|OUAT\s+Kalinga\s+Dhan\s+\d+)(?!\w)'
    r'|(?<!\w)\d+(?:[.,]\d+)*(?:\s*[-–—]\s*\d+(?:[.,]\d+)*)?'
    r'(?:\s*(?:kg/ha|t/ha|kg|mg|ml|%|°C)(?!\w))?(?!\w)',
    re.IGNORECASE,
)

class TranslationIntegrityError(ValueError):
    pass


def protect(text, target, mask_plain_numbers=True, group_adjacent=False):
    """Use synthetic email-shaped sentinels recognized by IndicProcessor.
    No email is sent; these strings are purely local placeholders.
    """
    nonce = uuid.uuid4().hex[:12]
    mapping = {}

    spans = []
    for match in PATTERN.finditer(text):
        original = match.group(0)
        # Standalone numerals can be left to the model on a retry, but
        # named entities, ranges and quantities with units stay protected.
        if not mask_plain_numbers and re.fullmatch(r"\d+(?:[.,]\d+)*", original):
            continue
        canonical = ALIASES.get(original.casefold())
        replacement = GLOSSARY[canonical].get(target, canonical) if canonical else original
        # Only coalesce adjacent protected spans separated by whitespace.
        # Never swallow intervening words, punctuation, or a sentence boundary.
        if group_adjacent and spans:
            start, end, value = spans[-1]
            gap = text[end:match.start()]
            if gap and gap.isspace() and "\n" not in gap and "\r" not in gap:
                spans[-1] = (start, match.end(), value + gap + replacement)
                continue
        spans.append((match.start(), match.end(), replacement))

    parts = []
    cursor = 0
    for start, end, replacement in spans:
        marker = f'kz{nonce}x{len(mapping)}@example.invalid'
        mapping[marker] = replacement
        parts.extend((text[cursor:start], marker))
        cursor = end
    parts.append(text[cursor:])
    return ''.join(parts), mapping


def restore(text, mapping):
    """Fail closed if a placeholder is missing or duplicated."""
    for index, (marker, value) in enumerate(mapping.items(), 1):
        pattern = re.compile(re.escape(marker), re.IGNORECASE)
        if len(pattern.findall(text)) != 1:
            raise TranslationIntegrityError(f'Protected term {index}/{len(mapping)} was lost or duplicated.')
        text = pattern.sub(lambda _: value, text)
    if re.search(r'kz[0-9a-f]{12}x\d+|@example\.invalid|<ID\d+>', text, re.I):
        raise TranslationIntegrityError('Unexpected placeholder remains.')
    return text


def numbers(value):
    normalized = ''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value)
    return Counter(re.findall(r'\d+(?:[.,]\d+)*', normalized))


def sentence_parts(text):
    """Conservative sentence splitting; retain whitespace and paragraph breaks."""
    start = 0
    for match in re.finditer(r'(?<=[.!?।])\s+', text):
        before = text[start:match.start()]
        # Do not split after initials or common English abbreviations.
        if re.search(r'(?i)(?:\b[a-z]|\b(?:dr|mr|mrs|ms|prof|no|fig|etc|vs|e\.g|i\.e))\.$', before):
            continue
        if before.strip():
            yield before, match.group(0)
            start = match.end()
    if text[start:]:
        yield text[start:], ''


def translate_segment(translator, text, source, target):
    errors = []
    attempted = set()
    # Preserve normal successful V2 behavior. On failure, try a different
    # placeholder layout, not just a new random nonce. Keep retries bounded.
    for mask_numbers, group_adjacent in ((True, False), (False, False),
                                         (True, True), (False, True)):
        masked, mapping = protect(text, target, mask_numbers, group_adjacent)
        signature = (re.sub(r'kz[0-9a-f]{12}x(\d+)@example\.invalid',
                            r'PLACEHOLDER\1', masked), tuple(mapping.values()))
        if signature in attempted:
            continue
        attempted.add(signature)
        try:
            result = translator.translate(masked, source, target)
            if not isinstance(result, str) or not result.strip():
                raise TranslationIntegrityError('Empty translation.')
            result = restore(result, mapping)
            if numbers(text) != numbers(result):
                raise TranslationIntegrityError('Numeric values changed during translation.')
            return result
        except TranslationIntegrityError as exc:
            errors.append(str(exc))
    raise TranslationIntegrityError('; retry: '.join(errors))


def translate_protected(translator, text, source, target):
    if source == target or not text.strip():
        return text
    output = []
    for index, (sentence, whitespace) in enumerate(sentence_parts(text), 1):
        try:
            output.append(translate_segment(translator, sentence, source, target) + whitespace)
        except TranslationIntegrityError as exc:
            raise TranslationIntegrityError(f'{source}->{target}, sentence {index}: {exc}') from exc
    result = ''.join(output)
    if numbers(text) != numbers(result):
        raise TranslationIntegrityError('Numeric values changed during translation.')
    return result


def main():
    import torch
    from .translator import Translator
    text = 'Rice blast is a fungal disease. CR Dhan 103 takes about 95 to 100 days to mature.'
    print('===== KRISIVEDA PROTECTED TRANSLATION V3 TEST =====')
    print('Original:', text)
    outputs = {}
    errors = 0
    model = Translator('en-indic')
    for lang in ('bn', 'hi', 'ta', 'te'):
        try:
            output = translate_protected(model, text, 'en', lang)
            outputs[lang] = output
            print(f'\n{lang}: {output}')
            print('Integrity checks: PASS (meaning still needs review)')
        except Exception as exc:
            errors += 1
            print(f'\n{lang}: FAIL: {exc}')
    del model
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    model = Translator('indic-en')
    for lang, text in outputs.items():
        try:
            print(f'\n{lang} -> en: {translate_protected(model, text, lang, "en")}')
            print('Integrity checks: PASS (meaning still needs review)')
        except Exception as exc:
            errors += 1
            print(f'\n{lang} -> en: FAIL: {exc}')
    print('\nIntegrity failures:', errors)
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
