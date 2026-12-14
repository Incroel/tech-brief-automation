# techbrief-dispatch — Cloudflare Cron → GitHub dispatch bridge

Reliable external trigger for **The Tech Brief Automation** workflow.

## Why this exists

GitHub's built-in `schedule` event is best-effort: under load GitHub
delays/drops scheduled triggers. Observed on this repo: scheduled runs
landing only every ~10–18 hours despite a `0 */2` cron, including an
11-hour gap with zero runs (and therefore zero posts) after the 4h posting
cooldown had already expired.

This Worker removes that dependency:

- **Cloudflare Cron Trigger** `19 */2 * * *` (UTC) fires every two hours.
- Each tick lists the latest runs of `.github/workflows/collect-news.yml`.
  - If a run started < ~110 minutes ago (e.g. GitHub's own backup schedule
    at minute 17 already fired this slot), it does nothing.
  - Otherwise it calls GitHub's `workflow_dispatch` API
    (`inputs.auto_post = "default"`, resolved by the workflow itself).
- Missed ticks self-heal: the next tick still sees a stale last run and
  dispatches, so worst case delay is ~2 hours, not ~11.

The GitHub schedule (`17 */2 * * *` in `collect-news.yml`) stays in place as
a backup; the workflow's concurrency group + posting cooldown make any rare
double-fire harmless.

## Status

Deployed on Cloudflare as **`techbrief-dispatch`**
(`https://techbrief-dispatch.rohanpoudel72.workers.dev/health`).
One manual step remains before it can dispatch: the `GITHUB_TOKEN` secret
(below). Until then ticks log `TOKEN_NOT_SET` and the GitHub schedule backup
carries posting.

## One-time setup: GitHub token → Worker secret

### 1. Create a fine-grained personal access token

1. Open <https://github.com/settings/personal-access-tokens/new>
2. **Token name:** `techbrief-dispatch`
3. **Resource owner:** `Incroel` → **Repository access:** *Only select
   repositories* → `tech-brief-automation`
4. **Repository permissions:** **Actions → Read and write**
   (read = list recent runs for the staleness check; write = dispatch).
   No other permissions.
5. **Expiration:** pick the maximum allowed (1 year) and note the date —
   when it expires the Worker logs `TOKEN_REJECTED` every tick until rotated.
6. Generate and copy the token (shown once). **Never commit it or paste it
   into chat/git** — it only goes into the Worker secret below.

### 2. Store it as the Worker secret

Cloudflare dashboard: **Workers & Pages → `techbrief-dispatch` → Settings →
Variables and Secrets → Add variable** — name `GITHUB_TOKEN`, type *Secret*,
value = the token.

Or CLI (after `npx wrangler login`), from this directory:

```bash
npx wrangler secret put GITHUB_TOKEN   # paste at the prompt
```

### 3. Verify

```bash
curl https://techbrief-dispatch.rohanpoudel72.workers.dev/health
# -> { "ok": true, ..., "token_configured": true }

# Force one dispatch right now (optional smoke test):
curl -X POST https://techbrief-dispatch.rohanpoudel72.workers.dev/dispatch \
  -H "Authorization: Bearer <GITHUB_TOKEN>"
# -> { "ok": true, "dispatched": true, "source": "manual" }
```

A new run should appear under the repo's **Actions** tab within ~1 minute.
Worker logs (`TOKEN_NOT_SET` / `skip:` / `dispatched:` / `TOKEN_REJECTED`)
are in the Cloudflare dashboard under the Worker's **Logs** (observability
is enabled in `wrangler.jsonc`).

## Operating notes

- **Redeploy code changes:** `npx wrangler deploy` from this directory
  (source of truth: `src/index.js`; config: `wrangler.jsonc`).
- **Rotate the token:** create a new one as above, update the secret, delete
  the old token on GitHub. No redeploy needed.
- **Disable:** remove the cron trigger in the dashboard
  (Worker → Settings → Triggers → Cron Triggers) or `npx wrangler delete`.
- **Cost:** Cloudflare Workers free plan covers 12 cron invocations/day
  trivially; the Worker only makes 1–2 GitHub API calls per tick.
- **Security:** `/health` reveals only whether a token is configured (never
  its value). `/dispatch` requires the same token as a Bearer credential and
  is rate-limited by GitHub's API authentication.
