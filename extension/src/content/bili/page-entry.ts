import {
  BILI_PAGE_ENTRY_KEY,
  BILI_PAGE_ENTRY_ORIGIN,
  OPEN_BILI_PAGE_ENTRY,
  isBiliPageEntryEnabled,
  isBiliPageEntryUrl,
} from "../../shared/bili-page-entry.ts";

const entryHosts = new WeakSet<EventTarget>();

export function isBiliPageEntryClick(event: MouseEvent): boolean {
  return event.composedPath().some((target) => entryHosts.has(target));
}

/** A standalone button in the isolated world, independent of Bilibili's DOM layout. */
export function installBiliPageEntry(): void {
  if (window !== window.top || window.location.origin !== BILI_PAGE_ENTRY_ORIGIN
      || !chrome.storage?.onChanged) return;

  let enabled = false;
  let observedStorageChange = false;
  let host: HTMLElement | null = null;

  function render(): void {
    if (!enabled || !isBiliPageEntryUrl(window.location.href) || document.fullscreenElement) {
      host?.remove();
      host = null;
      return;
    }
    if (host?.isConnected || !document.body) return;

    host = document.createElement("openbiliclaw-page-entry");
    entryHosts.add(host);
    Object.assign(host.style, {
      display: "block",
      position: "fixed",
      bottom: "20px",
      left: "16px",
      zIndex: "1000",
    });
    const shadow = host.attachShadow({ mode: "closed" });
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "OpenBiliClaw";
    button.title = "打开 OpenBiliClaw 推荐（新标签页）";
    Object.assign(button.style, {
      color: "#fff",
      background: "#16384e",
      font: "600 14px system-ui, sans-serif",
      padding: "0 14px",
      minHeight: "44px",
      border: "1px solid #49687c",
      borderRadius: "22px",
      boxShadow: "0 3px 12px #0003",
      cursor: "pointer",
    });
    const status = document.createElement("span");
    status.setAttribute("role", "status");
    status.hidden = true;
    Object.assign(status.style, {
      color: "#fff",
      background: "#16384e",
      borderRadius: "6px",
      font: "13px system-ui, sans-serif",
      marginLeft: "6px",
      padding: "6px 8px",
    });

    let opening = false;
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      if (!event.isTrusted || !enabled || !isBiliPageEntryUrl(window.location.href) || opening) {
        return;
      }
      opening = true;
      status.hidden = true;
      void (async () => {
        try {
          const reply: { ok?: boolean } | undefined = await chrome.runtime.sendMessage({
            action: OPEN_BILI_PAGE_ENTRY,
          });
          if (reply?.ok) return;
        } catch {
          // A reloaded extension or invalid backend must not break the Bilibili page.
        } finally {
          opening = false;
        }
        status.textContent = "未能打开，请检查扩展后端设置。";
        status.hidden = false;
      })();
    });
    shadow.append(button, status);
    document.body.append(host);
  }

  chrome.storage.onChanged.addListener((changes, area) => {
    const change = changes[BILI_PAGE_ENTRY_KEY];
    if (area !== "local" || !change) return;
    observedStorageChange = true;
    enabled = change.newValue === true;
    render();
  });
  void isBiliPageEntryEnabled().then((value) => {
    if (observedStorageChange) return;
    enabled = value;
    render();
  });
  (window as Window & { navigation?: EventTarget }).navigation?.addEventListener(
    "currententrychange", render,
  );
  window.addEventListener("popstate", render);
  window.addEventListener("pageshow", render);
  document.addEventListener("fullscreenchange", render);
}
