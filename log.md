# Project Log — The Tech Brief Automation

Chronological milestones for features, configuration, fixes, and
verification. Runtime state is persisted in the GitHub Actions cache
(not committed); this log records project history only.

---

## 2026-11-29 — Initial build and full automation

- RSS/Atom collector over `feeds.txt` with URL normalization, keyword/
  recency scoring, and Markdown/JSON candidate reports; CI unit tests.
- Cross-run deduplication: rolling 14-day posted history, fuzzy title
  matching, posting cooldown and score thresholds, `AUTO_POST` toggle
  (off locally by default).
- Facebook publishing via the Meta Graph API with the Page token passed
  in the `Authorization` header; unapproved/fallback drafts are never
  auto-published.
- Local `.env` loading for development; `.env.example` kept to empty
  placeholders (real credentials belong only in runtime secrets).
- AI provider migrated from Google Gemini to OpenRouter
  (`openrouter/free` default) with structured JSON evaluation,
  reasoning-token headroom, and graceful degradation when no key is
  configured.
- First live Facebook auto-publish verified end-to-end.

## 2026-12-13 — Four-stage CI pipeline

- `collect-news.yml` split into Validate → Collect/AI/publish → Persist
  → Report with named jobs, per-job timeouts, least-privilege
  permissions, and a manual `auto_post` dry-run input.
- Action versions bumped; summaries publish feed status, candidate
  scores, and AI decisions per run.

## 2026-12-14 — Schedule reliability and external dispatcher

- Diagnosed missed GitHub scheduled triggers (best-effort scheduler;
  top-of-hour congestion) and mitigated with minute-offset cron plus a
  Cloudflare Worker dispatcher (`cloudflare/techbrief-dispatch/`) that
  header-checks feeds every minute and dispatches discovery only when
  sources change, with a ~4h regular digest.
- Photo posts: approved stories publish as downloaded-image posts with
  caption, hashtags, and image credit (no outbound link), falling back
  to link shares on any image failure.

## 2026-12-14 — Near-real-time discovery lane

- `discover.yml`: incremental conditional-GET discovery (no AI) into a
  persistent pending queue with corroboration tracking and AI-result
  caching, followed by a publish job for breaking candidates and
  regular digests.
- Breaking lane: strong headline signals publish alone; moderate
  signals require independent corroboration or a first-party release
  announcement. Vendor benchmark claims stay attributed.

## 2026-12-23 — Pre-public hardening

- Runtime state moved off git: posted history, pending queue, and
  polling state now persist in the GitHub Actions cache between runs;
  workflows run read-only and create no bot commits.
- Repository prepared for public release: documentation polished,
  PolyForm Noncommercial license added, secret scanning enabled,
  internal identifiers removed from tracked configuration.
- Operator checklist before opening visibility: rotate any credential
  that was ever committed in error, confirm GitHub secret values, and
  throttle dispatcher frequency.

### Facebook Stories + faster breaking lane

- Every approved post now also publishes a photo Story via the
  two-step Meta flow (unpublished `/photos` upload, then
  `POST /{page_id}/photo_stories` with `photo_id`), controlled by
  `FB_STORY_MODE` (`all` default / `breaking` / `off`); story failures
  are isolated from the feed post and recorded as story status/id.
  The first live attempt used a direct `url`+`caption` call and Meta
  returned HTTP 500; the two-step flow above is the fix.
- Operations tuning via repository variables: regular cooldown
  2 hours, breaking cooldown 10 minutes (breaking lane already
  bypasses the regular cooldown).

### Code quality workflow

- New `.github/workflows/quality.yml` gates every PR/push: Ruff lint +
  format, mypy, unit tests (Python 3.11–3.13, branch coverage ≥65% on
  3.12), Bandit/pip-audit/Gitleaks, and actionlint; supersedes
  `tests.yml`.
- Baseline fixes to pass the gates: Ruff autofixes (py312 target),
  duplicate keyword keys removed, mypy annotations/guards, Bandit
  scheme guards + documented suppressions, one-time format pass.

## 2026-12-28 — Facebook image and editorial quality

- Retired gallery uploads in both workflows. Limit photos to RSS or declared
  article previews; validate dimensions and recent visual fingerprints.
  Optional Gemini review can reject all photos.
- Updated 4:5 feed cards and vertical Stories, shortened publisher credits,
  and kept queued images with their source. Recheck article age and exclude
  retrospective headlines before cached approvals. Compare recent coverage
  in the editorial prompt.

### Editorial layouts and dry-run review

- Bundled three OFL fonts and added balanced wrapping, category illustrations,
  full-frame photography, security, amount and comparison designs. Feed and
  Story uploads now use the same renderers as the offline HTML review.
- Default to original artwork; require exact permitted photo hosts and
  respect unavailable visual review. Record selection notes and feed layout.
- Added dry-run previews to reporting, tuned the caption prompt and lowered
  the regular category diversity threshold to 30%. No live settings changed.

## 2026-12-29 — Story-specific photography

- Photo mode now uses an unframed publisher photo or a Gemini-reviewed
  CC0/public-domain Wikimedia Commons image. Cache the search term with the
  caption and retain the file credit, license and duplicate checks.
- Preview and publish the same image treatment. Fall back to an article
  link without a Story when no photo qualifies. Cards are opt-in.
