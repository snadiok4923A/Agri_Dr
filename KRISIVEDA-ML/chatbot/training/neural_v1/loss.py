"""Symmetric multi-positive InfoNCE for question -> chunk retrieval.

Why multi-positive
------------------
One knowledge chunk can own several accepted questions (maturity, yield,
suitability), each in English and Bengali, and a chunk may also legitimately
overlap a sibling chunk on the same PDF page. All of those are *known
positives*. Treating any of them as a negative would push apart two inputs that
should share a neighbourhood, which corrupts the representation.

For a query with positive set ``P`` the loss is

    -log ( sum_{p in P} exp(s_p / tau) / sum_{c in C} exp(s_c / tau) )

i.e. the positive mass is pooled with log-sum-exp instead of picking one
arbitrary positive. The chunk -> query direction applies the same idea over the
batch's queries, so the objective is symmetric. A chunk with no positive query
in the batch contributes nothing to the chunk -> query term (its rows would
otherwise be all-negative and divide by zero).
"""

from __future__ import annotations

from dataclasses import dataclass

import torch
from torch.nn import functional as F


@dataclass
class LossOutput:
    loss: torch.Tensor
    query_to_chunk: torch.Tensor
    chunk_to_query: torch.Tensor
    positive_count: int


def multi_positive_infonce(
    query_embeddings: torch.Tensor,
    chunk_embeddings: torch.Tensor,
    positive_mask: torch.Tensor,
    temperature: float = 0.07,
) -> LossOutput:
    """Compute the symmetric multi-positive InfoNCE loss.

    Args:
        query_embeddings: (B, D) L2-normalised query vectors.
        chunk_embeddings: (N, D) L2-normalised candidate chunk vectors.
        positive_mask: (B, N) bool, True where the chunk is a known positive.
        temperature: softmax temperature (0.07 in the paper configuration).
    """
    if temperature <= 0:
        raise ValueError("temperature must be > 0")
    if positive_mask.shape != (query_embeddings.shape[0], chunk_embeddings.shape[0]):
        raise ValueError(
            f"positive_mask must be {(query_embeddings.shape[0], chunk_embeddings.shape[0])}, "
            f"got {tuple(positive_mask.shape)}"
        )
    if not bool(positive_mask.any(dim=1).all()):
        raise ValueError("every query needs at least one known positive")

    positive_mask = positive_mask.bool()
    logits = query_embeddings @ chunk_embeddings.T / temperature

    # query -> chunk
    log_probs = logits - torch.logsumexp(logits, dim=1, keepdim=True)
    masked = log_probs.masked_fill(~positive_mask, float("-inf"))
    loss_query = -torch.logsumexp(masked, dim=1).mean()

    # chunk -> query (only for chunks that are positive for some query here)
    logits_t = logits.T
    log_probs_t = logits_t - torch.logsumexp(logits_t, dim=1, keepdim=True)
    mask_t = positive_mask.T
    has_positive = mask_t.any(dim=1)
    masked_t = log_probs_t.masked_fill(~mask_t, float("-inf"))
    loss_chunk = -torch.logsumexp(masked_t[has_positive], dim=1).mean()

    loss = 0.5 * (loss_query + loss_chunk)
    return LossOutput(
        loss=loss,
        query_to_chunk=loss_query.detach(),
        chunk_to_query=loss_chunk.detach(),
        positive_count=int(positive_mask.sum().item()),
    )


def build_positive_mask(
    positive_indices: torch.Tensor, num_candidates: int
) -> torch.Tensor:
    """Turn padded positive index lists into a boolean mask.

    ``positive_indices`` is (B, K) with -1 padding.
    """
    mask = torch.zeros(
        (positive_indices.shape[0], num_candidates), dtype=torch.bool
    )
    for row in range(positive_indices.shape[0]):
        valid = positive_indices[row][positive_indices[row] >= 0].unique()
        mask[row, valid] = True
    return mask


__all__ = ["LossOutput", "multi_positive_infonce", "build_positive_mask", "F"]
