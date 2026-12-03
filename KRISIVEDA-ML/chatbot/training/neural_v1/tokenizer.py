"""Deterministic character n-gram feature-hashing tokenizer.

Design notes
------------
* NFC normalisation, case folding and whitespace collapsing are applied before
  any feature is extracted, so identical text always yields identical features.
* Features are character bigrams, trigrams and fourgrams. Bengali script,
  Bengali/ASCII digits, variety identifiers ("CR Dhan 415") and agricultural
  terms survive because n-grams are cut from the raw normalised characters --
  no word boundary, stemming or language-specific rule can delete them.
* Bucket assignment uses ``hashlib.blake2b`` (64-bit digest, modulo the bucket
  count). Python's ``hash()`` is intentionally not used: it is salted per
  process and would make persisted feature ids unreproducible.
* Id 0 is reserved for padding, so the embedding table has
  ``num_buckets + 1`` rows. The 4096 usable buckets are 1..4096.

The tokenizer is pure standard library and has no torch dependency.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Sequence

DEFAULT_NGRAM_RANGE = (2, 3, 4)
DEFAULT_NUM_BUCKETS = 4096
PAD_ID = 0
HASH_NAME = "blake2b"
HASH_DIGEST_SIZE = 8

_WHITESPACE_RE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """NFC -> case fold -> collapse whitespace -> strip."""
    normalised = unicodedata.normalize("NFC", text or "")
    normalised = normalised.casefold()
    normalised = _WHITESPACE_RE.sub(" ", normalised)
    return normalised.strip()


def bucket_of(gram: str, num_buckets: int = DEFAULT_NUM_BUCKETS, n: int | None = None) -> int:
    """Stable, process-independent bucket id in ``1..num_buckets``.

    ``n`` (the n-gram order) is mixed into the payload so that, for example,
    "ab" as a bigram and "ab" as part of a longer gram cannot alias by accident.
    """
    payload = f"{n}:{gram}" if n is not None else gram
    digest = hashlib.blake2b(
        payload.encode("utf-8"), digest_size=HASH_DIGEST_SIZE
    ).digest()
    return int.from_bytes(digest, "big") % num_buckets + 1


@dataclass(frozen=True)
class TokenizerConfig:
    ngram_range: tuple[int, ...] = DEFAULT_NGRAM_RANGE
    num_buckets: int = DEFAULT_NUM_BUCKETS
    max_query_tokens: int = 128
    max_chunk_tokens: int = 512

    def to_dict(self) -> dict:
        return {
            "normalization": "NFC",
            "case_fold": True,
            "whitespace": "collapsed",
            "ngram_range": list(self.ngram_range),
            "num_buckets": self.num_buckets,
            "hash": f"{HASH_NAME}-{HASH_DIGEST_SIZE * 8}",
            "update": "first_occurrence_dedup_then_even_stride_cap",
            "max_query_tokens": self.max_query_tokens,
            "max_chunk_tokens": self.max_chunk_tokens,
        }


class HashingTokenizer:
    """Character n-gram featuriser producing stable bucket ids."""

    def __init__(
        self,
        ngram_range: Sequence[int] = DEFAULT_NGRAM_RANGE,
        num_buckets: int = DEFAULT_NUM_BUCKETS,
        max_tokens: int = 512,
    ) -> None:
        if num_buckets < 2:
            raise ValueError("num_buckets must be >= 2")
        if not ngram_range or any(n < 2 for n in ngram_range):
            raise ValueError("ngram_range must contain orders >= 2")
        self.ngram_range = tuple(sorted(int(n) for n in ngram_range))
        self.num_buckets = int(num_buckets)
        self.max_tokens = int(max_tokens)

    # -- configuration --------------------------------------------------- #
    @property
    def vocab_size(self) -> int:
        """Embedding rows including the padding row."""
        return self.num_buckets + 1

    def config(self) -> dict:
        return {
            "ngram_range": list(self.ngram_range),
            "num_buckets": self.num_buckets,
            "max_tokens": self.max_tokens,
            "vocab_size": self.vocab_size,
        }

    # -- feature extraction ---------------------------------------------- #
    def grams(self, text: str) -> list[tuple[str, int]]:
        """All (n-gram, order) pairs of the normalised text."""
        normalised = normalize_text(text)
        out: list[tuple[str, int]] = []
        length = len(normalised)
        for n in self.ngram_range:
            if length < n:
                continue
            for i in range(length - n + 1):
                out.append((normalised[i : i + n], n))
        return out

    def features(self, text: str) -> list[int]:
        """Bucket ids, de-duplicated in first-occurrence order, then capped.

        Deduplicating means the masked mean pool weights each *distinct* n-gram
        equally instead of letting repeated phrases dominate. The cap uses an
        even stride over the occurrence order so a truncated chunk still covers
        its whole length rather than only its opening sentences.
        """
        seen: dict[int, None] = {}
        for gram, n in self.grams(text):
            seen.setdefault(bucket_of(gram, self.num_buckets, n), None)
        ids = list(seen)
        return self._cap(ids)

    def cap(self, ids: list[int], limit: int | None = None) -> list[int]:
        """Even-stride cap to ``limit`` (defaults to ``max_tokens``)."""
        limit = self.max_tokens if limit is None else int(limit)
        if limit <= 0 or len(ids) <= limit:
            return ids
        stride = len(ids) / float(limit)
        return [ids[min(int(i * stride), len(ids) - 1)] for i in range(limit)]

    def _cap(self, ids: list[int]) -> list[int]:
        return self.cap(ids)

    def encode(self, text: str) -> list[int]:
        return self.features(text)

    def encode_many(self, texts: Iterable[str]) -> list[list[int]]:
        return [self.encode(text) for text in texts]

    # -- helpers --------------------------------------------------------- #
    def padded(self, texts: Sequence[str], max_tokens: int | None = None) -> tuple[list[list[int]], list[list[int]]]:
        """Return (ids, mask) padded to the batch's longest sequence."""
        encoded = [
            self._cap(self.features(text)[: max_tokens or self.max_tokens]) for text in texts
        ]
        width = max(1, max((len(ids) for ids in encoded), default=1))
        ids_out = [[PAD_ID] * width for _ in encoded]
        mask_out = [[0] * width for _ in encoded]
        for row, ids in enumerate(encoded):
            ids_out[row][: len(ids)] = ids
            mask_out[row][: len(ids)] = [1] * len(ids)
        return ids_out, mask_out

    def stats(self, texts: Sequence[str]) -> dict:
        lengths = [len(self.features(text)) for text in texts]
        if not lengths:
            return {"documents": 0}
        lengths_sorted = sorted(lengths)
        return {
            "documents": len(lengths),
            "mean_tokens": round(sum(lengths) / len(lengths), 2),
            "min_tokens": lengths_sorted[0],
            "max_tokens": lengths_sorted[-1],
            "median_tokens": lengths_sorted[len(lengths_sorted) // 2],
            "truncated_documents": sum(1 for n in lengths if n >= self.max_tokens),
        }
