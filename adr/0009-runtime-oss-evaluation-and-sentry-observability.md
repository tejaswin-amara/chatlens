# ADR 0009: ADR-Gated Runtime OSS Evaluation and Sentry PII-Scrubbed Telemetry

* Status: proposed
* Deciders: Repository Maintainer, AI Systems Architect
* Date: 2026-12-18

## Context
Following post-merge (`daa2f84`) stabilization and dev/CI hardening, we evaluated five runtime open-source candidates for SPARK (`src/`) and ChatLens v2 (`chatlens-v2/backend/`), alongside unifying Sentry observability (`sentry-sdk`) across both components:

1. **Vector & Lexical RAG (`asg017/sqlite-vec`, `xhluca/bm25s`)**:
   - Measured `ContiguousVectorBuffer` (`src/knowledge/retriever.py`) performance on `daa2f84`:
     - `n=50, dim=3072`: **`21.55 µs/query`** (`<100 µs` gate: PASS)
     - `n=500, dim=3072`: **`532.46 µs/query`** (`0.53 ms`)
     - `n=5000, dim=768`: **`329.44 µs/query`** (`0.33 ms`)
   - `turbovec` remains an optional import fallback in `src/knowledge/retriever.py` and `benchmarks/benchmark_turbovec.py`, while `chatlens-v2/backend/core/ai.py` uses pgvector (`HNSW`) in PostgreSQL and streaming `yield_per(500)` cosine + SQL `LIKE` RRF fallback in SQLite.
   - Windows hosts running Application Control (`os error 4551`) block unsigned native `.pyd`/`.dll` extensions (observed on `mypy`, `hypothesis._native`, and Playwright's `chrome-headless-shell.exe`), posing a high risk for `sqlite-vec` (`vec0.dll`) loadable extensions in local Windows deployments.
2. **Rate Limiting (`mjpieters/aiolimiter`, `laurentS/slowapi`)**:
   - SPARK (`src/notify/bot.py`) already enforces `R-BAN-1`–`R-BAN-5` via a ~75-line stdlib `TokenBucket` + `TelegramRateLimiter` + SQLite `meta["telegram_backoff_until"]` persistence, plus atomic `llm_budget` SQLite accounting (`src/utils/deduplication.py`).
   - ChatLens v2 (`chatlens-v2/backend/`) enforces Firebase Auth (`REQUIRE_AUTH=true` + `CHATLENS_ALLOWED_EMAILS`) on all non-health routes in production (`main.py`).
3. **Structured LLM Extraction (`567-labs/instructor`)**:
   - `src/parsing/ai_extractor.py` already uses native `google-genai` `types.GenerateContentConfig(response_mime_type="application/json", response_schema=ExtractedAcademicEvent)` with Pydantic `model_validate_json` fallback and zero deprecated sampling parameters (`Invariant 9`).
4. **Observability (`getsentry/sentry-python`)**:
   - `src/utils/logging.py` wires `sentry_sdk.init` with `send_default_pii=False`, `include_local_variables=False`, and `_sentry_before_send`. `chatlens-v2/backend/requirements.txt` already pins `sentry-sdk==2.71.0`, but `chatlens-v2/backend/main.py` had no `sentry_sdk.init` or `before_send` PII scrubber.

## Decision

### Considered Options (Per Candidate Area)
1. **Vector/Lexical RAG**:
   - *Option A (Selected — Keep Stdlib/NumPy `ContiguousVectorBuffer` + pgvector/SQLite RRF)*: Zero new runtime dependencies, `0.33 ms` at `n=5,000` vectors, immune to Windows App Control DLL blocks on `vec0.dll`.
   - *Option B (`asg017/sqlite-vec`)*: Native C SQLite extension (`vec0`). Choose when local SQLite stores `>25,000` vectors on Linux containers where disk-backed ANN avoids RAM buffering.
   - *Option C (`xhluca/bm25s`)*: Pure-Python/SciPy sparse BM25 lexical scoring. Choose when SQLite `FTS5`/`LIKE` ranking quality proves insufficient for `>10,000` documents.
2. **Rate Limiting**:
   - *Option A (Selected — Retain `TelegramRateLimiter` + Auth-Gated FastAPI)*: Reuses existing tested stdlib `TokenBucket` and Firebase allowlist without adding Redis/ASGI middleware overhead.
   - *Option B (`mjpieters/aiolimiter`)*: Async leaky bucket (`AsyncLimiter`). Choose if `BotClient` migrates off synchronous `urllib` inside `asyncio.to_thread` to full async `httpx`.
   - *Option C (`laurentS/slowapi`)*: Redis-backed FastAPI/Starlette rate limiting. Choose if ChatLens v2 opens unauthenticated public routes or multi-tenant quotas beyond `CHATLENS_ALLOWED_EMAILS`.
3. **Structured Extraction**:
   - *Option A (Selected — Native `google-genai` `response_schema`)*: Already enforces `ExtractedAcademicEvent` schema natively without wrapping `genai.Client`.
   - *Option B (`567-labs/instructor`)*: Multi-provider validation retry wrapper. Choose only if switching off `google-genai` or observing reproducible schema-repair failures.
   - *Option C (Manual JSON repair)*: Rejected (brittle compared to native `response_schema`).
4. **Sentry Telemetry**:
   - *Selected*: Wire `init_sentry()` with `scrub_sentry_event` (`before_send`) in `chatlens-v2/backend/config.py` and `main.py` lifespan using existing `sentry-sdk==2.71.0` (`SENTRY_DSN`-gated, `send_default_pii=False`, `include_local_variables=False`, stripping `Authorization`/`Cookie` headers, raw message fields, tokens, emails, URLs, and roll numbers).

### Outcome
- **Defer/Reject** adding `sqlite-vec`, `bm25s`, `aiolimiter`, `slowapi`, and `instructor[google-genai]` to `pyproject.toml` under Ponytail Ultra minimalism (`0` new runtime dependencies; measured latencies already meet `<1 ms` targets).
- **Accept** wiring PII-scrubbed `sentry_sdk.init` in `chatlens-v2/backend/` using the already-installed `sentry-sdk` package.
- **Reconciliation note on ADR 0008**: `turbovec` remains an optional import fallback in `src/knowledge/retriever.py` and `benchmarks/run_benchmarks.py` (`SKIP` when absent), with `ContiguousVectorBuffer` serving as the primary offline NumPy implementation on hosts without `turbovec`.

## Consequences
- Zero runtime dependency bloat or Windows App Control extension failures.
- Both SPARK (`src/`) and ChatLens v2 (`chatlens-v2/backend/`) share consistent `SENTRY_DSN`-gated error reporting with verified `before_send` PII/credential scrubbing.
- Clear quantitative triggers (`>25k` SQLite vectors, full async `httpx` rewrite in `BotClient`, public unauthenticated FastAPI exposure) govern when any deferred package should be reconsidered.
