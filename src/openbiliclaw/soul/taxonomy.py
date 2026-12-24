"""Closed category vocabulary for the first level of the interest tree."""

from __future__ import annotations

from typing import Protocol

CATEGORY_VOCAB: tuple[str, ...] = (
    "娱乐",
    "生活",
    "科技",
    "知识",
    "游戏",
    "资讯",
    "体育",
    "健康",
    "社会",
    "音乐",
    "动漫",
    "财经",
    "影视",
    "美食",
    "教育",
    "文化",
    "萌宠",
    "汽车",
    "其他",
)
FALLBACK_CATEGORY = "其他"

# Category resolution is semantic routing, not duplicate detection. Keep the
# threshold below the consolidator's near-duplicate threshold, but fall back
# instead of force-fitting unrelated labels.
_NN_SIMILARITY_THRESHOLD = 0.55


class SupportsEmbed(Protocol):
    async def embed(self, text: str) -> list[float]: ...


_MAX_VOCAB_BUCKETS = 16
_vocab_vectors: dict[tuple[str, int], dict[str, list[float]]] = {}


def _embed_model_key(embed: SupportsEmbed) -> str:
    """Return a stable cache namespace key for the embedding model/provider."""
    for attr in ("_cache_model", "model", "_model", "model_name"):
        value = getattr(embed, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    provider = getattr(embed, "_provider", None) or getattr(embed, "provider", None)
    if provider is not None:
        for attr in ("model", "_model", "model_name", "name"):
            value = getattr(provider, attr, None)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return f"{type(embed).__module__}.{type(embed).__qualname__}"


async def resolve_category(raw: str, embed: SupportsEmbed | None = None) -> str:
    """Resolve an arbitrary category string into ``CATEGORY_VOCAB``."""
    name = str(raw or "").strip()
    if name in CATEGORY_VOCAB:
        return name
    if not name or embed is None:
        return FALLBACK_CATEGORY

    try:
        from openbiliclaw.llm.embedding import cosine_similarity

        raw_vec = await embed.embed(name)
        if not raw_vec:
            return FALLBACK_CATEGORY

        dim = len(raw_vec)
        bucket_key = (_embed_model_key(embed), dim)
        bucket = _vocab_vectors.get(bucket_key)
        if bucket is None:
            if len(_vocab_vectors) >= _MAX_VOCAB_BUCKETS:
                oldest_key = next(iter(_vocab_vectors))
                _vocab_vectors.pop(oldest_key, None)
            bucket = {}
            _vocab_vectors[bucket_key] = bucket

        best = FALLBACK_CATEGORY
        best_sim = 0.0
        for term in CATEGORY_VOCAB:
            if term == FALLBACK_CATEGORY:
                continue
            vec = bucket.get(term)
            if vec is None or len(vec) != dim:
                vec = await embed.embed(term)
                if vec and len(vec) == dim:
                    bucket[term] = vec
            if not vec or len(vec) != dim:
                continue
            sim = cosine_similarity(raw_vec, vec)
            if sim > best_sim:
                best = term
                best_sim = sim
        return best if best_sim >= _NN_SIMILARITY_THRESHOLD else FALLBACK_CATEGORY
    except Exception:
        return FALLBACK_CATEGORY
