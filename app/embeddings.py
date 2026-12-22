import threading
from collections.abc import Callable

from openai import OpenAI

from app.config import get_settings

_EMBED_LOCK = threading.Lock()
_EMBED_SINGLETON: tuple[tuple[str, str, str, int, bool], "EmbeddingClient"] | None = None


class EmbeddingClient:
    def __init__(self) -> None:
        settings = get_settings()
        self.model = settings.embedding_model
        self.dimensions = settings.embedding_dimensions
        self.use_nomic_prefixes = settings.effective_nomic_prefixes
        self._is_ollama = (
            "ollama" in (settings.embedding_api_key or "").lower()
            or "11434" in (settings.embedding_base_url or "")
        )
        self._send_dimensions = self.dimensions > 0 and not self._is_ollama
        self._client = OpenAI(
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key or "ollama",
            timeout=30.0,
            max_retries=1,
        )

    def _format(self, text: str, kind: str) -> str:
        clean = text.strip()
        if not self.use_nomic_prefixes:
            return clean
        prefix = "search_document: " if kind == "document" else "search_query: "
        return f"{prefix}{clean}"

    def embed_documents(
        self,
        texts: list[str],
        batch_size: int | None = None,
        on_batch_done: Callable[[int, int], None] | None = None,
    ) -> list[list[float]]:
        if not texts:
            return []
        # Local CPU Ollama processes embedding batches strictly serially on 1 slot,
        # so batch_size=1 avoids HTTP timeouts and streams smooth chunk progress.
        effective_batch_size = batch_size if batch_size is not None else (1 if self._is_ollama else 16)
        total = len(texts)
        all_vectors: list[list[float]] = []
        for start in range(0, total, effective_batch_size):
            batch = [self._format(t, "document") for t in texts[start : start + effective_batch_size]]
            kwargs: dict[str, object] = {"model": self.model, "input": batch, "timeout": 120.0}
            if self._send_dimensions:
                kwargs["dimensions"] = self.dimensions
            response = self._client.embeddings.create(**kwargs)  # type: ignore[arg-type]
            all_vectors.extend(item.embedding for item in sorted(response.data, key=lambda x: x.index))
            if on_batch_done:
                on_batch_done(min(start + len(batch), total), total)
        return all_vectors

    def embed_query(self, query: str) -> list[float]:
        kwargs: dict[str, object] = {
            "model": self.model,
            "input": self._format(query, "query"),
            "timeout": 15.0,
        }
        if self._send_dimensions:
            kwargs["dimensions"] = self.dimensions
        response = self._client.embeddings.create(**kwargs)  # type: ignore[arg-type]
        return response.data[0].embedding


def get_embedding_client() -> EmbeddingClient:
    """Return a cached thread-safe EmbeddingClient singleton (auto-refreshes if settings change)."""
    global _EMBED_SINGLETON
    settings = get_settings()
    key = (
        settings.embedding_base_url,
        settings.embedding_api_key,
        settings.embedding_model,
        settings.embedding_dimensions,
        settings.effective_nomic_prefixes,
    )
    with _EMBED_LOCK:
        if _EMBED_SINGLETON is None or _EMBED_SINGLETON[0] != key:
            _EMBED_SINGLETON = (key, EmbeddingClient())
        return _EMBED_SINGLETON[1]
