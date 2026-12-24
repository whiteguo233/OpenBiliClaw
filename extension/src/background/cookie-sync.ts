/**
 * OpenBiliClaw — browser cookie auto-sync.
 *
 * Reads the user's live bilibili.com / douyin.com cookies via
 * chrome.cookies.getAll() and POSTs them to the local backend so the user
 * does not have to do the F12 → Network → copy → paste dance. Triggers:
 *
 *   - on extension install / update
 *   - on browser startup
 *   - whenever chrome.cookies.onChanged fires for a relevant site cookie
 *     (debounced per platform, so a login that touches many cookies = 1
 *     sync round and doesn't re-POST the other platforms)
 *   - hourly fallback alarm per platform, in case onChanged misses
 *     something (per-platform so one site's retry cadence never clobbers
 *     another's)
 *
 * Backend endpoints: POST /api/bilibili/cookie validates against Bilibili
 * nav before persisting; POST /api/sources/dy/cookie stores the browser
 * Douyin cookie for direct discovery smoke / recall; POST /api/sources/x/cookie
 * stores the browser X (Twitter) cookie for server-side cookie-replay discovery;
 * POST /api/sources/reddit/cookie stores the browser Reddit cookie in rdt-cli's
 * credential store for command-backed Reddit discovery; POST
 * /api/sources/tiktok/credential stores the browser TikTok cookie via the
 * unified credential write gate (structural check + passport-beat live probe)
 * for the optional search-unlock login (guest identity works without it);
 * POST
 * /api/sources/xhs/login-state reports only whether xhs's web_session login
 * cookie exists; POST /api/sources/zhihu/login-state does the same for Zhihu's
 * z_c0 login cookie. Linux.do follows the same boolean-only channel for its
 * authenticated `_t` cookie; the content executor separately confirms identity
 * through `/session/current.json` before collecting personal scopes. V2EX
 * reports only whether the A2 cookie name exists.
 * None of these login-state endpoints receives raw cookie values.
 */

// .ts extension: see service-worker.ts for the node:test resolver rationale.
import { apiUrl } from "../shared/backend-endpoint.ts";
import { authenticatedFetch } from "../shared/auth.ts";

// Per-platform alarms: each site's retry cadence is independent, so a
// douyin/x success can no longer reset a pending bilibili quick-retry back
// to the hourly interval (and vice versa).
const BILI_COOKIE_SYNC_ALARM = "openbiliclaw-cookie-sync-bili";
const DY_COOKIE_SYNC_ALARM = "openbiliclaw-cookie-sync-dy";
const X_COOKIE_SYNC_ALARM = "openbiliclaw-cookie-sync-x";
const REDDIT_COOKIE_SYNC_ALARM = "openbiliclaw-cookie-sync-reddit";
const TIKTOK_COOKIE_SYNC_ALARM = "openbiliclaw-cookie-sync-tiktok";
const XHS_LOGIN_STATE_SYNC_ALARM = "openbiliclaw-cookie-sync-xhs";
const ZHIHU_LOGIN_STATE_SYNC_ALARM = "openbiliclaw-cookie-sync-zhihu";
const LINUXDO_LOGIN_STATE_SYNC_ALARM = "openbiliclaw-cookie-sync-linuxdo";
const V2EX_LOGIN_STATE_SYNC_ALARM = "openbiliclaw-cookie-sync-v2ex";
const INSTAGRAM_LOGIN_STATE_SYNC_ALARM = "openbiliclaw-cookie-sync-instagram";
const WEIBO_LOGIN_STATE_SYNC_ALARM = "openbiliclaw-cookie-sync-weibo";
// Pre-split shared alarm. chrome.alarms persist across extension updates,
// so an old install can still fire this name once after upgrading.
const LEGACY_COOKIE_SYNC_ALARM = "openbiliclaw-cookie-sync";
const COOKIE_SYNC_DEBOUNCE_MS = 2_000;
const COOKIE_SYNC_REFRESH_MINUTES = 60;
// HTTP-level failures (5xx, timeout, backend down): retry quickly.
const COOKIE_SYNC_RETRY_MINUTES = 1;
// Backend reachable but B站 validation network-failed (proxy / DNS):
// retry every 5 min — usually clears once user's network calms down,
// but don't hammer either.
const COOKIE_SYNC_VALIDATION_NETWORK_RETRY_MINUTES = 5;
// Backend says cookie itself is invalid / expired: only the user's
// next bilibili.com login fixes this. Quiet hourly retry as
// belt-and-braces in case the cookie was edited externally.
const COOKIE_SYNC_COOKIE_INVALID_RETRY_MINUTES = 60;

/** Critical cookie names — without these, the backend can't call B 站 API. */
const REQUIRED_COOKIE_NAMES = ["SESSDATA", "bili_jct", "DedeUserID"];
// Douyin's Web APIs are soft-failure heavy: bad / incomplete cookies
// often still get HTTP 200 with empty data. Modern logged-in jars do not
// always expose msToken, so we accept any session / passport signal and
// still send the full header because ttwid / odin / device cookies help.
const DOUYIN_AUTH_SIGNAL_COOKIE_NAMES = [
  "msToken",
  "sessionid",
  "sessionid_ss",
  "sid_guard",
  "sid_tt",
  "uid_tt",
  "uid_tt_ss",
  "passport_assist_user",
  "passport_mfa_token",
  "passport_csrf_token",
  "odin_tt",
];
const IMPORTANT_DOUYIN_COOKIE_NAMES = [
  "msToken",
  "ttwid",
  "sessionid",
  "sid_guard",
  "sid_tt",
  "uid_tt",
  "passport_csrf_token",
  "passport_auth_status",
  "odin_tt",
];
// X (Twitter) server-side cookie replay needs BOTH the session token
// (auth_token) and the CSRF token (ct0). Without either, twitter-cli calls
// 401 immediately, so we don't bother pushing partial jars to the backend.
const REQUIRED_X_COOKIE_NAMES = ["auth_token", "ct0"];
const REQUIRED_REDDIT_COOKIE_NAMES = ["reddit_session"];
// TikTok login jars: the sessionid family is the account signal (guest jars
// carry only ttwid / msToken, which must never count as a login — the
// backend's structural gate uses exactly this family). The full jar is sent
// because msToken / ttwid / device cookies help the web API session.
const TIKTOK_AUTH_COOKIE_NAMES = ["sessionid", "sessionid_ss", "sid_tt"];
// Cookie churn worth a re-sync: the session family plus the identity cookies
// the web API backend reads back from its jar.
const IMPORTANT_TIKTOK_COOKIE_NAMES = [
  "sessionid",
  "sessionid_ss",
  "sid_tt",
  "sid_guard",
  "uid_tt",
  "uid_tt_ss",
  "msToken",
  "ttwid",
];
const XHS_LOGIN_COOKIE_NAME = "web_session";
const ZHIHU_LOGIN_COOKIE_NAME = "z_c0";
const LINUXDO_LOGIN_COOKIE_NAME = "_t";
const V2EX_LOGIN_COOKIE_NAME = "A2";
const INSTAGRAM_LOGIN_COOKIE_NAME = "sessionid";
// SUB is also issued to anonymous visitors and therefore is never sufficient
// evidence of a logged-in account.  Require the account session pair instead.
const WEIBO_LOGIN_COOKIE_NAMES = ["SUBP", "ALF"];

type CookieSyncPlatform =
  | "bilibili"
  | "douyin"
  | "x"
  | "reddit"
  | "tiktok"
  | "xhs"
  | "zhihu"
  | "linuxdo"
  | "v2ex"
  | "instagram"
  | "weibo";

const debounceTimers: Partial<Record<CookieSyncPlatform, ReturnType<typeof setTimeout>>> = {};
let cookieSyncStarted = false;
let cookieChangeListenerRegistered = false;

function getChromeApi(): typeof chrome | null {
  if (typeof chrome === "undefined") {
    return null;
  }
  return chrome;
}

function scheduleCookieSyncAlarm(alarmName: string, minutes: number): void {
  const chromeApi = getChromeApi();
  if (!chromeApi?.alarms?.create) return;
  chromeApi.alarms.create(alarmName, {
    delayInMinutes: minutes,
    periodInMinutes: minutes,
  });
}

function scheduleHourlyCookieSync(alarmName: string, ifMissingOnly = false): void {
  const chromeApi = getChromeApi();
  if (!chromeApi?.alarms?.create) return;
  if (ifMissingOnly && typeof chromeApi.alarms.get === "function") {
    void Promise.resolve(chromeApi.alarms.get(alarmName))
      .then((existing) => {
        if (!existing) {
          chromeApi.alarms.create(alarmName, {
            periodInMinutes: COOKIE_SYNC_REFRESH_MINUTES,
          });
        }
      })
      .catch(() => {
        chromeApi.alarms.create(alarmName, {
          periodInMinutes: COOKIE_SYNC_REFRESH_MINUTES,
        });
      });
    return;
  }
  chromeApi.alarms.create(alarmName, {
    periodInMinutes: COOKIE_SYNC_REFRESH_MINUTES,
  });
}

/**
 * Safari's ``cookies.getAll`` domain filter historically matches the exact
 * domain rather than all subdomains the way Chrome/Firefox do. Because the
 * login cookies we need live on ``.bilibili.com`` / ``.douyin.com`` (the
 * bare registrable domain with a leading dot, not the current host), relying
 * on the domain filter can silently miss every session cookie on Safari.
 *
 * To keep one code path across browsers we read the full accessible jar
 * with ``getAll({})`` and filter in JS with the same "domain or subdomain"
 * rule Chrome documents. If a browser rejects the unfiltered call, fall
 * back to one domain-filtered call per site so the sync still works.
 * Safari can also expose an empty default store while the real login jar
 * lives in another store, so Safari builds may probe each store for required
 * cookies. Stores are never merged, and ambiguous complete jars are skipped.
 */
function stripLeadingDot(domain: string): string {
  return domain.startsWith(".") ? domain.slice(1) : domain;
}

export function cookieDomainMatchesSite(cookieDomain: string, siteDomain: string): boolean {
  const normalizedCookieDomain = stripLeadingDot(cookieDomain.toLowerCase());
  const normalizedSiteDomain = stripLeadingDot(siteDomain.toLowerCase());
  return (
    normalizedCookieDomain === normalizedSiteDomain ||
    normalizedCookieDomain.endsWith(`.${normalizedSiteDomain}`)
  );
}

function filterCookiesForDomains(
  cookies: chrome.cookies.Cookie[],
  siteDomains: string[],
): chrome.cookies.Cookie[] {
  return cookies.filter(
    (cookie) =>
      !cookie.domain ||
      siteDomains.some((siteDomain) =>
        cookieDomainMatchesSite(cookie.domain || "", siteDomain),
      ),
  );
}

function hasRequiredCookieNames(
  cookies: chrome.cookies.Cookie[],
  requiredNames: readonly string[],
  matchMode: "all" | "any" = "all",
): boolean {
  if (requiredNames.length === 0) {
    return cookies.length > 0;
  }
  const have = new Set(cookies.map((cookie) => cookie.name));
  return matchMode === "any"
    ? requiredNames.some((required) => have.has(required))
    : requiredNames.every((required) => have.has(required));
}

declare const __OBC_BROWSER_TARGET__: string | undefined;

function isSafariBuild(): boolean {
  return typeof __OBC_BROWSER_TARGET__ !== "undefined" && __OBC_BROWSER_TARGET__ === "safari";
}

async function readCookiesFromStore(
  chromeApi: typeof chrome,
  siteDomains: string[],
  storeId?: string,
): Promise<chrome.cookies.Cookie[]> {
  const storeQuery: chrome.cookies.GetAllDetails = storeId === undefined ? {} : { storeId };
  try {
    const allCookies = await chromeApi.cookies.getAll(storeQuery);
    const filtered = filterCookiesForDomains(allCookies, siteDomains);
    if (filtered.length > 0) {
      return filtered;
    }
  } catch {
    // Fall through to domain-filtered queries.
  }
  // Defensive fallback for engines/mocks that reject or return empty on unfiltered getAll.
  const merged = new Map<string, chrome.cookies.Cookie>();
  for (const siteDomain of siteDomains) {
    try {
      const cookies = await chromeApi.cookies.getAll({
        ...storeQuery,
        domain: siteDomain,
      });
      for (const cookie of cookies) {
        merged.set(`${cookie.domain}|${cookie.name}|${cookie.path}`, cookie);
      }
    } catch {
      // Ignore a single failed domain filter and try the remaining sites.
    }
  }
  return filterCookiesForDomains([...merged.values()], siteDomains);
}

async function readCookiesForDomains(
  siteDomains: string[],
  requiredCookieNames: readonly string[] = [],
  matchMode: "all" | "any" = "all",
): Promise<chrome.cookies.Cookie[]> {
  const chromeApi = getChromeApi();
  if (!chromeApi?.cookies?.getAll) {
    return [];
  }

  const defaultCookies = await readCookiesFromStore(chromeApi, siteDomains);
  if (
    hasRequiredCookieNames(defaultCookies, requiredCookieNames, matchMode) ||
    !isSafariBuild() ||
    !chromeApi.cookies.getAllCookieStores
  ) {
    return defaultCookies;
  }

  let stores: chrome.cookies.CookieStore[];
  try {
    stores = await chromeApi.cookies.getAllCookieStores();
  } catch {
    return defaultCookies;
  }
  let completeStoreCookies: chrome.cookies.Cookie[] | null = null;
  for (const store of stores) {
    const storeCookies = await readCookiesFromStore(chromeApi, siteDomains, store.id);
    if (!hasRequiredCookieNames(storeCookies, requiredCookieNames, matchMode)) {
      continue;
    }
    if (completeStoreCookies) {
      console.debug(
        `[openbiliclaw] cookie sync skipped for ${siteDomains.join(",")}; multiple complete Safari cookie stores`,
      );
      return defaultCookies;
    }
    completeStoreCookies = storeCookies;
  }
  return completeStoreCookies ?? defaultCookies;
}

/**
 * Read all bilibili.com cookies and return them as a single Cookie
 * header value (`SESSDATA=...; bili_jct=...; DedeUserID=...`).
 *
 * Returns null when the user isn't logged in (i.e. one of the
 * required cookies is missing). We deliberately do NOT push partial
 * cookies — the backend would fail validation and we'd send a useless
 * round trip.
 */
export async function readBilibiliCookieHeader(): Promise<string | null> {
  const cookies = await readCookiesForDomains(["bilibili.com"], REQUIRED_COOKIE_NAMES);
  const missing = REQUIRED_COOKIE_NAMES.filter(
    (required) => !cookies.some((cookie) => cookie.name === required),
  );
  if (missing.length > 0) {
    console.debug(`[openbiliclaw] Bilibili cookie sync skipped; missing: ${missing.join(", ")}`);
    return null;
  }
  // Render in the standard Cookie-header form. Order doesn't matter
  // to the B 站 API but we keep it stable for log readability.
  return cookies
    .map((c) => `${c.name}=${c.value}`)
    .join("; ");
}

/**
 * Read all douyin.com cookies and return them as a Cookie header.
 *
 * We do not attempt to prove login here. Douyin frequently returns
 * HTTP 200 + empty data for soft anti-bot / logged-out states, so the
 * backend persists the browser cookie and discovery smoke is the source
 * of truth for whether the current jar can actually fetch candidates.
 */
export async function readDouyinCookieHeader(): Promise<string | null> {
  const cookies = (
    await readCookiesForDomains(["douyin.com"], DOUYIN_AUTH_SIGNAL_COOKIE_NAMES, "any")
  ).filter((cookie) => cookie.name && cookie.value);
  const have = new Set(cookies.map((c) => c.name));
  if (!DOUYIN_AUTH_SIGNAL_COOKIE_NAMES.some((name) => have.has(name))) {
    return null;
  }
  return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
}

/**
 * Read all x.com cookies and return them as a Cookie header.
 *
 * Returns null unless BOTH `auth_token` and `ct0` are present — those are
 * the two cookies twitter-cli needs to authenticate server-side. We send
 * the full header (guest_id etc help with anti-bot) but gate on the two
 * required names so we never push a useless logged-out jar.
 */
export async function readXCookieHeader(): Promise<string | null> {
  const cookies = (await readCookiesForDomains(["x.com"], REQUIRED_X_COOKIE_NAMES)).filter(
    (cookie) => cookie.name && cookie.value,
  );
  const have = new Set(cookies.map((c) => c.name));
  for (const required of REQUIRED_X_COOKIE_NAMES) {
    if (!have.has(required)) {
      return null;
    }
  }
  return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
}

/**
 * Read all reddit.com cookies and return them as a Cookie header.
 *
 * rdt-cli only requires `reddit_session` for read authenticated requests, but
 * we send the full jar so later rdt capabilities (modhash / write-only paths)
 * can use whatever the browser already has.
 */
export async function readRedditCookieHeader(): Promise<string | null> {
  const cookies = (
    await readCookiesForDomains(["reddit.com"], REQUIRED_REDDIT_COOKIE_NAMES)
  ).filter((cookie) => cookie.name && cookie.value);
  const have = new Set(cookies.map((c) => c.name));
  for (const required of REQUIRED_REDDIT_COOKIE_NAMES) {
    if (!have.has(required)) {
      return null;
    }
  }
  return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
}

/**
 * Return whether the user is logged into xiaohongshu.com.
 *
 * XHS uses `web_session` as the logged-in session cookie. Device / guest
 * cookies such as `a1` and `webId` are deliberately ignored because they are
 * present when logged out.
 */
export async function readXhsLoginState(): Promise<boolean> {
  const cookies = await readCookiesForDomains(["xiaohongshu.com"], [XHS_LOGIN_COOKIE_NAME]);
  return cookies.some(
    (cookie) => cookie.name === XHS_LOGIN_COOKIE_NAME && String(cookie.value || "").trim() !== "",
  );
}

/**
 * Return whether the user is logged into zhihu.com.
 *
 * Zhihu's `z_c0` is the authenticated session token. Guest cookies such as
 * `_xsrf` and `d_c0` are deliberately ignored because they exist for logged-out
 * visitors too.
 */
export async function readZhihuLoginState(): Promise<boolean> {
  const cookies = await readCookiesForDomains(["zhihu.com"], [ZHIHU_LOGIN_COOKIE_NAME]);
  return cookies.some(
    (cookie) => cookie.name === ZHIHU_LOGIN_COOKIE_NAME && String(cookie.value || "").trim() !== "",
  );
}

/** Return whether linux.do has the authenticated `_t` cookie. */
export async function readLinuxdoLoginState(): Promise<boolean> {
  const cookies = await readCookiesForDomains(["linux.do"], [LINUXDO_LOGIN_COOKIE_NAME]);
  return cookies.some(
    (cookie) => cookie.name === LINUXDO_LOGIN_COOKIE_NAME && String(cookie.value || "").trim() !== "",
  );
}

/** Return whether the V2EX session-cookie name is present without reading its value. */
export async function readV2EXLoginState(): Promise<boolean> {
  const cookies = await readCookiesForDomains(["v2ex.com"], [V2EX_LOGIN_COOKIE_NAME]);
  return cookies.some((cookie) => cookie.name === V2EX_LOGIN_COOKIE_NAME);
}

/** Return only whether Instagram's authenticated session cookie exists without reading its value. */
export async function readInstagramLoginState(): Promise<boolean> {
  const cookies = await readCookiesForDomains(["instagram.com"], [INSTAGRAM_LOGIN_COOKIE_NAME]);
  return cookies.some((cookie) => cookie.name === INSTAGRAM_LOGIN_COOKIE_NAME);
}

/** Return whether Weibo has an account session, excluding anonymous SUB. */
export async function readWeiboLoginState(): Promise<boolean> {
  const cookies = (
    await readCookiesForDomains(["weibo.com", "weibo.cn"], WEIBO_LOGIN_COOKIE_NAMES)
  ).filter((cookie) => String(cookie.value || "").trim() !== "");
  const names = new Set(cookies.map((cookie) => cookie.name));
  return WEIBO_LOGIN_COOKIE_NAMES.every((name) => names.has(name));
}

/**
 * POST the current cookie to the backend if and only if the user is
 * actually logged in. Returns whether the sync round-tripped okay.
 *
 * Errors (network, 4xx, validation) are swallowed and logged so a flaky
 * backend never breaks the rest of the extension. The next debounce
 * tick or hourly alarm will retry.
 */
export async function syncBilibiliCookieToBackend(
  source: string = "extension",
): Promise<boolean> {
  const cookieHeader = await readBilibiliCookieHeader();
  if (!cookieHeader) {
    // User isn't logged in — don't pester the backend.
    return false;
  }
  try {
    const response = await authenticatedFetch(await apiUrl("/bilibili/cookie"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        cookie: cookieHeader,
        source,
        validate_with_bilibili: true,
      }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] cookie sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(BILI_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as {
      ok: boolean;
      authenticated: boolean;
      username?: string;
      error_code?: string;
      message?: string;
    };
    if (result.ok && result.authenticated) {
      console.log(
        `[openbiliclaw] cookie synced via ${source}` +
          (result.username ? ` (logged in as ${result.username})` : ""),
      );
      scheduleHourlyCookieSync(BILI_COOKIE_SYNC_ALARM);
      return true;
    }
    // Backend returned 200 but rejected the cookie. Use error_code to
    // pick a smart retry interval: validation network errors clear
    // quickly, but expired cookies need a real bilibili.com re-login
    // to fix.
    const errorCode = String(result.error_code || "").toLowerCase();
    const message = String(result.message || "");
    if (errorCode === "validation_network") {
      console.warn(
        `[openbiliclaw] cookie validation network-failed (${source}): ${message} — retry in ${COOKIE_SYNC_VALIDATION_NETWORK_RETRY_MINUTES}min`,
      );
      scheduleCookieSyncAlarm(BILI_COOKIE_SYNC_ALARM, COOKIE_SYNC_VALIDATION_NETWORK_RETRY_MINUTES);
    } else if (errorCode === "cookie_invalid") {
      console.warn(
        `[openbiliclaw] cookie invalid / expired (${source}): ${message} — waiting for next bilibili.com login (or hourly retry)`,
      );
      scheduleCookieSyncAlarm(BILI_COOKIE_SYNC_ALARM, COOKIE_SYNC_COOKIE_INVALID_RETRY_MINUTES);
    } else {
      // Unknown / legacy backend without error_code — fall back to a
      // moderate 5-min retry so we don't sit on a 1-hour gap by accident.
      console.warn(
        `[openbiliclaw] cookie sync rejected (${source}): code=${errorCode || "(unset)"} message=${message} — retry in 5min`,
      );
      scheduleCookieSyncAlarm(BILI_COOKIE_SYNC_ALARM, COOKIE_SYNC_VALIDATION_NETWORK_RETRY_MINUTES);
    }
    return false;
  } catch (err) {
    // Backend not running, network blocked, etc — silent retry on next tick.
    console.warn("[openbiliclaw] cookie sync failed:", err);
    scheduleCookieSyncAlarm(BILI_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

export async function syncDouyinCookieToBackend(
  source: string = "extension",
): Promise<boolean> {
  const cookieHeader = await readDouyinCookieHeader();
  if (!cookieHeader) {
    return false;
  }
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/dy/cookie"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        cookie: cookieHeader,
        source,
      }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] douyin cookie sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(DY_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as {
      ok: boolean;
      has_cookie: boolean;
      error_code?: string;
      message?: string;
    };
    if (result.ok && result.has_cookie) {
      console.log(`[openbiliclaw] douyin cookie synced via ${source}`);
      scheduleHourlyCookieSync(DY_COOKIE_SYNC_ALARM);
      return true;
    }
    const message = String(result.message || "");
    console.warn(`[openbiliclaw] douyin cookie sync rejected (${source}): ${message}`);
    scheduleCookieSyncAlarm(DY_COOKIE_SYNC_ALARM, COOKIE_SYNC_VALIDATION_NETWORK_RETRY_MINUTES);
    return false;
  } catch (err) {
    console.warn("[openbiliclaw] douyin cookie sync failed:", err);
    scheduleCookieSyncAlarm(DY_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

export async function syncXCookieToBackend(
  source: string = "extension",
): Promise<boolean> {
  const cookieHeader = await readXCookieHeader();
  if (!cookieHeader) {
    // Not logged into x.com (or missing auth_token / ct0) — nothing to send.
    return false;
  }
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/x/cookie"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        cookie: cookieHeader,
        source,
      }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] x cookie sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(X_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as {
      ok: boolean;
      has_cookie: boolean;
      error_code?: string;
      message?: string;
    };
    if (result.ok && result.has_cookie) {
      console.log(`[openbiliclaw] x cookie synced via ${source}`);
      scheduleHourlyCookieSync(X_COOKIE_SYNC_ALARM);
      return true;
    }
    const message = String(result.message || "");
    console.warn(`[openbiliclaw] x cookie sync rejected (${source}): ${message}`);
    scheduleCookieSyncAlarm(X_COOKIE_SYNC_ALARM, COOKIE_SYNC_VALIDATION_NETWORK_RETRY_MINUTES);
    return false;
  } catch (err) {
    console.warn("[openbiliclaw] x cookie sync failed:", err);
    scheduleCookieSyncAlarm(X_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

export async function syncRedditCookieToBackend(
  source: string = "extension",
): Promise<boolean> {
  const cookieHeader = await readRedditCookieHeader();
  if (!cookieHeader) {
    return false;
  }
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/reddit/cookie"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        cookie: cookieHeader,
        source,
      }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] reddit cookie sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(REDDIT_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as {
      ok: boolean;
      has_cookie: boolean;
      error_code?: string;
      message?: string;
    };
    if (result.ok && result.has_cookie) {
      console.log(`[openbiliclaw] reddit cookie synced via ${source}`);
      scheduleHourlyCookieSync(REDDIT_COOKIE_SYNC_ALARM);
      return true;
    }
    const message = String(result.message || "");
    console.warn(`[openbiliclaw] reddit cookie sync rejected (${source}): ${message}`);
    scheduleCookieSyncAlarm(REDDIT_COOKIE_SYNC_ALARM, COOKIE_SYNC_VALIDATION_NETWORK_RETRY_MINUTES);
    return false;
  } catch (err) {
    console.warn("[openbiliclaw] reddit cookie sync failed:", err);
    scheduleCookieSyncAlarm(REDDIT_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

/**
 * Read all tiktok.com cookies and return them as a Cookie header.
 *
 * Gates on the sessionid family: guest jars (ttwid / msToken only) are NOT
 * a login and are never pushed — most users have no TikTok login at all,
 * and guest identity discovery works fine without one. The full jar is sent
 * once a session cookie exists.
 */
export async function readTiktokCookieHeader(): Promise<string | null> {
  const cookies = (
    await readCookiesForDomains(["tiktok.com"], TIKTOK_AUTH_COOKIE_NAMES, "any")
  ).filter((cookie) => cookie.name && cookie.value);
  const have = new Set(cookies.map((c) => c.name));
  if (!TIKTOK_AUTH_COOKIE_NAMES.some((name) => have.has(name))) {
    return null;
  }
  return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
}

/**
 * POST the current TikTok cookie through the unified credential write gate
 * (structural check + passport-beat live probe server-side). Silent when
 * logged out: guest identity is a complete mode, so a missing cookie is
 * never an error and never nags. Logout (session cookie removed) also
 * resolves to a quiet no-op — the same shape as douyin; the stored cookie
 * is left for the probe / next sync to re-judge, since no endpoint may
 * erase a credential.
 */
export async function syncTiktokCookieToBackend(
  source: string = "extension",
): Promise<boolean> {
  const cookieHeader = await readTiktokCookieHeader();
  if (!cookieHeader) {
    return false;
  }
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/tiktok/credential"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        value: cookieHeader,
        source,
      }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] tiktok cookie sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(TIKTOK_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as {
      accepted: boolean;
      error_code?: string;
      message?: string;
    };
    if (result.accepted) {
      console.log(`[openbiliclaw] tiktok cookie synced via ${source}`);
      scheduleHourlyCookieSync(TIKTOK_COOKIE_SYNC_ALARM);
      return true;
    }
    const errorCode = String(result.error_code || "").toLowerCase();
    const message = String(result.message || "");
    if (errorCode === "cookie_invalid") {
      // The passport probe refused the jar — only a real tiktok.com
      // re-login fixes this, so wait quietly.
      console.warn(
        `[openbiliclaw] tiktok cookie invalid / expired (${source}): ${message} — waiting for next tiktok.com login (or hourly retry)`,
      );
      scheduleCookieSyncAlarm(TIKTOK_COOKIE_SYNC_ALARM, COOKIE_SYNC_COOKIE_INVALID_RETRY_MINUTES);
    } else {
      // validation_network / unknown: usually clears on its own.
      console.warn(`[openbiliclaw] tiktok cookie sync rejected (${source}): ${message}`);
      scheduleCookieSyncAlarm(TIKTOK_COOKIE_SYNC_ALARM, COOKIE_SYNC_VALIDATION_NETWORK_RETRY_MINUTES);
    }
    return false;
  } catch (err) {
    console.warn("[openbiliclaw] tiktok cookie sync failed:", err);
    scheduleCookieSyncAlarm(TIKTOK_COOKIE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

export async function syncXhsLoginStateToBackend(
  source: string = "extension",
): Promise<boolean> {
  const loggedIn = await readXhsLoginState();
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/xhs/login-state"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ logged_in: loggedIn }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] xhs login-state sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(XHS_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as {
      ok: boolean;
      logged_in: boolean;
      updated_at?: string;
      message?: string;
    };
    if (result.ok) {
      console.log(
        `[openbiliclaw] xhs login-state synced via ${source}` +
          ` (${result.logged_in ? "logged in" : "logged out"})`,
      );
      scheduleHourlyCookieSync(XHS_LOGIN_STATE_SYNC_ALARM);
      return true;
    }
    const message = String(result.message || "");
    console.warn(`[openbiliclaw] xhs login-state sync rejected (${source}): ${message}`);
    scheduleCookieSyncAlarm(XHS_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  } catch (err) {
    console.warn("[openbiliclaw] xhs login-state sync failed:", err);
    scheduleCookieSyncAlarm(XHS_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

export async function syncZhihuLoginStateToBackend(
  source: string = "extension",
): Promise<boolean> {
  const loggedIn = await readZhihuLoginState();
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/zhihu/login-state"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ logged_in: loggedIn }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] zhihu login-state sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(ZHIHU_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as {
      ok: boolean;
      logged_in: boolean;
      updated_at?: string;
      message?: string;
    };
    if (result.ok) {
      console.log(
        `[openbiliclaw] zhihu login-state synced via ${source}` +
          ` (${result.logged_in ? "logged in" : "logged out"})`,
      );
      scheduleHourlyCookieSync(ZHIHU_LOGIN_STATE_SYNC_ALARM);
      return true;
    }
    const message = String(result.message || "");
    console.warn(`[openbiliclaw] zhihu login-state sync rejected (${source}): ${message}`);
    scheduleCookieSyncAlarm(ZHIHU_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  } catch (err) {
    console.warn("[openbiliclaw] zhihu login-state sync failed:", err);
    scheduleCookieSyncAlarm(ZHIHU_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

export async function syncLinuxdoLoginStateToBackend(
  source: string = "extension",
): Promise<boolean> {
  const loggedIn = await readLinuxdoLoginState();
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/linuxdo/login-state"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ logged_in: loggedIn }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] linuxdo login-state sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(LINUXDO_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as {
      ok: boolean;
      logged_in: boolean;
      message?: string;
    };
    if (result.ok) {
      console.log(
        `[openbiliclaw] linuxdo login-state synced via ${source}` +
          ` (${result.logged_in ? "logged in" : "logged out"})`,
      );
      scheduleHourlyCookieSync(LINUXDO_LOGIN_STATE_SYNC_ALARM);
      return true;
    }
    console.warn(
      `[openbiliclaw] linuxdo login-state sync rejected (${source}): ${String(result.message || "")}`,
    );
    scheduleCookieSyncAlarm(LINUXDO_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  } catch (err) {
    console.warn("[openbiliclaw] linuxdo login-state sync failed:", err);
    scheduleCookieSyncAlarm(LINUXDO_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

export async function syncV2EXLoginStateToBackend(
  source: string = "extension",
): Promise<boolean> {
  const loggedIn = await readV2EXLoginState();
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/v2ex/credential"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: "login_state", value: loggedIn, source }),
    });
    if (!response.ok) {
      console.warn(`[openbiliclaw] v2ex login-state sync HTTP ${response.status}`);
      scheduleCookieSyncAlarm(V2EX_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as { accepted: boolean; message?: string };
    if (result.accepted) {
      console.log(
        `[openbiliclaw] v2ex login-state synced via ${source}` +
          ` (${loggedIn ? "logged in" : "logged out"})`,
      );
      scheduleHourlyCookieSync(V2EX_LOGIN_STATE_SYNC_ALARM);
      return true;
    }
    scheduleCookieSyncAlarm(V2EX_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  } catch (err) {
    console.warn("[openbiliclaw] v2ex login-state sync failed:", err);
    scheduleCookieSyncAlarm(V2EX_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

type InstagramSourceSyncState = "enabled" | "disabled" | "unavailable";

async function getInstagramSourceSyncState(): Promise<InstagramSourceSyncState> {
  const chromeApi = getChromeApi();
  try {
    if (chromeApi?.permissions?.contains) {
      const granted = await chromeApi.permissions.contains({
        origins: ["https://*.instagram.com/*"],
      });
      if (!granted) return "disabled";
    }
    const response = await authenticatedFetch(await apiUrl("/config"), {
      method: "GET",
      cache: "no-store",
    });
    if (!response.ok) return "unavailable";
    const config = await response.json() as {
      sources?: { instagram?: { enabled?: boolean } };
    };
    const enabled = config.sources?.instagram?.enabled;
    if (enabled === true) return "enabled";
    if (enabled === false) return "disabled";
    return "unavailable";
  } catch {
    // Fail closed: a disabled/unreachable source must not trigger cookie reads.
    return "unavailable";
  }
}

/** Probe opt-in readiness without accessing Instagram's browser cookies. */
export async function isInstagramSourceSyncEnabled(): Promise<boolean> {
  return (await getInstagramSourceSyncState()) === "enabled";
}

export async function syncInstagramLoginStateToBackend(
  source: string = "extension",
  bypassEnabledGate = false,
): Promise<boolean> {
  if (!bypassEnabledGate) {
    const state = await getInstagramSourceSyncState();
    if (state === "unavailable") {
      // A backend that starts after this worker must receive the readiness
      // heartbeat without waiting an hour or requiring another cookie change.
      scheduleCookieSyncAlarm(INSTAGRAM_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    if (state === "disabled") {
      scheduleHourlyCookieSync(INSTAGRAM_LOGIN_STATE_SYNC_ALARM);
      return true;
    }
  }
  const loggedIn = await readInstagramLoginState();
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/instagram/credential"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: "login_state", value: loggedIn, source }),
    });
    if (!response.ok) {
      scheduleCookieSyncAlarm(INSTAGRAM_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as { accepted?: boolean };
    if (result.accepted) {
      scheduleHourlyCookieSync(INSTAGRAM_LOGIN_STATE_SYNC_ALARM);
      return true;
    }
  } catch {
    // The alarm below keeps readiness eventually consistent with the browser.
  }
  scheduleCookieSyncAlarm(INSTAGRAM_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
  return false;
}

export async function syncWeiboLoginStateToBackend(
  source: string = "extension",
): Promise<boolean> {
  const loggedIn = await readWeiboLoginState();
  try {
    const response = await authenticatedFetch(await apiUrl("/sources/weibo/credential"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: "login_state", value: loggedIn, source }),
    });
    if (!response.ok) {
      scheduleCookieSyncAlarm(WEIBO_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
      return false;
    }
    const result = (await response.json()) as { accepted?: boolean };
    if (result.accepted) {
      scheduleHourlyCookieSync(WEIBO_LOGIN_STATE_SYNC_ALARM);
      return true;
    }
    scheduleCookieSyncAlarm(WEIBO_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  } catch {
    scheduleCookieSyncAlarm(WEIBO_LOGIN_STATE_SYNC_ALARM, COOKIE_SYNC_RETRY_MINUTES);
    return false;
  }
}

/**
 * Handle backend runtime-stream events that explicitly ask the extension
 * to push the current site cookie now.
 */
export function handleCookieSyncRuntimeEvent(event: Record<string, unknown>): boolean {
  const eventType = String(event.type ?? "");
  if (eventType === "bilibili_cookie_sync_requested") {
    void syncBilibiliCookieToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "douyin_cookie_sync_requested") {
    void syncDouyinCookieToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "x_cookie_sync_requested") {
    void syncXCookieToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "reddit_cookie_sync_requested") {
    void syncRedditCookieToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "tiktok_cookie_sync_requested") {
    void syncTiktokCookieToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "xhs_login_state_sync_requested") {
    void syncXhsLoginStateToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "zhihu_login_state_sync_requested") {
    void syncZhihuLoginStateToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "linuxdo_login_state_sync_requested") {
    void syncLinuxdoLoginStateToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "v2ex_login_state_sync_requested") {
    void syncV2EXLoginStateToBackend("runtime-stream-request");
    return true;
  }
  if (eventType === "instagram_login_state_sync_requested") {
    // Guided init is an explicit user flow and may request readiness before
    // the source enable flag has been committed; automatic heartbeats remain gated.
    void syncInstagramLoginStateToBackend("runtime-stream-request", true);
    return true;
  }
  if (eventType === "weibo_login_state_sync_requested") {
    void syncWeiboLoginStateToBackend("runtime-stream-request");
    return true;
  }
  return false;
}

/**
 * Debounced per-platform sync. A login on bilibili.com fires onChanged for
 * every cookie individually — without debouncing we'd POST 6-10 times per
 * second-long login. Debounce timers are per platform so a bilibili login
 * doesn't trigger pointless douyin / x re-POSTs (and vice versa).
 */
function scheduleCookieSync(platform: CookieSyncPlatform, source: string): void {
  const existing = debounceTimers[platform];
  if (existing !== undefined) {
    clearTimeout(existing);
  }
  debounceTimers[platform] = setTimeout(() => {
    delete debounceTimers[platform];
    if (platform === "bilibili") {
      void syncBilibiliCookieToBackend(source);
    } else if (platform === "douyin") {
      void syncDouyinCookieToBackend(source);
    } else if (platform === "x") {
      void syncXCookieToBackend(source);
    } else if (platform === "reddit") {
      void syncRedditCookieToBackend(source);
    } else if (platform === "tiktok") {
      void syncTiktokCookieToBackend(source);
    } else if (platform === "xhs") {
      void syncXhsLoginStateToBackend(source);
    } else if (platform === "zhihu") {
      void syncZhihuLoginStateToBackend(source);
    } else if (platform === "linuxdo") {
      void syncLinuxdoLoginStateToBackend(source);
    } else if (platform === "v2ex") {
      void syncV2EXLoginStateToBackend(source);
    } else if (platform === "instagram") {
      void syncInstagramLoginStateToBackend(source);
    } else {
      void syncWeiboLoginStateToBackend(source);
    }
  }, COOKIE_SYNC_DEBOUNCE_MS);
}

/**
 * Synchronously register chrome.cookies.onChanged at MV3 service worker top
 * level so login/logout events wake a sleeping worker. Idempotent.
 */
export function registerCookieChangeListener(): void {
  const chromeApi = getChromeApi();
  if (!chromeApi?.cookies?.onChanged) return;
  if (cookieChangeListenerRegistered) return;
  cookieChangeListenerRegistered = true;

  chromeApi.cookies.onChanged.addListener((changeInfo) => {
    const domain = (changeInfo.cookie.domain || "").toLowerCase();
    if (cookieDomainMatchesSite(domain, "bilibili.com")) {
      if (!REQUIRED_COOKIE_NAMES.includes(changeInfo.cookie.name)) {
        // Many bilibili.com cookies churn for tracking. Only the
        // session-bearing ones matter for our use case.
        return;
      }
      scheduleCookieSync("bilibili", changeInfo.removed ? "logout" : "cookies-onchange");
      return;
    }
    if (cookieDomainMatchesSite(domain, "douyin.com")) {
      if (!IMPORTANT_DOUYIN_COOKIE_NAMES.includes(changeInfo.cookie.name)) {
        return;
      }
      scheduleCookieSync("douyin", changeInfo.removed ? "douyin-logout" : "douyin-cookies-onchange");
      return;
    }
    if (cookieDomainMatchesSite(domain, "x.com")) {
      if (!REQUIRED_X_COOKIE_NAMES.includes(changeInfo.cookie.name)) {
        // x.com sets dozens of analytics cookies; only auth_token / ct0
        // moving means a login / logout / token refresh worth syncing.
        return;
      }
      scheduleCookieSync("x", changeInfo.removed ? "x-logout" : "x-cookies-onchange");
      return;
    }
    if (cookieDomainMatchesSite(domain, "reddit.com")) {
      if (!REQUIRED_REDDIT_COOKIE_NAMES.includes(changeInfo.cookie.name)) {
        return;
      }
      scheduleCookieSync(
        "reddit",
        changeInfo.removed ? "reddit-logout" : "reddit-cookies-onchange",
      );
      return;
    }
    if (cookieDomainMatchesSite(domain, "tiktok.com")) {
      if (!IMPORTANT_TIKTOK_COOKIE_NAMES.includes(changeInfo.cookie.name)) {
        return;
      }
      scheduleCookieSync(
        "tiktok",
        changeInfo.removed ? "tiktok-logout" : "tiktok-cookies-onchange",
      );
      return;
    }
    if (cookieDomainMatchesSite(domain, "xiaohongshu.com")) {
      if (changeInfo.cookie.name !== XHS_LOGIN_COOKIE_NAME) {
        return;
      }
      scheduleCookieSync("xhs", changeInfo.removed ? "xhs-logout" : "xhs-cookies-onchange");
      return;
    }
    if (cookieDomainMatchesSite(domain, "zhihu.com")) {
      if (changeInfo.cookie.name !== ZHIHU_LOGIN_COOKIE_NAME) {
        return;
      }
      scheduleCookieSync("zhihu", changeInfo.removed ? "zhihu-logout" : "zhihu-cookies-onchange");
      return;
    }
    if (cookieDomainMatchesSite(domain, "linux.do")) {
      if (changeInfo.cookie.name !== LINUXDO_LOGIN_COOKIE_NAME) return;
      scheduleCookieSync(
        "linuxdo",
        changeInfo.removed ? "linuxdo-logout" : "linuxdo-cookies-onchange",
      );
      return;
    }
    if (cookieDomainMatchesSite(domain, "v2ex.com")) {
      if (changeInfo.cookie.name !== V2EX_LOGIN_COOKIE_NAME) {
        return;
      }
      scheduleCookieSync("v2ex", changeInfo.removed ? "v2ex-logout" : "v2ex-cookies-onchange");
      return;
    }
    if (cookieDomainMatchesSite(domain, "instagram.com")) {
      if (changeInfo.cookie.name !== INSTAGRAM_LOGIN_COOKIE_NAME) return;
      scheduleCookieSync(
        "instagram",
        changeInfo.removed ? "instagram-logout" : "instagram-cookies-onchange",
      );
      return;
    }
    if (
      cookieDomainMatchesSite(domain, "weibo.com") ||
      cookieDomainMatchesSite(domain, "weibo.cn")
    ) {
      if (!WEIBO_LOGIN_COOKIE_NAMES.includes(changeInfo.cookie.name)) return;
      scheduleCookieSync("weibo", changeInfo.removed ? "weibo-logout" : "weibo-cookies-onchange");
    }
  });
}

/**
 * Wire up the listeners. Idempotent — safe to call from both
 * onInstalled and onStartup.
 */
export function startCookieSync(): void {
  const chromeApi = getChromeApi();
  if (!chromeApi?.cookies?.onChanged) {
    // Service worker without the cookies permission — silently no-op.
    return;
  }
  registerCookieChangeListener();
  if (cookieSyncStarted) {
    return;
  }
  cookieSyncStarted = true;

  // The pre-split shared alarm may still be persisted from an older
  // extension version — drop it so only the per-platform alarms fire.
  chromeApi.alarms?.clear?.(LEGACY_COOKIE_SYNC_ALARM);

  // Initial best-effort sync. The user might have been logged in before
  // installing the extension; this catches that case.
  void syncBilibiliCookieToBackend("startup");
  void syncDouyinCookieToBackend("startup");
  void syncXCookieToBackend("startup");
  void syncRedditCookieToBackend("startup");
  void syncTiktokCookieToBackend("startup");
  void syncXhsLoginStateToBackend("startup");
  void syncZhihuLoginStateToBackend("startup");
  void syncLinuxdoLoginStateToBackend("startup");
  void syncV2EXLoginStateToBackend("startup");
  void syncInstagramLoginStateToBackend("startup");
  void syncWeiboLoginStateToBackend("startup");

  // Hourly belt-and-braces refresh in case onChanged drops events while
  // the service worker is unloaded. Only create missing alarms so cold wakes
  // do not reset active retry/hourly timers.
  scheduleHourlyCookieSync(BILI_COOKIE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(DY_COOKIE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(X_COOKIE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(REDDIT_COOKIE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(TIKTOK_COOKIE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(XHS_LOGIN_STATE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(ZHIHU_LOGIN_STATE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(LINUXDO_LOGIN_STATE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(V2EX_LOGIN_STATE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(INSTAGRAM_LOGIN_STATE_SYNC_ALARM, true);
  scheduleHourlyCookieSync(WEIBO_LOGIN_STATE_SYNC_ALARM, true);
}

/**
 * Hook into the existing chrome.alarms.onAlarm dispatcher in the
 * service worker. Returns true when the alarm name matched and was
 * handled here.
 */
export function handleCookieSyncAlarm(alarmName: string): boolean {
  if (alarmName === BILI_COOKIE_SYNC_ALARM) {
    void syncBilibiliCookieToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === DY_COOKIE_SYNC_ALARM) {
    void syncDouyinCookieToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === X_COOKIE_SYNC_ALARM) {
    void syncXCookieToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === REDDIT_COOKIE_SYNC_ALARM) {
    void syncRedditCookieToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === TIKTOK_COOKIE_SYNC_ALARM) {
    void syncTiktokCookieToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === XHS_LOGIN_STATE_SYNC_ALARM) {
    void syncXhsLoginStateToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === ZHIHU_LOGIN_STATE_SYNC_ALARM) {
    void syncZhihuLoginStateToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === LINUXDO_LOGIN_STATE_SYNC_ALARM) {
    void syncLinuxdoLoginStateToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === V2EX_LOGIN_STATE_SYNC_ALARM) {
    void syncV2EXLoginStateToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === INSTAGRAM_LOGIN_STATE_SYNC_ALARM) {
    void syncInstagramLoginStateToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === WEIBO_LOGIN_STATE_SYNC_ALARM) {
    void syncWeiboLoginStateToBackend("hourly-alarm");
    return true;
  }
  if (alarmName === LEGACY_COOKIE_SYNC_ALARM) {
    // One last full round for an alarm persisted by an older version; each
    // sync re-registers its own per-platform alarm on success/failure and
    // startCookieSync clears this name on the next worker start.
    void syncBilibiliCookieToBackend("hourly-alarm");
    void syncDouyinCookieToBackend("hourly-alarm");
    void syncXCookieToBackend("hourly-alarm");
    void syncRedditCookieToBackend("hourly-alarm");
    void syncXhsLoginStateToBackend("hourly-alarm");
    void syncZhihuLoginStateToBackend("hourly-alarm");
    void syncLinuxdoLoginStateToBackend("hourly-alarm");
    void syncV2EXLoginStateToBackend("hourly-alarm");
    void syncInstagramLoginStateToBackend("hourly-alarm");
    void syncWeiboLoginStateToBackend("hourly-alarm");
    return true;
  }
  return false;
}
