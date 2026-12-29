<div align="center">

# The Tech Brief Automation

**Automated technology-news discovery, AI editorial gating, and attributed Facebook publishing.**

[![Quality](https://img.shields.io/github/actions/workflow/status/Incroel/tech-brief-automation/quality.yml?branch=main)](https://github.com/Incroel/tech-brief-automation/actions/workflows/tests.yml)
[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm%20Noncommercial%201.0.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)

</div>

A $0-first news automation for *The Tech Brief* Facebook Page. It collects
technology stories from RSS/Atom feeds and public model catalogs,
deduplicates and ranks them, runs an AI editorial quality gate, and
publishes approved stories as attributed photo posts — with safety
guardrails at every step.

## Contents

- [How it works](#how-it-works)
- [Features](#features)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Workflows](#workflows)
- [Operations](#operations)
- [Project structure](#project-structure)
- [Documentation](#documentation)
- [Security and privacy](#security-and-privacy)
- [Responsible use](#responsible-use)
- [License](#license)

## How it works

Near-real-time discovery is separated from publishing. A Cloudflare
Worker header-checks high-velocity feeds every minute and dispatches the
discovery workflow only when sources change; a regular digest runs about
every four hours. On a public repository, standard GitHub-hosted runners
are free and do not draw on included compute usage.

```mermaid
flowchart LR
    CF[Cloudflare detector<br/>header checks]
    FEEDS[RSS / Atom feeds<br/>HF + OpenRouter catalogs]
    DIS[discover.yml<br/>incremental discovery]
    QUEUE[(Pending queue<br/>Actions cache)]
    PUB[Publish pending<br/>breaking + digest]
    AI[AI editorial gate]
    FB[Facebook photo post<br/>link-share fallback]
    MANUAL[collect-news.yml<br/>manual full run]

    CF -->|dispatch on change| DIS
    FEEDS --> DIS
    DIS --> QUEUE
    QUEUE --> PUB
    MANUAL --> AI
    PUB --> AI
    AI -->|approved| FB
    AI -->|rejected / unavailable| SKIP[Skip posting]
```

1. **Discover** — conditional-GET polling of 86 feeds with per-source
   adaptive intervals, ETag/Last-Modified checks, and a persistent
   pending queue with corroboration tracking. No AI calls.
2. **Rank and filter** — keyword significance scoring, freshness bonuses,
   URL + fuzzy-title deduplication against 14 days of posted history, and
   20-category classification with soft diversity targets. Discovery and
   publishing both enforce `LOOKBACK_HOURS` (24 by default), including for
   queued stories. Undated, future-dated and obvious retrospective stories
   are excluded.
3. **Publish** — breaking candidates (strong headline signals, or
   moderate signals corroborated by at least two independent sources)
   publish immediately subject to cooldown; regular candidates publish
   from the pending queue on the normal cooldown.
4. **AI gate** — OpenRouter or Google Gemini evaluates shortlisted candidates for
   verification and rumor/deal/stub rejection, and drafts a neutral
   40–60 word caption. The editor sees up to ten recent headlines to
   distinguish repeat coverage from updates. Nothing auto-posts on
   editorial AI failure or rejection.
5. **Publish to Facebook** — photo mode uploads one unframed photo with
   caption, hashtags, article link and image credit. If no suitable photo
   is available or Meta rejects the upload, share the article link instead.
   Only photo uploads can also publish a Story (`FB_STORY_MODE`: `all`
   default, `breaking`, or `off`).

Runtime state (posted history, pending queue, polling state) is persisted
in the GitHub Actions cache between runs — never committed to git.

## Features

| Capability | Description |
|---|---|
| Incremental discovery | Conditional GETs (304 = skip), adaptive per-source polling, `Retry-After` backoff, AI-result caching |
| Model discovery | Free Hugging Face and OpenRouter catalog signals enter the same pipeline (never auto-verified news) |
| Breaking lane | Significant headlines with corroboration rules; vendor benchmark claims stay attributed in captions |
| Classification | 20 categories (AI, defence-tech, semiconductors, security, robotics, quantum, space, energy, EVs, and more) with region attribution |
| Safety guardrails | `MIN_POST_SCORE`, posting and breaking cooldowns, `MAX_POSTS_PER_RUN` — fallback captions are never auto-posted |
| Audit trail | Per-run candidate reports and feed status as downloadable Actions artifacts (2-day retention) |

## Quick start

Requires Python 3.12.

```bash
git clone https://github.com/Incroel/tech-brief-automation.git
cd tech-brief-automation

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env             # optional: fill in keys for AI/Facebook
python -m src.techbrief          # AUTO_POST defaults to false locally
python -m unittest discover -s tests -v
```

## Quality checks

CI (`.github/workflows/quality.yml`) runs on every pull request and push
to `main`: Ruff lint + format check, mypy type check, unit tests on
Python 3.11/3.12/3.13 (with branch coverage on 3.12, gate at 65%),
Bandit + pip-audit + Gitleaks security scans, and actionlint.

Run the same checks locally:

```bash
python -m ruff check src tests scripts main.py
python -m ruff format --check src tests scripts main.py
python -m mypy src
python -m bandit -r src
python -m pip_audit -r requirements.txt
python -m unittest discover -s tests -v
```

Optionally, `pre-commit install` enables the Ruff hooks
(`.pre-commit-config.yaml`) before each commit.

## Configuration

Add these repository secrets under
**Settings → Secrets and variables → Actions**:

| Secret | Purpose |
|---|---|
| `OPENROUTER_API_KEY` | OpenRouter access for the AI gate and caption drafting |
| `GEMINI_API_KEY` | Optional [Google AI Studio key](https://aistudio.google.com/apikey) for direct Gemini access |
| `FB_PAGE_ID` | Numeric ID of the Facebook Page |
| `FB_PAGE_ACCESS_TOKEN` | Page token with `pages_manage_posts`, `pages_read_engagement`, `pages_show_list` |

To enable direct Gemini calls, add `GEMINI_API_KEY` under **Secrets** and
create `GEMINI_MODEL` under **Variables**, for example `gemini-3.1-flash-lite`.
With both settings, the editorial gate tries Gemini first and falls back to
OpenRouter if Gemini cannot return a usable decision. An editorial rejection
is final. Without both settings, the existing OpenRouter path is used.
To test from GitHub without posting, run **Collect & Auto-Publish** with
`auto_post=false`. Locally, configure the same settings in `.env`.

### Visual review and publishing

Open `output/preview.html` after a local dry run, or download and extract the
run artifact and open `preview.html` offline. The pending workflow also
exports it for a dry-run publish job. It contains the selected candidates,
editorial decisions, captions, image checks and rendered JPEGs for AI approvals.
It does not publish, predict Meta link previews or guarantee a subsequent
live run selects the same stories. Discovery-only polling skips rendering.
Dry runs can still make AI and permitted photo requests.

`FB_PHOTO_DOMAINS` is empty by default, disabling publisher photo uploads.
After confirming rights to use and adapt the photos, list exact HTTPS hosts
for both articles and image files (including redirects), comma-separated,
for example `news.example.org,cdn.example.org`. No wildcards or implicit
subdomains. Only list sources whose images are covered by your permissions.
The list cannot establish the rights to any particular file.

`FB_POST_MODE=photo` considers the permitted RSS image, then the article's declared
Open Graph or Twitter preview. Page-body images are ignored. The selector
checks promotional filenames, decoding, dimensions, URL reuse, exact file
hashes and visual similarity against recent posts. Older history has no
visual fingerprints. Resizing and recompression are often detectable;
large crops and publisher branding can slip through. The retired
`FB_MAX_POST_IMAGES` setting has no effect.

With `GEMINI_PICK_IMAGE=true`, `GEMINI_MODEL` and `GEMINI_API_KEY`, Gemini
reviews resized previews. If no publisher photo qualifies, the automation
searches Wikimedia Commons using a short subject from the caption editor.
Only files identified as CC0 or public domain are considered. Gemini must
approve a match. A photo caption labels it illustrative and includes the
file page and license label. Check the file page during review: metadata
can be incomplete or inaccurate. Commons needs no API key and availability
is subject to Wikimedia's limits. Allow one Gemini request per nonempty
batch (publisher, then Commons); provider quotas and fees apply.

In photo mode the image keeps its aspect ratio without overlays. If review
fails or no photo qualifies, Facebook controls the article preview, which
may have a generic image or none. Link shares skip Stories. `FB_POST_MODE=link`
always shares links. `FB_POST_MODE=card` explicitly selects original artwork.

In card mode the renderer prioritizes security coverage, two labelled figures
or one monetary amount matched against the RSS text, then an illustrated
headline. Matching checks the supplied text only. Review
the facts and context before relying on numerical graphics. Story cards reserve space for Facebook's
controls and can include a complete sentence from the approved caption.
The bundled Space Grotesk, Inter and IBM Plex Mono fonts come from
[Google Fonts](https://github.com/google/fonts/tree/d50d12f162efc7bde4ce60f64b03949c56c9f317/ofl);
their individual SIL Open Font Licenses are in `assets/fonts/`.

The regular lane now demotes a category once it accounts for 30% of the
recent window (`CATEGORY_DIVERSITY_MAX_SHARE=0.3`). Breaking stories are
exempt. This affects ordering only.

Other optional repository variables (`AUTO_POST`, `OPENROUTER_MODEL`,
`FB_POST_MODE`, `FB_STORY_MODE`, score/cooldown thresholds,
breaking-lane bars) are
documented with defaults in [`.env.example`](.env.example). Never commit
a real `.env` file.

> While your Meta app is in Development Mode, API posts are visible only
> to app/Page admins. Switch to Live Mode after App Review when ready
> for public followers.

## Workflows

| Workflow | Purpose | Trigger |
|---|---|---|
| `discover.yml` | Incremental discovery, then publish-on-signal | Cloudflare Worker dispatch or manual |
| `collect-news.yml` | Full validate → collect → AI gate → publish → report pipeline | Manual dispatch (`auto_post`: `default` / `true` / `false`) |
| `quality.yml` | Lint, format, type check, tests + coverage, security scans, workflow lint | Pull request / push to `main` / manual |

The Cloudflare detector Worker lives in
[`cloudflare/techbrief-dispatch`](cloudflare/techbrief-dispatch/README.md).

## Operations

- **Run reports:** each pipeline run publishes a summary page and uploads
  `news_candidates.md` / `.json` plus `feed_status.json` artifacts
  (2-day retention).
- **State:** posted history, pending queue, and polling state are saved
  to the Actions cache at the end of each job and restored at the start
  of the next. No workflow commits state to git.
- **Dry runs:** dispatch `collect-news.yml` with `auto_post=false`, or
  run locally — posting is off unless explicitly enabled.
- **Triage:** start with the run summary (feed status, candidate scores,
  AI decisions, post status), then the report artifact.

## Project structure

```text
.github/workflows/          Collect/publish pipeline, discovery, and CI tests
cloudflare/                 Cron Worker that dispatches discovery on source changes
data/                       Runtime state directory (cache-persisted, not committed)
src/techbrief.py            Entrypoint (`python -m src.techbrief`) + re-exports
src/config.py               Paths, constants, keyword/breaking configuration, env helpers
src/feeds.py                RSS collection (parallel fetch), scoring, sorting
src/history.py              Posted-history store, indexed dedup, cooldown/breaking policy
src/ai.py                   AI editorial gate + caption drafting
src/publisher.py            Story-image download + Facebook Graph API publishing
src/pipeline.py             Candidate selection + publishing orchestration
src/reports.py              Run-report (md/json) generation
src/state.py                Per-source polling state, adaptive intervals, backoff
src/pending.py              Persistent pending queue: corroboration, AI cache, claiming
src/metrics.py              Latency/cache/AI-saved metrics (output/metrics.json)
src/classify.py             20-category classifier (primary+secondary) + region attribution
src/utils.py, src/models.py Text/URL helpers; Story dataclass
tests/                      Unit tests
feeds.txt                   RSS/Atom source list (one URL per line)
main.py                     Server entrypoint shim (delegates to src.techbrief:main)
output/                     Generated run reports (created at runtime, not committed)
```

## Documentation

- [Architecture](architecture.md) — system flow, components, CI stages
- [Design](design.md) — product goals and UX principles
- [Agent and contributor guide](agent.md) — editorial and engineering rules
- [Project log](log.md) — chronological milestones
- [WebSub audit](WEBSUB_AUDIT.md) — feed hub advertisement audit

## Security and privacy

Secrets are supplied only through GitHub Actions secrets or a local
`.env` (gitignored) and are passed to APIs in `Authorization` headers —
never in URLs, logs, reports, or committed files. RSS content is treated
as untrusted input throughout the pipeline. Runtime state lives in the
Actions cache, not in the repository. See [SECURITY.md](SECURITY.md) to
report a vulnerability privately.

## Responsible use

Feed content and images belong to their respective publishers. Attribution
does not establish reuse rights. Confirm permission before enabling photo
publishing, or use card mode to avoid third-party photos. This project is not
affiliated with Facebook/Meta, OpenRouter, or any listed publisher.

## License

PolyForm Noncommercial License 1.0.0 — free for education and other
non-commercial use with credit (retain the copyright notice in
[`LICENSE`](LICENSE)); commercial use requires separate permission
from the maintainer. See the LICENSE file for full terms.
