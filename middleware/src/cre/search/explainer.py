"""
Phase 5 — Async LLM Explainer.

Generates human-readable reasons for each recommendation using the Claude API.
All top-K explanations are requested in parallel with asyncio.gather to keep
total latency close to a single API call (~1–3 s).

Anti-hallucination guard: matched_tags is validated at output time against the
item's actual tags + genres — any fabricated tag is stripped with a warning.
Each reason must cite a field the item really has (title, type, year, rating,
genre, tag, entity, watch status) and must not quote a fabricated tag;
reasons that fail are dropped, and the template fallback is used when none
survive.

Falls back to a template-based reason string on any API or parse failure.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

from middleware.src.cre.core.config import Settings, get_settings
from middleware.src.cre.core.schema import ExplainedResult, MediaItem, RankedResult

logger = logging.getLogger(__name__)

_MAX_REASONS = 4  # matches rule 3 of the system prompt

_SYSTEM_PROMPT = """\
You are an explainer for a personal media recommendation engine.
Given a user's original search query and one recommended media item with its
full metadata and scores, generate a concise, factual explanation.

Output ONLY valid JSON matching this schema:
{
  "reasons": ["<2–4 short sentences grounded in the item metadata>"],
  "matched_tags": ["<tags or genres from the item that match the query>"]
}

Rules:
1. Each reason must cite a specific metadata field (title, genre, tag, entity, rating, year).
2. matched_tags MUST be a strict subset of the item's actual tags and genres — do NOT invent tags.
3. Maximum 4 reasons. Prefer quality over quantity.
4. Use the correct consumption verb: "watch" for anime/shows/movies, "read" for books/manga/papers.
5. Mention the recommendation_value only if it is above 0.7 (call it "strong match").
6. No plot spoilers. No hallucination. Only reference facts provided.
7. Output ONLY the JSON object.
"""


def _build_user_message(result: RankedResult, user_query: str, snippet_chars: int = 300) -> str:
    item = result.item
    meta = {
        "title": item.title,
        "type": item.type,
        "year": item.year_released,
        "rating": item.rating,
        "episodes": item.num_episodes_or_pages,
        "genres": item.genres,
        "tags": item.tags,
        "entities": item.associated_entities,
        "review_snippet": (item.review_notes or "")[:snippet_chars],
        "watch_status": item.watch_status,
        "recommendation_value": result.recommendation_value,
    }
    return f"User query: {user_query!r}\n\nItem metadata:\n{json.dumps(meta, ensure_ascii=False, indent=2)}"


def _norm(text: str) -> str:
    return re.sub(r"[\s_-]+", " ", text.lower()).strip()


def _mentions(text: str, term: str) -> bool:
    """Whole-word, case-insensitive; hyphens, underscores and spaces are equal."""
    t = _norm(term)
    return bool(t) and re.search(rf"(?<!\w){re.escape(t)}(?!\w)", text) is not None


# Double/curly quotes anywhere; straight single quotes only around a phrase,
# so apostrophes ("it's", "Akira's") are not read as quotes.
_QUOTED = re.compile(r"[\"“‘]([^\"”’]{2,60})[\"”’]|(?<!\w)'([^']{2,60})'(?!\w)")


def _grounded_terms(item: MediaItem) -> list[str]:
    terms = [item.title, item.type or "", item.watch_status or ""]
    terms += item.genres + item.tags + item.associated_entities
    if item.year_released:
        terms.append(str(item.year_released))
    if item.rating:
        terms += [f"{item.rating:g}", f"{item.rating:.1f}"]
    return [t for t in terms if t]


def _query_matched_tags(item: MediaItem, user_query: str) -> list[str]:
    q = _norm(user_query)
    return [t for t in item.tags + item.genres if _mentions(q, t)]


def _grounded_reasons(item: MediaItem, reasons: list[Any], claimed_tags: list[Any]) -> list[str]:
    """
    Keep reasons that cite at least one real field of *item* and quote no
    fabricated tag (a claimed tag the item lacks, or a quoted phrase that is
    not one of its fields).
    """
    grounded = _grounded_terms(item)
    real = {_norm(t) for t in item.tags + item.genres}
    fake = [str(t) for t in claimed_tags if _norm(str(t)) not in real]
    kept: list[str] = []
    for reason in reasons:
        if not isinstance(reason, str) or not reason.strip():
            continue
        text = _norm(reason)
        quoted = _QUOTED.findall(reason)
        bad = [f for f in fake if _mentions(text, f)]
        phrases = [a or b for a, b in quoted]
        bad += [q for q in phrases if not any(_norm(q) == _norm(g) for g in grounded)]
        if bad:
            logger.warning("Dropping ungrounded reason for %r: cites %s", item.title, bad)
        elif any(_mentions(text, g) for g in grounded):
            kept.append(reason)
        else:
            logger.warning("Dropping reason citing no item field for %r", item.title)
        if len(kept) == _MAX_REASONS:
            break
    return kept


def _fallback_reason(result: RankedResult, user_query: str) -> ExplainedResult:
    item = result.item
    reasons = [
        f"Recommended based on your query {user_query!r}.",
        f"This {item.type or 'item'} has a rating of {item.rating}/10."
        if item.rating
        else "Matches the thematic profile of your query.",
    ]
    return ExplainedResult(
        **result.model_dump(),
        reasons=reasons,
        matched_tags=_query_matched_tags(item, user_query),
    )


# Cached system prompt block — reused for every item in a batch so the
# prompt is transmitted once and cached for subsequent parallel calls.
_CACHED_SYSTEM = [
    {
        "type": "text",
        "text": _SYSTEM_PROMPT,
        "cache_control": {"type": "ephemeral"},
    }
]


async def _explain_one(
    async_client,
    result: RankedResult,
    user_query: str,
    model: str,
    max_tokens: int = 512,
    snippet_chars: int = 300,
) -> ExplainedResult:
    """Explain a single result; falls back to template on any error."""
    try:
        response = await async_client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=_CACHED_SYSTEM,
            messages=[
                {
                    "role": "user",
                    "content": _build_user_message(result, user_query, snippet_chars),
                }
            ],
        )
        raw = response.content[0].text.strip()
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.MULTILINE)
        raw = re.sub(r"\s*```$", "", raw, flags=re.MULTILINE).strip()
        data = json.loads(raw)
        claimed = data.get("matched_tags", [])
        reasons = _grounded_reasons(result.item, data.get("reasons", []), claimed)
        if not reasons:
            return _fallback_reason(result, user_query)

        return ExplainedResult(
            **result.model_dump(),
            reasons=reasons,
            matched_tags=claimed,
        )
    except Exception as exc:
        logger.warning("Explanation failed for %r: %s", result.item.title, exc)
        return _fallback_reason(result, user_query)


class Explainer:
    """
    Generates parallel Claude-based explanations for a list of RankedResults.

    Usage
    -----
    explainer = Explainer()
    explained = explainer.explain_batch(ranked_results, user_query="...")
    """

    def __init__(self, settings: Optional[Settings] = None):
        self._cfg = settings or get_settings()

    def explain_batch(
        self,
        results: list[RankedResult],
        user_query: str,
    ) -> list[ExplainedResult]:
        """
        Explain all *results* in parallel.  Runs the async loop internally
        so callers don't need to manage event loops.
        """
        if not results:
            return []
        return asyncio.run(self._explain_all(results, user_query))

    async def _explain_all(
        self,
        results: list[RankedResult],
        user_query: str,
    ) -> list[ExplainedResult]:
        if not self._cfg.anthropic_api_key:
            logger.info("No ANTHROPIC_API_KEY — using template fallback for all items.")
            return [_fallback_reason(r, user_query) for r in results]

        try:
            import anthropic

            async_client = anthropic.AsyncAnthropic(api_key=self._cfg.anthropic_api_key)
            tasks = [
                _explain_one(
                    async_client,
                    r,
                    user_query,
                    self._cfg.claude_model,
                    self._cfg.llm_max_tokens,
                    self._cfg.explain_snippet_chars,
                )
                for r in results
            ]
            return list(await asyncio.gather(*tasks))
        except ImportError:
            logger.warning("anthropic package not installed — using template fallback.")
            return [_fallback_reason(r, user_query) for r in results]
