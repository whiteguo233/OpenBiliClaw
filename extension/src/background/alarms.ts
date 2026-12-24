/**
 * Idempotent MV3 periodic alarm helper.
 *
 * Chrome MV3 service workers wake frequently (~every 30s). Calling
 * `chrome.alarms.create` unconditionally on every cold wake cancels and resets
 * existing periodic alarms, starving 45s–60s pollers and overwriting 1-minute
 * backoff retries. Checking `chrome.alarms.get` first preserves active timers.
 */

export function ensurePeriodicAlarm(name: string, periodInMinutes: number): void {
  if (typeof chrome === "undefined" || !chrome.alarms?.create) return;
  const createAlarm = (): void => {
    chrome.alarms.create(name, { periodInMinutes });
  };
  if (typeof chrome.alarms.get === "function") {
    void Promise.resolve(chrome.alarms.get(name))
      .then((existing) => {
        if (!existing) createAlarm();
      })
      .catch(createAlarm);
    return;
  }
  createAlarm();
}
