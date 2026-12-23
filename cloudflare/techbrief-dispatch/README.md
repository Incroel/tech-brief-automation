# techbrief-dispatch — Cloudflare near-real-time change detector

Reliable external trigger + change detector for **The Tech Brief** discovery
pipeline. GitHub's scheduler is best-effort (observed 10–18h gaps), and a
`*/5` GitHub schedule would exhaust a private repo's free Actions minutes
(~8,640 min/month vs ~2,000). This Worker (Cloudflare free tier) does the
cheap minute-by-minute detection; GitHub Actions runs only on events.

## How it works

- **Cron `* * * * *`** (every minute): conditional header checks
  (ETag/Last-Modified, body cancelled) — Tier-0 high-velocity sources every
  minute, other feeds when due per adaptive `next_poll` in D1. Feed list is
  read live from `feeds.txt` on `main`.
- **Cron `*/5 * * * *`**: Hugging Face trending + OpenRouter catalog ID-set
  comparison; newly appearing models queue a discovery signal.
- Changed sources accumulate in D1 (`pending_changed`) and are flushed as a
  coalesced `workflow_dispatch` to `.github/workflows/discover.yml`
  (max once per 2 min) with the changed URLs in the `sources` input.
- A **regular digest** dispatch (`publish_regular=true`) fires every ~4h,
  aligned with the regular posting cooldown.
- State in **D1** (`poll_state`, `meta`, `dispatch_log` — see `schema.sql`).
  Without a DB binding the Worker falls back to legacy stale-check
  dispatching, so code can deploy before the database exists.

Free-tier fit (verify in dashboard at deploy time): ~1,700 invocations/day
(limit 100k), ≤24 subrequests/tick on the every-minute cron (limit 50),
header-only checks keep CPU far under the 10ms limit, D1 writes batched and
only when state changes materially (limit ~100k/day).

## One-time setup

### 1. GitHub token → Worker secret (already done previously)

Fine-grained PAT: repo `Incroel/tech-brief-automation` only, **Actions
read+write**. Stored as Worker secret `GITHUB_TOKEN` (dashboard → Worker →
Settings → Variables and Secrets, or `npx wrangler secret put GITHUB_TOKEN`).
Never commit it.

### 2. Create the D1 state database

```bash
npx wrangler d1 create techbrief-state
# copy the returned database_id into wrangler.jsonc (uncomment d1_databases)
npx wrangler d1 execute techbrief-state --file=./schema.sql
```

### 3. Deploy (order matters)

```bash
npx wrangler deploy
curl https://techbrief-dispatch.<your-subdomain>.workers.dev/health
# -> { "ok": true, "token_configured": true, "db_configured": true, ... }
```

Deploy this **before** pushing workflow changes that disable the old
2-hourly GitHub schedule in `collect-news.yml`, otherwise there is a window
with no automatic trigger. Until D1 is bound, ticks use the legacy fallback
(stale-check every ~4 min against `discover.yml`).

### 4. Verify

```bash
# Force a regular digest dispatch now:
curl -X POST https://techbrief-dispatch.<your-subdomain>.workers.dev/dispatch \
  -H "Authorization: Bearer <GITHUB_TOKEN>"
```

A run of **The Tech Brief - Discover & Publish Pending** should appear in
Actions within ~1 minute. Logs: dashboard → Worker → Logs (observability
enabled). Expected log lines: `changed: N source(s)`, `dispatched: ...`,
`TOKEN_REJECTED` (rotate token), `TOKEN_NOT_SET` (secret missing).

## Tests

```bash
node --test test/worker.test.mjs
```

## Operating notes

- **Redeploy:** `npx wrangler deploy` from this directory.
- **Rollback:** remove cron triggers in the dashboard (Worker → Settings →
  Triggers); the manual `collect-news.yml` workflow remains available.
- **Token rotation:** create new PAT, update secret, delete old one. No
  redeploy needed.
- **Security:** `/health` exposes only booleans/counts. `/dispatch` requires
  the same token as Bearer credential.
- **Cost:** $0 on Workers Free + D1 Free. Watch the dashboard usage graphs;
  if D1 writes approach limits, increase adaptive intervals in `src/index.js`.
