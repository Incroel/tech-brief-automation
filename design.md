# Design

## Product

The Tech Brief Automation is a mobile-manageable, cloud-run editorial
assistant. GitHub Actions does the scheduled work; the maintainer operates
it from GitHub (manual dispatch, run summaries, artifacts) without keeping
a personal computer online.

## User journey

1. The Cloudflare detector notices changed sources (or a maintainer
   dispatches the full pipeline manually).
2. Discovery polls feeds conditionally, queues candidates with
   corroboration tracking, and surfaces breaking candidates immediately.
3. Candidates are normalized, deduplicated against 14 days of posted
   history, scored, and categorized.
4. The OpenRouter AI gate evaluates shortlisted candidates and drafts
   captions; unapproved or unverifiable stories are never published.
5. Approved stories publish to Facebook as photo posts (with link-share
   fallback) subject to cooldown and per-run caps. Every run leaves a
   reviewable report artifact.

## UX principles

- Mobile-first operations: avoid local setup for normal use.
- Clear status: feed success/failure, AI decisions, and post outcomes
  are visible in run summaries and artifacts.
- Human oversight: dry runs (`auto_post=false`), manual dispatch, and
  configurable guardrails (score, cooldown, caps) keep publishing
  deliberate even when automatic.
- Traceability: every candidate includes publisher, timestamp if
  available, original URL, and feed image URL if supplied.
- Safe defaults: collected reports work with no API key; publishing
  requires explicit configuration and passes the AI gate.
- $0-first: standard GitHub-hosted runners in a public repository,
  free-tier AI models, and a free-tier Cloudflare Worker.

## Caption style

- 40–60 words excluding hashtags.
- Neutral, clear, factual, and SEO-aware.
- No emojis or em dashes.
- Do not claim independent verification based only on an RSS feed.

## Editorial review

Publishing dry runs package a static `preview.html` with captions, source
links, decisions and embedded feed and Story JPEGs when available. Check
the photo subject and credit, especially for illustrative Commons images.
Link fallbacks show a notice because Facebook controls the preview. Check figures against
the article and confirm reuse rights before adding any photo host.
The review page has no publish controls. Live posting still uses the
workflow settings and editorial gate.
