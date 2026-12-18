/* Read-only Bilibili content-library panel shared by both Web shells. */
(() => {
  "use strict";

  const WATCH_LATER = "watch_later";
  const BVID = /^BV[0-9A-Za-z]{10}$/;
  const mounts = new WeakMap();

  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  function choices(parent, name, value, title, selected) {
    const label = node("label", "", "bili-mirror-choice");
    const box = node("input");
    box.type = "checkbox";
    box.name = name;
    box.value = value;
    box.checked = selected;
    label.append(box, node("span", title));
    parent.append(label);
  }

  function renderSources(target, sources) {
    target.replaceChildren();
    for (const source of sources) {
      if (!source || !Array.isArray(source.items)) continue;
      const section = node("section", "", "bili-mirror-source");
      const origin = source.key === WATCH_LATER ? "B 站稍后再看" : "B 站收藏夹";
      section.append(node("h3", source.key === WATCH_LATER ? origin : `${origin} · ${source.label}`));
      const timestamp = Date.parse(source.captured_at || "");
      const captured = Number.isFinite(timestamp) ? ` · ${new Date(timestamp).toLocaleString()}` : "";
      let status = "已读取";
      if (source.status === "error") status = source.retained ? "本次未读到，保留上次快照" : "本次读取失败";
      else if (source.status === "partial") status = source.retained ? "本次读取不完整，保留上次快照" : "仅读到部分数据";
      else if (!source.items.length) status = "没有可展示的视频";
      section.append(node("p", `${status} · ${source.items.length} 条${captured}`));
      const list = node("ul");
      for (const item of source.items) {
        if (typeof item?.bvid !== "string" || !BVID.test(item.bvid)) continue;
        const row = node("li");
        const link = node("a", typeof item.title === "string" ? item.title : item.bvid);
        link.href = `https://www.bilibili.com/video/${item.bvid}`;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        row.append(link);
        list.append(row);
      }
      if (list.childElementCount) section.append(list);
      target.append(section);
    }
  }

  function failureText(error) {
    const code = error?.details?.detail;
    if (code === "bilibili_login_required") return "请先在 OpenBiliClaw 设置中登录 B 站，再读取列表。";
    if (code === "bilibili_account_changed") return "B 站账号已变化，请重新读取当前账号的收藏夹。";
    if (code === "bilibili_folders_changed") return "收藏夹列表已变化，请重新读取后再选。";
    if (code === "bilibili_mirror_busy") return "另一个页面正在读取，请稍后重试。";
    if (code === "bilibili_rate_limited") return "B 站限制了本次读取，请稍后再试。";
    return "这次未能确认读取结果。已保存的快照不会因读取失败而删除；可以稍后重新读取。";
  }

  function unmount(root) {
    mounts.get(root)?.abort();
    mounts.delete(root);
    root.replaceChildren();
  }

  function mount(root, request) {
    if (!root || typeof request !== "function") return;
    unmount(root);
    const controller = new AbortController();
    const { signal } = controller;
    mounts.set(root, controller);

    const page = node("section", "", "bili-mirror");
    page.append(
      node("h2", "B 站清单 · 只读"),
      node("p", "选中要查看的收藏夹，或稍后再看，再手动更新。不会修改 B 站、合并本地收藏或向画像新增信号。")
    );
    const catalog = node("button", "读取 B 站收藏夹");
    catalog.type = "button";
    const messages = node("p");
    messages.setAttribute("role", "status");
    messages.setAttribute("aria-live", "polite");
    const form = node("form");
    const selector = node("fieldset");
    selector.append(node("legend", "选择要镜像的列表"));
    const hint = node("p");
    const refresh = node("button", "更新选中的快照");
    refresh.type = "submit";
    form.append(selector, hint, refresh);
    form.hidden = true;
    const listing = node("div");
    page.append(catalog, messages, form, listing);
    root.append(page);

    let accountVersion = "";
    let folderLimit = 5;
    const call = (path, body, timeoutMs) => request(`/bilibili/library/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      timeoutMs,
    });
    const selectedFolders = () => [...selector.querySelectorAll('input[name="folders"]:checked')];
    const selectedWatchLater = () => Boolean(selector.querySelector('input[name="later"]:checked'));
    function updateRefresh() {
      const count = selectedFolders().length;
      refresh.disabled = !accountVersion || count > folderLimit || (!count && !selectedWatchLater());
      hint.textContent = `最多选 ${folderLimit} 个收藏夹，每个列表最多读取 100 条视频。`;
    }
    selector.addEventListener("change", updateRefresh);
    catalog.addEventListener("click", async () => {
      catalog.disabled = true;
      accountVersion = "";
      form.hidden = true;
      listing.replaceChildren();
      messages.textContent = "正在读取当前 B 站账号的列表…";
      try {
        const result = await call("catalog", undefined, 18000);
        if (signal.aborted) return;
        const sources = Array.isArray(result?.sources) ? result.sources : [];
        const savedKeys = new Set(sources.map((source) => source.key));
        accountVersion = typeof result?.account_version === "string" ? result.account_version : "";
        folderLimit = Number.isInteger(result?.folder_limit) ? result.folder_limit : 5;
        selector.replaceChildren(node("legend", "选择要镜像的列表"));
        for (const folder of Array.isArray(result?.folders) ? result.folders : []) {
          if (typeof folder?.id !== "string" || !/^[1-9][0-9]{0,18}$/.test(folder.id)) continue;
          choices(selector, "folders", folder.id, `${folder.label}（${folder.total}）`, savedKeys.has(`favorite:${folder.id}`));
        }
        choices(selector, "later", WATCH_LATER, "B 站稍后再看", savedKeys.has(WATCH_LATER));
        renderSources(listing, sources);
        form.hidden = false;
        messages.textContent = sources.length ? "已载入上次快照。" : "请选择清单，再更新快照。";
        updateRefresh();
      } catch (error) {
        if (!signal.aborted) messages.textContent = failureText(error);
      } finally {
        catalog.disabled = false;
      }
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (refresh.disabled) return;
      const payload = {
        account_version: accountVersion,
        folder_ids: selectedFolders().map((box) => box.value),
        watch_later: selectedWatchLater(),
      };
      catalog.disabled = true;
      selector.disabled = true;
      refresh.disabled = true;
      messages.textContent = "正在只读更新选中的 B 站清单…";
      try {
        const result = await call("refresh", payload, 40000);
        if (signal.aborted) return;
        const sources = Array.isArray(result?.sources) ? result.sources : [];
        renderSources(listing, sources);
        messages.textContent = sources.some((source) => source.status !== "complete")
          ? "部分清单未完整读取，请看各清单的状态。"
          : "选中的清单已读取。";
      } catch (error) {
        if (signal.aborted) return;
        accountVersion = "";
        form.hidden = true;
        listing.replaceChildren();
        messages.textContent = failureText(error);
      } finally {
        catalog.disabled = false;
        selector.disabled = false;
        updateRefresh();
      }
    });
  }

  globalThis.OpenBiliClawBilibiliLibrary = { mount, unmount };
})();
