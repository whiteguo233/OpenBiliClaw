import {
  isPrivateHttpHost,
  isValidBackendHost,
  isValidBackendPort,
  type BackendEndpoint,
} from "./backend-endpoint.ts";
import { isTaskTabUrl } from "./task-tab.ts";

export const BILI_PAGE_ENTRY_KEY = "bili_page_recommendation_entry";
export const OPEN_BILI_PAGE_ENTRY = "OPEN_BILI_PAGE_ENTRY";
export const BILI_PAGE_ENTRY_ORIGIN = "https://www.bilibili.com";

/** Limit the entry to the ordinary HTTPS homepage and video watch pages. */
export function isBiliPageEntryUrl(rawUrl: string | undefined): boolean {
  if (!rawUrl || isTaskTabUrl(rawUrl)) return false;
  try {
    const url = new URL(rawUrl);
    return url.origin === BILI_PAGE_ENTRY_ORIGIN
      && (url.pathname === "/" || /^\/zh-Hans\/?$/.test(url.pathname)
        || /^\/video\/(?:BV[0-9A-Za-z]{10}|av\d+)\/?$/.test(url.pathname));
  } catch {
    return false;
  }
}

/** Use only the user's existing extension endpoint; never accept page-supplied data. */
export function biliPageEntryWebUrl(endpoint: BackendEndpoint): string | null {
  const { scheme, host, port } = endpoint;
  if (!host || !isValidBackendHost(host) || !isValidBackendPort(port)) return null;
  if (scheme !== "https" && (scheme !== "http" || !isPrivateHttpHost(host))) return null;
  return new URL("/web/", `${scheme}://${host}:${port}`).href;
}

/** MV3/Safari compatibility: use the callback form and fail closed if storage fails. */
export function isBiliPageEntryEnabled(): Promise<boolean> {
  return new Promise((resolve) => {
    try {
      chrome.storage.local.get(BILI_PAGE_ENTRY_KEY, (values) => {
        resolve(!chrome.runtime.lastError && values?.[BILI_PAGE_ENTRY_KEY] === true);
      });
    } catch {
      resolve(false);
    }
  });
}
