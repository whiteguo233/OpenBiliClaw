import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../popup/bili-page-entry-setting.js", import.meta.url), "utf8");
const key = "bili_page_recommendation_entry";
const tick = () => new Promise<void>((done) => setImmediate(done));

for (const mode of ["promise", "callback"] as const) {
  test(`launcher setting persists offline via ${mode} storage`, async () => {
    let enabled = false;
    let fail = false;
    const callbacks = new Map<string, () => Promise<void>>();
    const input = {
      checked: false, disabled: true,
      addEventListener(name: string, callback: () => Promise<void>) { callbacks.set(name, callback); },
    };
    const status = { textContent: "" };
    const chrome = { runtime: { lastError: undefined as { message: string } | undefined } };
    const promiseLocal = {
      async get() { return { [key]: enabled }; },
      async set(values: Record<string, boolean>) {
        if (fail) throw new Error("storage failure");
        enabled = values[key]!;
      },
    };
    const callbackLocal = {
      get(_key: string, cb: (values: Record<string, boolean>) => void) { cb({ [key]: enabled }); },
      set(values: Record<string, boolean>, cb: () => void) {
        if (fail) chrome.runtime.lastError = { message: "storage failure" };
        else enabled = values[key]!;
        cb();
        chrome.runtime.lastError = undefined;
      },
    };
    vm.runInNewContext(script, {
      document: { getElementById: (id: string) => id === "cfgBiliPageEntry" ? input : status },
      chrome: { ...chrome, storage: { local: callbackLocal } },
      browser: mode === "promise" ? { storage: { local: promiseLocal } } : undefined,
      fetch() { throw new Error("browser-local setting must not access backend"); },
    });
    await tick();
    assert.equal(input.disabled, false);
    assert.equal(input.checked, false);
    input.checked = true;
    await callbacks.get("change")!();
    assert.equal(enabled, true);
    assert.equal(input.checked, true);
    fail = true;
    input.checked = false;
    await callbacks.get("change")!();
    assert.equal(enabled, true);
    assert.equal(input.checked, true);
    assert.equal(input.disabled, false);
    assert.match(status.textContent, /重试/);
  });
}

test("Safari options and normal popup load independent launcher settings", () => {
  const safariManifest = JSON.parse(readFileSync(new URL("../manifest.safari.json", import.meta.url), "utf8"));
  const options = readFileSync(new URL(`../${safariManifest.options_ui.page}`, import.meta.url), "utf8");
  assert.match(options, /id="cfgBiliPageEntry"/);
  assert.match(options, /src="bili-page-entry-setting\.js"/);
  const popup = readFileSync(new URL("../popup/popup.html", import.meta.url), "utf8");
  assert.ok(popup.indexOf('src="bili-page-entry-setting.js"') < popup.indexOf('src="popup.js"'));
});
