"""KRISIVEDA Neural Retriever V1 -- from-scratch PyTorch retrieval model.

Modules
-------
tokenizer : deterministic character n-gram feature hashing (4096 buckets)
model     : shared-weight dual encoder (128-d unit embeddings)
loss      : symmetric multi-positive InfoNCE
dataset   : frozen-split loading, leakage-safe positive sets, collation
train     : smoke test, training loop, checkpointing, history
"""

from .dataset import (
    ChunkCorpus,
    QADataset,
    build_known_positives,
    collate_queries,
    collate_train,
    encode_corpus,
    load_jsonl,
    verify_split_integrity,
)
from .loss import LossOutput, build_positive_mask, multi_positive_infonce
from .model import DualEncoder, ModelConfig, count_trainable_parameters
from .tokenizer import HashingTokenizer, TokenizerConfig, normalize_text

__all__ = [
    "ChunkCorpus",
    "DualEncoder",
    "HashingTokenizer",
    "LossOutput",
    "ModelConfig",
    "QADataset",
    "TokenizerConfig",
    "build_known_positives",
    "build_positive_mask",
    "collate_queries",
    "collate_train",
    "count_trainable_parameters",
    "encode_corpus",
    "load_jsonl",
    "multi_positive_infonce",
    "normalize_text",
    "verify_split_integrity",
]
