import assert from "node:assert/strict";
import test from "node:test";
import "../../src/openbiliclaw/web/shared/agent-chat.js";

const helper = globalThis.OpenBiliClawAgentChat;
const result = (tool_name, page, ok = true) => ({
  type: "tool_result", tool_name, ok, text: JSON.stringify(page),
});

test("ordinary turns never render research cards or a refinement form", () => {
  assert.equal(helper.researchCardsMarkup({ reply: "普通聊天" }, { refine: true }), "");
  const turn = { payload: { agent_events: [result("lookup_profile", {})] } };
  assert.equal(helper.researchCardsMarkup(turn, { refine: true }), "");
});

test("source cards trust only durable tool events, not assistant prose", () => {
  const url = "https://example.com/body";
  const turn = { reply: "https://unverified.example", payload: { agent_events: [
    result("search_platform_content", { items: [{ url }] }),
    result("read_content", { url, title: "<main>", content: "Read text", material: "body" }),
    result("read_content", { url: "https://example.com/history", item_key: "local", material: "body", content: "old" }),
    result("read_content", { url: "javascript:alert(1)", title: "bad", content: "text", material: "body" }),
    result("read_webpage", { url: "https://restricted.example" }, false),
  ] } };
  const markup = helper.researchCardsMarkup(turn);
  assert.match(markup, /已读正文/);
  assert.match(markup, /本地材料 · 未在线核实/);
  assert.match(markup, /未取得材料/);
  assert.match(markup, /&lt;main&gt;/);
  assert.doesNotMatch(markup, /javascript:|unverified\.example|restricted\.example|检索预览/);
});

test("successful transport with partial scope does not imply original documents were read", () => {
  const turn = { payload: { agent_events: [result("search_platform_content", {
    platform: "github", scope_complete: false, items: [{ url: "https://example.com/preview" }],
  })] } };
  const markup = helper.researchCardsMarkup(turn);
  assert.match(markup, /覆盖有限/);
  assert.match(markup, /检索预览 · 未读原文/);
  assert.doesNotMatch(markup, /已读正文/);
});
