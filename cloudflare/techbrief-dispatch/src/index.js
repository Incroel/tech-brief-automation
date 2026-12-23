// techbrief-dispatch: near-real-time change detector for The Tech Brief.
//
// Why this exists: GitHub's built-in `schedule` event is best-effort and a
// */5 GitHub schedule would bill ~8,640 minutes/month on a private repo
// (free quota ~2,000). This Worker runs on Cloudflare Cron instead (free
// tier) and does the cheap part — detecting feed changes — while GitHub
// Actions (triggered by dispatch) does scoring/AI/publishing in Python.
//
// Behaviour:
//   * Cron "* * * * *" (every minute): conditional header checks.
//       - Tier-0 (high-velocity) sources: checked every minute.
//       - Tier-2 sources: checked when due per adaptive next_poll in D1.
//     Only ETag/Last-Modified headers are compared; bodies are cancelled.
//   * Cron "*/5 * * * *": Hugging Face trending + OpenRouter catalog ID-set
//     comparison; new IDs are queued as discovery signals.
//   * Changed sources accumulate in D1 and are flushed as a coalesced
//     workflow_dispatch to discover.yml (max once per DISPATCH_COALESCE_MS),
//     with the changed feed URLs as the `sources` input. A regular digest
//     dispatch (publish_regular=true) fires every ~4h (regular cooldown).
//
// State lives in D1 (binding "DB", see ../schema.sql + README). Without a
// DB binding the Worker falls back to legacy stale-check dispatching so
// deploying the code before creating the database cannot break triggering.
//
// Required secret: GITHUB_TOKEN (fine-grained PAT, this repo only,
// Actions read+write). See README.md. Never commit a real token.

const GH_API = "https://api.github.com";
const DISPATCH_COALESCE_MS = 2 * 60 * 1000;
const REGULAR_DIGEST_MS = 4 * 60 * 60 * 1000;

// URLs containing any of these substrings are Tier-0 (checked every minute).
const TIER0_MARKERS = [
  "heise.de", "theregister.com", "techcrunch.com/feed", "the-decoder.com",
  "bleepingcomputer.com", "thehackersnews", "krebsonsecurity.com",
  "darkreading.com", "feeds.arstechnica.com", "theverge.com/rss",
  "wired.com/feed/rss", "engadget.com/rss", "zdnet.com/news", "cnet.com/rss",
  "openai.com/news", "blog.google", "blogs.nvidia.com",
  "huggingface.co/blog", "technologyreview.com", "feeds.bbci.co.uk",
  "defensenews.com", "breakingdefense.com", "statnews.com", "scmp.com/rss",
];

function config(env) {
  return {
    repo: env.GH_REPO || "Incroel/tech-brief-automation",
    workflow: env.GH_WORKFLOW || "discover.yml",
    ref: env.GH_REF || "main",
    token: env.GITHUB_TOKEN || "",
    hasDb: Boolean(env.DB),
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

// ---------------------------------------------------------------------------
// Pure helpers (unit-tested in ../test/worker.test.mjs)
// ---------------------------------------------------------------------------

function isTier0(url) {
  return TIER0_MARKERS.some((marker) => url.includes(marker));
}

function parseRetryAfterSeconds(value, nowMs) {
  if (!value) return null;
  const text = String(value).trim();
  if (/^\d+$/.test(text)) return parseInt(text, 10);
  const when = Date.parse(text);
  if (Number.isNaN(when)) return null;
  return Math.max(0, Math.round((when - nowMs) / 1000));
}

function adaptiveDelayMinutes({ changed, consecutiveErrors, lastChangedMs, retryAfterSeconds }, nowMs) {
  if (consecutiveErrors > 0) {
    const backoff = Math.min(60, 5 * 2 ** Math.min(consecutiveErrors - 1, 4));
    if (retryAfterSeconds) return Math.max(backoff, Math.min(retryAfterSeconds / 60, 1440));
    return backoff;
  }
  if (changed) return 5;
  if (!lastChangedMs) return 15;
  const ageHours = (nowMs - lastChangedMs) / 3600000;
  if (ageHours <= 1) return 5;
  if (ageHours <= 6) return 15;
  if (ageHours <= 24) return 30;
  return 60;
}

// ---------------------------------------------------------------------------
// D1 state
// ---------------------------------------------------------------------------

async function ensureSchema(db) {
  await db.prepare(
    `CREATE TABLE IF NOT EXISTS poll_state (
       source TEXT PRIMARY KEY, etag TEXT, last_modified TEXT,
       last_checked INTEGER, last_changed INTEGER, next_poll INTEGER,
       errors INTEGER DEFAULT 0, requests INTEGER DEFAULT 0,
       not_modified INTEGER DEFAULT 0, changes INTEGER DEFAULT 0,
       has_validators INTEGER DEFAULT 1)`
  ).run();
  await db.prepare(
    `CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)`
  ).run();
  await db.prepare(
    `CREATE TABLE IF NOT EXISTS dispatch_log (
       id INTEGER PRIMARY KEY AUTOINCREMENT, intended_at INTEGER,
       dispatched_at INTEGER, changed_count INTEGER, mode TEXT)`
  ).run();
}

async function getMeta(env, key) {
  const row = await env.DB.prepare(`SELECT value FROM meta WHERE key = ?`).bind(key).first();
  return row ? row.value : null;
}

async function setMeta(env, key, value) {
  await env.DB.prepare(
    `INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value`
  ).bind(key, String(value)).run();
}

async function getStates(env, urls) {
  const states = new Map();
  if (!urls.length) return states;
  const placeholders = urls.map(() => "?").join(",");
  const { results } = await env.DB.prepare(
    `SELECT * FROM poll_state WHERE source IN (${placeholders})`
  ).bind(...urls).all();
  for (const row of results || []) states.set(row.source, row);
  return states;
}

function upsertStatement(env, url, fields) {
  return env.DB.prepare(
    `INSERT INTO poll_state(source, etag, last_modified, last_checked, last_changed,
        next_poll, errors, requests, not_modified, changes, has_validators)
     VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(source) DO UPDATE SET
       etag = excluded.etag, last_modified = excluded.last_modified,
       last_checked = excluded.last_checked, last_changed = excluded.last_changed,
       next_poll = excluded.next_poll, errors = excluded.errors,
       requests = excluded.requests, not_modified = excluded.not_modified,
       changes = excluded.changes, has_validators = excluded.has_validators`
  ).bind(
    url,
    fields.etag ?? null,
    fields.last_modified ?? null,
    fields.last_checked,
    fields.last_changed ?? null,
    fields.next_poll,
    fields.errors,
    fields.requests,
    fields.not_modified,
    fields.changes,
    fields.has_validators,
  );
}

// ---------------------------------------------------------------------------
// Feed checking
// ---------------------------------------------------------------------------

// Embedded fallback mirror of feeds.txt (the repo is private, so the raw
// fetch below needs the token header and can still fail). Keep in sync when
// feeds.txt changes; the raw fetch is tried first and wins when it works.
const EMBEDDED_FEEDS = [
  "https://feeds.arstechnica.com/arstechnica/index", "https://www.theverge.com/rss/index.xml",
  "https://techcrunch.com/feed/", "https://www.wired.com/feed/rss",
  "https://www.bleepingcomputer.com/feed/", "https://blog.google/technology/ai/rss/",
  "https://blogs.nvidia.com/feed/", "https://openai.com/news/rss.xml",
  "https://feeds.bbci.co.uk/news/technology/rss.xml", "https://www.engadget.com/rss.xml",
  "https://www.theregister.com/headlines.atom", "https://www.cnet.com/rss/news/",
  "https://www.zdnet.com/news/rss.xml", "https://techcrunch.com/category/artificial-intelligence/feed/",
  "https://www.wired.com/feed/tag/ai/latest/rss", "https://the-decoder.com/feed/",
  "https://www.technologyreview.com/feed/", "https://huggingface.co/blog/feed.xml",
  "https://blogs.microsoft.com/feed/", "https://aws.amazon.com/about-aws/whats-new/recent/feed/",
  "https://www.sciencedaily.com/rss/computers_math/artificial_intelligence.xml",
  "https://krebsonsecurity.com/feed/", "https://www.darkreading.com/rss.xml",
  "https://feeds.feedburner.com/TheHackersNews", "https://9to5mac.com/feed/",
  "https://9to5google.com/feed/", "https://www.androidauthority.com/feed/",
  "https://feeds.macrumors.com/MacRumors", "https://www.gsmarena.com/rss-news-reviews.php3",
  "https://technode.com/feed/", "https://pandaily.com/feed/", "https://www.scmp.com/rss/91/feed",
  "https://asiatimes.com/feed/", "https://www.japantimes.co.jp/feed/",
  "https://indianexpress.com/section/technology/feed/", "https://inc42.com/feed/",
  "https://e27.co/feed/", "https://vulcanpost.com/feed/", "https://www.wamda.com/feed",
  "https://techcabal.com/feed/", "https://disrupt-africa.com/feed/", "https://latamlist.com/feed/",
  "https://betakit.com/feed/", "https://www.smartcompany.com.au/feed/", "https://tech.eu/feed/",
  "https://thenextweb.com/feed", "https://www.heise.de/rss/heise.rdf",
  "https://www.euronews.com/rss?level=themes&name=technology", "https://engineering.fb.com/feed/",
  "https://sakana.ai/feed", "https://www.servethehome.com/feed/", "https://semianalysis.com/feed/",
  "https://chipsandcheese.com/feed/", "https://thequantuminsider.com/feed/",
  "https://spacenews.com/feed/", "https://www.nasa.gov/rss/dyn/breaking_news.rss",
  "https://www.canarymedia.com/feed/", "https://www.pv-tech.org/feed/",
  "https://robohub.org/feed/", "https://thediplomat.com/feed/",
  "https://www.defensenews.com/feed/", "https://breakingdefense.com/feed/",
  "https://defensescoop.com/feed/", "https://www.pymnts.com/feed/",
  "https://www.bankingdive.com/feeds/news/", "https://www.theblock.co/rss.xml",
  "https://www.statnews.com/feed/", "https://www.genengnews.com/feed/",
  "https://www.utilitydive.com/feeds/news/", "https://www.energy-storage.news/feed/",
  "https://www.lightreading.com/rss.xml", "https://www.sciencenews.org/feed",
  "https://www.newscientist.com/feed/", "https://api.quantamagazine.org/feed/",
  "https://www.eetimes.com/feed/", "https://github.blog/changelog/feed/",
  "https://kubernetes.io/feed.xml", "https://thenewstack.io/feed/", "https://devops.com/feed/",
  "https://www.polygon.com/rss/index.xml", "https://www.eurogamer.net/feed",
  "https://www.gamesindustry.biz/feed", "https://agfundernews.com/feed/",
  "https://www.darpa.mil/rss.xml",
  "https://www.gov.uk/government/organisations/department-for-science-innovation-and-technology.atom",
  "https://www.roboticstomorrow.com/rss/newsfeed.xml",
];

async function fetchFeedList(cfg) {
  const url = `https://raw.githubusercontent.com/${cfg.repo}/${cfg.ref}/feeds.txt`;
  const attempts = [
    { "User-Agent": "techbrief-dispatch-worker" },
    { "User-Agent": "techbrief-dispatch-worker", Authorization: `Bearer ${cfg.token}` },
  ];
  for (const headers of attempts) {
    try {
      const res = await fetch(url, { headers });
      if (!res.ok) continue;
      const text = await res.text();
      const urls = text.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("#"));
      if (urls.length >= 10) return urls;
    } catch { /* fall through to embedded list */ }
  }
  console.error(`feed_list_fetch_failed: using embedded fallback (${EMBEDDED_FEEDS.length} feeds)`);
  return EMBEDDED_FEEDS;
}

async function checkOne(url, state, nowMs) {
  const headers = { "User-Agent": "techbrief-dispatch-worker" };
  const hasValidators = state ? state.has_validators !== 0 : true;
  if (state?.etag) headers["If-None-Match"] = state.etag;
  if (state?.last_modified) headers["If-Modified-Since"] = state.last_modified;
  try {
    const res = await fetch(url, { headers, redirect: "follow" });
    if (res.status === 304) {
      try { await res.body?.cancel(); } catch { /* ignore */ }
      return { outcome: "unchanged", etag: state?.etag ?? null, last_modified: state?.last_modified ?? null, has_validators: hasValidators ? 1 : 0, retryAfterSeconds: null };
    }
    if (!res.ok) throw Object.assign(new Error(`http_${res.status}`), { status: res.status, headers: res.headers });
    const etag = res.headers.get("etag");
    const lastModified = res.headers.get("last-modified");
    try { await res.body?.cancel(); } catch { /* ignore */ }
    const validators = Boolean(etag || lastModified);
    let changed;
    if (!state) changed = true;
    else if (etag && state.etag) changed = etag !== state.etag;
    else if (lastModified && state.last_modified) changed = lastModified !== state.last_modified;
    else if (!validators) changed = true; // no validators: a due 200 counts as changed
    else changed = true; // validators appeared/disappeared
    return {
      outcome: changed ? "changed" : "unchanged",
      etag: etag ?? state?.etag ?? null,
      last_modified: lastModified ?? state?.last_modified ?? null,
      has_validators: validators ? 1 : 0,
      retryAfterSeconds: null,
    };
  } catch (err) {
    const retryAfterSeconds = parseRetryAfterSeconds(err.headers?.get?.("retry-after"), nowMs);
    return { outcome: "error", etag: state?.etag ?? null, last_modified: state?.last_modified ?? null, has_validators: hasValidators ? 1 : 0, retryAfterSeconds };
  }
}

async function checkFeeds(env, cfg, nowMs) {
  const urls = await fetchFeedList(cfg);
  const states = await getStates(env, urls);
  const due = [];
  for (const url of urls) {
    const state = states.get(url);
    if (isTier0(url) && (state?.has_validators !== 0)) {
      due.push(url); // validator-bearing Tier-0: every minute
    } else if (!state || !state.next_poll || state.next_poll <= nowMs) {
      due.push(url);
    }
  }
  const changed = [];
  const statements = [];
  // Cap fetches per invocation: Workers Free allows 50 subrequests, and the
  // raw feeds.txt fetch + GitHub dispatch also count. Deferred sources stay
  // due and are picked up on the next minute tick.
  const MAX_CHECKS_PER_TICK = 40;
  if (due.length > MAX_CHECKS_PER_TICK) {
    console.log(`deferring ${due.length - MAX_CHECKS_PER_TICK} due source(s) to next tick`);
    due.length = MAX_CHECKS_PER_TICK;
  }
  // Bounded concurrency (<=6 simultaneous connections per Worker limits).
  for (let i = 0; i < due.length; i += 6) {
    const batch = due.slice(i, i + 6);
    const results = await Promise.all(batch.map((url) => checkOne(url, states.get(url), nowMs)));
    batch.forEach((url, j) => {
      const state = states.get(url) || {};
      const r = results[j];
      const errors = r.outcome === "error" ? (state.errors || 0) + 1 : 0;
      const delayMin = adaptiveDelayMinutes({
        changed: r.outcome === "changed",
        consecutiveErrors: errors,
        lastChangedMs: r.outcome === "changed" ? nowMs : (state.last_changed || null),
        retryAfterSeconds: r.retryAfterSeconds,
      }, nowMs);
      const fields = {
        etag: r.etag,
        last_modified: r.last_modified,
        last_checked: nowMs,
        last_changed: r.outcome === "changed" ? nowMs : (state.last_changed ?? null),
        // Validator-bearing Tier-0 unchanged sources re-check next minute.
        next_poll: r.outcome === "unchanged" && isTier0(url) && r.has_validators ? nowMs + 60000 : nowMs + delayMin * 60000,
        errors,
        requests: (state.requests || 0) + 1,
        not_modified: (state.not_modified || 0) + (r.outcome === "unchanged" ? 1 : 0),
        changes: (state.changes || 0) + (r.outcome === "changed" ? 1 : 0),
        has_validators: r.has_validators,
      };
      statements.push(upsertStatement(env, url, fields));
      if (r.outcome === "changed") changed.push(url);
    });
  }
  if (statements.length) await env.DB.batch(statements);
  return changed;
}

// ---------------------------------------------------------------------------
// Model-registry monitoring (HF trending + OpenRouter catalogs)
// ---------------------------------------------------------------------------

async function monitorModels(env, nowMs) {
  const queued = [];
  try {
    const hfRes = await fetch("https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit=100", { headers: { "User-Agent": "techbrief-dispatch-worker" } });
    if (hfRes.ok) {
      const models = await hfRes.json();
      const ids = (Array.isArray(models) ? models : []).map((m) => m.id).filter(Boolean);
      const prevRaw = await getMeta(env, "hf_trending_ids");
      if (prevRaw) {
        const prev = new Set(JSON.parse(prevRaw));
        if (ids.some((id) => !prev.has(id))) queued.push("huggingface");
      }
      await setMeta(env, "hf_trending_ids", JSON.stringify(ids));
    }
  } catch (err) {
    console.error(`hf_monitor_failed: ${err.message}`);
  }
  try {
    const orRes = await fetch("https://openrouter.ai/api/v1/models", { headers: { "User-Agent": "techbrief-dispatch-worker" } });
    if (orRes.ok) {
      const payload = await orRes.json();
      const ids = ((payload && payload.data) || []).map((m) => m.id).filter(Boolean);
      const prevRaw = await getMeta(env, "or_catalog_ids");
      if (prevRaw) {
        const prev = new Set(JSON.parse(prevRaw));
        if (ids.some((id) => !prev.has(id))) queued.push("openrouter");
      }
      await setMeta(env, "or_catalog_ids", JSON.stringify(ids));
    }
  } catch (err) {
    console.error(`or_monitor_failed: ${err.message}`);
  }
  return queued;
}

// ---------------------------------------------------------------------------
// GitHub dispatch (coalesced; pending changes persisted in D1 meta)
// ---------------------------------------------------------------------------

function packSourcesInput(sources, maxLen = 900) {
  const packed = [];
  let length = 0;
  for (const raw of sources || []) {
    const item = String(raw || "").trim();
    if (!item) continue;
    const added = packed.length ? item.length + 1 : item.length;
    if (length + added > maxLen) break;
    packed.push(item);
    length += added;
  }
  return packed.join(",");
}

async function dispatchWorkflow(cfg, sources, publishRegular) {
  const url = `${GH_API}/repos/${cfg.repo}/actions/workflows/${cfg.workflow}/dispatches`;
  const res = await fetch(url, {
    method: "POST",
    headers: { ...ghHeaders(cfg.token), "Content-Type": "application/json" },
    body: JSON.stringify({
      ref: cfg.ref,
      inputs: {
        sources: packSourcesInput(sources, 900),
        auto_post: "default",
        publish_regular: publishRegular ? "true" : "false",
      },
    }),
  });
  if (res.status === 204) return { ok: true };
  const body = await res.text();
  return { ok: false, status: res.status, body: body.slice(0, 300) };
}

async function flushPending(env, cfg, nowMs, { forceRegular = false } = {}) {
  const pendingRaw = await getMeta(env, "pending_changed");
  const pending = pendingRaw ? JSON.parse(pendingRaw) : [];
  const pendingSince = Number((await getMeta(env, "pending_since")) || nowMs);
  const lastDispatch = Number((await getMeta(env, "last_dispatch_at")) || 0);
  const lastRegular = Number((await getMeta(env, "last_regular_at")) || 0);
  const regularDue = forceRegular || nowMs - lastRegular >= REGULAR_DIGEST_MS;
  if (!pending.length && !regularDue) return { dispatched: false, reason: "nothing_pending" };
  if (pending.length && nowMs - lastDispatch < DISPATCH_COALESCE_MS && !regularDue) {
    return { dispatched: false, reason: "coalescing" };
  }
  const result = await dispatchWorkflow(cfg, pending, regularDue);
  if (!result.ok) {
    if (result.status === 401 || result.status === 403) {
      console.error(`TOKEN_REJECTED: GitHub returned ${result.status} — ${result.body}`);
    } else {
      console.error(`dispatch_failed: HTTP ${result.status}: ${result.body}`);
    }
    return { dispatched: false, reason: `dispatch_failed_${result.status}` };
  }
  await env.DB.batch([
    env.DB.prepare(`INSERT INTO dispatch_log(intended_at, dispatched_at, changed_count, mode) VALUES(?, ?, ?, ?)`).bind(pendingSince, nowMs, pending.length, regularDue ? "regular" : "breaking"),
    env.DB.prepare(`INSERT INTO meta(key, value) VALUES('pending_changed', '[]') ON CONFLICT(key) DO UPDATE SET value = excluded.value`),
    env.DB.prepare(`INSERT INTO meta(key, value) VALUES('last_dispatch_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value`).bind(String(nowMs)),
    ...(regularDue ? [env.DB.prepare(`INSERT INTO meta(key, value) VALUES('last_regular_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value`).bind(String(nowMs))] : []),
  ]);
  console.log(`dispatched: ${cfg.workflow} sources=${pending.length} regular=${regularDue}`);
  return { dispatched: true, sources: pending.length, regular: regularDue };
}

async function queuePending(env, items, nowMs) {
  if (!items.length) return;
  const raw = await getMeta(env, "pending_changed");
  const pending = new Set(raw ? JSON.parse(raw) : []);
  const before = pending.size;
  for (const item of items) pending.add(item);
  if (pending.size === before) return;
  const existingSince = await getMeta(env, "pending_since");
  await env.DB.batch([
    env.DB.prepare(`INSERT INTO meta(key, value) VALUES('pending_changed', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value`).bind(JSON.stringify([...pending])),
    ...(existingSince ? [] : [env.DB.prepare(`INSERT INTO meta(key, value) VALUES('pending_since', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value`).bind(String(nowMs))]),
  ]);
}

// Legacy fallback (no D1 bound yet): stale-check dispatch, rate-limited by
// GitHub's recent-runs list. Replaced automatically once DB is bound.
async function legacyDispatchIfStale(env, cfg, source) {
  try {
    const url = `${GH_API}/repos/${cfg.repo}/actions/workflows/${cfg.workflow}/runs?per_page=3`;
    const res = await fetch(url, { headers: ghHeaders(cfg.token) });
    if (res.ok) {
      const data = await res.json();
      const latest = data.workflow_runs?.[0];
      if (latest) {
        const ageMinutes = (Date.now() - Date.parse(latest.created_at)) / 60000;
        if (ageMinutes < 4) {
          console.log(`skip: run #${latest.run_number} started ${ageMinutes.toFixed(1)}m ago`);
          return { ok: true, skipped: true };
        }
      }
    }
  } catch (err) {
    console.error(`skip_check_failed: ${err.message} — dispatching anyway`);
  }
  const result = await dispatchWorkflow(cfg, [], false);
  return result.ok ? { ok: true, dispatched: true, source } : { ok: false, reason: `dispatch_failed_${result.status}` };
}

async function runDetection(env, cfg, nowMs) {
  await ensureSchema(env.DB);
  const changed = await checkFeeds(env, cfg, nowMs);
  if (changed.length) {
    const existingSince = await getMeta(env, "pending_since");
    if (!existingSince) await setMeta(env, "pending_since", String(nowMs));
    await queuePending(env, changed, nowMs);
    console.log(`changed: ${changed.length} source(s)`);
  }
  return flushPending(env, cfg, nowMs);
}

function json(body, status = 200) {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export const _internals = {
  isTier0,
  parseRetryAfterSeconds,
  adaptiveDelayMinutes,
  TIER0_MARKERS,
};

export default {
  async scheduled(event, env, ctx) {
    const cfg = config(env);
    if (!cfg.token) {
      console.error("TOKEN_NOT_SET: GITHUB_TOKEN secret is missing on this Worker");
      return;
    }
    const nowMs = event.scheduledTime || Date.now();
    if (!env.DB) {
      ctx.waitUntil(legacyDispatchIfStale(env, cfg, "cron-legacy"));
      return;
    }
    if (typeof event.cron === "string" && event.cron.includes("*/5")) {
      ctx.waitUntil((async () => {
        await ensureSchema(env.DB);
        const queued = await monitorModels(env, nowMs);
        if (queued.length) await queuePending(env, queued, nowMs);
        await flushPending(env, cfg, nowMs);
      })());
      return;
    }
    ctx.waitUntil(runDetection(env, cfg, nowMs));
  },

  async fetch(request, env) {
    const cfg = config(env);
    const url = new URL(request.url);
    if (url.pathname === "/health") {
      let pendingCount = null;
      let lastDispatch = null;
      if (env.DB) {
        try {
          pendingCount = JSON.parse((await getMeta(env, "pending_changed")) || "[]").length;
          lastDispatch = await getMeta(env, "last_dispatch_at");
        } catch { /* health stays best-effort */ }
      }
      return json({
        ok: true,
        service: "techbrief-dispatch",
        time: new Date().toISOString(),
        token_configured: Boolean(cfg.token),
        db_configured: cfg.hasDb,
        workflow: cfg.workflow,
        pending_changed: pendingCount,
        last_dispatch_at: lastDispatch ? new Date(Number(lastDispatch)).toISOString() : null,
      });
    }
    if (url.pathname === "/dispatch" && request.method === "POST") {
      const auth = request.headers.get("Authorization") || "";
      if (!cfg.token || auth !== `Bearer ${cfg.token}`) {
        return json({ error: "unauthorized — send the same token as Authorization: Bearer ..." }, 401);
      }
      if (!env.DB) {
        const result = await legacyDispatchIfStale(env, cfg, "manual");
        return json(result, result.ok ? 200 : 502);
      }
      await ensureSchema(env.DB);
      const result = await flushPending(env, cfg, Date.now(), { forceRegular: true });
      return json(result, result.ok === false && result.reason?.startsWith("dispatch_failed") ? 502 : 200);
    }
    return json({
      service: "techbrief-dispatch",
      description: "Cloudflare Cron change-detector → GitHub discover workflow dispatch bridge for The Tech Brief.",
      endpoints: {
        "GET /health": "liveness, token/DB configured flags, pending dispatch count",
        "POST /dispatch": "force a regular digest dispatch now; Authorization: Bearer <GITHUB_TOKEN>",
      },
    });
  },
};
