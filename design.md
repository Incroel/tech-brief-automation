# Design Document

## Product
The Tech Brief Automation is a mobile-manageable, cloud-run editorial assistant. GitHub Actions does scheduled work; the owner uses GitHub on a phone to trigger runs and download results.

## User journey
1. A scheduled or manual GitHub Actions run starts.
2. The collector reads the configured RSS/Atom feeds.
3. It normalizes entries, filters old stories when publication dates exist, removes duplicate links, and calculates a transparent relevance score.
4. The top candidates are written to Markdown and JSON.
5. If a Gemini API secret exists, a caption draft is requested. Otherwise, a safe template is written.
6. The owner downloads the artifact, opens the original report, checks facts and image rights, and decides whether to publish.

## UX principles
- Mobile-first operations: avoid local setup for normal use.
- Clear status: show feed success/failure and AI generation status.
- Human approval: no silent or automatic publication.
- Traceability: every candidate includes publisher, timestamp if available, original URL, and feed image URL if supplied.
- Safe defaults: no API key required; no paid service required for basic collection.

## Caption style
- 40-60 words excluding hashtags.
- Neutral, clear, factual, and SEO-aware.
- No emojis or em dashes.
- Do not claim independent verification based only on an RSS feed.

## Future UI
A lightweight web dashboard could display candidates, approval state, and publishing history. This is intentionally deferred to keep the first release free and simple; GitHub artifacts serve as the initial interface.
