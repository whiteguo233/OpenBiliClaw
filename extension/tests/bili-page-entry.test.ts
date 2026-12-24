import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  BILI_PAGE_ENTRY_KEY,
  biliPageEntryWebUrl,
  isBiliPageEntryUrl,
} from "../src/shared/bili-page-entry.ts";

test("Bili recommendation entry is limited to HTTPS homepage and ordinary videos", () => {
  for (const path of ["/", "/?spm_id_from=333", "/zh-Hans", "/zh-Hans/", "/video/BV1r74y1e7Xp/?p=4", "/video/av123"]) {
    assert.equal(isBiliPageEntryUrl(`https://www.bilibili.com${path}`), true, path);
  }
  for (const path of [
    "/zh-Hans/about",
    "/video/",
    "/video/BV1r74y1e7Xp/comment",
    "/video/BV1r74y1e7Xp/?openbiliclaw_bili_task=1",
    "/video/BV1r74y1e7Xp#openbiliclaw_bili_task=1",
    "/list/watchlater",
    "/bangumi/play/ep123",
    "/search",
  ]) {
    assert.equal(isBiliPageEntryUrl(`https://www.bilibili.com${path}`), false, path);
  }
  for (const url of [
    undefined,
    "not a URL",
    "http://www.bilibili.com/",
    "https://space.bilibili.com/",
    "https://www.bilibili.com.evil.test/",
    "https://www.bilibili.com:9443/",
  ]) assert.equal(isBiliPageEntryUrl(url), false, url);
});

test("destination is only the configured Web path, and invalid endpoints fail closed", () => {
  assert.equal(
    biliPageEntryWebUrl({ scheme: "http", host: "127.0.0.1", port: 8420 }),
    "http://127.0.0.1:8420/web/",
  );
  assert.equal(
    biliPageEntryWebUrl({ scheme: "https", host: "backend.example.com", port: 443 }),
    "https://backend.example.com/web/",
  );
  assert.equal(
    biliPageEntryWebUrl({ scheme: "http", host: "backend.example.com", port: 8420 }), null,
  );
  for (const host of ["", "localhost@evil.test", "127.0.0.1/path", "localhost?token=test"]) {
    assert.equal(biliPageEntryWebUrl({ scheme: "https", host, port: 443 }), null, host);
  }
});

test("popup uses the shared storage key and has no pre-checked opt-in", () => {
  const js = readFileSync(new URL("../popup/bili-page-entry-setting.js", import.meta.url), "utf8");
  const html = readFileSync(new URL("../popup/popup.html", import.meta.url), "utf8");
  assert.ok(js.includes(`const key = "${BILI_PAGE_ENTRY_KEY}"`));
  const input = html.match(/<input id="cfgBiliPageEntry"[^>]*>/)?.[0];
  assert.ok(input && input.includes("data-settings-ignore-dirty") && input.includes("disabled"));
  assert.ok(!input?.includes("checked"));
});
