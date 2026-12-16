# The Tech Brief Automation

A \$0-first, GitHub Actions-based automated RSS news collector and Facebook Page publisher for **The Tech Brief**. Every two hours, it collects technology stories, filters out already-posted URLs and similar headlines using `data/posted_history.json`, ranks candidates, runs an AI editorial quality gate via OpenRouter, and automatically publishes approved stories to your Facebook Page via the Meta Graph API.

## Features

- **Near-real-time discovery (separate from publishing):** GitHub's scheduler alone is best-effort and a `*/5` schedule would exhaust a private repo's free Actions minutes (~8,640 min/month vs ~2,000). Instead the Cloudflare Worker (`cloudflare/techbrief-dispatch`, free tier) header-checks high-velocity feeds every minute and the rest adaptively, dispatching `discover.yml` only when sources change (coalesced) plus a ~4h regular digest. Discovery uses conditional GETs (ETag/Last-Modified, 304 = skip), per-source adaptive polling state, and a persistent pending queue with corroboration tracking and AI-result caching (`src/state.py`, `src/pending.py`, `src/metrics.py`). Breaking candidates publish immediately subject to the existing breaking cooldown/AI gate; regular candidates publish on the normal cooldown from the pending queue. The former 2-hourly `collect-news.yml` schedule is disabled (manual runs remain) to protect the minutes quota; a `*/5` GitHub schedule is documented in `discover.yml` for public repos. Deployment order and D1 setup: see `cloudflare/techbrief-dispatch/README.md`.
- **Reliable triggering:** GitHub's scheduler drops/delays triggers under load, so posting does not depend on it alone — the in-repo GitHub schedule (`17 */2`) is backed up by a Cloudflare Worker cron (`cloudflare/techbrief-dispatch`) that dispatches the workflow every two hours whenever no recent run exists. See `cloudflare/techbrief-dispatch/README.md`.
- **Cross-run deduplication:** Tracks posted URLs (with tracking query parameters stripped) and similar headlines in `data/posted_history.json` for 14 days so stories are never reposted.
- **AI quality gate & caption drafting:** Uses OpenRouter (`openrouter/free` by default) to reject unverified rumors, deals/affiliate posts, and vague stubs, while drafting a neutral 40-60 word caption for approved stories. Approved stories are published as **photo posts** — the story image (feed image, else the article's `og:image`) is downloaded and uploaded with the caption, hashtags, and an image credit, with **no outbound link** in the post; if no usable image exists or the upload fails, it falls back to the previous link-share post.
- **Safety guardrails:** Respects `MIN_POST_SCORE`, `MIN_HOURS_BETWEEN_POSTS` cooldown, `MAX_POSTS_PER_RUN`, and **never** auto-posts fallback templates if AI is unavailable or rejects a story.
- **Audit trail:** Saves `news_candidates.md`, `news_candidates.json`, and `feed_status.json` as downloadable GitHub Actions artifacts on every run.
- **Editable sources:** Manage RSS/Atom feeds in `feeds.txt` (60 feeds: US + international publishers across China/East Asia, India/SE Asia, Middle East/Africa/Latin America, Canada/Australia/Europe, plus chips/quantum/space/energy/robotics verticals and official labs).
- **Model discovery:** Free public APIs — Hugging Face recent/popular repos and the OpenRouter model catalog — are filtered for release significance (routine quantizations, mirrors, test repos, `:free`/`:beta` duplicates and minor listings are dropped) and enter the same scoring/dedup/AI pipeline. They are discovery signals, never auto-verified news. Significance scoring is entity-driven (model families, parameter scale, MoE/multimodal/reasoning signals, corroboration), so unknown organizations can qualify; ambiguous names (GLM, Falcon, Kimi, Seed, Apertus, Flux, SEA-LION) require AI context, and company aliases do not stack points.
- **Breaking lane:** Strong headline signals qualify alone; moderate signals need ≥2 independent sources or a verified first-party release announcement (official lab/vendor feed, true release verb, no rumor/preview/leak language). Vendor benchmark claims stay attributed in captions via the AI prompt.
- **Multi-category intelligence:** Every story is classified into a primary + secondary categories (AI, defence-tech, tech-finance, venture, semiconductors, security/privacy, robotics, geopolitics, space, quantum, fintech/blockchain, biotech-medtech, energy, EVs, telecom, software, consumer electronics, gaming, scientific research, agri/manufacturing/education) with region attribution (`src/classify.py`). Finance/military coverage requires technology context — generic funding/military/launch stories do not qualify. Soft diversity targets use recent publishing history to demote over-represented categories in the regular lane only; breaking news is exempt and never suppressed.

## GitHub Secrets & Variables setup

1. Upload/commit all files in this folder to your repository (keep `.github/workflows/` and `data/posted_history.json`).
2. In GitHub, open **Settings → Secrets and variables → Actions**.
3. Under **Secrets**, add:
   - `OPENROUTER_API_KEY` — OpenRouter API key
   - `FB_PAGE_ID` — Numeric ID of your Facebook Page
   - `FB_PAGE_ACCESS_TOKEN` — Meta System User or never-expiring Page Access Token with `pages_manage_posts`, `pages_read_engagement`, and `pages_show_list`
4. *(Optional)* Under **Variables**, override defaults without editing code:
   - `AUTO_POST` — defaults to `true` in GitHub Actions (`false` pauses posting while still generating reports)
   - `OPENROUTER_MODEL` — defaults to `openrouter/free` (supports comma-separated fallback IDs)
   - `FB_POST_MODE` — `photo` (default: download + upload the story image) or `link` (previous link-share posts)
   - `MIN_POST_SCORE` — defaults to `22` (significance scale: title keywords ×2, description ×1, freshness/corroboration bonuses, negative-keyword penalties; see `src/config.py` + `src/feeds.py`)
   - `MIN_HOURS_BETWEEN_POSTS` — defaults to `4`
   - `MAX_POSTS_PER_RUN` — defaults to `1`
   - `BREAKING_MIN_SCORE` / `BREAKING_MAX_AGE_HOURS` / `BREAKING_COOLDOWN_MINUTES` / `BREAKING_MIN_INDEPENDENT_SOURCES` — breaking lane defaults `28` / `3` / `30` / `2` (strong headline signals qualify alone; moderate signals need corroboration)
5. Open **Actions → The Tech Brief - Collect & Auto-Publish → Run workflow** to trigger your first run. Manual runs accept an **auto_post** input (`default` = use the variable/workflow default, `true`, or `false` for a dry run).

> **Note on Meta App Mode:** While your Meta app is in **Development Mode**, posts published via the API are visible only to app/Page admins. Switch your Meta app to **Live Mode** (after completing any required Meta App Review / verification) when you are ready for public followers to see automated posts.

## Configure feeds and ranking

- Edit `feeds.txt`; one RSS/Atom URL per line. Lines beginning with `#` are ignored.
- Edit `KEYWORDS` and weights in `src/techbrief.py` to tune relevance scoring.
- Tune `LOOKBACK_HOURS`, `MIN_POST_SCORE`, `MIN_HOURS_BETWEEN_POSTS`, or `MAX_POSTS_PER_RUN` via environment variables or workflow settings.

## Run locally (optional)

Python 3.10+ is recommended. `AUTO_POST` defaults to `false` locally so test runs won't publish to your Page unless explicitly enabled.

```bash
python -m pip install -r requirements.txt
python -m src.techbrief
python -m unittest discover -s tests -v
```

## Project structure

```text
.github/workflows/        4-stage scheduled collector/publisher pipeline and CI tests
cloudflare/               Cron Worker that reliably dispatches the workflow every 2h
data/posted_history.json  Cross-run deduplication & cooldown history (updated by CI)
src/techbrief.py          Entrypoint (`python -m src.techbrief`) + re-exports
src/config.py             Paths, constants, keyword/breaking config, env helpers
src/feeds.py              RSS collection (parallel fetch), scoring, sorting
src/history.py            Posted-history store, indexed dedup, cooldown/breaking policy
src/ai.py                 OpenRouter AI gate + caption drafting
src/publisher.py          Story-image download + Facebook Graph API publishing
src/pipeline.py           Candidate selection + publishing orchestration
src/reports.py            Run-report (md/json) generation
src/state.py              Per-source polling state, adaptive intervals, backoff/Retry-After
src/pending.py            Persistent pending queue: corroboration, AI cache, publish claiming
src/metrics.py            Latency/cache/AI-saved metrics (output/metrics.json)
src/classify.py           20-category classifier (primary+secondary) + region attribution
src/utils.py, src/models.py  Text/URL helpers; Story dataclass
tests/                    Unit tests
feeds.txt                 RSS/Atom source list
output/                   Generated run reports (created at runtime)
```
