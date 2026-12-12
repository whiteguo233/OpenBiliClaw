import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

import desktopCore from "../../src/openbiliclaw/web/desktop/assets/js/chat-agent-core.js";
await import("../../src/openbiliclaw/web/shared/agent-chat.js");
globalThis.location = new URL("http://test.local/m/");
const mobile = await import("../../src/openbiliclaw/web/js/api.js");
const popup = await import("../../extension/popup/popup-api.js");
const desktopSource = readFileSync(new URL("../../src/openbiliclaw/web/desktop/assets/js/app.js", import.meta.url), "utf8");

function desktopFunction(name) {
  const start = desktopSource.search(new RegExp(`    (?:async )?function ${name}\\(`));
  assert.ok(start >= 0, name);
  return desktopSource.slice(start, desktopSource.indexOf("\n    }\n", start) + 6);
}

function streamFetch(frames) {
  return async () => new Response(frames.join(""), {
    headers: { "Content-Type": "text/event-stream" },
  });
}

function frame(type, data) {
  return `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;
}

for (const [surface, api] of [["mobile", mobile], ["popup", popup]]) {
  test(`${surface}: a durable retry is distinguishable from a terminal error`, async () => {
    const previous = globalThis.fetch;
    globalThis.fetch = streamFetch([frame("error", { error: "正在后台重试", retrying: true })]);
    try {
      await assert.rejects(api.streamAgentChatTurn({ message: "你好" }), error => {
        assert.equal(error.agentRetrying, true);
        assert.equal(error.agentStreamError, true);
        return true;
      });
    } finally { globalThis.fetch = previous; }
  });
  test(`${surface}: EOF before done cannot report a completed agent turn`, async () => {
    const previous = globalThis.fetch;
    globalThis.fetch = streamFetch([frame("final", { text: "尚未持久化的答复" })]);
    try {
      await assert.rejects(api.streamAgentChatTurn({ message: "你好" }), /中断/);
    } finally { globalThis.fetch = previous; }
  });

  test(`${surface}: done acknowledges the completed agent turn`, async () => {
    const previous = globalThis.fetch;
    globalThis.fetch = streamFetch([frame("done", { reply: "已完成", turn_id: "t1" })]);
    try {
      const done = await api.streamAgentChatTurn({ message: "你好" });
      assert.equal(done.reply, "已完成");
    } finally { globalThis.fetch = previous; }
  });
}

test("desktop: EOF before done cannot finalize the agent stream", async () => {
  const context = vm.createContext({
    chatAgentCore: desktopCore, TextDecoder, withBearer: headers => headers,
    fetch: streamFetch([frame("final", { text: "尚未持久化的答复" })]),
    getApiBase: () => "/api", DEFAULT_API_BASE: "/api",
    ENDPOINTS: { chatAgentStream: "/chat/agent/stream" }, SHARED_CHAT_SESSION: "popup",
    handleAgentStreamEvent(name, _data, live) { if (name === "done") live.finished = true; },
  });
  vm.runInContext(desktopFunction("streamAgentChatTurn"), context);
  await assert.rejects(context.streamAgentChatTurn({
    turnId: "t1", message: "你好", live: { finished: false },
  }), /中断/);
});

test("research progress shows plain labels and counts empty result pages", () => {
  const chat = globalThis.OpenBiliClawAgentChat;
  assert.equal(chat.toolSummary("search_local_content", "search_local_content(query)"), "查找本地资料");
  assert.equal(chat.researchResultDetail("search_platform_content", '{"items":[]}', true), " · 本批 0 条");
  assert.equal(chat.researchResultDetail("read_content", '{"items":[]}', true), "");
  assert.equal(chat.researchResultDetail("read_content", '{"material":"metadata","title":"Blender"}', true), " · 元数据 · Blender");
});

test("desktop, mobile and popup show the same opened material and gaps on replay", () => {
  const shared = globalThis.OpenBiliClawAgentChat;
  const events = [];
  function add(name, result, ok = true) {
    const step = events.length + 1;
    events.push({ type: "tool_call", step, tool_name: name, arguments: {} },
      { type: "tool_result", step, tool_name: name, ok, text: JSON.stringify(result) });
  }
  const url = "https://example.org/doc";
  add("search_web", { results: [{ url }, { url: "https://unread.test/" }] });
  add("read_content", { url, content: "摘要", material: "description" });
  add("read_content", { url, content: "第一段", material: "body" });
  add("read_webpage", { url, title: "<img src=x>", content: "第二段" });
  add("read_content", { url, item_key: "local", content: "历史", material: "description" });
  add("read_content", { url: "javascript:alert(1)", content: "假正文", material: "body" });
  add("search_platform_content", {}, false);
  events.push({ type: "final", text: "回答" });
  const run = shared.agentRunFromEvents(events);
  const desktop = desktopCore.agentProcessMarkup(desktopCore.buildAgentProcess(events));
  for (const html of [desktop, shared.renderAgentRunMarkup(run, { collapsed: true }), shared.renderAgentRunMarkup(run, { compact: true })]) {
    assert.match(html, /检索 1 次 · 已读原文 1 份 · 仅概要 1 份 · 1 次未成功 · 1 份无法确认/);
    assert.match(html, /本地简介/);
    assert.match(html, /&lt;img src=x&gt;/);
    assert.doesNotMatch(html, /href="(?:javascript:|https:\/\/unread)|<img src=x>/);
  }
  assert.equal(shared.researchProgress([{ items: [{ name: "read_memory" }] }]), null);
  assert.equal(shared.researchResultDetail("search_web", '{"results":[{},{}]}', true), " · 本批 2 条");
});


test("concurrent source results stay on their steps and are readable after reload", () => {
  const shared = globalThis.OpenBiliClawAgentChat;
  const name = "search_platform_content";
  const events = [
    {type: "tool_call", tool_name: name, step: 1, arguments: {platform: "zhihu"}},
    {type: "tool_call", tool_name: name, step: 2, arguments: {platform: "v2ex"}},
    {type: "tool_result", tool_name: name, step: 2, ok: true, text: '{"items":[]}',summary: "v2ex · 本批未找到匹配 · 只查了最新和热门主题"},
    {type: "tool_result", tool_name: name, step: 1, ok: false, text: "失败",summary: "zhihu · 需要登录 <test>"},
    {type: "final", text: "回答"},
  ];
  const run = shared.agentRunFromEvents(events);
  assert.match(run.steps[0].items[0].resultSummary, /zhihu/);
  assert.match(shared.researchProgress(run.steps).summary, /2 个来源/);
  for (const html of [desktopCore.agentProcessMarkup(desktopCore.buildAgentProcess(events)),
    shared.renderAgentRunMarkup(run, { compact: true })]) {
    assert.match(html, /知乎<\/strong><span>需要登录 &lt;test&gt;/);
    assert.match(html, /V2EX<\/strong><span>本批未找到匹配，只查了最新和热门主题/);
    assert.doesNotMatch(html, /<test>/);
  }
});

test("source details show escaped timed passages and keep supplementary evidence distinct", () => {
  const shared = globalThis.OpenBiliClawAgentChat;
  const url = "https://www.youtube.com/watch?v=Y-rmzh0PI3c";
  const events = [
    { url, material: "subtitles", language: "zh-CN", content: "[02:20] 一段 <img onerror=alert(1)>" },
    { url, material: "subtitles", language: "zh-CN", content: "[02:25] 下一段" },
    { url: "https://bgm.tv/subject/1", material: "catalog", content: "评分" },
    { url: "https://www.bilibili.com/video/BV1234567890", material: "transcript", provenance: "本机转写前 40 秒", content: "[00:11] 文字", gap: "可能有误" }
  ].flatMap((row, i) => [
    { type: "tool_call", step: i + 1, tool_name: "read_content", arguments: { url: row.url } },
    { type: "tool_result", step: i + 1, tool_name: "read_content", ok: true, text: JSON.stringify(row) }
  ]);
  const { list, summary } = shared.researchProgress(shared.agentRunFromEvents(events).steps);
  assert.match(summary, /已读原文 1 份 · 补充材料 2 份/);
  assert.equal(list.match(/查看已读片段/g).length, 3);
  assert.match(list, /02:20.*&lt;img.*02:25.*下一段/);
  assert.match(list, /本机转写前 40 秒 · 可能有误/);
  assert.match(list, /download="字幕片段.txt" href="data:text\/plain;charset=utf-8,/);
  assert.match(list, /download="转写片段.txt"/);
  assert.equal(list.match(/ download=/g).length, 2);
  assert.doesNotMatch(list, /<img/);
});

test("a full track survives desktop and shared replay without merging it into the model preview", () => {
  const shared = globalThis.OpenBiliClawAgentChat;
  const url = "https://www.youtube.com/watch?v=Y-rmzh0PI3c";
  const events = [
    { type: "tool_call", step: 1, tool_name: "read_content", arguments: {url} },
    { type: "tool_result", step: 1, tool_name: "read_content", ok: true,
      text: JSON.stringify({url, material:"subtitles", content:"first", truncated:true}),
      caption_track: {complete:true,cues:[[1200,2600,"first"],[3612003,3614100,"later <img src=x>"]]} },
    { type: "final", text: "done" }
  ];
  const run = shared.agentRunFromEvents(events);
  for (const html of [desktopCore.agentProcessMarkup(desktopCore.buildAgentProcess(events)), shared.renderAgentRunMarkup(run,{collapsed:true}),shared.renderAgentRunMarkup(run,{compact:true})]) {
    assert.match(html, /查看字幕（2 条）/);
    assert.match(html, /later &lt;img src=x&gt;/);
    assert.doesNotMatch(html, /<img src=x>/);
    const files = [...html.matchAll(/download="([^"]+)" href="data:text\/plain;charset=utf-8,([^"]+)"/g)];
    assert.deepEqual(files.map(x => x[1]),["完整字幕轨.txt","完整字幕轨.srt"]);
    assert.match(decodeURIComponent(files[0][2]),/\[60:12\] later/);
    assert.match(decodeURIComponent(files[1][2]),/01:00:12,003 --> 01:00:14,100\r\nlater ＜img src=x＞/);
  }
  events[1].caption_track={complete:false,cues:[[0,null,"no end"]]};
  const partial=shared.researchProgress(shared.agentRunFromEvents(events).steps).list;
  assert.match(partial,/字幕片段.txt/);
  assert.doesNotMatch(partial,/完整字幕轨|\.srt/);
});
