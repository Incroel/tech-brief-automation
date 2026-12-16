# Architecture

## Overview

```text
GitHub Actions schedule / manual trigger
                |
                v
       Python RSS collector
                |
       +--------+---------+
       |                  |
       v                  v
 Parse feeds          Feed status
       |
 Normalize URLs, filter by lookback, deduplicate within run
       |
 Keyword + recency ranking
       |
 Filter against data/posted_history.json (URL + similar title)
       |
 Check cooldown & score thresholds
       |
       v
 OpenRouter AI quality gate + caption (JSON)
       |
       +---------------------------+
       |                           |
   Approved               Rejected / AI error /
       |                   AUTO_POST=false
       v                           |
 Meta Graph API                    v
 POST /{page_id}/feed     Skip posting (log reason)
       |                           |
       +-------------+-------------+
                     |
                     v
      Update data/posted_history.json (if published)
                     |
                     v
      Save Markdown + JSON artifacts
```

## Components
- **GitHub Actions:** The former 4-stage `collect-news.yml` pipeline (manual dispatch; schedule disabled to protect private-repo minutes) remains the full-run path. Near-real-time cadence lives in `discover.yml`: a light incremental discovery job (conditional GETs, adaptive per-source polling from cache-persisted `data/poll_state.json`, pending-queue updates in `data/pending_candidates.json`, no AI calls) followed by a publish job (`python -m src.techbrief --publish-pending`) only when breaking candidates exist or a regular digest is requested — the publish job is the only `contents: write` job and commits history + pending state. `--publish-pending`/`DISCOVERY_ONLY` modes live in `src/techbrief.py`; latency/cache metrics land in `output/metrics.json` (`src/metrics.py`).
- **Cloudflare detector Worker** (`cloudflare/techbrief-dispatch/`): cron every minute performs header-only conditional checks (Tier-0 sources every minute, others adaptively by D1 `next_poll`), plus a `*/5` cron comparing Hugging Face trending / OpenRouter catalog ID sets. Changed sources are coalesced in D1 and flushed as `workflow_dispatch` calls to `discover.yml`; a ~4h regular digest dispatch aligns with the regular cooldown. Without a D1 binding it falls back to legacy stale-check dispatching.
- **feeds.txt:** Editable RSS/Atom endpoints.
- **data/posted_history.json:** Rolling 14-day history of posted URLs, normalized titles, timestamps, and post IDs for cross-run deduplication and cooldown enforcement.
- **src/techbrief.py:** Feed parsing, URL normalization, fuzzy title deduplication, keyword/recency scoring, structured OpenRouter JSON evaluation, Meta Graph API link posting, and report generation.
- **Meta Graph API:** Uses `Authorization: Bearer` header to resolve Page token (if needed) and publish approved stories as photo posts: download the story image (feed media first, else the article's `og:image`; JPEG/PNG/GIF validated by magic bytes, ≤10 MB) and upload it via multipart to `/{page_id}/photos` with the caption (hashtags ensured, image credit appended) — no outbound link in the post. Any image failure (unavailable, wrong type, upload error) falls back to the previous link share (`message` + `link`) to `/{page_id}/feed`, so a story is never lost over an image problem. Set `FB_POST_MODE=link` to disable photo posting entirely. Note the uploaded image is the publisher's — credit is included in the caption, but reuse rights remain the publisher's.
- **Artifacts:** `news_candidates.md`, `news_candidates.json`, and `feed_status.json` for full run observability.

## CI pipeline stages (.github/workflows/collect-news.yml)

```text
1 · Validate & test ──► 2 · Collect, AI gate & publish ──► 3 · Persist history ──► 4 · Final report
   feeds.txt check        python -m src.techbrief          (only if posts > 0)     summary page +
   config resolution      job outputs: posts_published,    commit history          tech-brief-review-*
   secrets presence       fresh/evaluated candidates       [skip ci]               artifact
   unit tests             artifact: pipeline-state-<run> ────────────────┘
```

| Stage | Does | Visible in Actions UI |
|---|---|---|
| 1 Validate & test | Feed-list check, effective-config resolution (dispatch input → repo variable → default), secret-presence warnings (values never printed), unit tests | Summary: feed count, effective `AUTO_POST` |
| 2 Collect, AI gate & publish | Runs the collector exactly as before; masked config dump; extracts `posts_published` etc. as job outputs; stages `output/` + updated history as `pipeline-state-<run>` artifact | Summary: metrics, per-feed status table, candidates table (score / AI decision / post status) |
| 3 Persist history | Skipped when nothing was published; otherwise sole `contents: write` job — downloads pipeline state, commits & pushes `data/posted_history.json` (`[skip ci]`) | Summary: changed flag + commit SHA |
| 4 Final report | Runs whenever Stage 2 succeeded (even if Stage 3 skipped); writes the consolidated run page and uploads the final `tech-brief-review-<run>` artifact | Summary: per-stage outcome table, published posts, "what happens next" |

## Reliability and security
- One feed failure does not stop the remaining feeds.
- RSS feed fields are wrapped in `<UNTRUSTED_RSS_DATA>` tags to defend against prompt injection.
- API keys and tokens are passed via HTTP headers (`Authorization: Bearer`), never in URL query strings or reports.
- Unapproved stories, low-score leads, undated stories, and fallback templates are never auto-published.
