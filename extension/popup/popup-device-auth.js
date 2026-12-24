import { getBackendBaseUrl } from "./popup-backend-config.js";

export const DEVICE_KEY_STORAGE_KEY = "obc_extension_device_key";
export const SESSION_STORAGE_KEY = "obc_auth_session";
const LEGACY_KEYS = ["obc_auth_password", "obc_auth_token"];
const REFRESH_SKEW_SECONDS = 60;
const EXCHANGE_TIMEOUT_MS = 15_000;

let cachedSession = null;
let sessionLoaded = false;
let refreshInFlight = null;
let refreshWaiters = 0;
let refreshController = null;
let lastExchangeError = "invalid_device_key";
let storageChangeListenerRegistered = false;

function ensureStorageChangeListener() {
  if (storageChangeListenerRegistered) return;
  const onChanged = globalThis.chrome?.storage?.onChanged;
  if (typeof onChanged?.addListener !== "function") return;
  storageChangeListenerRegistered = true;
  onChanged.addListener((changes, areaName) => {
    if (areaName !== "local" || !changes) return;
    if (Object.hasOwn(changes, SESSION_STORAGE_KEY)) {
      cachedSession = parseSession(changes[SESSION_STORAGE_KEY]?.newValue);
      sessionLoaded = true;
    } else if (Object.hasOwn(changes, DEVICE_KEY_STORAGE_KEY)) {
      cachedSession = null;
      sessionLoaded = false;
    }
  });
}

function awaitSharedRefresh(promise, controller, signal) {
  if (signal?.aborted) {
    return Promise.reject(signal.reason || new DOMException("Aborted", "AbortError"));
  }
  refreshWaiters += 1;
  let settled = false;
  const releaseWaiter = (aborted, reason) => {
    if (settled) return;
    settled = true;
    refreshWaiters = Math.max(0, refreshWaiters - 1);
    if (aborted && refreshWaiters === 0 && refreshController === controller && !controller.signal.aborted) {
      controller.abort(reason || new DOMException("Aborted", "AbortError"));
    }
  };
  if (!signal) {
    return promise.finally(() => releaseWaiter(false));
  }
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      const reason = signal.reason || new DOMException("Aborted", "AbortError");
      releaseWaiter(true, reason);
      reject(reason);
    };
    signal.addEventListener("abort", onAbort, { once: true });
    promise.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        releaseWaiter(false);
        resolve(value);
      },
      (error) => {
        signal.removeEventListener("abort", onAbort);
        releaseWaiter(false);
        reject(error);
      },
    );
  });
}

function storageLocal() {
  try {
    return globalThis.chrome?.storage?.local ?? null;
  } catch {
    return null;
  }
}

function storageGet(keys) {
  const storage = storageLocal();
  if (!storage?.get) return Promise.resolve({});
  return new Promise((resolve) => {
    try {
      const maybePromise = storage.get(keys, (items) => resolve(items || {}));
      if (maybePromise?.then) maybePromise.then(resolve).catch(() => resolve({}));
    } catch {
      resolve({});
    }
  });
}

function storageSet(items) {
  const storage = storageLocal();
  if (!storage?.set) return Promise.resolve();
  return new Promise((resolve) => {
    try {
      const maybePromise = storage.set(items, () => resolve());
      if (maybePromise?.then) maybePromise.then(resolve).catch(resolve);
    } catch {
      resolve();
    }
  });
}

function storageRemove(keys) {
  const storage = storageLocal();
  if (!storage?.remove) return Promise.resolve();
  return new Promise((resolve) => {
    try {
      const maybePromise = storage.remove(keys, () => resolve());
      if (maybePromise?.then) maybePromise.then(resolve).catch(resolve);
    } catch {
      resolve();
    }
  });
}

function parseSession(value) {
  if (!value || typeof value !== "object") return null;
  const token = typeof value.token === "string" ? value.token.trim() : "";
  const expiresAt = Number(value.expires_at);
  return token && Number.isFinite(expiresAt) && expiresAt > 0
    ? { token, expires_at: expiresAt }
    : null;
}

async function loadSession() {
  ensureStorageChangeListener();
  if (sessionLoaded) return cachedSession;
  const items = await storageGet(SESSION_STORAGE_KEY);
  cachedSession = parseSession(items[SESSION_STORAGE_KEY]);
  sessionLoaded = true;
  return cachedSession;
}

async function saveSession(session) {
  cachedSession = parseSession(session);
  if (!cachedSession) throw new Error("invalid_device_session");
  sessionLoaded = true;
  await storageSet({ [SESSION_STORAGE_KEY]: cachedSession });
}

export async function clearPopupSession() {
  cachedSession = null;
  sessionLoaded = true;
  await storageRemove(SESSION_STORAGE_KEY);
}

export async function readPopupSessionToken() {
  const session = await loadSession();
  return session && session.expires_at > Date.now() / 1000 ? session.token : null;
}

async function exchange(options = {}, keyOverride = "", controller = new AbortController()) {
  ensureStorageChangeListener();
  const items = keyOverride ? {} : await storageGet(DEVICE_KEY_STORAGE_KEY);
  const key = keyOverride || (typeof items[DEVICE_KEY_STORAGE_KEY] === "string"
    ? items[DEVICE_KEY_STORAGE_KEY].trim() : "");
  if (!key) {
    lastExchangeError = "missing_device_key";
    return null;
  }
  const base = await (options.getBaseUrl || getBackendBaseUrl)();
  const doFetch = options.fetchImpl || globalThis.fetch.bind(globalThis);
  const timeoutTimer = globalThis.setTimeout(
    () => controller.abort(new Error("exchange_timeout")),
    EXCHANGE_TIMEOUT_MS,
  );
  let response;
  try {
    response = await doFetch(`${base}/auth/extension-token`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
      signal: controller.signal,
    });
  } catch (error) {
    if (controller.signal.aborted) throw controller.signal.reason || error;
    lastExchangeError = "backend_unreachable";
    return null;
  } finally {
    globalThis.clearTimeout(timeoutTimer);
  }
  if (!response.ok) {
    try {
      const payload = await response.json();
      lastExchangeError = String(payload?.error || "invalid_device_key");
    } catch {
      lastExchangeError = "invalid_device_key";
    }
    if (response.status === 401 || response.status === 403) {
      await clearPopupSession();
    }
    return null;
  }
  let payload;
  try {
    payload = await response.json();
  } catch {
    lastExchangeError = "invalid_device_key";
    return null;
  }
  if (!payload?.ok || !payload?.token || !Number.isFinite(Number(payload?.expires_at))) {
    lastExchangeError = "invalid_device_key";
    await clearPopupSession();
    return null;
  }
  const session = { token: payload.token, expires_at: Number(payload.expires_at) };
  if (keyOverride) {
    cachedSession = session;
    sessionLoaded = true;
    // One storage transaction prevents the service worker from observing a
    // device key without its freshly exchanged session and racing a duplicate
    // exchange in another extension context.
    await storageSet({
      [DEVICE_KEY_STORAGE_KEY]: keyOverride,
      [SESSION_STORAGE_KEY]: session,
    });
  } else {
    await saveSession(session);
  }
  lastExchangeError = "";
  await storageRemove(LEGACY_KEYS);
  return payload.token;
}

export async function ensurePopupSession(options = {}) {
  const session = await loadSession();
  if (!options.force && session && session.expires_at > Date.now() / 1000 + REFRESH_SKEW_SECONDS) {
    return session.token;
  }
  if (options.signal?.aborted) {
    throw options.signal.reason || new DOMException("Aborted", "AbortError");
  }
  if (!refreshInFlight) {
    const controller = new AbortController();
    refreshController = controller;
    const sharedOptions = {
      getBaseUrl: options.getBaseUrl,
      fetchImpl: options.fetchImpl,
    };
    const activePromise = exchange(sharedOptions, "", controller).finally(() => {
      if (refreshInFlight === activePromise) {
        refreshInFlight = null;
        refreshController = null;
      }
    });
    // Prevent unhandled rejection when all waiters abort before exchange settles.
    activePromise.catch(() => {});
    refreshInFlight = activePromise;
  }
  return awaitSharedRefresh(refreshInFlight, refreshController, options.signal);
}

export async function pairDeviceKey(key, options = {}) {
  const normalized = String(key || "").trim();
  if (!normalized) throw new Error("missing_device_key");
  cachedSession = null;
  sessionLoaded = true;
  if (refreshInFlight) await refreshInFlight.catch(() => null);
  const controller = new AbortController();
  refreshController = controller;
  const sharedOptions = {
    getBaseUrl: options.getBaseUrl,
    fetchImpl: options.fetchImpl,
  };
  const activePromise = exchange(sharedOptions, normalized, controller).finally(() => {
    if (refreshInFlight === activePromise) {
      refreshInFlight = null;
      refreshController = null;
    }
  });
  activePromise.catch(() => {});
  refreshInFlight = activePromise;
  const token = await awaitSharedRefresh(activePromise, controller, options.signal);
  if (!token) {
    await storageRemove(DEVICE_KEY_STORAGE_KEY);
    throw new Error(lastExchangeError || "invalid_device_key");
  }
  return token;
}

function withBearer(init, token) {
  const original = init?.headers;
  if (original instanceof Headers) {
    const headers = new Headers(original);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    else headers.delete("Authorization");
    return { ...init, headers };
  }
  const headers = Array.isArray(original)
    ? Object.fromEntries(original)
    : { ...(original || {}) };
  for (const key of Object.keys(headers)) {
    if (key.toLowerCase() === "authorization") delete headers[key];
  }
  if (token) headers.Authorization = `Bearer ${token}`;
  return { ...init, headers };
}

export async function popupAuthenticatedFetch(
  url,
  init = {},
  fetchImpl = globalThis.fetch.bind(globalThis),
  options = {},
) {
  const signal = options.signal || init?.signal;
  const token = Object.hasOwn(options, "sessionToken")
    ? options.sessionToken
    : await ensurePopupSession({ fetchImpl, signal });
  const first = await fetchImpl(url, withBearer(init, token));
  if (first.status !== 401 || !token) return first;
  const current = await readPopupSessionToken();
  const refreshed = current && current !== token
    ? current
    : await ensurePopupSession({ force: true, fetchImpl, signal });
  if (!refreshed) return first;
  return fetchImpl(url, withBearer(init, refreshed));
}

export function __resetPopupDeviceAuthForTests() {
  cachedSession = null;
  sessionLoaded = false;
  refreshInFlight = null;
  refreshWaiters = 0;
  refreshController = null;
  lastExchangeError = "invalid_device_key";
  storageChangeListenerRegistered = false;
}
