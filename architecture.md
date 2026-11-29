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
 Gemini AI quality gate + caption (JSON)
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
- **GitHub Actions:** Ubuntu runner, 2-hour schedule, manual dispatch, `contents: write` to persist `data/posted_history.json`, artifact upload (7-day retention).
- **feeds.txt:** Editable RSS/Atom endpoints.
- **data/posted_history.json:** Rolling 14-day history of posted URLs, normalized titles, timestamps, and post IDs for cross-run deduplication and cooldown enforcement.
- **src/techbrief.py:** Feed parsing, URL normalization, fuzzy title deduplication, keyword/recency scoring, structured Gemini JSON evaluation, Meta Graph API link posting, and report generation.
- **Meta Graph API:** Uses `Authorization: Bearer` header to resolve Page token (if needed) and post link shares (`message` + `link`) to `/{page_id}/feed`, avoiding direct re-upload of third-party images.
- **Artifacts:** `news_candidates.md`, `news_candidates.json`, and `feed_status.json` for full run observability.

## Reliability and security
- One feed failure does not stop the remaining feeds.
- RSS feed fields are wrapped in `<UNTRUSTED_RSS_DATA>` tags to defend against prompt injection.
- API keys and tokens are passed via HTTP headers (`x-goog-api-key`, `Authorization: Bearer`), never in URL query strings or reports.
- Unapproved stories, low-score leads, undated stories, and fallback templates are never auto-published.
