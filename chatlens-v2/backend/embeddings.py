"""Embeddings generation utility for ChatLens v2 semantic search."""

import logging
from typing import Any

try:
    from google.genai import types as genai_types
except ImportError:
    genai_types = None  # type: ignore

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
DEFAULT_EMBEDDING_DIM = 768


def _build_embed_config(task_type: str | None, output_dimensionality: int) -> Any:
    if genai_types is not None:
        return genai_types.EmbedContentConfig(
            task_type=task_type or None,
            output_dimensionality=output_dimensionality,
        )
    cfg: dict[str, Any] = {"output_dimensionality": output_dimensionality}
    if task_type:
        cfg["task_type"] = task_type
    return cfg


def generate_embedding(
    client: Any,
    text: str,
    *,
    task_type: str = "RETRIEVAL_DOCUMENT",
    model: str = DEFAULT_EMBEDDING_MODEL,
    output_dimensionality: int = DEFAULT_EMBEDDING_DIM,
) -> list[float] | None:
    """Generate a vector embedding for a single text using Google GenAI client.

    Returns a list of float values if successful, or None if client is missing or call fails.
    """
    if client is None or not text or not text.strip():
        return None

    try:
        config = _build_embed_config(task_type, output_dimensionality)
        result = client.models.embed_content(
            model=model,
            contents=text,
            config=config,
        )
        if hasattr(result, "embeddings") and result.embeddings:
            vals = result.embeddings[0].values
            return [float(v) for v in vals] if vals is not None else None
    except Exception as exc:
        logger.warning("Embedding generation failed for model %s: %s", model, exc)
        return None

    return None


def generate_embeddings_batch(
    client: Any,
    texts: list[str],
    *,
    task_type: str = "RETRIEVAL_DOCUMENT",
    model: str = DEFAULT_EMBEDDING_MODEL,
    batch_size: int = 100,
    output_dimensionality: int = DEFAULT_EMBEDDING_DIM,
) -> list[list[float] | None]:
    """Generate vector embeddings for a batch of texts safely.

    Batches up to 100 texts per API call into Gemini gemini-embedding-001 (768 dims),
    with fallback to per-item embedding if the batch call fails.
    """
    if client is None or not texts:
        return [None] * len(texts)

    all_results: list[list[float] | None] = []
    config = _build_embed_config(task_type, output_dimensionality)

    for i in range(0, len(texts), batch_size):
        chunk = texts[i : i + batch_size]
        chunk_results: list[list[float] | None] = [None] * len(chunk)

        # Identify non-empty candidates in chunk
        valid_indices = [idx for idx, t in enumerate(chunk) if t and t.strip()]
        if not valid_indices:
            all_results.extend(chunk_results)
            continue

        valid_texts = [chunk[idx] for idx in valid_indices]

        try:
            # Attempt multi-content batch request (up to 100 texts in one request)
            res = client.models.embed_content(
                model=model,
                contents=valid_texts,
                config=config,
            )
            if hasattr(res, "embeddings") and res.embeddings:
                for sub_idx, emb in enumerate(res.embeddings):
                    orig_idx = valid_indices[sub_idx]
                    vals = getattr(emb, "values", None)
                    if vals is not None:
                        chunk_results[orig_idx] = [float(v) for v in vals]
            else:
                raise ValueError("No embeddings returned in batch response")
        except Exception as exc:
            logger.warning(
                "Batch embedding failed for model %s (%s); falling back per item", model, exc
            )
            # Fallback to item-by-item processing for this chunk
            for orig_idx in valid_indices:
                chunk_results[orig_idx] = generate_embedding(
                    client,
                    chunk[orig_idx],
                    task_type=task_type,
                    model=model,
                    output_dimensionality=output_dimensionality,
                )

        all_results.extend(chunk_results)

    return all_results
