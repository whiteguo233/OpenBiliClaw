// Browser-local setting; never waits for the popup module or contacts the backend.
(() => {
  // Must match BILI_PAGE_ENTRY_KEY in shared/bili-page-entry.ts.
  const key = "bili_page_recommendation_entry";
  const input = document.getElementById("cfgBiliPageEntry");
  const status = document.getElementById("cfgBiliPageEntryStatus");
  if (!input || !status) return;

  const promiseApi = globalThis.browser?.storage?.local;
  const callbackApi = globalThis.chrome?.storage?.local;
  const invoke = (method, argument) => {
    if (promiseApi) return Promise.resolve().then(() => promiseApi[method](argument));
    return new Promise((resolve, reject) => {
      if (!callbackApi) return reject(new Error("storage unavailable"));
      callbackApi[method](argument, (result) => {
        const error = globalThis.chrome.runtime?.lastError;
        if (error) reject(new Error(error.message));
        else resolve(result);
      });
    });
  };

  let saved = false;
  let revision = 0;
  let writing = false;
  (globalThis.browser?.storage?.onChanged ?? globalThis.chrome?.storage?.onChanged)
    ?.addListener((changes, area) => {
      if (area !== "local" || !changes[key]) return;
      revision++;
      saved = changes[key].newValue === true;
      input.checked = saved;
    });
  invoke("get", key).then((values) => {
    if (revision === 0) saved = values?.[key] === true;
    input.checked = saved;
    input.disabled = false;
  }).catch(() => {
    status.textContent = "无法读取本浏览器的入口设置。";
  });

  input.addEventListener("change", async () => {
    if (input.disabled || writing) return;
    const enabled = input.checked;
    const startingRevision = revision;
    input.disabled = true;
    writing = true;
    try {
      await invoke("set", { [key]: enabled });
      if (revision === startingRevision) saved = enabled;
      status.textContent = saved ? "已开启 B 站推荐入口。" : "已关闭 B 站推荐入口。";
    } catch {
      status.textContent = "没能保存入口设置，请重试。";
    } finally {
      input.checked = saved;
      input.disabled = false;
      writing = false;
    }
  });
})();
