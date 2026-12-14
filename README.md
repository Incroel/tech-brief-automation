# The Tech Brief Automation

A \$0-first, GitHub Actions-based automated RSS news collector and Facebook Page publisher for **The Tech Brief**. Every two hours, it collects technology stories, filters out already-posted URLs and similar headlines using `data/posted_history.json`, ranks candidates, runs an AI editorial quality gate via OpenRouter, and automatically publishes approved stories to your Facebook Page via the Meta Graph API.

## Features

- **Fully automated pipeline:** Scheduled GitHub Actions run every two hours (`cron: "17 */2 * * *"` — minute offset from the congested top-of-hour slot; GitHub may still delay/drop individual scheduled triggers under load) as a visible 4-stage flow — **Validate & test → Collect, AI gate & publish → Persist history → Final report** — where each stage has its own job page and summary (feed status, AI decisions, posts published), plus manual runs with an optional `auto_post` override input.
- **Reliable triggering:** GitHub's scheduler drops/delays triggers under load, so posting does not depend on it alone — the in-repo GitHub schedule (`17 */2`) is backed up by a Cloudflare Worker cron (`cloudflare/techbrief-dispatch`) that dispatches the workflow every two hours whenever no recent run exists. See `cloudflare/techbrief-dispatch/README.md`.
- **Cross-run deduplication:** Tracks posted URLs (with tracking query parameters stripped) and similar headlines in `data/posted_history.json` for 14 days so stories are never reposted.
- **AI quality gate & caption drafting:** Uses OpenRouter (`openrouter/free` by default) to reject unverified rumors, deals/affiliate posts, and vague stubs, while drafting a neutral 40-60 word caption for approved stories. Approved stories are published as **photo posts** — the story image (feed image, else the article's `og:image`) is downloaded and uploaded with the caption, hashtags, and an image credit, with **no outbound link** in the post; if no usable image exists or the upload fails, it falls back to the previous link-share post.
- **Safety guardrails:** Respects `MIN_POST_SCORE`, `MIN_HOURS_BETWEEN_POSTS` cooldown, `MAX_POSTS_PER_RUN`, and **never** auto-posts fallback templates if AI is unavailable or rejects a story.
- **Audit trail:** Saves `news_candidates.md`, `news_candidates.json`, and `feed_status.json` as downloadable GitHub Actions artifacts on every run.
- **Editable sources:** Manage RSS/Atom feeds in `feeds.txt`.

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
   - `MIN_POST_SCORE` — defaults to `6`
   - `MIN_HOURS_BETWEEN_POSTS` — defaults to `4`
   - `MAX_POSTS_PER_RUN` — defaults to `1`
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
src/techbrief.py          RSS collection, scoring, AI gate, Graph API publisher
tests/                    Unit tests
feeds.txt                 RSS/Atom source list
output/                   Generated run reports (created at runtime)
```
