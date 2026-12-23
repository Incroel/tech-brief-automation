# The Tech Brief Automation

[![Tests](https://img.shields.io/github/actions/workflow/status/rohan7408/tech-brief-automation/tests.yml?branch=main)](https://github.com/rohan7408/tech-brief-automation/actions/workflows/tests.yml)
[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm%20Noncommercial%201.0.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)

A $0-first news automation for *The Tech Brief* Facebook Page. It collects
technology stories from RSS/Atom feeds and public model catalogs, deduplicates
and ranks them, runs an AI editorial quality gate, and publishes approved
stories as attributed photo posts — with safety guardrails at every step.

Near-real-time discovery is handled separately from publishing: a Cloudflare
Worker header-checks high-velocity feeds every minute and dispatches the
discovery workflow only when sources change, while a regular digest runs
about every four hours. This keeps GitHub Actions minutes at zero on a
public repository (standard runners are free there) instead of burning a
private-repo quota on a `*/5` schedule.

## How it works

1. **Discover** (`discover.yml`) — incremental, conditional-GET polling of
   86 feeds with per-source adaptive intervals, ETag/Last-Modified checks,
   and a persistent pending queue with corroboration tracking. No AI calls.
2. **Rank & filter** — keyword significance scoring, freshness bonuses,
   URL + fuzzy-title deduplication against 14 days of posted history, and
   20-category classification with soft diversity targets.
3. **Publish** — breaking candidates (strong headline signals, or moderate
   signals corroborated by ≥2 independent sources) publish immediately
   subject to cooldown; regular candidates publish from the pending queue
   on the normal cooldown. The manual full pipeline (`collect-news.yml`)
   runs the same collector end-to-end for emergency/forecast runs.
4. **AI gate** — OpenRouter evaluates shortlisted candidates for
   verification, rumor/deal/stub rejection, and drafts a neutral
   40–60 word caption. Nothing auto-posts on AI failure or rejection.
5. **Publish to Facebook** — approved stories post as photo posts (story
   image + caption + hashtags + image credit, no outbound link), falling
   back to a link-share post when no usable image exists.

Runtime state (posted history, pending queue, polling state) is persisted
in the GitHub Actions cache between runs — never committed to git.

## Features

- **Incremental discovery:** conditional GETs (304 = skip), per-source
  adaptive polling, `Retry-After` backoff, AI-result caching
- **Model discovery:** free Hugging Face and OpenRouter catalog signals
  enter the same scoring/dedup/AI pipeline (never auto-verified news)
- **Breaking lane:** editorially significant headlines with corroboration
  rules; vendor benchmark claims stay attributed in captions
- **Multi-category intelligence:** AI, defence-tech, semiconductors,
  security, robotics, quantum, space, energy, EVs, and more, with region
  attribution
- **Safety guardrails:** `MIN_POST_SCORE`, posting cooldown,
  `MAX_POSTS_PER_RUN`, breaking cooldown — and no fallback templates are
  ever auto-posted when AI is unavailable
- **Audit trail:** per-run candidate reports and feed status as
  downloadable Actions artifacts (2-day retention)

## Quick start (local)

Requires Python 3.12.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # optional: fill in keys for AI/Facebook
python -m src.techbrief          # AUTO_POST defaults to false locally
python -m unittest discover -s tests -v
```

## GitHub Actions setup

Add these repository secrets (**Settings → Secrets and variables → Actions**):

| Secret | Purpose |
|---|---|
| `OPENROUTER_API_KEY` | AI quality gate and caption drafting |
| `FB_PAGE_ID` | Numeric ID of the Facebook Page |
| `FB_PAGE_ACCESS_TOKEN` | Page token with `pages_manage_posts`, `pages_read_engagement`, `pages_show_list` |

Optional repository variables (`AUTO_POST`, `OPENROUTER_MODEL`,
`FB_POST_MODE`, score/cooldown thresholds, breaking-lane bars) are listed
with defaults in [`.env.example`](.env.example). Manual runs of
*The Tech Brief - Collect & Auto-Publish* accept an `auto_post` input
(`default` / `true` / `false`) for dry runs.

The Cloudflare detector Worker that triggers discovery near-real-time
lives in [`cloudflare/techbrief-dispatch`](cloudflare/techbrief-dispatch/README.md).

> While your Meta app is in Development Mode, API posts are visible only
> to app/Page admins. Switch to Live Mode after App Review when ready
> for public followers.

## Project structure

```text
.github/workflows/        Collect/publish pipeline, discovery, and CI tests
cloudflare/               Cron Worker that dispatches discovery on source changes
data/                     Runtime state directory (cache-persisted, not committed)
src/techbrief.py          Entrypoint (`python -m src.techbrief`) + re-exports
src/config.py             Paths, constants, keyword/breaking configuration, env helpers
src/feeds.py              RSS collection (parallel fetch), scoring, sorting
src/history.py            Posted-history store, indexed dedup, cooldown/breaking policy
src/ai.py                 OpenRouter AI gate + caption drafting
src/publisher.py          Story-image download + Facebook Graph API publishing
src/pipeline.py           Candidate selection + publishing orchestration
src/reports.py            Run-report (md/json) generation
src/state.py              Per-source polling state, adaptive intervals, backoff
src/pending.py            Persistent pending queue: corroboration, AI cache, claiming
src/metrics.py            Latency/cache/AI-saved metrics (output/metrics.json)
src/classify.py           20-category classifier (primary+secondary) + region attribution
src/utils.py, src/models.py  Text/URL helpers; Story dataclass
tests/                    Unit tests
feeds.txt                 RSS/Atom source list (one URL per line)
main.py                   Server entrypoint shim (delegates to src.techbrief:main)
output/                   Generated run reports (created at runtime, not committed)
```

## Responsible use

Feed content and images belong to their respective publishers. Posts
credit the publisher and image source; check reuse rights before
republishing assets outside this automation. RSS content is treated as
untrusted input throughout the pipeline. This project is not affiliated
with Facebook/Meta, OpenRouter, or any listed publisher.

## License

PolyForm Noncommercial License 1.0.0 — free for education and other
non-commercial use with credit (retain the copyright notice in
[`LICENSE`](LICENSE)); commercial use requires separate permission
from the maintainer. See the LICENSE file for full terms.
