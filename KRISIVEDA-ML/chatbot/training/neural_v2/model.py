import torch
import torch.nn as nn


FEATURE_NAMES = (
    "word_overlap",
    "ngram_overlap",
    "ngram_cosine",
    "number_match",
    "number_mismatch",
    "tfidf_score"
)


def feature_vector(features):
    return [
        float(features[name])
        for name in FEATURE_NAMES
    ]


class NeuralReranker(nn.Module):

    def __init__(self):
        super().__init__()

        self.network = nn.Sequential(

            # Input -> Hidden Layer 1
            nn.Linear(6, 16),
            nn.ReLU(),
            nn.Dropout(0.1),

            # Hidden Layer 1 -> Hidden Layer 2
            nn.Linear(16, 8),
            nn.ReLU(),

            # Hidden Layer 2 -> Output
            nn.Linear(8, 1)
        )

    def forward(self, x):
        return self.network(x).squeeze(-1)


def count_parameters(model):
    return sum(
        parameter.numel()
        for parameter in model.parameters()
        if parameter.requires_grad
    )


if __name__ == "__main__":

    torch.manual_seed(42)

    device = torch.device(
        "cuda" if torch.cuda.is_available()
        else "cpu"
    )

    model = NeuralReranker().to(device)
    model.eval()

    print("===== KRISIVEDA NEURAL V2 =====")
    print("Device:", device)
    print(model)

    print(
        "\nTrainable parameters:",
        count_parameters(model)
    )

    # Two example feature vectors
    sample = torch.tensor([
        [0.33, 0.41, 0.44, 1.0, 0.0, 0.22],
        [0.22, 0.33, 0.38, 0.0, 1.0, 0.16]
    ], dtype=torch.float32).to(device)

    with torch.no_grad():
        output = model(sample)

    print("\nInput shape:", sample.shape)
    print("Output shape:", output.shape)
    print("Raw scores:", output)

    assert output.shape == (2,)
    assert torch.isfinite(output).all().item()
    assert count_parameters(model) == 257

    print("\nModel architecture test passed.")
