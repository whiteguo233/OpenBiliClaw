import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const surfaces = {
  desktop: readFileSync(
    new URL("../../src/openbiliclaw/web/desktop/assets/js/fish-settings.js", import.meta.url),
    "utf8",
  ),
  extension: readFileSync(new URL("../../extension/popup/popup-fish.js", import.meta.url), "utf8")
    .replace(/^import \{ requestJson \} from "\.\/popup-api\.js";$/m, ""),
};

async function setup(surface, config) {
  const calls = [], nodes = new Map(), confirmations = [];
  let confirmed = false, statusFailure = false;
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {
      checked: false, value: "", textContent: "", addEventListener(type, handler) { this[type] = handler; },
    });
    return nodes.get(id);
  }
  async function requestJson(path, options) {
    const endpoint = path.replace(/^\/api/, "");
    const body = options?.body ? JSON.parse(options.body) : undefined;
    calls.push({ endpoint, body, method: options?.method });
    if (endpoint === "/fish/config") {
      if (options?.method === "PUT") config = body;
      return { config };
    }
    if (endpoint === "/fish/status") {
      if (statusFailure) throw new Error("offline");
      return { config, state: { ledger_healthy: false, uncertain_total: 2, waiting_for_inventory: true } };
    }
    if (endpoint === "/fish/run") {
      return body.dry_run
        ? { status: "preview", message: "只预览，没有发布", reply: "<b>一条预览</b>" }
        : { status: "delivery_uncertain", message: "结果未确认，已避免重发" };
    }
    throw new Error(`Unexpected endpoint ${path}`);
  }
  vm.runInNewContext(surfaces[surface], {
    document: { getElementById: node },
    window: { confirm(msg) { confirmations.push(msg); return confirmed; } },
    requestJson,
    async fetch(path, options) {
      const payload = await requestJson(path, options);
      return { ok: true, async json() { return payload; } };
    },
  });
  async function click(id) {
    node(id).click();
    await new Promise(setImmediate);
  }
  await click("settingsTabFish");
  return {
    node, click, calls, confirmations, runCalls: () => calls.filter(c => c.endpoint === "/fish/run"),
    accept: () => { confirmed = true; },
    failStatus: () => { statusFailure = true; },
  };
}

for (const surface of Object.keys(surfaces)) {
  test(`${surface}: saved preview and unsaved toggle never send`, async () => {
    const h = await setup(surface, { enabled: true, dry_run: true });
    await h.click("fishRunBtn");
    h.node("fishDryRun").checked = false;
    await h.click("fishRunBtn");
    assert.equal(h.runCalls().length, 0);
    assert.equal(h.confirmations.length, 0);
    assert.match(h.node("fishRunResult").textContent, /先保存/);
  });

  test(`${surface}: preview preserves edited form and displays reply when status refresh fails`, async () => {
    const h = await setup(surface, { enabled: true, dry_run: true, persona_name: "已保存" });
    assert.match(h.node("fishStatusLine").textContent, /账本不可用.*2 条发送结果未确认/);
    assert.doesNotMatch(h.node("fishStatusLine").textContent, /后台等推荐池补充/);
    h.node("fishPersonaName").value = "未保存";
    h.failStatus();
    await h.click("fishPreviewBtn");
    assert.deepEqual(h.runCalls().map(x => x.body), [{ dry_run: true, trigger: "manual" }]);
    assert.equal(h.node("fishPersonaName").value, "未保存");
    assert.match(h.node("fishRunResult").textContent, /没有发布.*未保存修改保留.*<b>一条预览<\/b>/);
    assert.match(h.node("fishStatusLine").textContent, /刷新失败/);
  });

  test(`${surface}: sending with saved configuration needs confirmation and keeps returned status`, async () => {
    const h = await setup(surface, { enabled: true, dry_run: false });
    assert.match(h.node("fishStatusLine").textContent, /后台等推荐池补充/);
    await h.click("fishRunBtn");
    assert.equal(h.runCalls().length, 0);
    assert.match(h.node("fishRunResult").textContent, /取消/);
    h.accept();
    await h.click("fishRunBtn");
    assert.deepEqual(h.runCalls().map(x => x.body), [{ dry_run: false, trigger: "manual" }]);
    assert.match(h.node("fishRunResult").textContent, /已避免重发/);
    assert.equal(h.calls.filter(x => x.endpoint === "/fish/config").length, 1);
  });
}
