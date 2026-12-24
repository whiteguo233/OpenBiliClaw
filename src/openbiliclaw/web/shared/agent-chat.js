/**
 * Agent chat loop shared helpers (「聊一聊」 M9).
 *
 * Classic script: installs ``globalThis.OpenBiliClawAgentChat`` so the mobile
 * web page (``/shared/agent-chat.js``), the desktop page and the extension
 * popup (copied to ``extension/popup/shared/`` by scripts/build.mjs) all share
 * one implementation of:
 *
 * - incremental SSE parsing for ``POST /api/chat/agent/stream``
 *   (``event: <type>\ndata: <json>\n\n`` frames, event name = AgentEvent type).
 *   The backend also emits ``delta`` frames (``{type, step, text}``) with
 *   incremental reply fragments; they are intentionally NOT reduced into
 *   the run model (history replay rebuilds text from ``thinking`` /
 *   ``final``) — each frontend renders them live on its own. Unknown event
 *   names are ignored by ``applyAgentEvent``, so old frontends tolerate
 *   the new frames;
 * - reducing the event stream (or a persisted ``payload.agent_events`` array)
 *   into a "process flow" run model (steps / tool calls / approvals /
 *   skill-switch suggestions / background-task proposals / final / error);
 * - markup rendering for the process flow, approval cards, skill-switch cards,
 *   background-task confirm cards, task-center rows and task-summary cards.
 *
 * Rendering is markup-only; interactive wiring happens in each frontend via
 * click delegation on the documented ``data-*`` hooks:
 *
 * - ``[data-agent-approval-action="approve|reject|reject-cancel|reject-submit"]``
 *   inside ``[data-approval-id]``; reject reason is read from
 *   ``input.agent-approval-reason`` inside the same card.
 * - ``[data-agent-skill-switch]`` (value = skill name) / ``[data-agent-skill-dismiss]``.
 * - ``[data-agent-task-confirm]`` inside ``[data-agent-task-proposal]``
 *   (prompt/title/skill carried as ``data-task-prompt`` etc.).
 * - ``[data-agent-task-open]`` / ``[data-agent-task-cancel]`` (``data-task-id``).
 * - ``[data-agent-suggestion-use]`` (summary carried as ``data-summary``).
 */
(function installAgentChat(global) {
  "use strict";

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function plainTextMarkup(value) {
    return escapeHtml(value).replace(/\n/g, "<br>");
  }

  const TOOL_LABELS = {
    search_local_content: "查找本地资料",
    search_platform_content: "搜索平台内容",
    read_content: "阅读原文",
    search_web: "搜索公开网页",
    read_webpage: "阅读网页",
    submit_purchase_choice: "核对型号与报价",
    prepare_discovery_source: "准备内容来源",
    trial_discovery_source: "试跑内容来源",
    activate_discovery_source: "启用内容来源",
    manage_discovery_source: "修改内容来源",
  };

  function toolDisplayName(name) {
    return TOOL_LABELS[name] || String(name || "操作");
  }

  function toolSummary(name, summary) {
    const value = String(summary || "");
    // Human-authored backend summaries may carry the exact source and change.
    // Only replace technical fallback summaries; full arguments stay in details.
    if (TOOL_LABELS[name] && (!value || value === name || value.startsWith(`${name}(`))) {
      return toolDisplayName(name);
    }
    return value || `${name}()`;
  }

  const materialTypes = { metadata: "元数据", title: "标题", description: "简介", subtitles: "字幕", transcript: "本机语音转写", catalog: "条目资料", excerpt: "平台片段", snapshot: "历史收录", readme: "README", body: "正文", web_text: "网页正文" };
  const researchSearch = new Set(["search_local_content", "search_platform_content", "search_web"]);
  const researchRead = new Set(["read_content", "read_webpage"]);

  function researchResultDetail(name, result, ok) {
    if (!ok || (!researchSearch.has(name) && !researchRead.has(name))) return "";
    try {
      const page = JSON.parse(result);
      if (researchRead.has(name)) {
        const kind = materialTypes[page.material] || (name === "read_webpage" ? "网页正文" : "");
        if (!kind) return "";
        const title = String(page.title || "").slice(0, 80);
        const source = String(page.provenance || kind).slice(0, 60);
        return " · " + source + (page.language ? " (" + String(page.language).slice(0, 15) + ")" : "") + (title ? " · " + title : "");
      }
      const rows = page.items || page.results;
      return Array.isArray(rows) ? ` · 本批 ${rows.length} 条` : "";
    } catch {
      return "";
    }
  }

  const researchLabels = new Map(Object.entries({
    bilibili: "B 站", zhihu: "知乎", xiaohongshu: "小红书", douyin: "抖音", weibo: "微博",
    github: "GitHub", youtube: "YouTube", tiktok: "TikTok", reddit: "Reddit", twitter: "X",
    linuxdo: "Linux.do", v2ex: "V2EX", bangumi: "Bangumi", instagram: "Instagram",
  }));

  function channelMarkup(channels) {
    if (!channels.size) return "";
    const items = Array.from(channels, ([source, labels]) => {
      const label = researchLabels.get(source) || source;
      return '<li><strong>' + escapeHtml(label) + '</strong><span>' +
        escapeHtml([...labels].join("，")) + '</span></li>';
    });
    return '<ul class="agent-channels" aria-label="各来源检索情况">' + items.join("") + '</ul>';
  }

  function trackView(track) {
    const cues = track?.cues;
    if (!Array.isArray(cues) || !cues.length || cues.length > 20000) return null;
    const pad = (n, digits = 2) => String(n).padStart(digits, "0");
    const valid = ms => Number.isSafeInteger(ms) && ms >= 0 && ms < 360000000;
    const stamp = ms => pad(Math.floor(ms / 3600000)) + ":" + pad(Math.floor(ms / 60000) % 60)
      + ":" + pad(Math.floor(ms / 1000) % 60) + "," + pad(ms % 1000, 3);
    const lines = [], blocks = [];
    for (const cue of cues) {
      if (!Array.isArray(cue) || typeof cue[2] !== "string" || !cue[2].trim()) return null;
      const [start, end, text] = cue;
      const time = valid(start) ? "[" + pad(Math.floor(start / 60000)) + ":" + pad(Math.floor(start / 1000) % 60) + "] " : "";
      lines.push(time + text);
      if (valid(start) && valid(end) && end > start) {
        const plain = text.replace(/\r?\n\s*\n/g, "\n").replace(/[<>]/g, c => c === "<" ? "＜" : "＞");
        blocks.push(String(lines.length) + "\r\n" + stamp(start) + " --> " + stamp(end) + "\r\n" + plain);
      }
    }
    return { text: lines.join("\n"), complete: track.complete === true, count: lines.length,
      srt: blocks.length === lines.length ? blocks.join("\r\n\r\n") + "\r\n" : "" };
  }

  function captionDownload(doc, track) {
    if (!["subtitles", "transcript"].includes(doc.kind)) return "";
    const speech = doc.kind === "transcript";
    const name = track?.complete ? (speech ? "整集转写" : "完整字幕轨") : (speech ? "转写片段" : "字幕片段");
    const link = (ext, data) => '<a download="' + name + '.' + ext + '" href="data:text/plain;charset=utf-8,' +
      encodeURIComponent(data.replace(/[\uD800-\uDFFF]/gu, "\uFFFD")) + '">保存' + name + '（' + ext.toUpperCase() + '）</a>';
    const text = [doc.title, doc.url, doc.note, ...(track ? [track.text] : doc.passages)].filter(Boolean).join("\n\n");
    return link("txt", text) + (track?.srt ? " " + link("srt", track.srt) : "");
  }

  // Rebuild from real tool events on every surface, including persisted turns.
  function researchProgress(steps) {
    let searches = 0, failed = 0, pending = 0, unknown = 0;
    const docs = new Map();
    const channels = new Map();
    for (const step of steps) {
      for (const item of step.toolCalls || step.items || []) {
        const name = item.toolName || item.name;
        if (!researchSearch.has(name) && !researchRead.has(name)) continue;
        const status = item.toolName ? (!item.result ? "running" : item.result.ok ? "ok" : "failed") : item.status;
        if (status === "running") { pending++; continue; }
        const summary = item.toolName ? item.result?.summary : item.resultSummary;
        if (researchSearch.has(name) && summary) {
          const [source, ...details] = String(summary).split(" · ");
          if (details.length) {
            if (!channels.has(source)) channels.set(source, new Set());
            for (const detail of details) channels.get(source).add(detail);
          }
        }
        if (status !== "ok") { failed++; continue; }
        if (researchSearch.has(name)) { searches++; continue; }
        try {
          const page = JSON.parse(item.toolName ? item.result.text : item.result);
          const url = new URL(page.url);
          if (!["http:", "https:"].includes(url.protocol) || !String(page.content || "").trim()) {
            unknown++;
            continue;
          }
          const kind = name === "read_webpage" ? "web_text" : page.material;
          const primary = ["body", "web_text", "subtitles", "readme"].includes(kind);
          const key = (page.item_key ? "local:" : "public:") + url.href;
          const previous = docs.get(key);
          if (previous && !primary && previous.kind !== kind) continue;
          const label = (page.item_key ? "本地" : "") + (materialTypes[kind] || "材料类型未知") + " · " + url.hostname.replace(/^www\./, "");
          const passages = previous?.kind === kind ? previous.passages : [];
          const content = String(page.content).slice(0, 4000);
          if (passages.length < 8 && !passages.includes(content)) passages.push(content);
          const note = [page.provenance, page.language, page.gap].filter(Boolean).join(" · ").slice(0, 240);
          const track = (item.toolName ? item.result?.captionTrack : item.captionTrack)
            || (previous?.kind === kind ? previous.track : null);
          docs.set(key, { url: url.href, title: String(page.title || url.hostname).slice(0, 80), primary, label, kind, note, passages, track });
        } catch { unknown++; }
      }
    }
    const items = [...docs.values()];
    if (!items.length && !searches && !pending && !failed && !unknown) return null;
    const full = items.filter(doc => doc.primary).length;
    const labels = [];
    if (channels.size) labels.push(channels.size + " 个来源");
    else if (searches) labels.push("检索 " + searches + " 次");
    labels.push("已读原文 " + full + " 份");
    const supplementary = items.filter(doc => ["catalog", "transcript", "excerpt", "snapshot"].includes(doc.kind)).length;
    if (supplementary) labels.push("补充材料 " + supplementary + " 份");
    const summaries = items.length - full - supplementary;
    if (summaries) labels.push("仅概要 " + summaries + " 份");
    if (failed) labels.push(failed + " 次未成功");
    if (unknown) labels.push(unknown + " 份无法确认");
    if (pending) labels.push("查询中");
    const rows = items.map(doc => {
      const link = '<a target="_blank" rel="noopener noreferrer" href="' + escapeHtml(doc.url) + '">' + escapeHtml(doc.title) + '</a>';
      const note = doc.note ? '<div class="agent-source-note">' + escapeHtml(doc.note) + '</div>' : "";
      const track = trackView(doc.track);
      const title = track ? "查看" + (doc.kind === "transcript" ? "转写" : "字幕") + "（" + track.count + " 条）" : "查看已读片段";
      const text = (track ? [track.text] : doc.passages).map(content => '<div dir="auto">' + escapeHtml(content) + '</div>').join("");
      const details = '<details class="agent-source-text"><summary>' + title + '</summary>' + note +
        '<div tabindex="0" role="region" aria-label="来源文字">' + text + '</div>' + captionDownload(doc, track) + '</details>';
      return '<li>' + escapeHtml(doc.label) + ' · ' + link + details + '</li>';
    });
    const sources = rows.length ? '<ul class="agent-sources" aria-label="本轮读取的资料">' + rows.join("") + '</ul>' : "";
    return { summary: labels.join(" · "), list: channelMarkup(channels) + sources };
  }

  // ── SSE parsing ──────────────────────────────────────────────
  /**
   * Incremental parser for ``text/event-stream`` bodies. Feed decoded text
   * chunks to ``push()``; each complete ``event:``/``data:`` frame with a JSON
   * object payload is delivered to ``onEvent(eventName, data)``. Malformed
   * frames are dropped so one bad line never kills the stream.
   */
  function createAgentSseParser(onEvent) {
    const emit = typeof onEvent === "function" ? onEvent : () => {};
    let buffer = "";
    let eventName = "";
    let dataLines = [];

    function dispatchFrame() {
      const name = eventName;
      const lines = dataLines;
      eventName = "";
      dataLines = [];
      if (!name || lines.length === 0) return;
      let data = null;
      try {
        data = JSON.parse(lines.join("\n"));
      } catch {
        data = null;
      }
      if (data && typeof data === "object") emit(name, data);
    }

    function processLine(rawLine) {
      const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
      if (line === "") {
        dispatchFrame();
        return;
      }
      if (line.startsWith(":")) return; // comment / heartbeat
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
        return;
      }
      if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).replace(/^ /, ""));
      }
    }

    return {
      push(chunk) {
        buffer += String(chunk ?? "");
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";
        for (const line of lines) processLine(line);
      },
      end() {
        if (buffer) {
          const rest = buffer;
          buffer = "";
          processLine(rest);
        }
        dispatchFrame();
      },
    };
  }

  // ── SSE read watchdog ────────────────────────────────────────
  const SSE_READ_WATCHDOG_MS = 60_000;

  /**
   * Read watchdog for SSE fetch streams. Pass ``signal`` to fetch() and call
   * ``reset()`` around every ``reader.read()``; when no byte arrives within
   * ``timeoutMs`` the request is aborted, so a silently dropped connection
   * (proxy idle timeout, NAT drop, iOS backgrounding) rejects instead of
   * hanging forever. Server heartbeat comment lines (``: ping``) count as
   * bytes and keep the watchdog fed. ``cancel()`` disarms it for good.
   */
  function createSseReadWatchdog({ timeoutMs = SSE_READ_WATCHDOG_MS } = {}) {
    const controller = new AbortController();
    let timer = null;
    const reset = () => {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      if (!(timeoutMs > 0) || controller.signal.aborted) return;
      timer = setTimeout(() => {
        timer = null;
        if (!controller.signal.aborted) {
          controller.abort(new Error("SSE 读取超时：连接可能已中断"));
        }
      }, timeoutMs);
    };
    return {
      signal: controller.signal,
      reset,
      cancel() {
        if (timer !== null) clearTimeout(timer);
        timer = null;
      },
    };
  }

  // ── Run model (过程流状态) ────────────────────────────────────
  function createAgentRun() {
    return {
      steps: [],
      approvals: [],
      skillSuggestion: null,
      taskProposal: null,
      stepLimitReached: false,
      stepLimitText: "",
      finalText: "",
      done: null,
      error: "",
      settled: false,
    };
  }

  function stepEntry(run, stepNumber) {
    const step = Math.max(1, Math.floor(Number(stepNumber) || 1));
    let entry = run.steps.find((item) => item.step === step);
    if (!entry) {
      entry = { step, thinking: "", items: [] };
      run.steps.push(entry);
      run.steps.sort((a, b) => a.step - b.step);
    }
    return entry;
  }

  function applyAgentEvent(run, type, data = {}) {
    if (!run || !type) return run;
    if (type === "thinking") {
      const entry = stepEntry(run, data.step);
      // One thinking event per intermediate hop; replace rather than append
      // so replaying the same log stays idempotent.
      entry.thinking = String(data.text || "");
      return run;
    }
    if (type === "tool_call") {
      const entry = stepEntry(run, data.step);
      const args = data.arguments && typeof data.arguments === "object" ? data.arguments : {};
      const item = {
        kind: "tool",
        name: String(data.tool_name || "tool"),
        arguments: args,
        summary: String(data.summary || ""),
        status: "running",
        result: "",
        truncated: false,
      };
      entry.items.push(item);
      if (item.name === "suggest_skill") {
        run.skillSuggestion = {
          skill: String(args.skill || ""),
          reason: String(args.reason || ""),
        };
      } else if (item.name === "start_background_task") {
        run.taskProposal = {
          prompt: String(args.prompt || ""),
          title: String(args.title || ""),
          skill: String(args.skill || ""),
        };
      }
      return run;
    }
    if (type === "tool_result") {
      const entry = stepEntry(run, data.step);
      const name = String(data.tool_name || "");
      const item = [...entry.items]
        .reverse()
        .find((candidate) => candidate.kind === "tool" && candidate.name === name
          && candidate.status === "running");
      if (item) {
        item.result = String(data.text || "");
        if (data.caption_track) item.captionTrack = data.caption_track;
        item.resultSummary = String(data.summary || "");
        item.truncated = data.truncated === true;
        item.status = data.ok === false ? "failed" : "ok";
      }
      return run;
    }
    if (type === "approval_request") {
      const approval = {
        approval_id: String(data.approval_id || ""),
        tool_name: String(data.tool_name || ""),
        arguments: data.arguments && typeof data.arguments === "object" ? data.arguments : {},
        summary: String(data.summary || ""),
        reason: String(data.reason || ""),
        impact: String(data.impact || ""),
        status: "pending",
        resultText: "",
      };
      run.approvals.push(approval);
      stepEntry(run, data.step).items.push({ kind: "approval", approval });
      return run;
    }
    if (type === "approval_result") {
      const approval = run.approvals.find(
        (item) => item.approval_id === String(data.approval_id || ""),
      );
      if (approval) {
        const decision = String(data.decision || "");
        if (decision === "approved") {
          approval.status = data.ok === false ? "failed" : "executed";
        } else if (decision) {
          approval.status = "rejected";
        }
        approval.resultText = String(data.text || "");
      }
      return run;
    }
    if (type === "step_limit_reached") {
      run.stepLimitReached = true;
      run.stepLimitText = String(data.text || "");
      return run;
    }
    if (type === "final") {
      // Exactly one per run; history replays persist up to ``final`` (the
      // endpoint-level ``done`` is not part of ``payload.agent_events``), so
      // this is also what marks a replayed run as settled.
      run.finalText = String(data.text || "");
      run.settled = true;
      return run;
    }
    if (type === "done") {
      run.done = {
        reply: String(data.reply || ""),
        turn_id: String(data.turn_id || ""),
        session_id: String(data.session_id || ""),
        skill: String(data.skill || ""),
      };
      if (!run.finalText && run.done.reply) run.finalText = run.done.reply;
      run.settled = true;
      return run;
    }
    if (type === "error") {
      run.error = String(data.error || "对话失败了，请稍后重试。");
      run.settled = true;
      return run;
    }
    return run;
  }

  /** Reduce a persisted ``payload.agent_events`` array into the same run. */
  function agentRunFromEvents(events) {
    const run = createAgentRun();
    for (const event of Array.isArray(events) ? events : []) {
      if (!event || typeof event !== "object") continue;
      applyAgentEvent(run, String(event.type || ""), event);
    }
    return run;
  }

  function agentEventsFromTurn(turn) {
    const payload = turn && typeof turn === "object" ? turn.payload : null;
    const events = payload && typeof payload === "object" ? payload.agent_events : null;
    return Array.isArray(events) ? events : [];
  }

  function agentRunStepCount(run) {
    return Array.isArray(run?.steps) ? run.steps.length : 0;
  }

  /** Keep an open rejection editor (including draft/focus) across polling renders. */
  function captureApprovalDrafts(root) {
    const drafts = [];
    for (const card of root?.querySelectorAll("[data-approval-id], [data-agent-approval-id]") || []) {
      const editor = card.querySelector(".agent-approval-reject");
      const input = editor?.querySelector("input.agent-approval-reason");
      if (!editor || editor.hidden || !input) continue;
      drafts.push({
        id: card.dataset.approvalId || card.dataset.agentApprovalId,
        editor,
        input,
        actionsHidden: card.querySelector(".agent-approval-actions")?.hidden === true,
        focused: input.ownerDocument?.activeElement === input,
      });
    }
    return drafts;
  }

  function restoreApprovalDrafts(root, drafts = []) {
    const cards = [...root?.querySelectorAll("[data-approval-id], [data-agent-approval-id]") || []];
    for (const draft of drafts) {
      const card = cards.find((item) => (item.dataset.approvalId || item.dataset.agentApprovalId) === draft.id);
      if (!card || !card.querySelector('[data-agent-approval-action="approve"], [data-approval-action="approve"]')) continue;
      const actions = card.querySelector(".agent-approval-actions");
      const editor = card.querySelector(".agent-approval-reject");
      if (editor) editor.replaceWith(draft.editor);
      else actions?.after(draft.editor);
      if (actions) actions.hidden = draft.actionsHidden;
      // A live stream may have folded its surrounding process since the user
      // opened this editor. Keep the active decision visible until it settles.
      for (let parent = card.parentElement; parent && parent !== root; parent = parent.parentElement) {
        if (parent.tagName === "DETAILS") parent.open = true;
      }
      if (draft.focused) draft.input.focus({ preventScroll: true });
      cards.splice(cards.indexOf(card), 1);
    }
  }

  // ── Skills ───────────────────────────────────────────────────
  function normalizeChatSkill(raw) {
    if (!raw || typeof raw !== "object") return null;
    const name = String(raw.name || "").trim();
    if (!name) return null;
    return {
      name,
      title: String(raw.title || "").trim() || name,
      description: String(raw.description || "").trim(),
      tools: Array.isArray(raw.tools) ? raw.tools.map(String) : [],
      source: raw.source === "custom" ? "custom" : "builtin",
      isDefault: raw.default === true,
    };
  }

  function normalizeChatSkillList(payload) {
    const items = Array.isArray(payload?.skills) ? payload.skills : [];
    return items.map(normalizeChatSkill).filter(Boolean);
  }

  function skillDisplayTitle(name, skills) {
    const found = (Array.isArray(skills) ? skills : []).find((skill) => skill.name === name);
    return found ? found.title : String(name || "") || "口味伙伴";
  }

  // ── Approvals ────────────────────────────────────────────────
  // 状态机 pending → approved → executing → executed / failed（approve 端点
  // 异步执行：响应只表示已入队，终态靠轮询 GET /api/chat/approvals 恢复）。
  const APPROVAL_STATUS_LABELS = {
    pending: "待批准",
    approved: "已批准",
    executing: "执行中…",
    executed: "已批准并执行",
    rejected: "已拒绝",
    expired: "已过期",
    failed: "执行失败",
  };
  const APPROVAL_TERMINAL_STATUSES = new Set(["executed", "failed", "rejected", "expired"]);

  function approvalStatusLabel(status) {
    return APPROVAL_STATUS_LABELS[String(status || "")] || String(status || "未知");
  }

  function isApprovalTerminalStatus(status) {
    return APPROVAL_TERMINAL_STATUSES.has(String(status || ""));
  }

  /** Normalize a GET /api/chat/approvals record into the run approval shape. */
  function normalizeApprovalRecord(record) {
    if (!record || typeof record !== "object") return null;
    const approvalId = String(record.approval_id || "").trim();
    if (!approvalId) return null;
    let status = String(record.status || "pending");
    if (status === "approved") status = "approved";
    if (record.error && (status === "executed" || status === "approved")) status = "failed";
    return {
      approval_id: approvalId,
      tool_name: String(record.tool_name || ""),
      arguments: record.arguments && typeof record.arguments === "object" ? record.arguments : {},
      summary: String(record.summary || ""),
      reason: String(record.reason || ""),
      impact: String(record.impact || ""),
      status,
      resultText: String(record.result || record.error || ""),
      session_id: String(record.session_id || ""),
      created_at: String(record.created_at || ""),
    };
  }

  function normalizeApprovalList(payload) {
    const items = Array.isArray(payload?.items) ? payload.items : [];
    return items.map(normalizeApprovalRecord).filter(Boolean);
  }

  /**
   * Classify a ``POST /api/chat/approvals/{id}/approve`` response.
   *
   * New protocol (async execution): the response carries ``queued`` and the
   * record sits in ``executing`` until a background task settles it; the
   * frontend polls ``GET /api/chat/approvals`` for the terminal state.
   * ``already_executed`` responses are the idempotent terminal reply.
   * Legacy backends executed synchronously and returned ``ok``/``result``
   * without a ``queued`` field — treat those as settled right away.
   */
  function normalizeApproveResponse(payload) {
    const record = payload && typeof payload === "object" ? payload : {};
    const approval = normalizeApprovalRecord(record.approval);
    if (!("queued" in record)) {
      return {
        kind: "settled",
        ok: record.ok !== false,
        resultText: String(record.result || approval?.resultText || ""),
        approval,
      };
    }
    if (record.already_executed === true) {
      return {
        kind: "settled",
        ok: record.ok !== false,
        resultText: String(record.result || approval?.resultText || ""),
        approval,
      };
    }
    return { kind: "queued", alreadyQueued: record.already_queued === true, approval };
  }

  /**
   * Merge a ``GET /api/chat/approvals`` record into a run's approval entry
   * (poll tracking + replay recovery of the intermediate ``executing`` state).
   * A terminal replay (``approval_result`` event) is authoritative and never
   * downgraded by a stale list snapshot.
   */
  function applyApprovalRecordToRun(run, record) {
    const normalized = normalizeApprovalRecord(record);
    if (!normalized || !run || !Array.isArray(run.approvals)) return null;
    const approval = run.approvals.find((item) => item.approval_id === normalized.approval_id);
    if (!approval) return null;
    if (isApprovalTerminalStatus(approval.status)) return approval;
    approval.status = normalized.status;
    if (normalized.resultText) approval.resultText = normalized.resultText;
    return approval;
  }

  // ── Tasks ────────────────────────────────────────────────────
  const AGENT_TASK_STATUS_LABELS = {
    pending: "排队中",
    running: "进行中",
    completed: "已完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断",
  };
  const AGENT_TASK_ACTIVE_STATUSES = new Set(["pending", "running"]);

  function agentTaskStatusLabel(status) {
    return AGENT_TASK_STATUS_LABELS[String(status || "")] || String(status || "未知");
  }

  function isAgentTaskActive(status) {
    return AGENT_TASK_ACTIVE_STATUSES.has(String(status || ""));
  }

  function normalizeAgentTask(raw) {
    if (!raw || typeof raw !== "object") return null;
    const taskId = String(raw.task_id || "").trim();
    if (!taskId) return null;
    return {
      ...raw,
      task_id: taskId,
      session_id: String(raw.session_id || ""),
      title: String(raw.title || "").trim() || String(raw.prompt || "").slice(0, 40),
      prompt: String(raw.prompt || ""),
      status: String(raw.status || "pending"),
      skill: String(raw.skill || ""),
      progress: String(raw.progress || ""),
      report: String(raw.report || ""),
      suggestions: Array.isArray(raw.suggestions) ? raw.suggestions : [],
      steps: Array.isArray(raw.steps) ? raw.steps : [],
      error: String(raw.error || ""),
    };
  }

  function isAgentTaskSummaryTurn(turn) {
    const payload = turn && typeof turn === "object" ? turn.payload : null;
    return Boolean(payload && typeof payload === "object" && payload.type === "agent_task_summary");
  }

  // ── Markup rendering ─────────────────────────────────────────
  function renderJsonBlock(value) {
    let text = "";
    try {
      text = JSON.stringify(value, null, 2);
    } catch {
      text = String(value ?? "");
    }
    return `<pre class="agent-detail-pre">${escapeHtml(text)}</pre>`;
  }

  function renderApprovalCardMarkup(approval, { compact = false } = {}) {
    if (!approval?.approval_id) return "";
    const status = String(approval.status || "pending");
    const statusLabel = approvalStatusLabel(status);
    const parts = [];
    parts.push(
      `<div class="agent-approval-card${compact ? " is-compact" : ""}" data-approval-id="${escapeHtml(approval.approval_id)}" data-status="${escapeHtml(status)}">`,
    );
    parts.push(
      `<div class="agent-approval-head"><span class="agent-approval-title">需要批准：${escapeHtml(toolDisplayName(approval.tool_name))}</span>`,
      `<span class="agent-approval-status" data-tone="${escapeHtml(status)}">${escapeHtml(statusLabel)}</span></div>`,
    );
    if (approval.summary) {
      parts.push(`<p class="agent-approval-summary">${plainTextMarkup(approval.summary)}</p>`);
    }
    if (approval.reason) {
      parts.push(`<p class="agent-approval-reason">理由：${plainTextMarkup(approval.reason)}</p>`);
    }
    if (approval.impact) {
      parts.push(`<p class="agent-approval-impact">影响：${plainTextMarkup(approval.impact)}</p>`);
    }
    if (approval.arguments && Object.keys(approval.arguments).length > 0) {
      parts.push(
        `<details class="agent-approval-args"><summary>参数</summary>${renderJsonBlock(approval.arguments)}</details>`,
      );
    }
    if (approval.resultText && status !== "pending") {
      parts.push(`<p class="agent-approval-result">${plainTextMarkup(approval.resultText)}</p>`);
    }
    if (status === "pending") {
      parts.push('<div class="agent-approval-actions">');
      parts.push(
        `<button type="button" class="agent-btn agent-btn-primary" data-agent-approval-action="approve">批准执行</button>`,
        `<button type="button" class="agent-btn agent-btn-secondary" data-agent-approval-action="reject">拒绝</button>`,
      );
      parts.push("</div>");
      parts.push(
        '<div class="agent-approval-reject" hidden>',
        '<input type="text" class="agent-approval-reason" placeholder="拒绝原因（可选）" maxlength="200">',
        '<div class="agent-approval-actions">',
        '<button type="button" class="agent-btn agent-btn-secondary" data-agent-approval-action="reject-submit">确认拒绝</button>',
        '<button type="button" class="agent-btn agent-btn-ghost" data-agent-approval-action="reject-cancel">取消</button>',
        "</div></div>",
      );
    }
    parts.push("</div>");
    return parts.join("");
  }

  function renderSkillSuggestionMarkup(suggestion) {
    if (!suggestion?.skill) return "";
    return [
      `<div class="agent-skill-card" data-skill="${escapeHtml(suggestion.skill)}">`,
      `<p class="agent-skill-card-text">阿B 建议切换到「${escapeHtml(suggestion.skill)}」`,
      suggestion.reason ? `：${plainTextMarkup(suggestion.reason)}` : "",
      "</p>",
      '<div class="agent-approval-actions">',
      `<button type="button" class="agent-btn agent-btn-primary" data-agent-skill-switch="${escapeHtml(suggestion.skill)}">切换</button>`,
      '<button type="button" class="agent-btn agent-btn-ghost" data-agent-skill-dismiss>先不换</button>',
      "</div></div>",
    ].join("");
  }

  function renderTaskProposalMarkup(proposal) {
    if (!proposal?.prompt) return "";
    return [
      `<div class="agent-task-proposal" data-agent-task-proposal`,
      ` data-task-prompt="${escapeHtml(proposal.prompt)}"`,
      ` data-task-title="${escapeHtml(proposal.title || "")}"`,
      ` data-task-skill="${escapeHtml(proposal.skill || "")}">`,
      `<p class="agent-task-proposal-text">建议转成后台任务${proposal.title ? `「${escapeHtml(proposal.title)}」` : ""}，完成后会把结果和建议带回这里。</p>`,
      `<p class="agent-task-proposal-prompt">${plainTextMarkup(proposal.prompt)}</p>`,
      '<div class="agent-approval-actions">',
      '<button type="button" class="agent-btn agent-btn-primary" data-agent-task-confirm>确认发起</button>',
      '<button type="button" class="agent-btn agent-btn-ghost" data-agent-task-dismiss>先不了</button>',
      "</div></div>",
    ].join("");
  }

  function renderToolItemMarkup(item, { compact = false } = {}) {
    const statusIcon = item.status === "ok" ? "✓" : item.status === "failed" ? "✗" : "…";
    const summary = toolSummary(item.name, item.summary) + researchResultDetail(item.name, item.result, item.status === "ok");
    const detail = [
      '<div class="agent-tool-detail">',
      renderJsonBlock(item.arguments),
      item.result
        ? `<pre class="agent-detail-pre agent-tool-result${item.status === "failed" ? " is-error" : ""}">${escapeHtml(item.result)}${item.truncated ? "\n…（结果已截断）" : ""}</pre>`
        : "",
      "</div>",
    ].join("");
    return [
      `<details class="agent-tool${compact ? " is-compact" : ""}" data-tool="${escapeHtml(item.name)}" data-status="${escapeHtml(item.status)}"${item.status === "running" ? " open" : ""}>`,
      `<summary><span class="agent-tool-name">${escapeHtml(summary)}</span><span class="agent-tool-state">${statusIcon}</span></summary>`,
      detail,
      "</details>",
    ].join("");
  }

  /**
   * Render the whole process flow. ``collapsed`` wraps the flow in a
   * ``<details>`` so completed turns collapse into a one-line summary;
   * live runs render expanded. Approval cards keep their action buttons
   * only while pending.
   */
  function renderAgentRunMarkup(run, { compact = false, collapsed = false } = {}) {
    if (!run || (run.steps.length === 0 && !run.error && !run.skillSuggestion && !run.taskProposal)) {
      return "";
    }
    const parts = [];
    for (const step of run.steps) {
      const stepParts = [];
      if (step.thinking) {
        stepParts.push(`<p class="agent-thinking">${plainTextMarkup(step.thinking)}</p>`);
      }
      for (const item of step.items) {
        if (item.kind === "approval") {
          stepParts.push(renderApprovalCardMarkup(item.approval, { compact }));
        } else {
          stepParts.push(renderToolItemMarkup(item, { compact }));
        }
      }
      if (stepParts.length > 0) {
        parts.push(`<div class="agent-step" data-step="${step.step}">${stepParts.join("")}</div>`);
      }
    }
    if (run.stepLimitReached) {
      parts.push(
        `<p class="agent-step-limit">已达到思考步数上限，先汇报了当前进展${run.stepLimitText ? `：${plainTextMarkup(run.stepLimitText)}` : "。"}</p>`,
      );
    }
    if (run.skillSuggestion) parts.push(renderSkillSuggestionMarkup(run.skillSuggestion));
    if (run.taskProposal) parts.push(renderTaskProposalMarkup(run.taskProposal));
    if (run.error) {
      parts.push(`<p class="agent-run-error" role="alert">${plainTextMarkup(run.error)}</p>`);
    }
    const progress = researchProgress(run.steps);
    const body = (progress?.list || "") + parts.join("");
    const label = progress ? escapeHtml(progress.summary) : "";
    if (!collapsed) {
      return `<div class="agent-run${compact ? " is-compact" : ""}" data-agent-run>${label}${body}</div>`;
    }
    const steps = agentRunStepCount(run);
    return [
      `<details class="agent-run is-collapsed${compact ? " is-compact" : ""}" data-agent-run>`,
      `<summary class="agent-run-toggle">${label || `执行过程（${steps} 步${run.settled ? "，已完成" : ""}）`}</summary>`,
      body,
      "</details>",
    ].join("");
  }

  /** Summary card for a ``payload.type === "agent_task_summary"`` turn. */
  function renderAgentTaskSummaryMarkup(payload, { markdown = null } = {}) {
    if (!payload || typeof payload !== "object") return "";
    const taskId = String(payload.task_id || "");
    const status = String(payload.task_status || "completed");
    const report = String(payload.report || payload.reply || "");
    const suggestions = Array.isArray(payload.suggestions) ? payload.suggestions : [];
    const parts = [
      `<div class="agent-task-summary" data-task-id="${escapeHtml(taskId)}">`,
      `<div class="agent-task-summary-head"><span>后台任务${escapeHtml(agentTaskStatusLabel(status))}</span>`,
      taskId
        ? `<button type="button" class="agent-btn agent-btn-ghost" data-agent-task-open="${escapeHtml(taskId)}">查看任务</button>`
        : "",
      "</div>",
    ];
    if (report) {
      const rendered = typeof markdown === "function" ? markdown(report) : plainTextMarkup(report);
      parts.push(`<div class="agent-task-summary-report chat-markdown">${rendered}</div>`);
    }
    if (suggestions.length > 0) {
      parts.push('<ul class="agent-task-suggestions">');
      for (const suggestion of suggestions.slice(0, 20)) {
        const summaryText = String(suggestion?.summary || "");
        if (!summaryText) continue;
        parts.push(
          `<li><span class="agent-task-suggestion-text">${plainTextMarkup(summaryText)}</span>`,
          `<button type="button" class="agent-btn agent-btn-secondary" data-agent-suggestion-use data-summary="${escapeHtml(summaryText)}">带入对话</button></li>`,
        );
      }
      parts.push("</ul>");
    }
    parts.push("</div>");
    return parts.join("");
  }

  // ── Task center markup ───────────────────────────────────────
  function renderAgentTaskRowMarkup(task, { compact = false } = {}) {
    if (!task?.task_id) return "";
    const active = isAgentTaskActive(task.status);
    return [
      `<div class="agent-task-row${compact ? " is-compact" : ""}" data-task-id="${escapeHtml(task.task_id)}" data-status="${escapeHtml(task.status)}">`,
      `<button type="button" class="agent-task-row-main" data-agent-task-open="${escapeHtml(task.task_id)}">`,
      `<span class="agent-task-row-title">${escapeHtml(task.title)}</span>`,
      task.progress ? `<span class="agent-task-row-progress">${plainTextMarkup(task.progress)}</span>` : "",
      "</button>",
      `<span class="agent-task-row-status" data-tone="${escapeHtml(task.status)}">${escapeHtml(agentTaskStatusLabel(task.status))}</span>`,
      active
        ? `<button type="button" class="agent-btn agent-btn-ghost" data-agent-task-cancel="${escapeHtml(task.task_id)}">取消</button>`
        : "",
      "</div>",
    ].join("");
  }

  /** Full task detail: process flow from the step log + report + suggestions. */
  function renderAgentTaskDetailMarkup(task, { compact = false, markdown = null } = {}) {
    if (!task?.task_id) return "";
    const parts = [
      `<div class="agent-task-detail" data-task-id="${escapeHtml(task.task_id)}">`,
      `<div class="agent-task-detail-head"><strong>${escapeHtml(task.title)}</strong>`,
      `<span class="agent-task-row-status" data-tone="${escapeHtml(task.status)}">${escapeHtml(agentTaskStatusLabel(task.status))}</span></div>`,
      `<p class="agent-task-detail-prompt">${plainTextMarkup(task.prompt)}</p>`,
    ];
    const run = agentRunFromEvents(task.steps);
    const runMarkup = renderAgentRunMarkup(run, { compact, collapsed: !isAgentTaskActive(task.status) });
    if (runMarkup) parts.push(runMarkup);
    if (task.error) {
      parts.push(`<p class="agent-run-error" role="alert">${plainTextMarkup(task.error)}</p>`);
    }
    if (task.report) {
      const rendered = typeof markdown === "function" ? markdown(task.report) : plainTextMarkup(task.report);
      parts.push(`<div class="agent-task-detail-report chat-markdown">${rendered}</div>`);
    }
    if (task.suggestions.length > 0) {
      parts.push('<ul class="agent-task-suggestions">');
      for (const suggestion of task.suggestions.slice(0, 20)) {
        const summaryText = String(suggestion?.summary || "");
        if (!summaryText) continue;
        parts.push(
          `<li><span class="agent-task-suggestion-text">${plainTextMarkup(summaryText)}</span>`,
          `<button type="button" class="agent-btn agent-btn-secondary" data-agent-suggestion-use data-summary="${escapeHtml(summaryText)}">带入对话</button></li>`,
        );
      }
      parts.push("</ul>");
    }
    if (isAgentTaskActive(task.status)) {
      parts.push(
        `<button type="button" class="agent-btn agent-btn-secondary" data-agent-task-cancel="${escapeHtml(task.task_id)}">取消任务</button>`,
      );
    }
    parts.push("</div>");
    return parts.join("");
  }

  function researchGuideMarkup() {
    return '<details class="research-topic-guide"><summary>调整深度研究范围</summary>' +
      '<form data-research-guide><label>想弄清的问题<input name="question" required maxlength="600"></label> ' +
      '<label>只用或排除哪些来源（可选）<input name="scope" maxlength="400"></label> ' +
      '<label>比较维度或时间范围（可选）<input name="criteria" maxlength="400"></label> ' +
      '<button type="submit">带入发送框</button></form>' +
      '<p>先明确范围，再发送。已有答案时，可以直接追问或用此表补充条件。</p></details>';
  }

  function researchPrompt(form) {
    const fields = new FormData(form);
    const question = String(fields.get("question") || "").trim();
    if (!question) return "";
    const scope = String(fields.get("scope") || "").trim();
    const criteria = String(fields.get("criteria") || "").trim();
    return ["请做深度研究，读取实际能访问的资料并注明出处；标明未读到或无法核对的部分。",
      "要研究的问题：" + question, scope && "来源范围：" + scope,
      criteria && "比较维度或时间范围：" + criteria].filter(Boolean).join("\n");
  }

  function researchCardsMarkup(turn, { refine = false } = {}) {
    const events = agentEventsFromTurn(turn);
    const screening = events.find(event => event?.type === "final" &&
      Array.isArray(event.research_screened_urls));
    const visible = screening ? new Set(screening.research_screened_urls.map(value => {
      try { return new URL(value).href; } catch { return ""; }
    })) : null;
    const cards = new Map();
    const blocked = new Set();
    const labels = { body: "已读正文", web_text: "已读网页", readme: "已读 README",
      snapshot: "本地历史 · 未在线核实", local: "本地材料 · 未在线核实", search_preview: "检索预览 · 未读原文" };
    function add(item, kind, replace) {
      if (!labels[kind]) return;
      let url;
      try { url = new URL(item.url); } catch { return; }
      if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return;
      if (visible && !visible.has(url.href)) return;
      if (!replace && cards.has(url.href)) return;
      cards.set(url.href, { title: String(item.title || url.hostname).slice(0, 160), kind });
    }
    for (const event of events) {
      if (event?.type !== "tool_result") continue;
      const name = String(event.tool_name || "");
      if (!researchRead.has(name) && !researchSearch.has(name)) continue;
      if (event.ok === false) {
        blocked.add(toolDisplayName(name));
        continue;
      }
      let data;
      try { data = JSON.parse(event.text); } catch { continue; }
      if (!data || typeof data !== "object") continue;
      if (researchSearch.has(name)) {
        const platform = researchLabels.get(data.platform) || toolDisplayName(name);
        if (data.degraded === true || data.scope_complete === false) {
          blocked.add(platform + "（覆盖有限）");
        }
        const items = data.items || data.results;
        if (Array.isArray(items)) {
          for (const item of items.slice(0, 12)) {
            if (item && typeof item === "object") add(item, "search_preview", false);
          }
        }
      } else if (String(data.content || "").trim()) {
        add(data, data.item_key ? "local" : name === "read_webpage" ? "web_text" : data.material, true);
      }
    }
    if (!cards.size && !blocked.size) return "";
    return '<section class="research-source-cards" aria-label="研究来源"><strong>研究来源</strong><ul>' +
      Array.from(cards).slice(0, 12).map(([url, item]) =>
        '<li><small>' + labels[item.kind] + '</small> <a href="' + escapeHtml(url) +
        '" target="_blank" rel="noopener noreferrer">' + escapeHtml(item.title) + '</a></li>').join("") +
      Array.from(blocked).slice(0, 6).map(name => '<li>未取得材料 · ' + escapeHtml(name) + '</li>').join("") +
      "</ul>" + (refine ? researchGuideMarkup() : "") + "</section>";
  }

  global.OpenBiliClawAgentChat = {
    researchGuideMarkup, researchPrompt, researchCardsMarkup,
    escapeHtml,
    researchResultDetail,
    researchProgress,
    toolDisplayName,
    toolSummary,
    createAgentSseParser,
    createSseReadWatchdog,
    SSE_READ_WATCHDOG_MS,
    createAgentRun,
    applyAgentEvent,
    agentRunFromEvents,
    agentEventsFromTurn,
    agentRunStepCount,
    captureApprovalDrafts,
    restoreApprovalDrafts,
    normalizeChatSkill,
    normalizeChatSkillList,
    skillDisplayTitle,
    approvalStatusLabel,
    isApprovalTerminalStatus,
    normalizeApprovalRecord,
    normalizeApprovalList,
    normalizeApproveResponse,
    applyApprovalRecordToRun,
    agentTaskStatusLabel,
    isAgentTaskActive,
    normalizeAgentTask,
    isAgentTaskSummaryTurn,
    renderApprovalCardMarkup,
    renderSkillSuggestionMarkup,
    renderTaskProposalMarkup,
    renderAgentRunMarkup,
    renderAgentTaskSummaryMarkup,
    renderAgentTaskRowMarkup,
    renderAgentTaskDetailMarkup,
  };
})(typeof globalThis !== "undefined" ? globalThis : window);
