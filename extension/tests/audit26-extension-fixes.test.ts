import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import test from "node:test";

import { ensurePeriodicAlarm } from "../src/background/alarms.ts";
import {
  dispatcherMutexHolder,
  releaseDispatcherMutex,
  tryAcquireDispatcherMutex,
} from "../src/background/dispatcher-mutex.ts";
import { ensureLinuxdoTaskRecovery, resetLinuxdoTaskRuntimeForTest } from "../src/background/linuxdo-task-dispatcher.ts";
import { isValidDouyinBootstrapMessage } from "../src/content/dy/task-executor.ts";
import { scriptsForHostname } from "../src/content/safari-page-injector.ts";
import { installFetchTap, installXhrTap } from "../src/main/dy-fetch-tap.ts";
import { parseXMutation } from "../src/main/x-graphql-tap.ts";
import { __resetAuthForTests, ensureSession } from "../src/shared/auth.ts";
import { __resetBackendEndpointForTests } from "../src/shared/backend-endpoint.ts";
import { isTaskTabUrl } from "../src/shared/task-tab.ts";
import { __resetTokenStoreForTests, loadSession } from "../src/shared/token-store.ts";
import { verifyManifestPlatformAlignment } from "../scripts/verify-build-assets.mjs";
import { normalizeSavedItemInput, startInit, streamChatTurn } from "../popup/popup-api.js";
import { buildContentUrl, sanitizeExternalUrl } from "../popup/popup-helpers.js";
import {
  createSavedSyncTaskTracker,
  createSavedTaskCoordinator,
} from "../popup/popup-saved-sync.js";
import { createRuntimeStreamClient } from "../popup/popup-stream.js";
import {
  __resetPopupDeviceAuthForTests,
  ensurePopupSession,
  readPopupSessionToken,
} from "../popup/popup-device-auth.js";

function walkTsFiles(dir: string): string[] {
  const results: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    const info = statSync(full);
    if (info.isDirectory()) {
      results.push(...walkTsFiles(full));
    } else if (entry.endsWith(".ts")) {
      results.push(full);
    }
  }
  return results;
}

// ---------------------------------------------------------------------------
// Static guards: forbid MV3 async onMessage listeners, unbound originalFetch,
// and inline 6-minute mutex copies.
// ---------------------------------------------------------------------------

test("static guard: extension/src never registers an async chrome.runtime.onMessage listener", () => {
  const srcRoot = resolve("src");
  const violations: string[] = [];
  const asyncOnMessagePattern = /onMessage\.addListener\s*\(\s*async\b/;
  for (const file of walkTsFiles(srcRoot)) {
    const content = readFileSync(file, "utf8");
    if (asyncOnMessagePattern.test(content)) {
      violations.push(file);
    }
  }
  assert.deepEqual(
    violations,
    [],
    `Found async onMessage.addListener in: ${violations.join(", ")}`,
  );
});

test("static guard: extension/src never calls unbound originalFetch(", () => {
  const srcRoot = resolve("src");
  const violations: string[] = [];
  const unboundFetchPattern = /\boriginalFetch\s*\(/;
  for (const file of walkTsFiles(srcRoot)) {
    const content = readFileSync(file, "utf8");
    if (unboundFetchPattern.test(content)) {
      violations.push(file);
    }
  }
  assert.deepEqual(
    violations,
    [],
    `Found strict-mode unbound originalFetch( in: ${violations.join(", ")}`,
  );
});

test("static guard: all background dispatchers share dispatcher-mutex.ts (no inline 6m mutex)", () => {
  const bgRoot = resolve("src", "background");
  const violations: string[] = [];
  for (const file of walkTsFiles(bgRoot)) {
    if (file.endsWith("dispatcher-mutex.ts")) continue;
    const content = readFileSync(file, "utf8");
    if (/function\s+tryAcquireDispatcherMutex\b/.test(content) || /_MUTEX_STALE_MS\s*=\s*6\s*\*/.test(content)) {
      violations.push(file);
    }
  }
  assert.deepEqual(
    violations,
    [],
    `Found inline dispatcher mutex copy in: ${violations.join(", ")}`,
  );
});

// ---------------------------------------------------------------------------
// P0-18 + dy-fetch-tap P1: strict-mode `this` binding, non-blocking fetch,
// XHR responseType="json" and no duplicate listeners on XHR reuse.
// ---------------------------------------------------------------------------

test("P0-18: dy-fetch-tap binds `this === target` when calling native fetch and never blocks response", async () => {
  let observedThis: unknown = null;
  let releaseBody!: () => void;
  const bodyGate = new Promise<void>((resolve) => { releaseBody = resolve; });

  const stream = new ReadableStream<Uint8Array>({
    async start(controller) {
      await bodyGate;
      controller.enqueue(
        new TextEncoder().encode(JSON.stringify({ aweme_list: [{ aweme_id: "strict-1", desc: "ok" }] })),
      );
      controller.close();
    },
  });

  const fakeWindow = {
    fetch(this: unknown) {
      "use strict";
      observedThis = this;
      if (this !== fakeWindow) {
        throw new TypeError("Failed to execute 'fetch' on 'Window': Illegal invocation");
      }
      return Promise.resolve(new Response(stream, { status: 200 }));
    },
  } as unknown as Window;

  const captured: unknown[] = [];
  installFetchTap(fakeWindow, (items) => captured.push(...items));

  // Fetch must resolve immediately without waiting for the streaming body to finish.
  const resp = await fakeWindow.fetch("https://www.douyin.com/aweme/v1/web/aweme/favorite/?count=18");
  assert.equal(observedThis, fakeWindow);
  assert.equal(resp.status, 200);
  assert.equal(captured.length, 0, "tap must not block fetch() waiting for body completion");

  releaseBody();
  await resp.text();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(captured.length, 1);
});

test("dy-fetch-tap installXhrTap reads responseType='json' and does not duplicate listeners on XHR reuse", () => {
  const calls: unknown[] = [];
  class FakeXhr extends EventTarget {
    readyState = 0;
    status = 200;
    responseType = "";
    response: unknown = null;
    responseText = "";
    open(): void {}
  }
  const fakeWindow = { XMLHttpRequest: FakeXhr } as unknown as Window;
  installXhrTap(fakeWindow, (items) => calls.push(...items));

  const xhr = new FakeXhr();
  xhr.open("GET", "https://www.douyin.com/aweme/v1/web/aweme/favorite/?count=18");
  xhr.responseType = "json";
  xhr.response = { aweme_list: [{ aweme_id: "xhr-json-1", desc: "json mode" }] };
  xhr.readyState = 4;
  xhr.dispatchEvent(new Event("readystatechange"));
  assert.equal(calls.length, 1);

  // Reuse the same XHR instance — must emit only 1 more event, not 2 stacked events.
  xhr.open("GET", "https://www.douyin.com/aweme/v1/web/aweme/favorite/?count=18");
  xhr.response = { aweme_list: [{ aweme_id: "xhr-json-2", desc: "reused" }] };
  xhr.readyState = 4;
  xhr.dispatchEvent(new Event("readystatechange"));
  assert.equal(calls.length, 2);
});

test("dy/task-executor validates event.source and event.origin against window", () => {
  const target = { location: { origin: "https://www.douyin.com" } } as unknown as Window;
  const payload = { type: "OPENBILICLAW_DOUYIN_AWEME_PAGE", scope: "dy_post", items: [] };
  assert.equal(
    isValidDouyinBootstrapMessage({ source: target, origin: "https://www.douyin.com", data: payload } as unknown as MessageEvent, target),
    true,
  );
  assert.equal(
    isValidDouyinBootstrapMessage({ source: {} as Window, origin: "https://www.douyin.com", data: payload } as unknown as MessageEvent, target),
    false,
  );
  assert.equal(
    isValidDouyinBootstrapMessage({ source: target, origin: "https://evil.example", data: payload } as unknown as MessageEvent, target),
    false,
  );
});

// ---------------------------------------------------------------------------
// P0-19: kernel.ts Navigation API + tabs.onUpdated URL push
// ---------------------------------------------------------------------------

test("P0-19: kernel.ts and service-worker.ts wire Navigation API and tabs.onUpdated URL push", () => {
  const kernelSource = readFileSync(resolve("src", "content", "kernel.ts"), "utf8");
  const swSource = readFileSync(resolve("src", "background", "service-worker.ts"), "utf8");
  assert.match(kernelSource, /nav\.addEventListener\("navigate"/);
  assert.match(kernelSource, /OBC_TAB_URL_CHANGED/);
  assert.match(kernelSource, /const handleUrlChange = /);
  assert.match(swSource, /chrome\.tabs\.onUpdated\.addListener/);
  assert.match(swSource, /OBC_TAB_URL_CHANGED/);
  assert.match(swSource, /registerCookieChangeListener\(\)/);
});

// ---------------------------------------------------------------------------
// P1 Background: idempotent alarms, auth 5xx resilience, bounded linuxdo recovery
// ---------------------------------------------------------------------------

test("ensurePeriodicAlarm skips chrome.alarms.create when the alarm already exists", async () => {
  const originalChrome = (globalThis as { chrome?: unknown }).chrome;
  const created: Array<{ name: string; info: unknown }> = [];
  const existing = new Set<string>(["already-running"]);
  (globalThis as { chrome?: unknown }).chrome = {
    alarms: {
      get: async (name: string) => (existing.has(name) ? { name } : undefined),
      create: (name: string, info: unknown) => {
        existing.add(name);
        created.push({ name, info });
      },
    },
  };
  try {
    ensurePeriodicAlarm("already-running", 1);
    ensurePeriodicAlarm("fresh-alarm", 1);
    await new Promise((r) => setTimeout(r, 10));
    assert.deepEqual(created, [{ name: "fresh-alarm", info: { periodInMinutes: 1 } }]);
  } finally {
    (globalThis as { chrome?: unknown }).chrome = originalChrome;
  }
});

test("auth.ts preserves existing valid session on transient 5xx and malformed JSON", async () => {
  const originalChrome = (globalThis as { chrome?: unknown }).chrome;
  const values: Record<string, unknown> = {
    obc_extension_device_key: "dev-key",
    obc_auth_session: { token: "still-good", expires_at: Date.now() / 1000 + 300 },
  };
  (globalThis as { chrome?: unknown }).chrome = {
    storage: {
      local: {
        get(keys: string | string[], cb: (items: Record<string, unknown>) => void) {
          const list = Array.isArray(keys) ? keys : [keys];
          cb(Object.fromEntries(list.filter((k) => k in values).map((k) => [k, values[k]])));
        },
        set(items: Record<string, unknown>, cb: () => void) {
          Object.assign(values, items);
          cb();
        },
        remove(keys: string | string[], cb: () => void) {
          for (const k of Array.isArray(keys) ? keys : [keys]) delete values[k];
          cb();
        },
      },
    },
  };
  __resetTokenStoreForTests();
  __resetAuthForTests();
  __resetBackendEndpointForTests();
  try {
    const token503 = await ensureSession({
      force: true,
      fetchImpl: async () => new Response("upstream down", { status: 503 }),
    });
    assert.equal(token503, null);
    assert.equal((await loadSession())?.token, "still-good", "5xx must not wipe cached session");

    const tokenBadJson = await ensureSession({
      force: true,
      fetchImpl: async () => new Response("<html>bad gateway</html>", { status: 200 }),
    });
    assert.equal(tokenBadJson, null);
    assert.equal((await loadSession())?.token, "still-good", "malformed JSON must not crash or wipe session");
  } finally {
    (globalThis as { chrome?: unknown }).chrome = originalChrome;
    __resetTokenStoreForTests();
    __resetAuthForTests();
    __resetBackendEndpointForTests();
  }
});

test("linuxdo recovery mutex wait is bounded so startup is never deadlocked", async () => {
  const originalChrome = (globalThis as { chrome?: unknown }).chrome;
  (globalThis as { chrome?: unknown }).chrome = {
    storage: {
      session: {
        get: async () => ({ openbiliclaw_linuxdo_task_runner: { task: { id: "t1" } } }),
        set: async () => {},
        remove: async () => {},
      },
    },
  };
  resetLinuxdoTaskRuntimeForTest();
  assert.equal(tryAcquireDispatcherMutex("instagram"), true);
  try {
    const started = Date.now();
    await ensureLinuxdoTaskRecovery({ maxWaitMs: 30 });
    assert.ok(Date.now() - started < 500, "recovery wait must exit after bounded cap");
    assert.equal(dispatcherMutexHolder(), "instagram");
  } finally {
    releaseDispatcherMutex("instagram");
    resetLinuxdoTaskRuntimeForTest();
    (globalThis as { chrome?: unknown }).chrome = originalChrome;
  }
});

// ---------------------------------------------------------------------------
// P1 Safari completeness & manifest alignment
// ---------------------------------------------------------------------------

test("Safari registers Instagram in page injector, task-tab markers, and 3-browser manifest alignment", async () => {
  assert.deepEqual(scriptsForHostname("www.instagram.com"), ["main/instagram-response-tap.js"]);
  assert.equal(isTaskTabUrl("https://www.instagram.com/?openbiliclaw_instagram_task=1"), true);
  await assert.doesNotReject(verifyManifestPlatformAlignment({ root: resolve(".") }));
});

// ---------------------------------------------------------------------------
// P1 x-graphql-tap HTTP status & GraphQL errors
// ---------------------------------------------------------------------------

test("x-graphql-tap rejects non-2xx HTTP status and GraphQL error payloads", () => {
  assert.equal(
    parseXMutation({
      url: "https://x.com/i/api/graphql/abc/FavoriteTweet",
      requestBody: JSON.stringify({ variables: { tweet_id: "123456" } }),
      responseBody: JSON.stringify({ data: {} }),
      responseStatus: 403,
    }),
    null,
  );
  assert.equal(
    parseXMutation({
      url: "https://x.com/i/api/graphql/abc/CreateBookmark",
      requestBody: JSON.stringify({ variables: { tweet_id: "123456" } }),
      responseBody: JSON.stringify({ errors: [{ message: "denied" }] }),
      responseStatus: 200,
    }),
    null,
  );
});

// ---------------------------------------------------------------------------
// P1 Popup contract, XSS, URL whitelist, saved-sync 4xx, stream, device-auth
// ---------------------------------------------------------------------------

test("popup-api: startInit forwards reset_cognition and normalizeSavedItemInput sets non-empty content_type", async () => {
  const originalFetch = globalThis.fetch;
  const originalChrome = (globalThis as { chrome?: unknown }).chrome;
  const bodies: Record<string, unknown>[] = [];
  (globalThis as { chrome?: unknown }).chrome = {
    storage: { local: { get: (_k: unknown, cb: (v: Record<string, unknown>) => void) => cb({}) } },
  };
  __resetBackendEndpointForTests();
  __resetPopupDeviceAuthForTests();
  globalThis.fetch = (async (_url: RequestInfo | URL, init?: RequestInit) => {
    bodies.push(JSON.parse(String(init?.body || "{}")));
    return Response.json({ started: true });
  }) as typeof fetch;
  try {
    await startInit({ force: true, reset_cognition: true });
    assert.equal(bodies[0]?.reset_cognition, true);
    assert.equal(bodies[0]?.force, true);

    assert.equal(normalizeSavedItemInput({ source_platform: "reddit", content_id: "t3_1" }).content_type, "post");
    assert.equal(normalizeSavedItemInput({ source_platform: "xiaohongshu", content_id: "n1" }).content_type, "note");
    assert.equal(normalizeSavedItemInput({ source_platform: "web", content_url: "https://a.example" }).content_type, "item");
  } finally {
    globalThis.fetch = originalFetch;
    (globalThis as { chrome?: unknown }).chrome = originalChrome;
    __resetBackendEndpointForTests();
    __resetPopupDeviceAuthForTests();
  }
});

test("popup-api: streamChatTurn authenticates and throws on SSE error event or premature EOF", async () => {
  await import("../../src/openbiliclaw/web/shared/agent-chat.js");
  const originalFetch = globalThis.fetch;
  const originalChrome = (globalThis as { chrome?: unknown }).chrome;
  const authHeaders: Array<string | null> = [];
  (globalThis as { chrome?: unknown }).chrome = {
    storage: {
      local: {
        get(_keys: unknown, cb: (items: Record<string, unknown>) => void) {
          cb({ obc_auth_session: { token: "popup-tok", expires_at: Date.now() / 1000 + 3600 } });
        },
      },
    },
  };
  __resetBackendEndpointForTests();
  __resetPopupDeviceAuthForTests();

  const makeStream = (text: string) => new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text));
      controller.close();
    },
  });

  try {
    globalThis.fetch = (async (_url: RequestInfo | URL, init?: RequestInit) => {
      authHeaders.push(new Headers(init?.headers).get("authorization"));
      return new Response(makeStream('event: error\ndata: {"error":"boom"}\n\n'), { status: 200 });
    }) as typeof fetch;
    await assert.rejects(streamChatTurn({ turnId: "t-err", message: "hi" }), /boom/);
    assert.equal(authHeaders[0], "Bearer popup-tok");

    globalThis.fetch = (async () =>
      new Response(makeStream('event: content\ndata: {"delta":"partial"}\n\n'), { status: 200 })
    ) as typeof fetch;
    await assert.rejects(streamChatTurn({ turnId: "t-eof", message: "hi" }), /before done/);
  } finally {
    globalThis.fetch = originalFetch;
    (globalThis as { chrome?: unknown }).chrome = originalChrome;
    __resetBackendEndpointForTests();
    __resetPopupDeviceAuthForTests();
  }
});

test("popup-helpers: buildContentUrl and sanitizeExternalUrl block javascript: and data: URLs", () => {
  assert.equal(sanitizeExternalUrl("javascript:alert(1)"), "");
  assert.equal(sanitizeExternalUrl("data:text/html,<script>alert(1)</script>"), "");
  assert.equal(sanitizeExternalUrl("https://example.com/a?x=1"), "https://example.com/a?x=1");
  assert.equal(buildContentUrl({ content_url: "javascript:alert(document.domain)", source_platform: "web" }), "");
  assert.equal(buildContentUrl({ content_url: "https://www.bilibili.com/video/BV1xx411c7mD" }), "https://www.bilibili.com/video/BV1xx411c7mD");
});

test("popup-saved-sync: stops polling on 404 and recover() releases ownership without forging syncing", async () => {
  const scheduled: Array<() => void> = [];
  let abandoned = 0;
  const tracker = createSavedSyncTaskTracker({
    poll: async () => {
      const err = new Error("HTTP 404") as Error & { status?: number };
      err.status = 404;
      throw err;
    },
    schedule: (run: () => void) => { scheduled.push(run); return scheduled.length; },
    cancel: () => {},
  });
  tracker.track({ task_id: "gone-task", items: [{ item_key: "youtube:1", status: "syncing" }] }, {
    onAbandon: () => { abandoned += 1; },
  });
  assert.equal(scheduled.length, 1);
  await scheduled.shift()!();
  assert.equal(abandoned, 1);
  assert.equal(tracker.has("gone-task"), false);
  assert.equal(scheduled.length, 0, "404 must not schedule another 750ms poll");

  const coordinator = createSavedTaskCoordinator({
    tracker,
    fetchTask: async () => {
      const err = new Error("HTTP 404") as Error & { status?: number };
      err.status = 404;
      throw err;
    },
  });
  await coordinator.recover([{ item_key: "youtube:1", sync_status: "syncing", sync_task_id: "gone-2" }]);
  assert.equal(coordinator.owns("youtube:1"), false, "failed recover must release ownership instead of locking button");
  assert.equal(tracker.has("gone-2"), false);
});

test("popup-stream: concurrent connect() calls do not leak sockets and token errors trigger reconnect", async () => {
  const sockets: Array<{ url: string; closed: boolean; close(): void }> = [];
  class FakeWs {
    url: string;
    closed = false;
    constructor(url: string) {
      this.url = url;
      sockets.push(this);
    }
    close() {
      this.closed = true;
    }
  }
  let resolveFirst!: (v: string) => void;
  let resolveSecond!: (v: string) => void;
  let call = 0;
  const client = createRuntimeStreamClient({
    WebSocketImpl: FakeWs,
    resolveBackendUrl: () => new Promise<string>((resolve) => {
      call += 1;
      if (call === 1) resolveFirst = resolve;
      else resolveSecond = resolve;
    }),
    resolveSessionToken: async () => "tok",
    reconnectDelayMs: 10,
  });
  client.connect();
  client.connect();
  resolveSecond("http://127.0.0.1:8420/api");
  await new Promise((r) => setTimeout(r, 5));
  resolveFirst("http://127.0.0.1:8420/api");
  await new Promise((r) => setTimeout(r, 5));
  assert.equal(sockets.length, 1, "stale concurrent connect must not open a second WebSocket");
  client.disconnect();

  // Error thrown by resolveSessionToken must be caught and schedule reconnect.
  let attempts = 0;
  const recovering = createRuntimeStreamClient({
    WebSocketImpl: FakeWs,
    resolveBackendUrl: async () => "http://127.0.0.1:8420/api",
    resolveSessionToken: async () => {
      attempts += 1;
      if (attempts === 1) throw new Error("storage busy");
      return "tok-2";
    },
    reconnectDelayMs: 5,
  });
  recovering.connect();
  await new Promise((r) => setTimeout(r, 30));
  assert.ok(attempts >= 2, "failed resolveSessionToken must schedule reconnect");
  recovering.disconnect();
});

test("popup-device-auth: caller signal abort does not abort shared refreshInFlight and storage.onChanged updates cache", async () => {
  const originalChrome = (globalThis as { chrome?: unknown }).chrome;
  const values: Record<string, unknown> = { obc_extension_device_key: "dev-key" };
  const changeListeners: Array<(changes: Record<string, { newValue?: unknown }>, area: string) => void> = [];
  (globalThis as { chrome?: unknown }).chrome = {
    storage: {
      onChanged: {
        addListener: (fn: (changes: Record<string, { newValue?: unknown }>, area: string) => void) => {
          changeListeners.push(fn);
        },
      },
      local: {
        get(keys: string | string[], cb: (items: Record<string, unknown>) => void) {
          const list = Array.isArray(keys) ? keys : [keys];
          cb(Object.fromEntries(list.filter((k) => k in values).map((k) => [k, values[k]])));
        },
        set(items: Record<string, unknown>, cb: () => void) {
          Object.assign(values, items);
          cb();
        },
        remove(keys: string | string[], cb: () => void) {
          for (const k of Array.isArray(keys) ? keys : [keys]) delete values[k];
          cb();
        },
      },
    },
  };
  __resetPopupDeviceAuthForTests();
  __resetBackendEndpointForTests();

  let releaseFetch!: () => void;
  const gate = new Promise<void>((resolve) => { releaseFetch = resolve; });
  let exchangeAborted = false;
  const fetchImpl = async (_url: string, init?: RequestInit) => {
    init?.signal?.addEventListener("abort", () => { exchangeAborted = true; });
    await gate;
    return Response.json({ ok: true, token: "shared-tok", expires_at: Date.now() / 1000 + 3600 });
  };

  try {
    const caller1 = new AbortController();
    const p1 = ensurePopupSession({ fetchImpl, signal: caller1.signal });
    const p2 = ensurePopupSession({ fetchImpl });
    await new Promise((r) => setTimeout(r, 5));
    caller1.abort(new Error("caller1_timeout"));
    await assert.rejects(p1, /caller1_timeout/);
    assert.equal(exchangeAborted, false, "aborting caller1 must not abort shared refreshInFlight");
    releaseFetch();
    assert.equal(await p2, "shared-tok");

    // Simulate service worker rotating the session in chrome.storage.local.
    for (const listener of changeListeners) {
      listener(
        { obc_auth_session: { newValue: { token: "sw-rotated", expires_at: Date.now() / 1000 + 3600 } } },
        "local",
      );
    }
    assert.equal(await readPopupSessionToken(), "sw-rotated");
  } finally {
    (globalThis as { chrome?: unknown }).chrome = originalChrome;
    __resetPopupDeviceAuthForTests();
    __resetBackendEndpointForTests();
  }
});
