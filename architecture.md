# Architecture

## Overview

```text
Cloudflare detector Worker (cron, header checks)
                |
                v
GitHub Actions: discover.yml (manual / Worker dispatch)
                |
                v
       Incremental discovery (conditional GETs,
       adaptive per-source polling, pending queue)
                |
                v
       Breaking candidates? ──yes──► Publish pending (AI gate)
                |                       ▲
                no                      │ regular digest (~4h)
                v                       │
       Manual full run: collect-news.yml ┘
       (validate → collect/AI/publish → final report)
                |
                v
       Meta Graph API photo post (fallback: link share)
                |
                v
       State saved to Actions cache; run report artifact
```

## Components

- **GitHub Actions:** `discover.yml` is the near-real-time path: a light
  incremental discovery job (conditional GETs, adaptive per-source polling,
  pending-queue updates, no AI calls) followed by a publish job
  (`python -m src.techbrief --publish-pending`) only when breaking
  candidates exist or a regular digest is requested. `collect-news.yml`
  is the full manual pipeline (validate → collect/AI/publish → report).
  `--publish-pending` / `DISCOVERY_ONLY` modes live in `src/techbrief.py`;
  latency/cache metrics land in `output/metrics.json` (`src/metrics.py`).
  Standard runners are free in public repositories; the manual pipeline's
  schedule is disabled to protect the minutes quota in private contexts.
- **Cloudflare detector Worker** (`cloudflare/techbrief-dispatch/`): cron
  performs header-only conditional checks (Tier-0 sources frequently,
  others adaptively by D1 `next_poll`), plus periodic Hugging Face /
  OpenRouter catalog monitoring. Changed sources are coalesced in D1 and
  flushed as `workflow_dispatch` calls to `discover.yml`; a regular digest
  dispatch aligns with the regular posting cooldown. Without a D1 binding
  it falls back to legacy stale-check dispatching.
- **feeds.txt:** Editable RSS/Atom endpoints (86 feeds).
- **Runtime state** (`data/posted_history.json`,
  `data/pending_candidates.json`, `data/poll_state.json`): rolling 14-day
  posted history, pending candidate queue, and per-source polling state.
  Persisted between runs in the GitHub Actions cache; never committed.
- **src/techbrief.py:** Feed parsing, URL normalization, fuzzy title
  deduplication, keyword/recency scoring, structured OpenRouter JSON
  evaluation, Meta Graph API posting, and report generation.
- **Meta Graph API:** Uses `Authorization: Bearer` header to resolve the
  Page token (if needed) and publish approved stories as photo posts:
  `src/publisher.py` allows one RSS or article preview image from exact
  HTTPS article and asset hosts listed in `FB_PHOTO_DOMAINS` (JPEG/PNG/GIF,
  ≤10 MB, ≤24 MP, at least 600 px on the long side and 300 px on the short
  side, aspect ratio within 3:1). Normalized URL, SHA-256 and 64-bit dHash
  filter repeats. With visual review enabled, `src/commons.py` searches for
  CC0 or public-domain photos when publisher photos are unavailable or
  rejected. These candidates require Gemini approval even when the publisher
  host list is empty. Photo mode preserves the frame without overlays;
  `src/story_card.py` renders cards only in explicit card mode. History
  retains the published feed layout and Commons credit.
  A multipart request to `/{page_id}/photos` includes the caption, hashtags
  and photo credit. Missing photos and failed uploads fall back
  to a link share (`message` + `link`) to
  `/{page_id}/feed`. Set `FB_POST_MODE=link` to disable photo posting. Photo posts
  can also publish a Story via an unpublished `/photos` upload
  followed by `POST /{page_id}/photo_stories` with the resulting
  `photo_id`, when `FB_STORY_MODE` is `all`
  (default) or `breaking` for breaking-lane posts; story failures never
  fail the feed post. A Story accompanying a photo must match the selected
  file digest or it is skipped. No gallery uploads are made.
- **Artifacts:** `news_candidates.md`, `news_candidates.json`, and
  `feed_status.json` for full run observability (2-day retention). Publishing
  dry runs also generate a self-contained `preview.html` through the same
  photo selector and renderers. No live Facebook request is needed.

Code-quality gates for every pull request and push to `main` live in
`.github/workflows/quality.yml`: Ruff lint/format, mypy, unit tests on
Python 3.11–3.13 with a 65% branch-coverage floor on 3.12,
Bandit/pip-audit/Gitleaks security scans, and actionlint.

## CI pipeline stages (.github/workflows/collect-news.yml)

```text
1 · Validate & test ──► 2 · Collect, AI gate & publish ──► 3 · Final report
   feeds.txt check        python -m src.techbrief            summary page +
   config resolution      history restored from cache,       tech-brief-review-*
   secrets presence       saved back to cache after run      artifact
   unit tests
```

| Stage | Does | Visible in Actions UI |
|---|---|---|
| 1 Validate & test | Feed-list check, effective-config resolution (dispatch input → repo variable → default), secret-presence warnings (values never printed), unit tests | Summary: feed count, effective `AUTO_POST` |
| 2 Collect, AI gate & publish | Restores posted history from cache, runs the collector, saves history back to cache; extracts `posts_published` etc. as job outputs; stages `output/` as the `pipeline-state-<run>` artifact | Summary: metrics, per-feed status table, candidates table (score / AI decision / post status) |
| 3 Final report | Runs whenever Stage 2 succeeded; writes the consolidated run page and uploads the final `tech-brief-review-<run>` artifact | Summary: per-stage outcome table, published posts, "what happens next" |

All jobs run with `contents: read`. No job commits state to git.

## Reliability and security

- One feed failure does not stop the remaining feeds.
- RSS feed fields are wrapped in `<UNTRUSTED_RSS_DATA>` tags to defend
  against prompt injection.
- API keys and tokens are passed via HTTP headers
  (`Authorization: Bearer`), never in URL query strings or reports.
- Runtime state lives in the Actions cache (branch-scoped, not publicly
  downloadable); secrets live only in Actions secrets / Worker secrets.
- Both direct and pending selections recheck publication age and retrospective
  titles before using cached approvals. The editorial prompt includes up to
  ten recent headlines. New posts invalidate older cached approvals.
- Unapproved stories, low-score leads, undated stories, and fallback
  captions are never auto-published.
