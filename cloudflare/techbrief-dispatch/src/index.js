// techbrief-dispatch: external, reliable trigger for The Tech Brief workflow.
//
// Why this exists: GitHub's built-in `schedule` event is best-effort — under
// load GitHub delays/drops scheduled triggers (observed locally: runs landing
// only every ~10-18h despite a */2 cron). This Worker runs on Cloudflare's
// Cron Triggers instead, and calls GitHub's workflow_dispatch API every two
// hours, so posting no longer depends on GitHub's scheduler.
//
// Behaviour per tick:
//   1. List the most recent runs of the collect workflow.
//   2. If a run started < STALE_MINUTES ago (e.g. GitHub's own backup
//      schedule already fired this slot), do nothing — avoids duplicates.
//   3. Otherwise dispatch the workflow (auto_post resolved by the workflow
//      itself from its input/variable/default chain).
//
// Required secret:
//   GITHUB_TOKEN — fine-grained PAT, this repo only, Actions: read+write.
//   See ../README.md for creation steps. Never commit a real token.

const GH_API = "https://api.github.com";
const STALE_MINUTES = 110; // tick cadence is 120 min; a run younger than this counts as "this slot done"

function config(env) {
  return {
    repo: env.GH_REPO || "Incroel/tech-brief-automation",
    workflow: env.GH_WORKFLOW || "collect-news.yml",
    ref: env.GH_REF || "main",
    token: env.GITHUB_TOKEN || "",
  };
}

function ghHeaders(token) {
  return {
    Authorization: `Bearer ${token}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "techbrief-dispatch-worker",
  };
}

async function latestRun(cfg) {
  const url = `${GH_API}/repos/${cfg.repo}/actions/workflows/${cfg.workflow}/runs?per_page=5`;
  const res = await fetch(url, { headers: ghHeaders(cfg.token) });
  if (!res.ok) {
    const body = await res.text();
    throw new Error(`runs_list_failed_${res.status}: ${body.slice(0, 200)}`);
  }
  const data = await res.json();
  return data.workflow_runs?.[0] ?? null;
}

async function dispatchWorkflow(cfg) {
  const url = `${GH_API}/repos/${cfg.repo}/actions/workflows/${cfg.workflow}/dispatches`;
  const res = await fetch(url, {
    method: "POST",
    headers: { ...ghHeaders(cfg.token), "Content-Type": "application/json" },
    body: JSON.stringify({ ref: cfg.ref, inputs: { auto_post: "default" } }),
  });
  if (res.status === 204) return { ok: true, status: 204 };
  const body = await res.text();
  return { ok: false, status: res.status, body: body.slice(0, 300) };
}

async function dispatchIfStale(env, source, { force = false } = {}) {
  const cfg = config(env);
  if (!cfg.token) {
    console.error("TOKEN_NOT_SET: GITHUB_TOKEN secret is missing on this Worker — set it (see cloudflare/techbrief-dispatch/README.md)");
    return { ok: false, reason: "missing_github_token" };
  }

  if (!force) {
    try {
      const latest = await latestRun(cfg);
      if (latest) {
        const ageMinutes = (Date.now() - Date.parse(latest.created_at)) / 60000;
        if (ageMinutes < STALE_MINUTES) {
          console.log(`skip: run #${latest.run_number} (${latest.event}) started ${ageMinutes.toFixed(1)}m ago`);
          return { ok: true, skipped: true, reason: "recent_run_exists", latest_run_number: latest.run_number, latest_event: latest.event };
        }
      } else {
        console.log("skip_check: no runs found, dispatching");
      }
    } catch (err) {
      // Fail open: if we cannot list runs, still try to dispatch (a wrong
      // extra dispatch is harmless — the workflow's concurrency group and
      // posting cooldown absorb it). A bad token surfaces at dispatch below.
      console.error(`skip_check_failed: ${err.message} — dispatching anyway`);
    }
  }

  const result = await dispatchWorkflow(cfg);
  if (result.ok) {
    console.log(`dispatched: ${cfg.workflow} on ${cfg.repo}@${cfg.ref} (source=${source})`);
    return { ok: true, dispatched: true, source };
  }
  if (result.status === 401 || result.status === 403) {
    console.error(`TOKEN_REJECTED: GitHub returned ${result.status} — token expired or lacks Actions permissions. Body: ${result.body}`);
    return { ok: false, reason: "github_token_rejected", status: result.status };
  }
  console.error(`dispatch_failed: HTTP ${result.status} ${result.body}`);
  return { ok: false, reason: `dispatch_failed_${result.status}` };
}

function json(body, status = 200) {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(dispatchIfStale(env, "cron"));
  },

  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      return json({ ok: true, service: "techbrief-dispatch", time: new Date().toISOString(), token_configured: Boolean(env.GITHUB_TOKEN) });
    }

    if (url.pathname === "/dispatch" && request.method === "POST") {
      const auth = request.headers.get("Authorization") || "";
      if (!env.GITHUB_TOKEN || auth !== `Bearer ${env.GITHUB_TOKEN}`) {
        return json({ error: "unauthorized — send the same token as Authorization: Bearer ..." }, 401);
      }
      const result = await dispatchIfStale(env, "manual", { force: true });
      return json(result, result.ok ? 200 : 502);
    }

    return json({
      service: "techbrief-dispatch",
      description: "Cloudflare Cron → GitHub workflow_dispatch bridge for The Tech Brief Automation.",
      endpoints: {
        "GET /health": "liveness + whether GITHUB_TOKEN is configured (never the value)",
        "POST /dispatch": "force dispatch now; requires Authorization: Bearer <GITHUB_TOKEN>",
      },
    });
  },
};
