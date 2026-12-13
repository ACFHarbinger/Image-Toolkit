"""
Phase 2 — Self-Querying Retriever: converts free-form user prompts into
(semantic_query, SQL filter) using the Claude API.

Falls back to a deterministic rule-based parser (type, status, rating, year
and length phrases become filters; the rest stays semantic) on any API error,
malformed JSON, or missing API key — so the pipeline never crashes due to a
parsing failure.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from middleware.src.cre.core.cache import QueryCache
from middleware.src.cre.core.config import Settings, get_settings
from middleware.src.cre.core.schema import FilterClause, ParsedQuery

logger = logging.getLogger(__name__)

# -----------------------------------------------------------------------
# Few-shot examples embedded directly in the system prompt
# -----------------------------------------------------------------------

_SYSTEM_PROMPT = """\
You are a structured query parser for a personal media recommendation engine.
The media library contains items with these filterable fields:

  type            : string  — anime | show | movie | book | manga | paper | game | other
  watch_status    : string  — watched | reading | plan_to_watch | on_hold | dropped
  rating          : float   — 0.0 – 10.0 (personal rating)
  year_released   : int     — calendar year (e.g. 2019)
  num_episodes_or_pages : int — episode count for video, page count for books
  genres          : string[] — e.g. ["Action", "Sci-Fi"]
  tags            : string[] — e.g. ["time-travel", "mecha"]

Allowed operators:
  eq  — exact match (use for type, watch_status, single-value fields)
  ne  — not equal
  gt / gte / lt / lte — numeric comparisons
  in  — value is in a list  (use for multi-value fields like genres/tags)
  nin — value is NOT in a list

Parse the user query and return ONLY valid JSON matching this schema:
{
  "semantic_query": "<the descriptive/thematic part, empty string if purely structural>",
  "filters": [
    {"field": "<field>", "op": "<op>", "value": <value>}
  ],
  "length_preference_episodes": <int or null>
}

Rules:
1. Extract ALL structural constraints as filters; keep only the thematic description in semantic_query.
2. If the query is purely structural with no semantic content, semantic_query = "".
3. Never invent fields or operators not listed above.
4. length_preference_episodes: set only when the user explicitly expresses an episode/length preference.
5. Output ONLY the JSON object — no markdown, no explanation.

--- EXAMPLES ---

User: "something like Evangelion but less depressing"
{"semantic_query":"something like Neon Genesis Evangelion but with a less depressing tone","filters":[],"length_preference_episodes":null}

User: "all anime I haven't watched yet"
{"semantic_query":"","filters":[{"field":"type","op":"eq","value":"anime"},{"field":"watch_status","op":"nin","value":["watched","dropped"]}],"length_preference_episodes":null}

User: "short highly-rated mecha from the 90s I haven't seen"
{"semantic_query":"mecha giant robots action","filters":[{"field":"watch_status","op":"ne","value":"watched"},{"field":"rating","op":"gte","value":8.0},{"field":"year_released","op":"gte","value":1990},{"field":"year_released","op":"lte","value":1999},{"field":"tags","op":"in","value":["mecha"]}],"length_preference_episodes":26}

User: "psychological thriller anime rated above 8 I haven't seen"
{"semantic_query":"psychological thriller dark atmosphere","filters":[{"field":"type","op":"eq","value":"anime"},{"field":"watch_status","op":"nin","value":["watched","dropped"]},{"field":"rating","op":"gte","value":8.0},{"field":"genres","op":"in","value":["Psychological","Thriller"]}],"length_preference_episodes":null}

User: "manga with over 30 volumes"
{"semantic_query":"","filters":[{"field":"type","op":"eq","value":"manga"},{"field":"num_episodes_or_pages","op":"gt","value":30}],"length_preference_episodes":null}

User: "CS paper about attention mechanisms in transformers"
{"semantic_query":"attention mechanisms transformer architecture self-attention","filters":[{"field":"type","op":"eq","value":"paper"}],"length_preference_episodes":null}

User: "classic sci-fi movies from before 2000"
{"semantic_query":"classic science fiction space exploration futurism","filters":[{"field":"type","op":"eq","value":"movie"},{"field":"year_released","op":"lt","value":2000}],"length_preference_episodes":null}

User: "show me everything on my plan-to-watch list"
{"semantic_query":"","filters":[{"field":"watch_status","op":"eq","value":"plan_to_watch"}],"length_preference_episodes":null}

User: "dark fantasy books I'm currently reading"
{"semantic_query":"dark fantasy magic world-building","filters":[{"field":"type","op":"eq","value":"book"},{"field":"watch_status","op":"eq","value":"reading"}],"length_preference_episodes":null}

User: "space opera anime under 26 episodes with action"
{"semantic_query":"space opera interstellar adventure action","filters":[{"field":"type","op":"eq","value":"anime"},{"field":"genres","op":"in","value":["Action","Sci-Fi"]}],"length_preference_episodes":26}
"""

# Fields whose values are stored as JSON arrays in SQLite
_ARRAY_FIELDS = frozenset({"genres", "tags", "associated_entities"})

# FilterClause.field is interpolated into SQL, so only real store columns pass.
_SCALAR_FIELDS = frozenset({"type", "watch_status", "rating", "year_released", "num_episodes_or_pages"})
_ALLOWED_OPS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte", "in", "nin"})


def _build_array_clause(field: str, op: str, value: Any) -> tuple[str, list]:
    vals = value if isinstance(value, list) else [value]
    if op == "in":
        ph = ",".join("?" * len(vals))
        return f"EXISTS (SELECT 1 FROM json_each({field}) WHERE value IN ({ph}))", vals
    if op == "nin":
        ph = ",".join("?" * len(vals))
        return f"NOT EXISTS (SELECT 1 FROM json_each({field}) WHERE value IN ({ph}))", vals
    if op == "eq":
        return f"EXISTS (SELECT 1 FROM json_each({field}) WHERE value = ?)", [value]
    if op == "ne":
        return f"NOT EXISTS (SELECT 1 FROM json_each({field}) WHERE value = ?)", [value]
    return "", []


_SCALAR_OPS = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def _build_scalar_clause(field: str, op: str, value: Any) -> tuple[str, list]:
    if op in _SCALAR_OPS:
        return f"{field} {_SCALAR_OPS[op]} ?", [value]
    if op in ("in", "nin"):
        vals = value if isinstance(value, list) else [value]
        ph = ",".join("?" * len(vals))
        if op == "in":
            return f"{field} IN ({ph})", vals
        return f"{field} NOT IN ({ph})", vals
    return "", []


def _build_sql_filter(filters: list[FilterClause]) -> tuple[str, list]:
    """
    Convert ParsedQuery filters into a SQL WHERE clause.

    Returns (where_clause, params) where where_clause is a SQL condition
    string without the WHERE keyword, or ("", []) when filters is empty.
    Clauses with a field or op outside the allowlist are dropped.
    """
    if not filters:
        return "", []

    clauses: list[str] = []
    params: list[Any] = []

    for f in filters:
        field, op, value = f.field, f.op, f.value
        if op not in _ALLOWED_OPS or field not in _ARRAY_FIELDS | _SCALAR_FIELDS:
            logger.warning("Dropping filter with unknown field/op: %s %s", field, op)
            continue

        if field in _ARRAY_FIELDS:
            clause, vals = _build_array_clause(field, op, value)
        else:
            clause, vals = _build_scalar_clause(field, op, value)

        if clause:
            clauses.append(clause)
            params.extend(vals)

    return " AND ".join(clauses), params


# -----------------------------------------------------------------------
# Rule-based fallback parser (no API key, API error, bad JSON)
# -----------------------------------------------------------------------

_TYPE_WORDS = {
    "anime": r"animes?",
    # "show me ..." is a request, not a type.
    "show": r"tv\s+series|(?:tv\s+)?shows?(?!\s+(?:me|us|them|everything|all|anything|something|some)\b)",
    "movie": r"movies?|films?",
    "book": r"books?|novels?",
    "manga": r"mangas?",
    "paper": r"papers?",
    "game": r"(?:video\s+)?games?",
}
_TYPE_RE = re.compile("|".join(rf"(?P<{t}>\b(?:{p})\b)" for t, p in _TYPE_WORDS.items()), re.I)

_UNSEEN = ["watched", "dropped"]
_STATUS_RULES: list[tuple[re.Pattern[str], str, Any]] = [
    (
        re.compile(
            r"\b(?:that\s+|which\s+)?(?:i\s+)?(?:haven'?t|have\s+not|never|did\s*n[o']?t)"
            r"\s+(?:yet\s+)?(?:watched|seen|read|watch|see)(?:\s+(?:yet|before))?\b",
            re.I,
        ),
        "nin",
        _UNSEEN,
    ),
    (re.compile(r"\b(?:unwatched|unseen|unread|not\s+yet\s+seen)\b", re.I), "nin", _UNSEEN),
    (
        re.compile(
            r"\b(?:on\s+)?(?:my\s+)?plan[\s_-]*to[\s_-]*(?:watch|read)(?:\s+list)?\b",
            re.I,
        ),
        "eq",
        "plan_to_watch",
    ),
    (
        re.compile(
            r"\b(?:(?:that\s+)?i'?m\s+|i\s+am\s+)?currently\s+(?:reading|watching)\b",
            re.I,
        ),
        "eq",
        "reading",
    ),
    (
        re.compile(r"\b(?:that\s+)?(?:i'?ve|i\s+have)\s+(?:already\s+)?(?:watched|seen|read|finished)\b", re.I),
        "eq",
        "watched",
    ),
    (re.compile(r"\b(?:that\s+)?(?:i\s+)?dropped\b", re.I), "eq", "dropped"),
    (re.compile(r"\bon[\s_-]+hold\b", re.I), "eq", "on_hold"),
]

_NUM = r"(\d+(?:\.\d+)?)"
_RATING_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"\brated\s+(?:above|over|more\s+than|higher\s+than|at\s+least)\s+{_NUM}", re.I), "gte"),
    (re.compile(rf"\brated\s+{_NUM}\s*\+", re.I), "gte"),
    (re.compile(rf"\brated\s+(?:below|under|less\s+than|lower\s+than|at\s+most)\s+{_NUM}", re.I), "lt"),
]
_HIGHLY_RATED = re.compile(r"\b(?:highly|top|well|best)[\s-]+rated\b", re.I)
_HIGH_RATING = 8.0

_YEAR = r"((?:18|19|20|21)\d\d)"
_DECADE = re.compile(r"\b(?:(?:from|in)\s+)?(?:the\s+)?'?((?:19|20)?\d)0'?s\b", re.I)
_YEAR_RANGE = re.compile(rf"\b(?:from|between)\s+{_YEAR}\s*(?:to|and|-|–)\s*{_YEAR}\b", re.I)
_YEAR_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"\b(?:(?:from|released)\s+)?(?:before|pre-?)\s*{_YEAR}\b", re.I), "lt"),
    (re.compile(rf"\b(?:(?:from|released)\s+)?after\s+{_YEAR}\b", re.I), "gt"),
    (re.compile(rf"\b(?:released\s+)?(?:since\s+{_YEAR}|from\s+{_YEAR}\s+on(?:wards?)?)\b", re.I), "gte"),
    (re.compile(rf"\b(?:released\s+)?(?:from|in)\s+{_YEAR}\b", re.I), "eq"),
]

_UNIT = r"(episodes?|eps?|volumes?|vols?|chapters?|pages?)"
_LENGTH_RULES: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(rf"\b(?:under|less\s+than|fewer\s+than|below|at\s+most|no\s+more\s+than)\s+(\d+)\s+{_UNIT}\b", re.I),
        "lt",
    ),
    (re.compile(rf"\b(?:over|more\s+than|above|at\s+least)\s+(\d+)\s+{_UNIT}\b", re.I), "gt"),
    (re.compile(rf"\b(?:around|about|roughly|~)\s*(\d+)\s+{_UNIT}\b", re.I), ""),
]
# Episode-based, so not for "short stories" or page-counted types.
_SHORT = re.compile(r"\bshort\b(?!\s+(?:stor(?:y|ies)|films?)\b)", re.I)
_EPISODIC = frozenset({"anime", "show", "movie"})

# Tokens that carry no meaning once the structural phrases are gone.
_FILLER = frozenset(
    {
        *("a", "all", "an", "and", "any", "anything", "are", "by", "every"),
        *("everything", "find", "for", "from", "give", "i", "in", "is", "list"),
        *("me", "my", "of", "on", "or", "some", "something", "show", "the"),
        *("to", "which", "with", "yet"),
    }
)


def _decade_start(digits: str) -> int:
    if len(digits) == 3:  # "199" from "1990s"
        return int(digits) * 10
    d = int(digits) * 10  # "9" from "90s"
    return 1900 + d if d >= 30 else 2000 + d


class _Scan:
    """Query text with matched phrases blanked out, plus what they meant."""

    def __init__(self, query: str) -> None:
        self.text = query
        self.filters: list[FilterClause] = []
        self.length_pref: Optional[int] = None

    def take(self, m: re.Match[str]) -> None:
        # Blank rather than delete so later matches keep word boundaries.
        self.text = self.text[: m.start()] + " " * (m.end() - m.start()) + self.text[m.end() :]

    def add(self, field: str, op: str, value: Any) -> None:
        self.filters.append(FilterClause(field=field, op=op, value=value))


def _scan_status(sc: _Scan) -> None:
    for rx, op, value in _STATUS_RULES:
        m = rx.search(sc.text)
        if m:
            sc.add("watch_status", op, value)
            sc.take(m)
            return


def _scan_rating(sc: _Scan) -> None:
    for rx, op in _RATING_RULES:
        m = rx.search(sc.text)
        if m:
            sc.add("rating", op, float(m.group(1)))
            sc.take(m)
            return
    m = _HIGHLY_RATED.search(sc.text)
    if m:
        sc.add("rating", "gte", _HIGH_RATING)
        sc.take(m)


def _scan_length(sc: _Scan, short_episodes: Optional[int]) -> None:
    for rx, op in _LENGTH_RULES:
        m = rx.search(sc.text)
        if not m:
            continue
        n, unit = int(m.group(1)), m.group(2).lower()
        if op:
            sc.add("num_episodes_or_pages", op, n)
        if unit.startswith("ep") and op in ("lt", ""):
            sc.length_pref = n
        sc.take(m)
        break
    types = {v for f in sc.filters if f.field == "type" for v in (f.value if f.op == "in" else [f.value])}
    m = _SHORT.search(sc.text)
    if m and types <= _EPISODIC:
        if sc.length_pref is None:
            sc.length_pref = short_episodes
        sc.take(m)


def _scan_year(sc: _Scan) -> None:
    m = _YEAR_RANGE.search(sc.text)
    if m:
        lo, hi = sorted((int(m.group(1)), int(m.group(2))))
        sc.add("year_released", "gte", lo)
        sc.add("year_released", "lte", hi)
        sc.take(m)
        return
    m = _DECADE.search(sc.text)
    if m:
        start = _decade_start(m.group(1))
        sc.add("year_released", "gte", start)
        sc.add("year_released", "lte", start + 9)
        sc.take(m)
        return
    for rx, op in _YEAR_RULES:
        m = rx.search(sc.text)
        if m:
            year = next(g for g in m.groups() if g)
            sc.add("year_released", op, int(year))
            sc.take(m)
            return


def _scan_type(sc: _Scan) -> None:
    types: list[str] = []
    for m in list(_TYPE_RE.finditer(sc.text)):
        if m.lastgroup and m.lastgroup not in types:
            types.append(m.lastgroup)
        sc.take(m)
    if len(types) == 1:
        sc.add("type", "eq", types[0])
    elif types:
        sc.add("type", "in", types)


def _rule_based_parse(query: str, short_episodes: Optional[int] = None) -> ParsedQuery:
    """
    Deterministic parse for when Claude is unavailable.

    Extracts type, watch_status, rating, year and length phrases into filters
    and strips them; the rest is the semantic query (the original text when
    nothing matched). *short_episodes* is the length preference a bare
    "short" maps to.
    """
    sc = _Scan(query)
    _scan_status(sc)
    _scan_rating(sc)
    _scan_type(sc)  # before length: "short" depends on the type
    _scan_length(sc, short_episodes)
    _scan_year(sc)

    if not sc.filters and sc.length_pref is None:
        return ParsedQuery(semantic_query=query)

    semantic = re.sub(r"\s+", " ", sc.text).strip(" ,.;:-")
    if all(w in _FILLER for w in re.findall(r"[\w']+", semantic.lower())):
        semantic = ""
    return ParsedQuery(
        semantic_query=semantic,
        filters=sc.filters,
        length_preference_episodes=sc.length_pref,
        raw_filters=[f.model_dump() for f in sc.filters],
    )


class QueryParser:
    """
    Uses the Claude API (claude-sonnet-4-6 by default) to parse a free-form
    user query into structured retrieval parameters.

    Falls back to the rule-based parser on any failure.
    """

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._cfg = settings or get_settings()
        self._cache = QueryCache(self._cfg.query_cache_size)

    def parse(self, query: str) -> ParsedQuery:
        """
        Parse *query* → ParsedQuery.  Checks cache first; calls Claude on miss.
        Falls back to the rule-based parser on any error; that result is
        cached the same way.
        """
        cached = self._cache.get(query)
        if cached is not None:
            logger.debug("Cache hit for query: %r", query[:60])
            return cached

        parsed = self._call_claude(query)
        self._cache.put(query, parsed)
        return parsed

    def parse_to_sql(self, query: str) -> tuple[ParsedQuery, tuple[str, list]]:
        """Convenience: parse query and return (ParsedQuery, (where_clause, params))."""
        parsed = self.parse(query)
        sql_filter = _build_sql_filter(parsed.filters)
        return parsed, sql_filter

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _rule_based_parse(self, query: str) -> ParsedQuery:
        return _rule_based_parse(query, short_episodes=self._cfg.length_origin)

    def _call_claude(self, query: str) -> ParsedQuery:
        if not self._cfg.anthropic_api_key:
            logger.info("No ANTHROPIC_API_KEY set — using the rule-based parser.")
            return self._rule_based_parse(query)

        try:
            import anthropic

            client = anthropic.Anthropic(api_key=self._cfg.anthropic_api_key)
            # Cache the static system prompt so repeated calls hit the cache.
            system_block = [
                {
                    "type": "text",
                    "text": _SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
            # pyrefly: ignore [no-matching-overload]
            response = client.messages.create(
                model=self._cfg.claude_model,
                max_tokens=self._cfg.llm_max_tokens,
                system=system_block,
                messages=[{"role": "user", "content": query}],
            )
            raw_text = response.content[0].text.strip()
            return self._parse_response(raw_text, query)

        except Exception as exc:
            logger.warning("Claude API call failed (%s) — falling back.", exc)
            return self._rule_based_parse(query)

    def _parse_response(self, text: str, original_query: str) -> ParsedQuery:
        """Extract JSON from Claude's response and build a ParsedQuery."""
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
        text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)
        text = text.strip()

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning("Malformed JSON from Claude (%s) — falling back.", exc)
            return self._rule_based_parse(original_query)

        try:
            raw_filters = data.get("filters", [])
            filter_clauses = [FilterClause(**f) for f in raw_filters]
            return ParsedQuery(
                semantic_query=data.get("semantic_query", ""),
                filters=filter_clauses,
                length_preference_episodes=data.get("length_preference_episodes"),
                raw_filters=raw_filters,
            )
        except Exception as exc:
            logger.warning("Invalid filter structure (%s) — falling back.", exc)
            return self._rule_based_parse(original_query)
