/**
 * Zhihu task dispatcher — background polling for fetch-only bootstrap_events.
 */

import type { ZhihuScope, ZhihuTaskResult, ZhihuTaskType } from "../content/zhihu/task-executor.ts";
import { ZHIHU_TASK_TAB_URL } from "../content/zhihu/task-mode.ts";
import { apiUrl } from "../shared/backend-endpoint.ts";
import { authenticatedFetch } from "../shared/auth.ts";
import { isNativeSaveTask, type NativeSaveResult, type NativeSaveTask } from "../shared/native-save.ts";
import { ensureNativeSaveTaskRecovery, runNativeSaveTask } from "./native-save-task-runner.ts";
import { releaseDispatcherMutex, tryAcquireDispatcherMutex } from "./dispatcher-mutex.ts";
import { ensurePeriodicAlarm } from "./alarms.ts";
import { createTaskTab } from "./task-tab.ts";

const DEFAULT_POLL_INTERVAL_MS = 60_000;
const POLL_ALARM_NAME = "openbiliclaw-zhihu-task-poll";
const DEFAULT_SCOPES: readonly ZhihuScope[] = [
  "zhihu_read_history",
  "zhihu_collection",
];
const BASE_TIMEOUT_MS = 45_000;
const PER_SCOPE_MS = 45_000;
const MAX_TIMEOUT_MS = 300_000;

export interface ZhihuLegacyTask {
  id: string;
  type: ZhihuTaskType;
  scopes?: ZhihuScope[];
  profile_slug?: string;
  max_items_per_scope?: number;
  max_collections?: number;
  keywords?: string[];
  max_items_per_keyword?: number;
  source_keyword_ids?: Record<string, number>;
  max_items?: number;
  creator_urls?: string[];
  max_items_per_creator?: number;
  related_urls?: string[];
  max_items_per_seed?: number;
}

export type ZhihuTask = ZhihuLegacyTask | NativeSaveTask;

export function isValidZhihuTask(task: unknown): task is ZhihuTask {
  if (isNativeSaveTask(task)) {
    return task.platform === "zhihu" && task.platform_slug === "zhihu";
  }
  if (typeof task !== "object" || task === null) return false;
  const t = task as Record<string, unknown>;
  if (typeof t.id !== "string" || !t.id) return false;
  if (!["bootstrap_events", "search", "hot", "feed", "creator", "related"].includes(String(t.type))) return false;
  if (t.scopes !== undefined) {
    if (!Array.isArray(t.scopes)) return false;
    for (const scope of t.scopes) {
      if (!["zhihu_read_history", "zhihu_activity", "zhihu_collection"].includes(String(scope))) {
        return false;
      }
    }
  }
  if (t.type === "search") {
    if (!Array.isArray(t.keywords) || t.keywords.length === 0) return false;
  }
  if ((t.type === "hot" || t.type === "feed") && t.max_items !== undefined) {
    if (!Number.isFinite(Number(t.max_items)) || Number(t.max_items) < 1) return false;
  }
  if (t.type === "creator") {
    if (!Array.isArray(t.creator_urls) || t.creator_urls.length === 0) return false;
  }
  if (t.type === "related") {
    if (!Array.isArray(t.related_urls) || t.related_urls.length === 0) return false;
  }
  return true;
}

export function computeZhihuTaskTimeoutMs(task: ZhihuLegacyTask): number {
  let scopeCount =
    Array.isArray(task.scopes) && task.scopes.length > 0 ? task.scopes.length : DEFAULT_SCOPES.length;
  if (task.type === "search") scopeCount = Math.max(1, task.keywords?.length ?? 1);
  if (task.type === "hot" || task.type === "feed") scopeCount = 1;
  if (task.type === "creator") scopeCount = Math.max(1, task.creator_urls?.length ?? 1);
  if (task.type === "related") scopeCount = Math.max(1, task.related_urls?.length ?? 1);
  return Math.min(Math.max(BASE_TIMEOUT_MS, BASE_TIMEOUT_MS + scopeCount * PER_SCOPE_MS), MAX_TIMEOUT_MS);
}

export function shouldOpenZhihuTaskActive(task: ZhihuTask): boolean {
  return task.type === "bootstrap_events";
}

let taskInFlight = false;
let taskTabId: number | null = null;
let taskTimeoutId: ReturnType<typeof setTimeout> | null = null;
let currentTask: ZhihuLegacyTask | null = null;

async function fetchNextTask(): Promise<ZhihuTask | null> {
  try {
    const resp = await authenticatedFetch(await apiUrl("/sources/zhihu/next-task"));
    if (resp.status === 204) return null;
    if (!resp.ok) return null;
    const payload: unknown = await resp.json();
    return isValidZhihuTask(payload) ? payload : null;
  } catch {
    return null;
  }
}

async function postTaskResult(result: ZhihuTaskResult): Promise<void> {
  try {
    await authenticatedFetch(await apiUrl("/sources/zhihu/task-result"), {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(result),
    });
  } catch {
    // Backend transient unavailability — drop rather than crash.
  }
}

export interface ZhihuNativeSaveResultTransport {
  resolveUrl: (path: string) => Promise<string>;
  fetch: (input: string, init: RequestInit) => Promise<{ ok?: boolean }>;
}

const ZHIHU_NATIVE_SAVE_RESULT_TRANSPORT: ZhihuNativeSaveResultTransport = {
  resolveUrl: apiUrl,
  fetch: authenticatedFetch,
};

export async function postZhihuNativeSaveResult(
  result: NativeSaveResult,
  signal?: AbortSignal,
  transport: ZhihuNativeSaveResultTransport = ZHIHU_NATIVE_SAVE_RESULT_TRANSPORT,
): Promise<void> {
  const response = await transport.fetch(await transport.resolveUrl("/sources/zhihu/task-result"), {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(result),
    signal,
  });
  if (response.ok !== true) throw new Error("Zhihu native-save result was not acknowledged");
}

export interface ZhihuNativeSaveDispatchDependencies {
  run: (
    task: NativeSaveTask,
    platformSlug: "zhihu",
    postResult: (result: NativeSaveResult, signal?: AbortSignal) => Promise<void>,
  ) => Promise<void>;
  postResult: (result: NativeSaveResult, signal?: AbortSignal) => Promise<void>;
}

export async function dispatchZhihuNativeSaveTask(
  task: NativeSaveTask,
  dependencies: ZhihuNativeSaveDispatchDependencies,
): Promise<void> {
  await dependencies.run(task, "zhihu", dependencies.postResult);
}

const ZHIHU_NATIVE_SAVE_DISPATCH_DEPENDENCIES: ZhihuNativeSaveDispatchDependencies = {
  run: runNativeSaveTask,
  postResult: postZhihuNativeSaveResult,
};

function cleanupTask(): void {
  if (taskTimeoutId !== null) {
    clearTimeout(taskTimeoutId);
    taskTimeoutId = null;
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
  releaseDispatcherMutex("zhihu");
}

function armTaskTimeout(task: ZhihuLegacyTask): void {
  const ms = computeZhihuTaskTimeoutMs(task);
  taskTimeoutId = setTimeout(async () => {
    await postTaskResult({
      task_id: task.id,
      status: "failed",
      items: [],
      scope_counts: {},
      error: "task_timeout",
    });
    cleanupTask();
  }, ms);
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

function sendExecuteMessage(): void {
  if (!currentTask || taskTabId === null) return;
  const expectedTask = currentTask;
  const expectedTabId = taskTabId;
  void chrome.tabs
    .sendMessage(expectedTabId, {
      action: "ZHIHU_BOOTSTRAP_EXECUTE",
      data: {
        task_id: expectedTask.id,
        type: expectedTask.type,
        scopes: expectedTask.scopes,
        profile_slug: expectedTask.profile_slug,
        max_items_per_scope: expectedTask.max_items_per_scope,
        max_collections: expectedTask.max_collections,
        keywords: expectedTask.keywords,
        max_items_per_keyword: expectedTask.max_items_per_keyword,
        source_keyword_ids: expectedTask.source_keyword_ids,
        max_items: expectedTask.max_items,
        creator_urls: expectedTask.creator_urls,
        max_items_per_creator: expectedTask.max_items_per_creator,
        related_urls: expectedTask.related_urls,
        max_items_per_seed: expectedTask.max_items_per_seed,
      },
    })
    .catch(() => {
      if (!currentTask || currentTask.id !== expectedTask.id) return;
      void postTaskResult({
        task_id: expectedTask.id,
        status: "failed",
        items: [],
        scope_counts: {},
        error: "sendMessage_failed",
      });
      cleanupTask();
    });
}

export async function executeTask(
  task: ZhihuTask,
  nativeDependencies: ZhihuNativeSaveDispatchDependencies = ZHIHU_NATIVE_SAVE_DISPATCH_DEPENDENCIES,
  mutexAlreadyHeld: boolean = false,
): Promise<boolean> {
  if (task.type === "native_save") {
    if (taskInFlight) return false;
    taskInFlight = true;
    try {
      await dispatchZhihuNativeSaveTask(task, nativeDependencies);
    } finally {
      taskInFlight = false;
    }
    return true;
  }
  if (taskInFlight) return false;
  if (!mutexAlreadyHeld && !tryAcquireDispatcherMutex("zhihu")) return false;

  taskInFlight = true;
  currentTask = task;

  let tab: chrome.tabs.Tab;
  try {
    tab = await createTaskTab({ url: ZHIHU_TASK_TAB_URL, active: shouldOpenZhihuTaskActive(task) });
  } catch {
    await postTaskResult({
      task_id: task.id,
      status: "failed",
      items: [],
      scope_counts: {},
      error: "tab_create_failed",
    });
    cleanupTask();
    return true;
  }

  taskTabId = tab.id ?? null;
  if (taskTabId === null) {
    await postTaskResult({
      task_id: task.id,
      status: "failed",
      items: [],
      scope_counts: {},
      error: "tab_id_unknown",
    });
    cleanupTask();
    return true;
  }

  armTaskTimeout(task);
  onTabReady(taskTabId, sendExecuteMessage, 12_000);
  return true;
}

export async function handleZhihuTaskResult(result: ZhihuTaskResult): Promise<void> {
  if (!currentTask || result.task_id !== currentTask.id) return;
  await postTaskResult(result);
  cleanupTask();
}

let pollInFlight: Promise<void> | null = null;

async function pollNextTask(): Promise<void> {
  if (pollInFlight) return pollInFlight;
  const running = (async () => {
    await ensureNativeSaveTaskRecovery();
    if (taskInFlight) return;
    if (!tryAcquireDispatcherMutex("zhihu")) return;
    let releaseOnExit = true;
    try {
      const task = await fetchNextTask();
      if (!task) return;
      if (task.type === "native_save") {
        releaseDispatcherMutex("zhihu");
        releaseOnExit = false;
        await executeTask(task, ZHIHU_NATIVE_SAVE_DISPATCH_DEPENDENCIES, false);
        return;
      }
      const accepted = await executeTask(task, ZHIHU_NATIVE_SAVE_DISPATCH_DEPENDENCIES, true);
      if (accepted) {
        releaseOnExit = false;
      }
    } finally {
      if (releaseOnExit) releaseDispatcherMutex("zhihu");
    }
  })();
  pollInFlight = running;
  void running.finally(() => {
    if (pollInFlight === running) pollInFlight = null;
  });
  return running;
}

function pollNextTaskBestEffort(): void {
  void pollNextTask().catch(() => {
    // Result delivery is bounded and cleanup has already run; the next alarm can recover the task.
  });
}

export function startZhihuTaskPolling(): void {
  ensurePeriodicAlarm(POLL_ALARM_NAME, DEFAULT_POLL_INTERVAL_MS / 60_000);
}

export function handleZhihuTaskAlarm(alarmName: string): void {
  if (alarmName === POLL_ALARM_NAME) {
    pollNextTaskBestEffort();
  }
}

export function pollZhihuTaskNow(): void {
  pollNextTaskBestEffort();
}
