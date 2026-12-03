import torch


def pairwise_ranking_loss(
    positive_scores,
    negative_scores,
    margin=0.5
):
    score_difference = (
        positive_scores - negative_scores
    )

    losses = torch.clamp(
        margin - score_difference,
        min=0.0
    )

    return losses.mean()


if __name__ == "__main__":

    device = torch.device(
        "cuda" if torch.cuda.is_available()
        else "cpu"
    )

    print("===== KRISIVEDA RANKING LOSS =====")
    print("Device:", device)

    positive = torch.tensor(
        [0.2238],
        device=device,
        requires_grad=True
    )

    negative = torch.tensor(
        [0.1918],
        device=device,
        requires_grad=True
    )

    loss = pairwise_ranking_loss(
        positive,
        negative
    )

    print("\nPositive score:", positive.item())
    print("Negative score:", negative.item())
    print("Loss:", loss.item())

    # Backpropagation
    loss.backward()

    print("\nPositive gradient:", positive.grad)
    print("Negative gradient:", negative.grad)

    # Check expected loss
    assert abs(loss.item() - 0.468) < 1e-6

    # Check gradient direction
    assert positive.grad.item() < 0
    assert negative.grad.item() > 0

    # Test correctly ranked samples
    good_loss = pairwise_ranking_loss(
        torch.tensor([0.9], device=device),
        torch.tensor([0.2], device=device)
    )

    assert good_loss.item() == 0.0

    # Test incorrectly ranked samples
    bad_loss = pairwise_ranking_loss(
        torch.tensor([0.2], device=device),
        torch.tensor([0.9], device=device)
    )

    print("\nGood ranking loss:", good_loss.item())
    print("Bad ranking loss:", bad_loss.item())

    assert bad_loss.item() > 0

    print("\nRanking loss test passed.")
