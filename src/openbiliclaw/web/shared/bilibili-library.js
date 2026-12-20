/* Bilibili content-library comparison panel shared by both Web shells. */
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

  const LABELS = {
    add_local: "加入本地",
    remove_local: "从本地移除",
    add_remote: "加入 B 站",
    remove_remote: "从 B 站移除",
  };

  function renderSources(target, sources, localLists, change, batchLimit, verificationLimit) {
    target.replaceChildren();
    for (const source of sources) {
      if (!source || !Array.isArray(source.items)) continue;
      const section = node("section", "", "bili-mirror-source");
      const origin = source.key === WATCH_LATER ? "B 站稍后再看" : "B 站收藏夹";
      section.append(node("h3", source.key === WATCH_LATER ? origin : `${origin} · ${source.label}`));
      const timestamp = Date.parse(source.captured_at || "");
      const captured = Number.isFinite(timestamp) ? ` · ${new Date(timestamp).toLocaleString()}` : "";
      let status = "已读取";
      if (source.needsRefresh) status = "操作后等待更新核对";
      else if (source.status === "error") status = source.retained ? "本次未读到，保留上次快照" : "本次读取失败";
      else if (source.windowed) status = `展示前 100 条（共 ${source.expected_rows} 条）`;
      else if (source.status === "partial") status = source.retained ? "本次读取不完整，保留上次快照" : "仅读到部分数据";
      else if (!source.items.length) status = "没有可展示的视频";
      section.append(node("p", `${status} · ${source.items.length} 条${captured}`));
      const kind = source.key === WATCH_LATER ? WATCH_LATER : "favorite";
      const local = localLists?.[kind] || {};
      const localItems = Array.isArray(local.items) ? local.items : [];
      const remoteIds = new Set(source.items.map(item => item?.bvid));
      const canChange = (source.status === "complete" || source.windowed) && !source.needsRefresh;
      const canAddRemote = canChange && (!source.windowed || source.expected_rows <= verificationLimit);
      if (source.windowed && canChange) {
        section.append(node("p", canAddRemote
          ? "加入 B 站前会重新扫描完整清单；已在后续页的条目不会重复加入。"
          : `超过 ${verificationLimit} 条的清单只允许操作已核对的成员，不能批量补入 B 站。`));
      }
      if (!canChange) {
        section.append(node("p", "只展示快照。完整读取后才能对账或修改。"));
      }
      const localIds = new Set(localItems.map(item => item?.bvid));
      if (canChange) {
        const pending = [
          ["add_local", local.truncated ? [] : source.items.filter(item => !localIds.has(item.bvid))],
          ["add_remote", canAddRemote ? localItems.filter(item => !remoteIds.has(item.bvid)) : []],
        ];
        for (const [action, items] of pending) {
          if (!items.length) continue;
          const selected = items.slice(0, batchLimit);
          const button = node("button", `批量${LABELS[action]}（${selected.length} 条）`);
          button.type = "button";
          button.addEventListener("click", () => change(source, selected, action));
          section.append(button);
        }
      }
      const drawRows = (items, remote) => {
        const list = node("ul");
        for (const item of items) {
          if (typeof item?.bvid !== "string" || !BVID.test(item.bvid)) continue;
          const row = node("li");
          const link = node("a", typeof item.title === "string" ? item.title : item.bvid);
          link.href = `https://www.bilibili.com/video/${item.bvid}`;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          row.append(link);
          if (canChange) {
            const actions = remote
              ? [localIds.has(item.bvid) ? null : "add_local", "remove_remote"]
              : [!canAddRemote || remoteIds.has(item.bvid) ? null : "add_remote", "remove_local"];
            for (const action of actions) {
              if (!action) continue;
              const button = node("button", LABELS[action]);
              button.type = "button";
              button.addEventListener("click", () => change(source, item, action));
              row.append(button);
            }
          }
          list.append(row);
        }
        if (list.childElementCount) section.append(list);
      };
      drawRows(source.items, true);
      if (canChange) {
        section.append(node("h4", kind === WATCH_LATER ? "本地稍后再看" : "本地收藏"));
        if (!localItems.length) section.append(node("p", "暂无对应的本地 B 站视频。"));
        if (local.truncated) section.append(node("p", "仅显示最新的 100 条本地 B 站视频。"));
        drawRows(localItems, false);
      }
      target.append(section);
    }
  }

  function failureText(error) {
    const code = error?.details?.detail;
    if (code === "bilibili_login_required") return "请先在 OpenBiliClaw 设置中登录 B 站，再读取列表。";
    if (code === "bilibili_account_changed") return "B 站账号已变化，请重新读取当前账号的收藏夹。";
    if (code === "bilibili_folders_changed") return "收藏夹列表已变化，请重新读取后再选。";
    if (code === "bilibili_comparison_limit") return "加入后将超出可完整核对的 300 条上限，未执行修改。";
    if (code === "bilibili_comparison_incomplete") return "未能完整核对该清单，未执行修改。";
    if (code === "bilibili_source_not_selected") return "先选择并更新清单，再操作。";
    if (code === "bilibili_write_unconfirmed") return "B 站结果未确认。请先更新快照，不要直接重试。";
    if (code === "bilibili_write_rejected") return "B 站未接受本次修改。";
    if (code === "bilibili_local_item_missing" || code === "bilibili_remote_item_missing") return "条目已不在原清单中，请更新快照。";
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
      node("h2", "B 站清单"),
      node("p", "先手动读取和更新选中的清单，再逐条确认要同步的条目。两侧独立：不会自动复制、跨收藏夹同步或传播删除。")
    );
    const catalog = node("button", "读取 B 站收藏夹");
    catalog.type = "button";
    const messages = node("p");
    messages.setAttribute("role", "status");
    messages.setAttribute("aria-live", "polite");
    const form = node("form");
    const selector = node("fieldset");
    selector.append(node("legend", "选择要查看和同步的列表"));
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
    let batchLimit = 8;
    let verificationLimit = 300;
    let shownSources = [];
    let shownLocal = {};
    let mutating = false;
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
    function show(result) {
      shownSources = Array.isArray(result?.sources) ? result.sources : [];
      shownLocal = result?.local_lists || {};
      renderSources(listing, shownSources, shownLocal, change, batchLimit, verificationLimit);
    }

    async function change(source, selection, action) {
      if (mutating || catalog.disabled || !accountVersion) return;
      const destination = action.endsWith("_remote")
        ? source.label
        : `本地内容库的全局${source.key === WATCH_LATER ? "稍后再看" : "收藏"}，不关联单个 B 站收藏夹`;
      const batch = Array.isArray(selection);
      const items = batch ? selection : [selection];
      const details = items.map(item => `${item.title || item.bvid} [${item.bvid}]`).join("\n");
      if (!window.confirm(`${LABELS[action]}（${destination}）？只修改这一侧。\n\n${details}`)) return;
      mutating = true;
      catalog.disabled = true;
      selector.disabled = true;
      refresh.disabled = true;
      messages.textContent = "正在重新核对并操作选中的条目…";
      try {
        const result = await call(batch ? "reconcile" : "membership", {
          account_version: accountVersion,
          source_key: source.key,
          ...(batch ? { bvids: items.map(item => item.bvid) } : { bvid: selection.bvid }),
          action,
          confirmed: true,
        }, 40000);
        if (signal.aborted) return;
        if (result.status === "partial") {
          const completed = Object.keys(result.results || {}).length;
          accountVersion = "";
          form.hidden = true;
          listing.replaceChildren();
          const stopped = result.error === "bilibili_write_unconfirmed"
            ? `其中 ${result.stopped_at || "一条"} 的 B 站结果未知，后续条目未继续。`
            : "其余未继续。";
          messages.textContent = `已处理 ${completed}/${items.length} 条。${stopped}请重读清单核对，不要直接重试。`;
          return;
        }
        if (result.status === "accepted") {
          shownSources = shownSources.map(entry => entry.key === source.key
            ? {...entry, needsRefresh: true}
            : entry);
          messages.textContent = "B 站已接受操作，更新快照可核对结果。";
        } else {
          messages.textContent = result.status === "unchanged" ? "已经是所选状态。" : "本地清单已更新。";
        }
        shownLocal = result.local_lists;
        renderSources(listing, shownSources, shownLocal, change, batchLimit, verificationLimit);
      } catch (error) {
        if (signal.aborted) return;
        accountVersion = "";
        form.hidden = true;
        listing.replaceChildren();
        const code = error?.details?.detail;
        messages.textContent = code === "bilibili_account_changed"
          ? "账号已切换，先前的条目可能已修改。请重读对应账号的清单核对，不要直接重试。"
          : code ? failureText(error) : "操作结果未确认。请先重读清单核对，不要直接重试。";
      } finally {
        mutating = false;
        catalog.disabled = false;
        selector.disabled = false;
        updateRefresh();
      }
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
        batchLimit = Number.isInteger(result?.batch_limit) ? result.batch_limit : 8;
        verificationLimit = Number.isInteger(result?.verification_limit) ? result.verification_limit : 300;
        selector.replaceChildren(node("legend", "选择要查看和同步的列表"));
        for (const folder of Array.isArray(result?.folders) ? result.folders : []) {
          if (typeof folder?.id !== "string" || !/^[1-9][0-9]{0,18}$/.test(folder.id)) continue;
          choices(selector, "folders", folder.id, `${folder.label}（${folder.total}）`, savedKeys.has(`favorite:${folder.id}`));
        }
        choices(selector, "later", WATCH_LATER, "B 站稍后再看", savedKeys.has(WATCH_LATER));
        show(result);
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
        show(result);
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
