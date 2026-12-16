"""Local open-source models: embeddings and a cross-encoder reranker.

- Embeddings: BAAI/bge-base-en-v1.5 (MIT, 110M params, 768 dims, 512 tokens).
  Among the strongest open retrieval models of its size and fast enough to embed
  ~43k bug reports on an M1 laptop in minutes. Bug-to-bug search is symmetric, so
  queries and documents are embedded the same way, without an instruction prefix.
- Reranker: Alibaba-NLP/gte-reranker-modernbert-base (Apache 2.0, 149M params,
  cross-encoder). Reads query and candidate together; used on the top 30 only.
  Picked on 300 tuning pairs by hit@5 when it orders the top 30 alone:
  69% vs 60% for BAAI/bge-reranker-base and 61% for ms-marco-MiniLM-L6-v2.
Both run on the Apple GPU (MPS) when available, else on CPU.
"""

from functools import cached_property

EMBED_MODEL = "BAAI/bge-base-en-v1.5"
EMBED_DIM = 768
RERANK_MODEL = "Alibaba-NLP/gte-reranker-modernbert-base"


def _device() -> str:
    import torch

    return "mps" if torch.backends.mps.is_available() else "cpu"


class Embedder:
    def __init__(self, model_name: str = EMBED_MODEL) -> None:
        self.model_name = model_name

    @cached_property
    def model(self):
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(self.model_name, device=_device())

    def encode(self, texts: list[str], batch_size: int = 32):
        return self.model.encode(
            texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False
        )


class Reranker:
    def __init__(self, model_name: str = RERANK_MODEL) -> None:
        self.model_name = model_name

    @cached_property
    def model(self):
        from sentence_transformers import CrossEncoder

        return CrossEncoder(self.model_name, max_length=512, device=_device())

    def score(self, query: str, texts: list[str], batch_size: int = 16) -> list[float]:
        if not texts:
            return []
        scores = self.model.predict([(query, t) for t in texts], batch_size=batch_size)
        return [float(s) for s in scores]
