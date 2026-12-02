# Content Recommendation Engine (CRE) Service Module (`services/cre`)

| Field | Value |
|---|---|
| **Capability ID** | `cre` |
| **Service Package** | `middleware/src/services/cre/service.py` |
| **Frontend View** | N/A (Core Recommendation Service) |
| **Contract Schema** | `contracts/CONTRACTS.sha256` |
| **Contract SHA-256** | `9fe77d2de0e32c92dfddbdf87c37a1f78a2aa550494a3394c78ad951fd387f08` |
| **Contract SHA-256** | `9fe77d2de0e32c92dfddbdf87c37a1f78a2aa550494a3394c78ad951fd387f08` |

## Overview

The Content Recommendation Engine (CRE) provides multi-modal media item recommendation, hybrid semantic retrieval, cross-encoder reranking, and natural language explanation generation. Absorbed in W0-03 (#867 Phase C) and relocated from `submodules/CRE/` to `middleware/src/cre/` in #1035 (phase E), it provides ranking and discovery across media catalogs. Reference docs (architecture, roadmaps, research notes) live in [`docs/guides/recommendation.md`](../guides/recommendation.md).

## Public Surface

- **Python Service API (`middleware/src/services/cre/`):**
  - Commands: `RecommendCommand`, `IndexMediaItemCommand`, `RecommendationItem`
  - Results: `RecommendResult`, `IndexMediaItemResult`
  - Handlers & Service: `CreService`, `CreServiceProtocol`
- **Core Pipeline:** `RecommendationPipeline` (`middleware.src.cre.search.pipeline`), `SQLiteStore` / `EncryptedSQLiteStore` (`middleware.src.cre.data.store`), `Embedder` (`middleware.src.cre.data.embedder`), `Settings` (`middleware.src.cre.core.config`).

## Image-Toolkit Integration

The Qt app imports CRE in-process (`middleware.src.cre.*`). It does not shell out to the CLI and does not call `CreService`.

| Qt action | Worker (`gui/src/helpers/database/`) | CRE parts used | Vectors live in |
|---|---|---|---|
| Series / Entity listings → Recommend | `RecommendationWorker` (QThread) | `Settings`, `Embedder`, `HybridRetriever`, `Scorer`, `_build_sql_filter` | `rec_engine_items` (see [Caching and Storage](#caching-and-storage)) |
| Listings → Build Search Index | `ListingsEmbeddingWorker` (QThread) | `Embedder.embed_dense` | library.db `embeddings`, model `bge-m3` |
| Listings → Search by Meaning | `ListingsSemanticSearchWorker` (QRunnable) | `Embedder.embed_dense` | knn over the same `embeddings` rows |

### RecommendationWorker

`RecommendationWorker(entries, all_entities, inputs, top_k=50, parent=None)`

- `entries`: listing dicts. `id` and `title` are required. It also reads `type`, `status`, `personal_rating` (else `rating`), `year`, `episodes`, `genres` / `tags` (comma-separated), `associated_entities` (entity UUIDs), `local_file`, `web_link`, and `review` (else `summary`) as the dense text. Entity recommendations pass entities with `title` copied from `name`, into the same index.
- `all_entities`: `[{id, name}]`, used to turn `associated_entities` UUIDs into names for the sparse leg.
- `inputs` (`_RecommendationDialog.get_inputs()`): `prompt`, `type`, `genres`, `tags`, `entities`. Genres, tags and entities are folded into the query text (`"<prompt>. Genres: …. Tags: …. Featuring: …"`). Only `type` becomes a SQL filter (`type = ?`), skipped for "All Types" / "All".
- Run: embed entries whose `id` is not in the index yet, retrieve `2 × top_k` hybrid candidates, score them with a history profile (entries with status "Completed" or "Watching / Reading" rated at least `HISTORY_MIN_RATING`), cut to `top_k`. No Claude parsing, reranker or explainer.
- Signals: `finished(object)` fires once with `list[tuple[str, float]]` (listing id, Recommendation Value), best first, or `None` after a failure. `error(str)` carries the reason (empty index, empty query, or an exception). `status(str)` and `progress(int, int)` report indexing and search.

### CreService

`CreService.recommend(RecommendCommand) -> RecommendResult` (`middleware/src/services/cre/`) is the service-layer contract. `RecommendCommand(query, user_id=None, top_k=10, media_types=(), explain=False, use_reranker=False)`; `RecommendResult(success, items, total_found, elapsed_seconds, error)` with `items` a tuple of `RecommendationItem(item_id, title, media_type, score, explanation, metadata)`. An empty `query` raises `CommandValidationError`; other failures return `success=False` with `error`.

Known gap: the default adapter does not fit the real pipeline. It calls `RecommendationPipeline.run(query=…, user_id=…)` (`run` takes only `query`) and reads `item_id` / `title` / `media_type` / `score` off each result (`ExplainedResult` has `item.id`, `item.title`, `item.type`, `recommendation_value`). Without an injected `pipeline`, every call returns `success=False`. `media_types`, `explain` and `use_reranker` are ignored.

### CLI and JSON (external scripts)

`recommend` is registered in `middleware/pyproject.toml` (`middleware.src.cre.cli.cli:cli`) and appears after the next `uv sync`; until then use `python -m middleware.src.cre.cli.cli`.

```bash
recommend ingest --input items.json [--batch-size N] [--reset] [--json]
recommend sync   --input items.json [--batch-size N] [--json]
recommend export --output backup.json [--limit N] [--json]
recommend delete ITEM_ID [--yes] [--json]
recommend info   [--json]
recommend query  "TEXT" [--json | --format json] [-k N] [--rerank] [--no-explain] [--no-history]
```

The CLI uses its own plaintext store at `SQLITE_PATH`, not the app's library.db. With `--json`, stdout carries exactly one JSON document and progress goes to stderr. Summaries: `ingest` `{"ingested", "skipped", "total"}`, `sync` `{"synced", "skipped", "total"}`, `export` `{"exported", "output"}`, `delete` `{"id", "deleted"}`, `info` `{"storage", "items", "settings", "anthropic_api_key_set"}` (the key itself is never printed). A failure prints `{"error": "…", "exit_code": n}`.

`query --json` prints an array, best first. It carries every table column, plus the item `id` (the listing UUID) and the full component breakdown; the components multiply to `recommendation_value`:

```json
[{"rank": 1, "id": "…", "title": "…", "type": "anime", "year": 1998, "rating": 9.0,
  "watch_status": "watched", "recommendation_value": 0.61,
  "component_scores": {"rrf_score": 0.03, "rating_boost": 1.64, "recency_decay": 0.27,
                       "length_decay": 1.0, "history_boost": 1.05},
  "reasons": ["…"], "matched_tags": ["…"], "genres": ["…"], "tags": ["…"],
  "associated_entities": ["…"], "web_link": null, "local_file": null}]
```

Exit codes, the same for every command:

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | nothing found: `query` returned no results (`--json` prints `[]`), or `delete`'s id is not in the store |
| 2 | bad input: usage error, unreadable input file, empty query, no valid items in the file |
| 3 | store, model or pipeline failure (no traceback; `-v` logs it) |

**Parsing without Claude.** With no `ANTHROPIC_API_KEY`, or when the API call or its JSON fails, `QueryParser` uses a rule-based parser. It turns type words (anime, show, movie/film, book/novel, manga, paper, game), watch-status phrases ("haven't seen", "plan to watch", "currently reading", "I've watched", "dropped", "on hold"), ratings ("rated above 8", "highly rated" = 8+), years (decades, before/after/since/from/in YYYY, ranges) and lengths ("under 26 episodes", "over 30 volumes", bare "short" = `LENGTH_ORIGIN`) into filters, and keeps the rest as the semantic query. A query with none of these passes through unchanged. Only real store columns and the eight operators reach the SQL; other filters are dropped with a warning.

**Explanations.** The explainer keeps at most 4 Claude reasons, and only those that cite something the item has (title, type, year, rating, genre, tag, entity, watch status). It drops a reason that names a tag the item lacks or quotes a phrase that is not one of its fields, and logs a warning. With no surviving reason it uses the template, whose `matched_tags` are the item tags and genres the query mentions.

## Configuration

`Settings` (`middleware/src/cre/core/config.py`) takes each key from the environment, then from `.env` in the **current working directory** (not the repo root and not `~/.image-toolkit`), then its default. The root [`.env.example`](../../.env.example) lists every key with its default and a one-line note; `middleware/test/cre/test_env_example.py` fails when a field is added, renamed or re-defaulted without it. `.env` is git-ignored.

- The Qt worker builds `Settings(sqlite_path=…)` itself, so `SQLITE_PATH` never applies there. The other keys come from `.env` in the directory the app was launched from. The listings workers call `Embedder()` with the built-in model and lengths and ignore `EMBED_MODEL`, `EMBED_MAX_LENGTH` and `SPARSE_MAX_LENGTH`.
- `ANTHROPIC_API_KEY` stays empty in the example. The Qt worker makes no Claude calls; without a key the CLI parser and explainer use their deterministic fallbacks.
- `RERANK_TOP_N` was removed: the pipeline always passed its own keep-count, so it never applied. It is ignored if still set.

| Setting | Env | Default | Effect |
|---|---|---|---|
| `anthropic_api_key` | `ANTHROPIC_API_KEY` | empty | Claude parsing and explanations; empty = rule-based parser and template reasons |
| `sqlite_path` | `SQLITE_PATH` | `data/rec_engine.db` | CLI store |
| `embed_model` | `EMBED_MODEL` | `BAAI/bge-m3` | dense + sparse embedder |
| `embed_max_length` | `EMBED_MAX_LENGTH` | 512 | token limit for dense texts and queries |
| `sparse_max_length` | `SPARSE_MAX_LENGTH` | 256 | token limit for item sparse texts (title, genres, tags, entities) |
| `default_top_k` | `DEFAULT_TOP_K` | 10 | results per query without `--top-k` |
| `batch_size` | `BATCH_SIZE` | 32 | `ingest`/`sync` embedding batch without `--batch-size` |
| `upsert_batch_size` | `UPSERT_BATCH_SIZE` | 64 | rows per SQLite upsert transaction |
| `lambda_recency` | `LAMBDA_RECENCY` | 0.05 | recency decay `exp(-λ × age)` |
| `length_origin` | `LENGTH_ORIGIN` | 12 | episodes a bare "short" means (rule-based parser) |
| `length_scale` | `LENGTH_SCALE` | 24 | width of the Gaussian length decay |
| `fusion_method` | `FUSION_METHOD` | `rrf` | `rrf` or `dbsf` (max-normalised sum) |
| `rrf_k` | `RRF_K` | 60 | RRF leg score `weight / (k + rank)`; lower favours top ranks |
| `dense_weight` | `DENSE_WEIGHT` | 1.0 | dense leg weight (RRF and DBSF) |
| `sparse_weight` | `SPARSE_WEIGHT` | 1.0 | sparse leg weight; 0 = dense-only order |
| `candidate_cap` | `CANDIDATE_CAP` | 200 | most candidates retrieved |
| `fetch_multiplier` | `FETCH_MULTIPLIER` | 2 | retrieve `top_k ×` this |
| `rerank_fetch_multiplier` | `RERANK_FETCH_MULTIPLIER` | 4 | same, with `--rerank` |
| `pool_multiplier` | `POOL_MULTIPLIER` | 2 | reranker keeps and scorer sees `top_k ×` this |
| `rerank_model` | `RERANK_MODEL` | `BAAI/bge-reranker-v2-m3` | cross-encoder for `--rerank` |
| `rerank_max_chars` | `RERANK_MAX_CHARS` | 512 | item-text characters the reranker reads |
| `claude_model` | `CLAUDE_MODEL` | `claude-sonnet-4-6` | parser and explainer model |
| `llm_max_tokens` | `LLM_MAX_TOKENS` | 512 | Claude reply token limit |
| `query_cache_size` | `QUERY_CACHE_SIZE` | 256 | parsed-query LRU entries |
| `explain_snippet_chars` | `EXPLAIN_SNIPPET_CHARS` | 300 | review characters sent to the explainer |
| `history_min_rating` | `HISTORY_MIN_RATING` | 7.0 | watched items rated at least this feed the history profile |
| `history_boost_weight` | `HISTORY_BOOST_WEIGHT` | 0.15 | boost `1 + w × overlap` |
| `history_limit` | `HISTORY_LIMIT` | 500 | most history items read for the profile |

`middleware/scripts/cre_sweep.py` grid-searches `LAMBDA_RECENCY`, `FUSION_METHOD`, `RRF_K` and the leg weights against `middleware/test/cre/golden_queries.json` (needs an ingested store).

## Caching and Storage

**Query cache.** `QueryCache` (`core/cache.py`) is an in-process, thread-safe LRU of parsed queries: `QUERY_CACHE_SIZE` (256) entries, key = query lowercased with whitespace collapsed, no TTL, never written to disk. Each `QueryParser` owns one, so each `RecommendationPipeline` does, and every CLI run starts empty. Entries leave on LRU eviction, `QueryCache.clear()`, a new parser, or process exit. Rule-based fallback parses (no key, API error, bad JSON) are cached too, so a transient Claude failure sticks for that query until then. The Qt worker builds its `ParsedQuery` directly and never touches the cache.

**Stores.** Vectors are JSON text columns (1024-float dense, sparse indices and values).

| Caller | Store | Location |
|---|---|---|
| CLI, `RecommendationPipeline`, `CreService` default | `SQLiteStore`, table `items`, WAL | `SQLITE_PATH` (default `data/rec_engine.db`, relative to the CWD), plaintext |
| `RecommendationWorker`, library unlocked | `EncryptedSQLiteStore`, table `rec_engine_items` | `~/.image-toolkit/library.db` (SQLCipher) |
| `RecommendationWorker`, no library session | `SQLiteStore`, table `items` | `~/.image-toolkit/rec_engine.db`, plaintext, logged as a warning. Both Recommend buttons require login, so this is an edge case. |
| Build Search Index / Search by Meaning | unified `embeddings`, model `bge-m3` | `~/.image-toolkit/library.db` |

**Embedding staleness.** Nothing detects changed content; there is no content hash.

- CLI `ingest` and `sync` re-embed every item in the input file (`INSERT OR REPLACE`). `ingest --reset` drops the table first; `delete` removes one id.
- `RecommendationWorker` embeds only ids missing from the index. Editing a listing does not refresh its vector or metadata, and deleted listings stay in the index, where they take candidate slots but are never shown. The app has no reindex action.
- Build Search Index embeds listings that have no `bge-m3` row (`list_unembedded`).
- Changing `EMBED_MODEL` does not invalidate stored vectors. Re-ingest with `--reset`.

**Model weights.** BGE-M3 (~2 GB) and the reranker download on first use through `huggingface_hub` into its cache (`~/.cache/huggingface/hub`; `HF_HOME` or `HF_HUB_CACHE` move it). Each model is loaded once per process.

## Candidate Cap

`RecommendationPipeline.run` (`search/pipeline.py`) sizes each stage from `top_k` and the Settings above (defaults shown).

| Stage | Candidates |
|---|---|
| Retrieve | `min(top_k × RERANK_FETCH_MULTIPLIER (4), CANDIDATE_CAP (200))` with `--rerank`, else `min(top_k × FETCH_MULTIPLIER (2), CANDIDATE_CAP)` |
| Rerank (optional) | keeps `top_k × POOL_MULTIPLIER (2)` |
| Score | the first `top_k × POOL_MULTIPLIER` |
| Output | `top_k` |

`RecommendationWorker` retrieves `2 × top_k` (100 at its `top_k=50`) with no cap.

The cap bounds what the reranker and scorer see. It does not bound retrieval: `HybridRetriever` loads every row that passes the SQL filter with its vectors (`fetch_all`), decodes the JSON and scores both legs in pure Python, so each query costs O(filtered rows) at any `top_k`. Synthetic timing (1024-d dense plus 40 sparse terms per row, in-memory store, stub query embedding, dev workstation):

| Rows | `fetch_all` | Retrieve total, `top_k` 20 or 200 |
|---|---|---|
| 1,000 | 0.17 s | 0.2 s |
| 5,000 | 0.87 s | 1.2 s |
| 10,000 | 1.7 s | 2.4 s |

About 70 % of that is loading and decoding vectors, and the cap makes no measurable difference. Hence the ~10k-item target. The BGE-M3 query embedding and the reranker come on top. Only SQL filters shrink the scan.

Trade-off: the scorer's rating, recency, length and history multipliers can only reorder the `top_k × POOL_MULTIPLIER` pool that fusion picked, so an item RRF ranks just below the pool cannot be rescued. With `--rerank` the `RERANK_FETCH_MULTIPLIER × top_k` pool gives the cross-encoder more recall to work with, at one cross-encoder pass per candidate; `CANDIDATE_CAP` bounds that cost for large `top_k`, at the price of recall beyond it.

## Contract & Routing

- **Contract Manifest:** `contracts/CONTRACTS.sha256` (`a4f0fd0f3b4e540630dddc3eaec3ec0e11e1e32419cff02dda892fb79373d8d4`).
- **Contract Manifest:** `contracts/CONTRACTS.sha256` (`6a45b8f32749068100d96710e9ad83f596745d32b6cb9702fc61e1997c228ea4`).
- **Boundary Enforcement:**
  - `import-linter` contracts in `pyproject.toml` (`middleware.src.services must not import GUI`, `middleware.src.services must not import PySide`, `middleware.src.services features must be independent`).

## Accessibility & Known Gaps

- **Keyboard parity:** Query input, filter pills, and recommendation list navigation operate via Tab and Arrow keys.
- **Screen-reader notes & known gaps:** Scored results announce item title, media category, and relevance score with polite status regions.

## Verification

```bash
source .venv/bin/activate
pytest middleware/test/services/test_cre_service.py -v
pytest middleware/test/cre -q --cov=middleware/src/cre --cov-fail-under=84
PYTHONPATH=. mypy middleware/src/cre/core middleware/src/cre/search/scorer.py --ignore-missing-imports
QT_QPA_PLATFORM=offscreen pytest gui/test/database/test_recommendation_worker.py -q
lint-imports
python middleware/validation/check_docs_freshness.py
python middleware/validation/check_migration_ledger.py
```
