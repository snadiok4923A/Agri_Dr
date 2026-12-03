"""Compact shared-weight dual encoder, trained from random initialisation.

Architecture (all parameters randomly initialised, no pretrained weights):

    input bucket ids (int64, B x L)
      -> nn.Embedding(4097, 128, padding_idx=0)
      -> masked mean pooling over the sequence
      -> Linear(128 -> 128)
      -> GELU
      -> LayerNorm(128)
      -> Dropout(0.1)
      -> Linear(128 -> 128)
      -> L2 normalise  -> 128-dimensional unit embedding

The same module encodes questions and knowledge chunks, which is what makes it
a *shared-weight* dual encoder: there is one set of parameters, used twice.
"""

from __future__ import annotations

from dataclasses import dataclass

import torch
from torch import nn
from torch.nn import functional as F

PAD_ID = 0


@dataclass(frozen=True)
class ModelConfig:
    num_buckets: int = 4096
    embedding_dim: int = 128
    hidden_dim: int = 128
    dropout: float = 0.1
    padding_idx: int = PAD_ID

    @property
    def vocab_size(self) -> int:
        return self.num_buckets + 1

    def to_dict(self) -> dict:
        return {
            "num_buckets": self.num_buckets,
            "vocab_size": self.vocab_size,
            "embedding_dim": self.embedding_dim,
            "hidden_dim": self.hidden_dim,
            "dropout": self.dropout,
            "padding_idx": self.padding_idx,
            "pooling": "masked_mean",
            "activation": "gelu",
            "normalization": "layernorm",
            "output_normalization": "l2",
            "shared_weights": True,
        }


class DualEncoder(nn.Module):
    """Shared-weight hashing dual encoder."""

    def __init__(self, config: ModelConfig | None = None) -> None:
        super().__init__()
        self.config = config or ModelConfig()

        cfg = self.config
        self.embedding = nn.Embedding(
            cfg.vocab_size, cfg.embedding_dim, padding_idx=cfg.padding_idx
        )
        self.projection = nn.Sequential(
            nn.Linear(cfg.embedding_dim, cfg.hidden_dim),
            nn.GELU(),
            nn.LayerNorm(cfg.hidden_dim),
            nn.Dropout(cfg.dropout),
            nn.Linear(cfg.hidden_dim, cfg.hidden_dim),
        )
        self.reset_parameters()

    def reset_parameters(self) -> None:
        """Explicit random initialisation (no pretrained tensors are loaded)."""
        nn.init.normal_(self.embedding.weight, mean=0.0, std=0.02)
        with torch.no_grad():
            self.embedding.weight[self.config.padding_idx].fill_(0.0)
        for module in self.projection:
            if isinstance(module, nn.Linear):
                nn.init.xavier_uniform_(module.weight)
                nn.init.zeros_(module.bias)

    def forward(self, input_ids: torch.Tensor, attention_mask: torch.Tensor | None = None) -> torch.Tensor:
        if attention_mask is None:
            attention_mask = (input_ids != self.config.padding_idx).to(input_ids.dtype)
        mask = attention_mask.to(self.embedding.weight.dtype).unsqueeze(-1)

        embedded = self.embedding(input_ids) * mask
        counts = mask.sum(dim=1).clamp(min=1e-6)
        pooled = embedded.sum(dim=1) / counts

        hidden = self.projection(pooled)
        return F.normalize(hidden, p=2, dim=-1, eps=1e-8)

    # Convenience wrappers: the weights are shared, the two methods exist only
    # to make call sites self-documenting.
    def encode_queries(self, input_ids: torch.Tensor, attention_mask: torch.Tensor | None = None) -> torch.Tensor:
        return self.forward(input_ids, attention_mask)

    def encode_chunks(self, input_ids: torch.Tensor, attention_mask: torch.Tensor | None = None) -> torch.Tensor:
        return self.forward(input_ids, attention_mask)

    def parameter_breakdown(self) -> dict[str, int]:
        groups = {
            "embedding": self.embedding.weight.numel(),
            "linear_1": sum(p.numel() for p in self.projection[0].parameters()),
            "layer_norm": sum(p.numel() for p in self.projection[2].parameters()),
            "linear_2": sum(p.numel() for p in self.projection[4].parameters()),
        }
        groups["total_trainable"] = sum(
            p.numel() for p in self.parameters() if p.requires_grad
        )
        return groups


def count_trainable_parameters(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters() if p.requires_grad)
