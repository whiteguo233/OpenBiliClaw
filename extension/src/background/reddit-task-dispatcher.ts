/**
 * Reddit task dispatcher — background polling for extension-backed tasks.
 */

import type { RedditTaskResult, RedditTaskType } from "../content/reddit/task-executor.ts";
import { REDDIT_TASK_TAB_URL } from "../content/reddit/task-mode.ts";
import { releaseDispatcherMutex, tryAcquireDispatcherMutex } from "./dispatcher-mutex.ts";
import { apiUrl } from "../shared/backend-endpoint.ts";
import { authenticatedFetch } from "../shared/auth.ts";
import { ASSET_PREFIX } from "../shared/asset-prefix.ts";
import { isNativeSaveTask, type NativeSaveResult, type NativeSaveTask } from "../shared/native-save.ts";
import { ensureNativeSaveTaskRecovery, runNativeSaveTask } from "./native-save-task-runner.ts";
import { ensurePeriodicAlarm } from "./alarms.ts";
import { createTaskTab } from "./task-tab.ts";
import { createDiscoveryReceipt } from "./discovery-task-receipt.ts";

const DEFAULT_POLL_INTERVAL_MS = 60_000;
const POLL_ALARM_NAME = "openbiliclaw-reddit-task-poll";
const BASE_TIMEOUT_MS = 45_000;
const PER_INPUT_MS = 25_000;
const MAX_TIMEOUT_MS = 240_000;
const CONTENT_SCRIPT_RETRY_INTERVAL_MS = 250;
const CONTENT_SCRIPT_READY_TIMEOUT_MS = 8_000;

export interface RedditLegacyTask {
  id: string;
  claim_token?: string;
  receiptUrl?: string;
  type: RedditTaskType;
  keywords?: string[];
  max_items_per_keyword?: number;
  source_keyword_ids?: Record<string, number>;
  subreddit?: string;
  subreddits?: string[];
  max_items?: number;
  max_items_per_subreddit?: number;
  related_urls?: string[];
  max_items_per_seed?: number;
  max_items_per_scope?: number;
  fetch_timeout_ms?: number;
}

export type RedditTask = RedditLegacyTask | NativeSaveTask;

export function isValidRedditTask(task: unknown): task is RedditTask {
  if (isNativeSaveTask(task)) {
    return task.platform === "reddit" && task.platform_slug === "reddit";
  }
  if (typeof task !== "object" || task === null) return false;
  const t = task as Record<string, unknown>;
  if (typeof t.id !== "string" || !t.id) return false;
  if (!["search", "hot", "subreddit", "related", "bootstrap_events"].includes(String(t.type))) {
    return false;
  }
  if (t.type === "bootstrap_events") {
    return true;
  }
  if (t.type === "search") {
    return Array.isArray(t.keywords) && t.keywords.length > 0;
  }
  if (t.type === "subreddit") {
    if (t.subreddits !== undefined) {
      return Array.isArray(t.subreddits) && t.subreddits.length > 0;
    }
    return typeof t.subreddit === "string" && t.subreddit.trim().length > 0;
  }
  if (t.type === "related") {
    return Array.isArray(t.related_urls) && t.related_urls.length > 0;
  }
  return true;
}

export function computeRedditTaskTimeoutMs(task: RedditTask): number {
  if (task.type === "native_save") return 240_000;
  let breadth = 1;
  if (task.type === "search") breadth = Math.max(1, task.keywords?.length ?? 1);
  if (task.type === "subreddit") breadth = Math.max(1, task.subreddits?.length ?? 1);
  if (task.type === "related") breadth = Math.max(1, task.related_urls?.length ?? 1);
  if (task.type === "bootstrap_events") breadth = 3;
  return Math.min(Math.max(BASE_TIMEOUT_MS, BASE_TIMEOUT_MS + breadth * PER_INPUT_MS), MAX_TIMEOUT_MS);
}

export function shouldOpenRedditTaskActive(task: RedditTask): boolean {
  return task.type === "bootstrap_events" || task.type === "native_save";
}

let taskInFlight = false;
let taskTabId: number | null = null;
let taskTimeoutId: ReturnType<typeof setTimeout> | null = null;
let messageRetryTimeoutId: ReturnType<typeof setTimeout> | null = null;
let currentTask: RedditLegacyTask | null = null;

async function fetchNextTask(): Promise<RedditTask | null> {
  try {
    const requestUrl = await apiUrl("/sources/reddit/next-task?discovery_lease=true");
    const resp = await authenticatedFetch(requestUrl);
    if (resp.status === 204) return null;
    if (!resp.ok) return null;
    const payload: unknown = await resp.json();
    if (!isValidRedditTask(payload)) return null;
    if (payload.type === "native_save") return payload;
    return {
      ...payload,
      claim_token: typeof payload.claim_token === "string" ? payload.claim_token : undefined,
      receiptUrl: requestUrl.replace(/next-task\?discovery_lease=true$/, "task-result"),
    };
  } catch {
    return null;
  }
}

const receipt = createDiscoveryReceipt("reddit");
let transferInFlight = false;

async function finishTask(result: RedditTaskResult): Promise<void> {
  const task = currentTask;
  if (!task || result.task_id !== task.id || transferInFlight) return;
  transferInFlight = true;
  let delivered = false;
  try {
    delivered = await receipt.deliver({ ...result }, task.claim_token, task.receiptUrl);
  } finally {
    transferInFlight = false;
    if (currentTask === task) cleanupTask();
    if (!delivered) schedulePoll();
  }
}

async function postNativeSaveResult(result: NativeSaveResult, signal?: AbortSignal): Promise<void> {
  const response = await authenticatedFetch(await apiUrl("/sources/reddit/task-result"), {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(result),
    signal,
  });
  if (response.ok !== true) {
    throw new Error(`Reddit native-save result was not acknowledged (HTTP ${response.status})`);
  }
}

function cleanupTask(): void {
  if (taskTimeoutId !== null) {
    clearTimeout(taskTimeoutId);
    taskTimeoutId = null;
  }
  if (messageRetryTimeoutId !== null) {
    clearTimeout(messageRetryTimeoutId);
    messageRetryTimeoutId = null;
  }
  if (taskTabId !== null) {
    try {
      chrome.tabs.remove(taskTabId);
    } catch {
      // Tab may already be closed.
    }
  }
  taskTabId = null;
  currentTask = null;
  taskInFlight = false;
  releaseDispatcherMutex("reddit");
  if (pendingWake) schedulePoll(0);
}

function armTaskTimeout(task: RedditTask): void {
  if (task.type === "native_save") return;
  taskTimeoutId = setTimeout(async () => {
    await finishTask({
      task_id: task.id,
      status: "failed",
      items: [],
      scope_counts: {},
      error: "task_timeout",
    });
  }, computeRedditTaskTimeoutMs(task));
}

function onTabReady(tabId: number, callback: () => void, fallbackMs = 10_000): void {
  let completed = false;
  let fallbackTimer: ReturnType<typeof setTimeout> | null = null;
  const runOnce = (): void => {
    if (completed) return;
    completed = true;
    if (fallbackTimer !== null) clearTimeout(fallbackTimer);
    chrome.tabs.onUpdated.removeListener(listener);
    callback();
  };
  const listener = (updatedId: number, info: { status?: string }): void => {
    if (updatedId === tabId && info.status === "complete") runOnce();
  };
  chrome.tabs.onUpdated.addListener(listener);
  fallbackTimer = setTimeout(runOnce, fallbackMs);
  void chrome.tabs.get(tabId).then((tab) => {
    if (tab.status === "complete") runOnce();
  }).catch(() => {});
}

function scheduleExecuteMessageRetry(task: RedditTask, startedAt: number): void {
  if (messageRetryTimeoutId !== null) clearTimeout(messageRetryTimeoutId);
  messageRetryTimeoutId = setTimeout(() => {
    messageRetryTimeoutId = null;
    sendExecuteMessage(task, startedAt);
  }, CONTENT_SCRIPT_RETRY_INTERVAL_MS);
}

async function injectRedditContentScriptInto(tabId: number): Promise<void> {
  if (typeof chrome === "undefined" || !chrome.scripting?.executeScript) return;
  try {
    await chrome.scripting.executeScript({
      target: { tabId, allFrames: false },
      files: [`${ASSET_PREFIX}content/reddit.js`],
      world: "ISOLATED",
    });
  } catch {
    // Manifest content_scripts normally inject reddit.js. This explicit
    // injection is a best-effort fallback for task tabs that missed it.
  }
}

function sendExecuteMessage(task: RedditTask, startedAt: number = Date.now()): void {
  if (task.type === "native_save") return;
  if (!currentTask || currentTask.id !== task.id || taskTabId === null) return;
  const tabId = taskTabId;
  void (async () => {
    await injectRedditContentScriptInto(tabId);
    if (!currentTask || currentTask.id !== task.id) return;
    await chrome.tabs.sendMessage(tabId, {
      action: "REDDIT_TASK_EXECUTE",
      data: {
        task_id: task.id,
        type: task.type,
        keywords: task.keywords,
        max_items_per_keyword: task.max_items_per_keyword,
        source_keyword_ids: task.source_keyword_ids,
        subreddit: task.subreddit,
        subreddits: task.subreddits,
        max_items: task.max_items,
        max_items_per_subreddit: task.max_items_per_subreddit,
        related_urls: task.related_urls,
        max_items_per_seed: task.max_items_per_seed,
        max_items_per_scope: task.max_items_per_scope,
        fetch_timeout_ms: task.fetch_timeout_ms,
      },
    });
  })().catch(() => {
    if (!currentTask || currentTask.id !== task.id) return;
    if (Date.now() - startedAt < CONTENT_SCRIPT_READY_TIMEOUT_MS) {
      scheduleExecuteMessageRetry(task, startedAt);
      return;
    }
    void finishTask({
      task_id: task.id,
      status: "failed",
      items: [],
      scope_counts: {},
      error: "sendMessage_failed",
    });
    cleanupTask();
  });
}

export async function executeTask(
  task: RedditTask,
  mutexAlreadyHeld = false,
): Promise<boolean> {
  if (task.type === "native_save") {
    if (taskInFlight) return false;
    taskInFlight = true;
    try {
      await runNativeSaveTask(task, "reddit", postNativeSaveResult);
    } finally {
      taskInFlight = false;
    }
    return true;
  }
  if (taskInFlight) return false;
  if (!mutexAlreadyHeld && !tryAcquireDispatcherMutex("reddit")) return false;
  taskInFlight = true;
  currentTask = task;

  let tab: chrome.tabs.Tab;
  try {
    tab = await createTaskTab({
      url: REDDIT_TASK_TAB_URL,
      active: shouldOpenRedditTaskActive(task),
    });
  } catch {
    await finishTask({
      task_id: task.id,
      status: "failed",
      items: [],
      scope_counts: {},
      error: "tab_create_failed",
    });
    return true;
  }

  taskTabId = tab.id ?? null;
  if (taskTabId === null) {
    await finishTask({
      task_id: task.id,
      status: "failed",
      items: [],
      scope_counts: {},
      error: "tab_id_unknown",
    });
    return true;
  }

  armTaskTimeout(task);
  onTabReady(taskTabId, () => sendExecuteMessage(task), 12_000);
  return true;
}

export async function handleRedditTaskResult(
  result: RedditTaskResult,
  senderTabId?: number | null,
): Promise<void> {
  if (senderTabId !== undefined && (senderTabId === null || senderTabId !== taskTabId)) return;
  await finishTask(result);
}

let pendingWake = false;
let pollInFlight = false;
let retryTimer: ReturnType<typeof setTimeout> | null = null;
let retryCount = 0;

function schedulePoll(delay?: number): void {
  if (retryTimer !== null) {
    if (delay !== 0) return;
    clearTimeout(retryTimer);
  }
  const seconds = Math.min(30, 2 ** Math.min(5, retryCount++));
  retryTimer = setTimeout(() => {
    retryTimer = null;
    void pollNextTask().catch(() => schedulePoll());
  }, delay ?? seconds * 1000);
}

async function pollNextTask(): Promise<void> {
  pendingWake = true;
  if (pollInFlight || taskInFlight || transferInFlight) return;
  if (retryTimer !== null) {
    clearTimeout(retryTimer);
    retryTimer = null;
  }
  pollInFlight = true;
  pendingWake = false;
  let acquired = false;
  let transferred = false;
  try {
    await ensureNativeSaveTaskRecovery();
    if (!(await receipt.flush())) {
      schedulePoll();
      return;
    }
    if (!tryAcquireDispatcherMutex("reddit")) {
      schedulePoll();
      return;
    }
    acquired = true;
    const task = await fetchNextTask();
    if (!task) {
      retryCount = 0;
      return;
    }
    retryCount = 0;
    if (task.type === "native_save") {
      releaseDispatcherMutex("reddit");
      acquired = false;
      await executeTask(task, false);
      return;
    }
    const accepted = await executeTask(task, true);
    if (accepted) {
      transferred = true;
    }
  } finally {
    if (acquired && !transferred) releaseDispatcherMutex("reddit");
    pollInFlight = false;
    if (pendingWake && !taskInFlight && retryTimer === null) schedulePoll(0);
  }
}

export function startRedditTaskPolling(): void {
  ensurePeriodicAlarm(POLL_ALARM_NAME, DEFAULT_POLL_INTERVAL_MS / 60_000);
}

export function handleRedditTaskAlarm(alarmName: string): Promise<void> {
  return alarmName === POLL_ALARM_NAME ? pollNextTask() : Promise.resolve();
}

export function pollRedditTaskNow(): Promise<void> {
  return pollNextTask();
}
