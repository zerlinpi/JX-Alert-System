"use strict";
/* JX owner console. All provider, model and Feishu text is rendered with textContent only. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.JXConsole = api;
  if (typeof document !== "undefined" && typeof window !== "undefined") {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => api.start(document, window));
    else api.start(document, window);
  }
})(typeof self !== "undefined" ? self : this, function () {
  const LANES = {
    daily: { label: "广告日报" },
    review: { label: "广告异常复盘" },
    hourly: { label: "实时监控" },
  };
  const OUTBOX = {
    DELIVERED: ["已送达", "ok"], PENDING: ["等待发送", "info"], RETRY: ["等待重试", "warn"],
    PRE_SEND_RETRY: ["等待重试", "warn"], PREPARING: ["发送中", "info"], SUBMITTING: ["发送中", "info"],
    SENDING: ["发送中", "info"], DELIVERY_UNKNOWN: ["可能已提交（不自动重发）", "warn"], SKIPPED: ["已跳过", ""],
    EXPIRED: ["已过发送时段", ""], DEAD: ["发送失败", "bad"], REJECTED: ["飞书拒绝", "bad"],
  };
  const RUNS = { SUCCEEDED: ["已生成", "ok"], FAILED: ["生成失败", "bad"], SKIPPED: ["跳过", "warn"] };
  const RUN_DELIVERY = { pending: "等待或发送中", rejected: "飞书拒绝", failed: "发送失败", skipped: "跳过",
                         expired: "超时未发", uncertain: "待核实", missing: "缺少记录" };
  const TOGGLES = { daily: ["enabled", "to_group", "mention_operators", "to_lead"],
                    review: ["enabled", "to_group", "mention_operators", "to_lead", "to_operators", "weekly"],
                    hourly: ["enabled", "to_group", "mention_operators", "to_lead", "to_operators"] };
  // Match reports.settings.validate so a rejected field can be shown even in a collapsed rule.
  const HOURLY_LIMITS = {
    start_hour: ["开始时间", 0, 23], end_hour: ["结束时间", 1, 24],
    high_spend: ["高花费线", 1, 100000], low_spend: ["低花费起算", 0, 100000],
    min_clicks: ["最少点击", 1, 10000], acos_high: ["低转化 ACOS", 1, 1000], cvr_low: ["低转化 CVR", 0, 100],
    acos_good: ["高转化 ACOS", 1, 100], min_orders_good: ["最少广告订单", 1, 1000],
  };
  const INTEGERS = ["start_hour", "end_hour", "min_clicks", "min_orders_good"];
  const MAX_OPERATORS = 10;
  const MAX_LEADS = 10;
  const SKILL_STATES = {
    on: ["使用中", "ok"], off: ["已停用", ""], missing_tools: ["需开通工具", "warn"],
    not_installed: ["未安装", "warn"], write_off: ["写入未开启", ""], unsupported: ["不支持，不安装", "bad"],
  };
  const WRITES = {
    RUNNING: ["已提交，结果未知", "warn"], PREVIEW: ["预览（待二次确认）", "info"], EXECUTED: ["已执行", "ok"],
    FAILED: ["失败", "bad"], BLOCKED: ["已拦截，未执行", ""],
  };

  // Leads are lists since multiple leads (older servers answered one object or null).
  function leadList(value) {
    return Array.isArray(value) ? value : value ? [value] : [];
  }

  function leadNames(value) {
    return leadList(value).map((person) => person.name).join("、");
  }

  function skillState(entry) {
    const found = SKILL_STATES[entry && entry.state] || [entry && entry.state ? entry.state : "—", ""];
    const tools = (entry && entry.tools) || [];
    const kind = entry && entry.state;
    const detail = kind === "missing_tools" ? "当前 SparkX Token 没有提供：" + tools.join("、")
      : kind === "unsupported" ? "需要本系统不提供的工具：" + tools.join("、")
        : kind === "write_off" ? "开启「广告写入」后启用"
          : kind === "not_installed" ? "点「安装 / 更新」后可用" : "";
    return { text: found[0], tone: found[1], detail };
  }

  function writeLabel(status) {
    const found = WRITES[status];
    return found ? { text: found[0], tone: found[1] } : { text: status || "—", tone: "" };
  }

  function fileSize(bytes) {
    const number = Number(bytes);
    if (!Number.isFinite(number) || number < 0) return "—";
    return number < 1024 ? `${number} B` : number < 1024 * 1024 ? `${(number / 1024).toFixed(1)} KB`
      : `${(number / 1024 / 1024).toFixed(1)} MB`;
  }

  function statusLabel(status) {
    const found = OUTBOX[status];
    return found ? { text: found[0], tone: found[1] } : { text: status || "—", tone: "" };
  }

  function runLabel(status) {
    const found = RUNS[status];
    return found ? { text: found[0], tone: found[1] } : { text: status || "尚未运行", tone: "" };
  }

  function scheduleText(lane, config) {
    if (lane !== "hourly") return (config.weekly ? "每周一" : "每天") + " 08:30";
    const { start_hour: start, end_hour: end } = config;
    if ([start, end].some(value => value == null || value === "" || !Number.isInteger(Number(value)))
      || +start < 0 || +end > 24 || +start >= +end) return "时段待填写";
    const hour = value => String(+value).padStart(2, "0") + ":00";
    return hour(start) + "–" + hour(end) + " 每小时";
  }

  function laneResult(last) {
    if (!last) return "—";
    const analysis = last.status === "SUCCEEDED" && Number.isInteger(last.findings);
    const parts = [analysis ? "分析完成" : runLabel(last.status).text];
    if (last.report_date) parts.push(`美西报表日 ${last.report_date}`
      + (last.cutoff_hour ? ` ${String(last.cutoff_hour).padStart(2, "0")}:00 前` : ""));
    if (last.hours_checked_at) parts.push(`小时数据核验（北京）${formatTime(last.hours_checked_at)}`);
    if (analysis && last.findings > 0) parts.push(`筛出 ${last.findings} 项`);
    if (Number.isInteger(last.elapsed_seconds) && last.elapsed_seconds >= 0) {
      parts.push(`用时 ${durationText(last.elapsed_seconds)}`);
    }
    if (last.sparkx_calls) parts.push(`查询 SparkX ${last.sparkx_calls} 次`);
    if (last.tokens) parts.push(`Token ${formatTokens(last.tokens)}` + (last.model ? `（${last.model}）` : ""));
    if (last.message) parts.push(last.message);
    return parts.join("；");
  }

  function runDelivery(last) {
    if (!last) return { text: "—", tone: "" };
    const delivery = last.delivery || {};
    const missingFiles = delivery.missing_attachments || 0;
    const total = (delivery.total || 0) + missingFiles;
    const partial = last.reason === "PARTIAL_ROUTING" ? "部分提醒无可用收件人" : "";
    if (!total) {
      if (last.queued) {
        return { text: [`入队 ${last.queued} 条，回执待核实`, partial].filter(Boolean).join(" · "), tone: "warn" };
      }
      if (partial) return { text: partial, tone: "warn" };
      if (last.reason === "UNROUTED") return { text: "无可用收件人，未发送", tone: "bad" };
      if (last.reason === "FILTERED") return { text: "数据未通过核验，未发送", tone: "warn" };
      return { text: last.reason === "NO_FINDINGS" ? "本次无需发送" : "未入队", tone: "" };
    }
    const base = `送达 ${delivery.delivered || 0}/${total} 条`;
    const text = [base + (delivery.text_delivered ? `（文本补发 ${delivery.text_delivered} 条）` : "")];
    for (const [key, label] of Object.entries(RUN_DELIVERY)) {
      if (delivery[key]) text.push(`${label} ${delivery[key]} 条`);
    }
    if (missingFiles) text.push(`Excel 未生成 ${missingFiles} 份`);
    if (partial) text.push(partial);
    const tone = delivery.rejected || delivery.failed || delivery.expired || delivery.missing || missingFiles ? "bad"
      : delivery.skipped || delivery.uncertain || partial ? "warn" : delivery.delivered === total ? "ok" : "info";
    return { text: text.join(" · "), tone };
  }

  function formatTime(iso) {
    if (!iso) return "—";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "—";
    return new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
  }

  function parseBold(text) {
    const parts = String(text || "").split("**");
    return parts.map((part, index) => ({ text: part, bold: index % 2 === 1 })).filter((part) => part.text);
  }

  function cardText(card) {
    if (!card || !card.header || !card.body) return "";
    const lines = [card.header.title.content];
    for (const element of card.body.elements || []) {
      if (element.tag === "markdown") lines.push(element.content);
      else if (element.tag === "table") {
        const names = element.columns.map((column) => column.name);
        lines.push(element.columns.map((column) => column.display_name).join(" | "));
        for (const row of element.rows) lines.push(names.map((name) => row[name]).join(" | "));
      } else if (element.tag === "hr") lines.push("————————");
    }
    return lines.join("\n");
  }

  function siteOf(row) {
    return row.country_label || "—";
  }

  function storeCounts(rows, site) {
    const list = (rows || []).filter((row) => !site || siteOf(row) === site);
    return { all: list.length, unmapped: list.filter((row) => row.monitored && !(row.operators || []).length).length,
             paused: list.filter((row) => !row.monitored).length };
  }

  function siteOptions(rows) {
    const counts = new Map();
    for (const row of rows || []) counts.set(siteOf(row), (counts.get(siteOf(row)) || 0) + 1);
    return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "zh-CN"))
      .map(([label, count]) => ({ label, count }));
  }

  function filterStores(rows, query, kind, site) {
    const needle = String(query || "").trim().toLowerCase();
    return (rows || []).filter((row) => {
      if (site && siteOf(row) !== site) return false;
      if (kind === "unmapped" && !(row.monitored && !(row.operators || []).length)) return false;
      if (kind === "paused" && row.monitored) return false;
      if (!needle) return true;
      return [row.name, row.short_name, row.country_label, row.profile_id, ...(row.operators || []).map((person) => person.name)]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  }

  function formatTokens(value) {
    const number = Number(value);
    if (!Number.isFinite(number) || number <= 0) return "";
    return number >= 10000 ? `${(number / 10000).toFixed(1)} 万` : String(Math.round(number));
  }

  function durationText(seconds) {
    return seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
  }

  // What a lane's preview button area says about its latest preview job.
  function previewStateText(entry, now) {
    if (!entry || !entry.status) return { text: "", tone: "" };
    if (entry.status === "running") {
      const started = new Date(entry.started_at).getTime();
      const seconds = Number.isFinite(started) ? Math.max(0, Math.round(((now === undefined ? Date.now() : now) - started) / 1000)) : null;
      return { text: "预览生成中" + (seconds === null ? "…" : `（已用 ${durationText(seconds)}）`) + "，点「预览」查看进度", tone: "running" };
    }
    if (entry.status === "failed") return { text: "上次预览失败，可重新预览", tone: "failed" };
    return { text: `已生成预览 · ${formatTime(entry.finished_at)}（30 分钟内重复打开不会重新生成）`, tone: "" };
  }

  function mentionText(mentions) {
    return (mentions || []).map((person) => `${person.name}（${(person.stores || []).join("、")}）`).join("、");
  }

  function promptValue(text, fallback) {
    const value = String(text || "").trim();
    return value === String(fallback || "").trim() ? "" : value;
  }

  function invalidSetting(lane, field, message) {
    return Object.assign(new Error(message), { lane, field });
  }

  function lanePayload(values, defaults, onlyLane) {
    const lanes = {};
    for (const [lane, keys] of Object.entries(TOGGLES)) {
      if (onlyLane && lane !== onlyLane) continue;
      lanes[lane] = {};
      for (const key of keys) lanes[lane][key] = Boolean(values[lane] && values[lane][key]);
      lanes[lane].prompt = promptValue(values[lane] && values[lane].prompt, defaults && defaults[lane]);
      if (lanes[lane].prompt.length > 4000) throw invalidSetting(lane, "prompt", "任务说明不能超过 4000 字。");
      if (/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(lanes[lane].prompt)) {
        throw invalidSetting(lane, "prompt", "请移除任务说明中的无效控制字符。");
      }
    }
    if (!lanes.hourly) return lanes;
    for (const [key, [label, min, max]] of Object.entries(HOURLY_LIMITS)) {
      const raw = values.hourly ? values.hourly[key] : undefined;
      const number = Number(raw);
      if (raw === "" || raw == null || !Number.isFinite(number)) {
        throw invalidSetting("hourly", key, "请填写完整的监控阈值，缺少「" + label + "」。");
      }
      if (number < min || number > max || (INTEGERS.includes(key) && !Number.isInteger(number))) {
        throw invalidSetting("hourly", key, label + "须为 " + min + " 至 " + max + (INTEGERS.includes(key) ? " 的整数。" : " 之间的数。"));
      }
      lanes.hourly[key] = number;
    }
    if (lanes.hourly.start_hour >= lanes.hourly.end_hour) throw invalidSetting("hourly", "start_hour", "发送时段的开始须早于结束。");
    if (lanes.hourly.low_spend >= lanes.hourly.high_spend) throw invalidSetting("hourly", "low_spend", "低花费起算须小于高花费线。");
    return lanes;
  }

  function setupSteps(overview) {
    const data = overview || {};
    const sparkx = data.sparkx || {}, deepseek = data.deepseek || {}, feishu = data.feishu || {};
    const skills = data.skills || {}, stores = data.stores || {};
    return [
      { key: "sparkx", title: "保存 SparkX MCP Token", detail: "DeepSeek 通过它读取广告数据（只读）", done: Boolean(sparkx.configured), view: "sparkx" },
      { key: "skills", title: "安装 SparkX 官方 Skills", detail: "让 DeepSeek 按官方方法查询和分析", done: Boolean(skills.installed), view: "sparkx" },
      { key: "deepseek", title: "配置 DeepSeek", detail: "三条通知和飞书问答都由 DeepSeek 完成", done: Boolean(deepseek.configured), view: "deepseek" },
      { key: "recipients", title: "确认通知群和负责人", detail: "通知群、总负责人、广告负责人",
        done: Boolean(feishu.group && feishu.company_lead && feishu.ad_lead), view: "notifications" },
      { key: "operators", title: "为店铺指定运营（可选）", detail: "指定后群消息会 @ 出问题店铺的运营",
        done: Boolean(stores.mapped), view: "stores", optional: true },
      { key: "delivery", title: "开启飞书发送", detail: "服务器配置 FEISHU_ENABLED、APP_DRY_RUN、SCHEDULER_ENABLED",
        done: Boolean(feishu.delivery_enabled && feishu.scheduler_enabled), view: null },
    ];
  }

  function start(doc, win) {
    if (doc.documentElement.dataset.jxStarted) return;  // One set of listeners per page.
    doc.documentElement.dataset.jxStarted = "1";
    const $ = (id) => doc.getElementById(id);
    const csrf = doc.querySelector('meta[name="jx-console-csrf"]').content;
    const state = { view: "overview", overview: null, stores: null, filter: "all", site: "", selected: new Set(), members: null,
                    dialog: null, reports: null, saved: null, recipients: null, groups: null, sparkx: null,
                    deepseek: null, skills: null, editingLane: "daily" };
    // Latest preview job per lane (kept while the drawer is closed) and the lane shown in the drawer.
    const previews = {};
    const drawer = { lane: null, rendered: null, attention: false };
    let skillsRequest = null;

    // ---------------------------------------------------------------- helpers
    function el(tag, text, className) {
      const node = doc.createElement(tag);
      if (text !== undefined && text !== null) node.textContent = String(text);
      if (className) node.className = className;
      return node;
    }

    function badge(label) {
      return el("span", label.text, "badge" + (label.tone ? " " + label.tone : ""));
    }

    function setBadge(node, label) {
      node.textContent = label.text;
      node.className = "badge" + (label.tone ? " " + label.tone : "");
    }

    function row(cells) {
      const tr = doc.createElement("tr");
      for (const cell of cells) {
        const td = doc.createElement("td");
        if (cell instanceof win.Node) td.append(cell); else td.textContent = cell === null || cell === undefined ? "—" : String(cell);
        tr.append(td);
      }
      return tr;
    }

    function fill(id, rows, empty, columns) {
      const body = $(id);
      body.replaceChildren(...rows);
      if (!rows.length) {
        const td = el("td", empty, "muted");
        td.colSpan = columns;
        const tr = doc.createElement("tr");
        tr.append(td);
        body.append(tr);
      }
    }

    function notice(id, text, tone) {
      const node = $(id);
      node.textContent = text || "";
      node.className = "notice" + (tone ? " " + tone : "");
      node.hidden = !text;
    }

    function toast(text, tone) {
      const node = el("div", text, "toast" + (tone ? " " + tone : ""));
      node.setAttribute("role", tone === "error" ? "alert" : "status");
      $("toasts").append(node);
      win.setTimeout(() => node.remove(), tone === "error" ? 7000 : 3500);
    }

    async function api(path, options) {
      const init = { method: (options && options.method) || "GET", credentials: "same-origin", headers: {} };
      if (init.method === "POST") {
        init.headers["Content-Type"] = "application/json";
        init.headers["X-CSRF-Token"] = csrf;
        init.body = JSON.stringify((options && options.body) || {});
      }
      const response = await win.fetch(path, init);
      let data = null;
      try { data = await response.json(); } catch (error) { data = null; }
      if (response.status === 401) { win.location.assign("/console/login"); throw new Error("登录已过期，请重新登录。"); }
      if (!response.ok) {
        const error = new Error((data && data.error) || "请求失败，请稍后重试。");
        error.status = response.status;
        throw error;
      }
      return data;
    }

    async function guarded(action, busy) {
      if (busy) { busy.disabled = true; busy.setAttribute("aria-busy", "true"); }
      try { return await action(); }
      catch (error) { toast(error.message, "error"); return null; }
      finally { if (busy) { busy.disabled = false; busy.removeAttribute("aria-busy"); } }
    }

    // ---------------------------------------------------------------- dialogs
    function syncScrollLock() {
      // While a dialog or the drawer is open the page behind it must not scroll.
      const open = [...doc.querySelectorAll(".overlay")].some((overlay) => !overlay.hidden);
      doc.documentElement.classList.toggle("scroll-locked", open);
    }

    function openOverlay(id, focus) {
      // The user can open quick search while a preview or member list is loading.
      if (menu.open) menu.close();
      const overlay = $(id);
      overlay.hidden = false;
      syncScrollLock();
      const target = focus || overlay.querySelector("input, select, textarea, button");
      if (target && target.focus) target.focus();
    }

    function closeOverlay(id) {
      $(id).hidden = true;
      if (id === "preview-drawer") drawer.lane = null;  // the job keeps running; the lane shows its state
      syncScrollLock();
    }

    function scrollToTop() {
      const scroller = doc.scrollingElement || doc.documentElement;
      if (scroller) scroller.scrollTop = 0;
    }

    for (const overlay of doc.querySelectorAll(".overlay")) {
      overlay.addEventListener("click", (event) => {
        if (event.target === overlay || event.target.closest("[data-close]")) closeOverlay(overlay.id);
      });
    }
    doc.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      for (const overlay of doc.querySelectorAll(".overlay")) if (!overlay.hidden) closeOverlay(overlay.id);
    });

    // ---------------------------------------------------------------- overview
    function stat(title, value, detail, tone, view) {
      const node = el("article", null, "stat");
      const head = el("div", null, "stat-head");
      head.append(el("h2", title));
      if (tone) head.append(badge(tone));
      node.append(head, el("strong", value), ...[].concat(detail).filter(Boolean).map((line) => el("span", line, "detail")));
      if (view) {
        const link = el("button", view === "stores" ? "管理" : "设置", "button ghost small link");
        link.setAttribute("aria-label", link.textContent + title);
        link.type = "button";
        link.addEventListener("click", () => {
          if (view === "notifications") selectSettings(false);
          show(view);
        });
        head.append(link);
      }
      return node;
    }

    function renderSetup(data) {
      const steps = setupSteps(data);
      const required = steps.filter((step) => !step.optional);
      const done = required.filter((step) => step.done).length;
      $("setup-panel").hidden = done === required.length;
      $("setup-pending").textContent = required.filter(step => !step.done).map(step => step.title).join("、");
      setBadge($("setup-progress"), { text: `已完成 ${done}/${required.length}`, tone: done === required.length ? "ok" : "info" });
      $("setup-steps").replaceChildren(...steps.map((step, index) => {
        const item = el("li", null, "step" + (step.done ? " done" : ""));
        const text = doc.createElement("div");
        text.append(el("strong", step.title), el("span", step.detail, "muted"));
        let action;
        if (step.done) action = badge({ text: "已完成", tone: "ok" });
        else if (step.view) {
          action = el("button", "去设置", "button secondary small");
          action.type = "button";
          action.addEventListener("click", () => {
            if (step.key === "recipients") selectSettings(false);
            show(step.view);
          });
        } else action = badge({ text: "需服务器配置", tone: "warn" });
        item.append(el("span", step.done ? "✓" : String(index + 1), "step-mark"), text, action);
        return item;
      }));
    }

    function runDetails(last) {
      if (!last) return "暂无记录";
      const text = laneResult(last);
      const split = text.indexOf("；");
      const tone = runLabel(last.status).tone;
      if (split < 0) return el("span", text, "run-label " + tone);
      const details = el("details", null, "run-details " + tone);
      const label = last.findings > 0 && last.status === "SUCCEEDED" ? "筛出 " + last.findings + " 项" : text.slice(0, split);
      details.append(el("summary", label), el("p", text.slice(split + 1)));
      return details;
    }

    async function loadOverview() {
      const data = await guarded(() => api("/console/api/overview"));
      if (!data) return;
      state.overview = data;
      const sparkx = data.sparkx || {}, deepseek = data.deepseek || {}, feishu = data.feishu || {}, stores = data.stores || {};
      const skills = data.skills || {};
      renderSetup(data);
      $("status-cards").replaceChildren(
        stat("SparkX MCP", sparkx.configured ? "已配置" : "未配置",
          skills.installed ? `官方 Skills ${skills.release || ""}（${skills.count} 个）` : "官方 Skills 未安装",
          !sparkx.configured ? { text: "待配置", tone: "warn" }
            : (data.writes || {}).enabled ? { text: "广告写入已开启", tone: "warn" } : { text: "只读", tone: "ok" }, "sparkx"),
        stat("DeepSeek", deepseek.configured ? (deepseek.model || "已配置") : "未配置",
          deepseek.configured ? (deepseek.thinking === false ? "深度思考已关闭" : "深度思考已开启") : "未配置时三条通知不会运行",
          deepseek.configured ? { text: "已配置", tone: "ok" } : { text: "待配置", tone: "warn" }, "deepseek"),
        stat("飞书发送", feishu.delivery_enabled ? "已开启" : (feishu.dry_run ? "演练模式" : "未开启"),
          "通知群：" + (feishu.group || "未设置") + (feishu.bot_enabled ? " · 机器人已开启" : " · 机器人未开启"),
          !feishu.delivery_enabled ? { text: "不发送", tone: "warn" }
            : feishu.scheduler_enabled ? { text: "定时开启", tone: "ok" } : { text: "定时关闭", tone: "warn" }, "notifications"),
        stat("店铺", `${stores.monitored || 0} / ${stores.authorized || 0}`,
          [`纳入通知 / 授权店铺 · 已分配 ${stores.mapped || 0} 家`,
           Object.keys(stores.sites || {}).length ? "纳入通知：" + Object.entries(stores.sites)
             .sort((a, b) => b[1] - a[1]).map(([site, count]) => `${site} ${count}`).join(" · ") : ""], null, "stores"));
      const lanes = data.lanes || {};
      fill("lane-rows", Object.entries(LANES).map(([key, meta]) => {
        const lane = lanes[key] || {}, last = lane.last || null;
        const when = scheduleText(key, lane);
        return row([meta.label, when, badge(lane.enabled ? { text: "开启", tone: "ok" } : { text: "关闭", tone: "" }),
          last ? formatTime(last.at) : "—", runDetails(last), badge(runDelivery(last))]);
      }), "", 6);
      fill("recent-rows", (data.recent || []).map((item) => row([formatTime(item.created_at), item.lane, item.recipient,
        badge(statusLabel(item.status))])), "还没有发送记录。", 4);
    }

    // ---------------------------------------------------------------- stores
    function chips(people, emptyText) {
      const span = el("span", null, "chips");
      if (!people || !people.length) { span.append(el("span", emptyText, "chip empty")); return span; }
      for (const person of people) span.append(el("span", person.name || person.id, "chip"));
      return span;
    }

    function visibleStores() {
      return state.stores ? filterStores(state.stores.rows, $("store-search").value, state.filter, state.site) : [];
    }

    function renderSites(rows) {
      const options = siteOptions(rows);
      if (state.site && !options.some((option) => option.label === state.site)) state.site = "";
      const all = el("option", `全部站点（${rows.length}）`);
      all.value = "";
      $("store-site").replaceChildren(all, ...options.map((option) => {
        const node = el("option", `${option.label}（${option.count}）`);
        node.value = option.label;
        return node;
      }));
      $("store-site").value = state.site;
    }

    function renderBulk() {
      const count = state.selected.size;
      $("bulk-bar").hidden = count === 0;
      $("bulk-count").textContent = `已选 ${count} 家店铺`;
      const visible = visibleStores();
      const all = $("select-all");
      const chosen = visible.filter((store) => state.selected.has(store.profile_id)).length;
      all.checked = visible.length > 0 && chosen === visible.length;
      all.indeterminate = chosen > 0 && chosen < visible.length;
    }

    function renderStores() {
      const data = state.stores;
      if (!data) return;
      $("roster-time").textContent = data.roster_at ? "更新于 " + formatTime(data.roster_at) : "尚未刷新";
      renderSites(data.rows);
      const counts = storeCounts(data.rows, state.site);
      for (const span of doc.querySelectorAll("[data-count]")) span.textContent = String(counts[span.dataset.count]);
      for (const button of doc.querySelectorAll("[data-filter]")) button.setAttribute("aria-pressed", String(button.dataset.filter === state.filter));
      const rows = visibleStores().map((store) => {
        const check = doc.createElement("input");
        check.type = "checkbox";
        check.checked = state.selected.has(store.profile_id);
        check.setAttribute("aria-label", "选择 " + store.short_name);
        check.addEventListener("change", () => {
          if (check.checked) state.selected.add(store.profile_id); else state.selected.delete(store.profile_id);
          check.closest("tr").classList.toggle("selected", check.checked);
          renderBulk();
        });
        const name = el("div", null, "store-name");
        name.append(el("strong", store.short_name || store.name));
        if (store.name && store.short_name && store.name !== store.short_name) name.append(el("span", store.name));
        if (!store.authorized) name.append(el("span", "授权已失效", "danger-text"));
        const toggle = el("label", null, "switch");
        const input = doc.createElement("input");
        input.type = "checkbox"; input.setAttribute("role", "switch"); input.checked = store.monitored;
        input.setAttribute("aria-label", "纳入通知 " + store.short_name);
        input.addEventListener("change", () => saveStores({ [store.profile_id]: { monitored: input.checked } }, input,
          input.checked ? `${store.short_name} 已纳入通知。` : `${store.short_name} 已暂停通知。`));
        toggle.append(input, el("span", null, "switch-track"));
        const edit = el("button", "编辑运营", "button ghost small");
        edit.type = "button";
        edit.addEventListener("click", () => openMembers({ mode: "operators", stores: [store] }));
        const tr = row([check, name, store.country_label, store.store_type === "vendor" ? "Vendor" : store.store_type === "seller" ? "Seller" : "—",
          chips(store.operators, "未映射运营"), toggle, edit]);
        tr.cells[0].className = "col-check";
        tr.cells[6].className = "col-actions";
        if (check.checked) tr.classList.add("selected");
        return tr;
      });
      fill("store-rows", rows, data.rows.length ? "没有符合条件的店铺。" : "还没有店铺：请先在「SparkX MCP」保存 Token，再点「从 SparkX 刷新店铺」。", 7);
      renderBulk();
    }

    async function loadStores() {
      const data = await guarded(() => api("/console/api/stores"));
      if (data) {
        state.stores = data;
        const known = new Set(data.rows.map((store) => store.profile_id));
        for (const key of [...state.selected]) if (!known.has(key)) state.selected.delete(key);
        renderStores();
      }
    }

    async function saveStores(changes, control, message) {
      const rows = new Map((state.stores.rows || []).map((store) => [store.profile_id, store]));
      const body = { revision: state.stores.revision, changes: {} };
      for (const [key, change] of Object.entries(changes)) {
        const store = rows.get(key);
        if (!store) continue;
        body.changes[key] = { monitored: change.monitored === undefined ? store.monitored : change.monitored,
                              operator_ids: change.operator_ids || store.operators.map((person) => person.id) };
      }
      const data = await guarded(() => api("/console/api/stores/save", { method: "POST", body }), control);
      if (data) { state.stores = data; renderStores(); toast(message || "已保存。"); }
      else await loadStores();
      return data;
    }

    async function members(force) {
      if (!state.members || force) {
        const data = await api("/console/api/members");
        state.members = data.members || [];
      }
      return state.members;
    }

    function renderMembers() {
      const dialog = state.dialog;
      const container = $("member-list");
      const needle = $("member-search").value.trim().toLowerCase();
      const items = (state.members || []).filter((person) => !needle || person.name.toLowerCase().includes(needle));
      const legend = container.querySelector("legend");
      container.replaceChildren(...(legend ? [legend] : []), ...items.map((person) => {
        const label = el("label", null, "check");
        const input = doc.createElement("input");
        input.type = "checkbox";
        input.name = "member"; input.value = person.id; input.checked = dialog.selected.has(person.id);
        input.addEventListener("change", () => {
          if (input.checked) dialog.selected.add(person.id); else dialog.selected.delete(person.id);
          renderMemberHint();
        });
        label.append(input, doc.createTextNode(person.name));
        return label;
      }));
      if (!items.length) container.append(el("p", "没有匹配的群成员。", "muted"));
      renderMemberHint();
    }

    function renderMemberHint() {
      const dialog = state.dialog;
      const count = dialog.selected.size;
      $("member-hint").textContent = dialog.mode === "lead" ? `已选 ${count} 位（最多 ${MAX_LEADS} 位），每人都私聊接收。`
        : `已选 ${count} 位（每家店最多 ${MAX_OPERATORS} 位）` + (dialog.stores.length > 1 ? "；保存后替换所选店铺的运营。" : "");
    }

    async function openMembers(options) {
      try { await members(options.mode === "lead"); } catch (error) { toast(error.message, "error"); return; }
      const initial = options.mode === "lead" ? leadList(options.current).map((person) => person.id)
        : options.stores.length === 1 ? options.stores[0].operators.map((person) => person.id) : [];
      state.dialog = { ...options, selected: new Set(initial) };
      $("member-dialog-title").textContent = options.mode === "lead" ? (options.kind === "company" ? "选择总负责人" : "选择广告负责人") : "指定运营";
      $("member-dialog-subtitle").textContent = options.mode === "lead" ? "从通知群成员中选择，可多选，私聊接收。"
        : options.stores.length === 1 ? `${options.stores[0].short_name} · ${options.stores[0].country_label}` : `批量设置 ${options.stores.length} 家店铺`;
      $("member-clear").hidden = options.mode !== "lead";
      $("member-search").value = "";
      renderMembers();
      openOverlay("member-dialog", $("member-search"));
    }

    // ---------------------------------------------------------------- notifications
    function renderRecipients() {
      const data = state.recipients;
      $("current-group").textContent = (data.group_detail && data.group_detail.name) || data.group || "未设置";
      $("load-groups").textContent = data.group_detail?.chat_id || data.group ? "更换" : "选择通知群";
      for (const kind of ["company", "ad"]) {
        const names = leadNames(data[kind]);
        const chip = $("lead-" + kind);
        chip.textContent = names || "未设置";
        chip.className = "chip" + (names ? "" : " empty");
      }
    }

    function defaultPrompt(lane) {
      return ((state.reports && state.reports.default_prompts) || {})[lane] || "";
    }

    function renderPromptState(lane) {
      const area = doc.querySelector(`#lanes-form [data-lane="${lane}"] textarea[name="prompt"]`);
      const custom = promptValue(area.value, defaultPrompt(lane));
      doc.querySelector(`[data-prompt-state="${lane}"]`).textContent = custom ? "已自定义" : (defaultPrompt(lane) ? "使用默认说明" : "未填写");
    }

    function selectSettings(rules) {
      $("lanes-form").hidden = !rules;
      $("recipient-settings").hidden = rules;
      for (const tab of doc.querySelectorAll("[data-settings]")) {
        tab.setAttribute("aria-pressed", String((tab.dataset.settings === "rules") === rules));
      }
    }

    function renderRuleList(values, dirty) {
      const titles = Object.fromEntries(Object.entries(LANES).map(([key, meta]) => [key, meta.label]));
      const people = state.recipients;
      const count = Object.values(values).filter(rule => rule.enabled).length;
      $("rule-count").textContent = (dirty ? "未保存 · " : "") + count + " / 3 项启用";
      const saved = JSON.parse(state.saved);
      for (const [lane, config] of Object.entries(values)) {
        const section = $("edit-" + lane);
        const open = state.editingLane === lane;
        section.hidden = !open;
        section.classList.toggle("off", !config.enabled);
        section.querySelector(".switch-text").textContent = config.enabled ? "已启用" : "已停用";
        section.querySelector('[name="enabled"]').setAttribute("aria-label", "启用" + titles[lane]);
        const mention = section.querySelector('[name="mention_operators"]');
        mention.disabled = !config.to_group;
        mention.closest("label").hidden = !config.to_group;
        const targets = [];
        if (config.to_group) targets.push(people && !(people.group || people.group_detail?.chat_id)
          ? "通知群未设置" : lane === "review" ? "群内简报" : "通知群");
        if (config.to_lead) {
          const kind = lane === "daily" ? "company" : "ad";
          const title = kind === "company" ? "总负责人" : "广告负责人";
          targets.push(title + (people && !leadNames(people[kind]) ? "未设置" : ""));
        }
        if (config.to_operators) targets.push("对应运营");
        const when = scheduleText(lane, config);
        let tr = $("rule-" + lane);
        if (!tr) {
          const edit = el("button", "", "button ghost small");
          edit.type = "button";
          edit.setAttribute("aria-controls", section.id);
          edit.addEventListener("click", () => {
            state.editingLane = section.hidden ? lane : null;
            renderDirty();
          });
          tr = row([el("strong", titles[lane]), "", "", el("span"), edit]);
          tr.id = "rule-" + lane;
          $("rule-rows").append(tr);
        }
        tr.classList.toggle("selected", open);
        const [title, timing, target, enabled, action] = tr.cells;
        title.querySelector("strong").textContent = titles[lane];
        if (JSON.stringify(saved[lane]) !== JSON.stringify(config)) title.querySelector("strong").append(el("small", "未保存"));
        timing.textContent = when;
        target.replaceChildren();
        if (!targets.length) targets.push("未选接收对象");
        targets.forEach((label, index) => {
          const missing = label.endsWith("未设置");
          const item = el(missing ? "button" : "span", label);
          if (missing) {
            item.type = "button";
            item.addEventListener("click", () => {
              selectSettings(false);
              (label.startsWith("通知群") ? $("load-groups") :
                doc.querySelector(lane === "daily" ? '[data-lead="company"]' : '[data-lead="ad"]')).focus();
            });
          }
          if (config.enabled && (missing || label === "未选接收对象")) item.className = "unassigned";
          if (index) target.append("、");
          target.append(item);
        });
        setBadge(enabled.firstChild, config.enabled ? { text: "启用", tone: "ok" } : { text: "停用", tone: "" });
        action.firstChild.setAttribute("aria-expanded", String(open));
        action.firstChild.setAttribute("aria-label", (open ? "收起" : "编辑") + titles[lane]);
        action.firstChild.textContent = open ? "收起" : "编辑";
      }
    }

    function renderLanes(submitted) {
      const lanes = state.reports.lanes;
      const saved = {};
      for (const section of doc.querySelectorAll("#lanes-form [data-lane]")) {
        const lane = section.dataset.lane;
        saved[lane] = {};
        for (const input of section.querySelectorAll("input, textarea")) {
          const name = input.name, value = lanes[lane][name];
          const property = input.type === "checkbox" ? "checked" : "value";
          saved[lane][name] = property === "checked" ? Boolean(value) : name === "prompt" ? value || defaultPrompt(lane) : String(value);
          // A save updates the baseline for every field, but leaves edits made during the request intact.
          if (!submitted || input[property] === submitted[lane][name]) input[property] = saved[lane][name];
        }
        renderPromptState(lane);
      }
      if (!$("rule-daily")) $("rule-rows").replaceChildren();
      state.saved = JSON.stringify(saved);
      $("lanes-updated").textContent = state.reports.updated_at ? "上次保存：" + formatTime(state.reports.updated_at) : "当前为默认设置";
      renderDirty();
    }

    function formValues() {
      const values = {};
      for (const section of doc.querySelectorAll("#lanes-form [data-lane]")) {
        const lane = section.dataset.lane;
        values[lane] = {};
        for (const input of section.querySelectorAll("input, textarea")) {
          values[lane][input.name] = input.type === "checkbox" ? input.checked : input.value;
        }
      }
      return values;
    }

    function renderDirty() {
      if (!state.reports) return;
      const values = formValues();
      const dirty = JSON.stringify(values) !== state.saved;
      $("lanes-savebar").hidden = !dirty;
      doc.querySelector('[data-settings="rules"]').textContent = dirty ? "通知规则 · 未保存" : "通知规则";
      renderRuleList(values, dirty);
    }

    function showSettingError(error) {
      if (error.lane && error.field) {
        state.editingLane = error.lane;
        selectSettings(true);
        renderDirty();
        const input = $("edit-" + error.lane).querySelector('[name="' + error.field + '"]');
        const collapsed = input.closest("details");
        if (collapsed) collapsed.open = true;
        input.focus();
        input.scrollIntoView?.({ block: "center" });
      }
      toast(error.message, "error");
    }

    async function loadNotifications() {
      const previousReports = state.reports;
      const [recipients, reports] = await Promise.all([
        guarded(() => api("/console/api/recipients")), guarded(() => api("/console/api/reports"))]);
      if (recipients) { state.recipients = recipients; renderRecipients(); }
      // Reloading recipients or returning to this page must not overwrite an unsaved draft.
      if (reports && state.reports === previousReports && !$("save-lanes").disabled && $("lanes-savebar").hidden) {
        state.reports = reports;
        renderLanes();
      }
      else if (state.reports) renderDirty();
      // Previews started earlier (also before a page reload) are still on the server for 30 minutes.
      for (const lane of Object.keys(LANES)) {
        if (previews[lane]) { renderPreviewState(lane); continue; }
        api("/console/api/reports/preview?lane=" + lane).then((data) => { if (data && data.job) trackPreview(lane, data); })
          .catch(() => {});
      }
    }

    function renderCard(value) {
      const container = el("article", null, "feishu-card");
      const header = el("header", value.header.title.content, value.header.template || "");
      const body = el("div", null, "card-body");
      for (const element of value.body.elements) {
        if (element.tag === "markdown") {
          for (const line of String(element.content).split("\n")) {
            const paragraph = doc.createElement("p");
            for (const part of parseBold(line)) paragraph.append(part.bold ? el("strong", part.text) : doc.createTextNode(part.text));
            body.append(paragraph);
          }
        } else if (element.tag === "table") {
          const wrap = el("div", null, "table-scroll");
          const table = doc.createElement("table");
          const head = doc.createElement("thead");
          const tr = doc.createElement("tr");
          for (const column of element.columns) tr.append(el("th", column.display_name));
          head.append(tr);
          const tbody = doc.createElement("tbody");
          for (const item of element.rows) tbody.append(row(element.columns.map((column) => item[column.name])));
          table.append(head, tbody);
          wrap.append(table);
          body.append(wrap);
        } else if (element.tag === "hr") body.append(doc.createElement("hr"));
      }
      container.append(header, body);
      return container;
    }

    function previewInfo(info) {
      const usage = info.usage || {};
      const cutoff = info.cutoff_hour ? ` ${String(info.cutoff_hour).padStart(2, "0")}:00 前` : "";
      return [info.report_date ? "美西 " + info.report_date + cutoff : "",
              info.previous_window ? (cutoff ? "前 7 日同时段 " : "前 7 日基准 ") + info.previous_window.join(" ~ ") : "",
        info.hours_checked_at ? `小时数据核验（北京）${formatTime(info.hours_checked_at)}` : "",
        info.day ? "美西 " + info.day : "", info.profiles !== undefined ? `店铺 ${info.profiles} 家` : "",
        info.sparkx_calls !== undefined && info.sparkx_calls !== null ? `SparkX 查询 ${info.sparkx_calls} 次` : "",
        info.findings !== undefined ? `提醒 ${info.findings} 个` : "", info.seconds !== undefined ? `用时 ${info.seconds} 秒` : "",
        usage.total_tokens ? `Token ${formatTokens(usage.total_tokens)}` + (usage.prompt_cache_hit_tokens
          ? `（缓存命中 ${formatTokens(usage.prompt_cache_hit_tokens)}）` : "") : "",
        info.model || ""].filter(Boolean).join(" · ");
    }

    // Preview jobs live on the server. Asking again for a lane returns its running job, or the finished one
    // for the same settings, so closing the drawer by accident never costs a second DeepSeek run.
    function trackPreview(lane, data) {
      const entry = previews[lane] || (previews[lane] = { timer: null, failures: 0 });
      for (const key of ["job", "status", "result", "error", "started_at", "finished_at", "sent", "current", "reused"]) {
        if (data[key] !== undefined) entry[key] = data[key];
      }
      renderPreviewState(lane);
      if (drawer.lane === lane) renderDrawer();
      if (entry.status === "running") schedulePreviewPoll(lane);
    }

    function schedulePreviewPoll(lane) {
      const entry = previews[lane];
      if (!entry || entry.timer) return;
      entry.timer = win.setTimeout(async () => {
        entry.timer = null;
        const job = entry.job;
        let data;
        try {
          data = await api("/console/api/reports/preview?job=" + encodeURIComponent(job));
          entry.failures = 0;
        } catch (error) {
          if (entry.job !== job) return;
          if (error.status === 404 || ++entry.failures >= 5) trackPreview(lane, { status: "failed", error: error.message });
          else schedulePreviewPoll(lane);  // a passing network error: keep following the job
          return;
        }
        if (entry.job === job) trackPreview(lane, data);
      }, win.JX_PREVIEW_INTERVAL || 3000);
    }

    function renderPreviewState(lane) {
      const node = doc.querySelector(`[data-preview-state="${lane}"]`);
      if (!node) return;
      const label = previewStateText(previews[lane]);
      node.textContent = label.text;
      node.className = "preview-state" + (label.tone ? " " + label.tone : "");
    }

    function renderDrawer() {
      const lane = drawer.lane, entry = previews[lane];
      if (!lane || !entry) return;
      const running = entry.status === "running", done = entry.status === "done";
      const result = done ? (entry.result || {}) : null;
      $("preview-progress").hidden = !running;
      if (running) {
        const label = previewStateText(entry);
        $("preview-progress-text").textContent = "DeepSeek 正在调用 SparkX 查询并撰写…" +
          label.text.replace(/^预览生成中/, "").replace(/，点「预览」查看进度$/, "") + "，通常需要 1–10 分钟。可以先关闭，稍后再点「预览」回来查看。";
      }
      notice("preview-error", entry.status === "failed" ? (entry.error || "预览失败。") : "", "error");
      const stale = entry.current === false;
      notice("preview-notice", stale ? "正在显示的是修改设置之前开始生成的预览；" + (running ? "完成后" : "") + "点「重新生成」可按当前设置重新预览。"
        : done && entry.reused ? `这是 ${formatTime(entry.finished_at)} 生成的预览，没有重新调用 DeepSeek；需要最新数据请点「重新生成」。` : "",
        stale ? "warn" : "");
      const key = `${lane}:${entry.job}:${entry.status}`;
      if (drawer.rendered !== key) {
        drawer.rendered = key;
        const cards = result ? result.cards || [] : [];
        const pages = lane === "review" ? result?.info?.review_pages : null;
        const paginated = Array.isArray(pages) && pages.length > 1 && pages.length === cards.length
          && pages.every((label) => typeof label === "string" && label.trim());
        const picker = $("preview-operator");
        $("preview-operator-field").hidden = !paginated;
        picker.replaceChildren(...(paginated ? pages.map((label, index) => {
          const option = el("option", label);
          option.value = String(index);
          return option;
        }) : []));
        const content = (paginated ? cards.slice(0, 1) : cards).map(renderCard);
        if (result && !cards.length) content.push(el("p", result.text || "没有内容。", "muted"));
        $("preview-cards").replaceChildren(...content);
        $("preview-text").textContent = result ? result.text || "" : "";
        $("preview-plain").hidden = !cards.length;
      }
      $("preview-info").textContent = result ? previewInfo(result.info || {}) : "只读：预览不会排队或发送消息。";
      $("preview-regenerate").disabled = running;
      renderTestSend(lane, entry, result);
    }

    function renderTestSend(lane, entry, result) {
      const cards = result ? (result.cards || []).length : 0;
      $("test-send").disabled = !cards;
      const review = lane === "review";
      const kind = lane === "daily" ? "company" : "ad";
      const known = Boolean(state.recipients);
      const names = known ? leadNames(state.recipients[kind]) : "";
      const lead = lane === "daily" ? "总负责人" : "广告负责人";
      $("test-group-label").textContent = review ? "群内提醒（无明细）" : "通知群";
      $("test-lead-label").textContent = lead + (names ? `（${names}）` : known ? "（未设置）" : "");
      $("test-to-lead").disabled = known && !names;
      if (known && !names) $("test-to-lead").checked = false;
      const mentions = result && result.info ? result.info.mentions || [] : [];
      const mentionNames = review ? mentions.map((entry) => entry.name).join("、") : mentionText(mentions);
      $("test-mention-label").textContent = mentions.length ? "@ 对应运营：" + mentionNames : "@ 对应运营（这份预览没有可 @ 的运营）";
      $("test-mention").disabled = !mentions.length;
      if (!mentions.length) $("test-mention").checked = false;
      const sent = (entry.sent || []).map((name) => (name === "group" ? (review ? "群内提醒" : "通知群") : lead));
      const excel = result?.info?.excel ? "和 Excel 文件" : "";
      const unsent = review ? `群里只发简短提醒。广告负责人私聊接收完整复盘${excel}。`
        : "发送的就是上面这份预览" + (excel ? "和它的 Excel 文件" : "") + "，不会再调用 DeepSeek，也不计入定时发送。";
      const sentLabel = review ? `测试已排队（${sent.join("、")}）` : `已发送测试到：${sent.join("、")}`;
      $("test-send-hint").textContent = !result ? "预览生成后可以发送测试。" : !cards ? "这份预览没有内容，无法发送测试。"
        : sent.length ? `${sentLabel}。同一份预览不会重复发给同一对象；需要新内容请「重新生成」。`
          : unsent;
      if (drawer.attention && cards) {
        drawer.attention = false;
        $("test-send").classList.remove("lane-attention");
        void $("test-send").offsetWidth;  // restart the highlight animation
        $("test-send").classList.add("lane-attention");
        $("test-send-button").focus();
      }
    }

    async function requestPreview(lane, options) {
      const { fresh = false, button = null, test = false } = options || {};
      let lanes;
      try { lanes = lanePayload(formValues(), state.reports.default_prompts, lane); } catch (error) { showSettingError(error); return; }
      const body = { lane, draft: lanes[lane] };
      if (fresh) body.fresh = true;
      const data = await guarded(() => api("/console/api/reports/preview", { method: "POST", body }), button);
      if (!data) return;
      drawer.lane = lane;
      drawer.attention = test;
      $("preview-title").textContent = "预览 · " + LANES[lane].label;
      if ($("preview-drawer").hidden) openOverlay("preview-drawer", doc.querySelector("#preview-drawer [data-close]"));
      trackPreview(lane, data);
      if (fresh && data.reused) toast("预览正在生成，完成后再重新生成。", "warn");
    }

    async function sendTest(button) {
      const lane = drawer.lane, entry = previews[lane];
      if (!entry || entry.status !== "done") return;
      const body = { job: entry.job, to_group: $("test-to-group").checked, to_lead: $("test-to-lead").checked && !$("test-to-lead").disabled,
                     mention: $("test-mention").checked && !$("test-mention").disabled };
      if (!body.to_group && !body.to_lead) { toast("请至少选择一个接收对象。", "warn"); return; }
      const data = await guarded(() => api("/console/api/reports/test-send", { method: "POST", body }), button);
      if (!data) return;
      trackPreview(lane, { sent: data.sent });
      if (data.status === "QUEUED") toast(`测试消息已排队（${data.cards === undefined ? data.queued : data.cards} 张卡片` +
        (data.files ? ` + ${data.files} 个 Excel` : "") + (data.mentions ? `，@ ${data.mentions} 位运营` : "") +
        "），约 10 秒内发出，可在「发送记录」查看结果。");
      else toast("这份预览已经发送过测试，没有重复发送。", "warn");
    }

    // ---------------------------------------------------------------- sparkx & deepseek
    function facts(id, entries) {
      const list = $(id);
      list.replaceChildren();
      for (const [term, value] of entries) {
        const dd = el("dd");
        dd.append(value instanceof win.Node ? value : String(value ?? "—"));
        list.append(el("dt", term), dd);
      }
    }

    const skillSearch = $("skill-search"), skillFilter = $("skill-filter");
    function filterSkills() {
      const query = skillSearch.value.trim().toLowerCase(), filter = skillFilter.value;
      // Keep hidden checkboxes in the DOM so saving never resets a filtered-out choice.
      const items = $("skills-rows").querySelectorAll("tr[data-kind]");
      let visible = 0;
      for (const item of items) {
        item.hidden = Boolean((filter && filter !== item.dataset.kind && filter !== item.dataset.usage)
          || (query && !item.textContent.toLowerCase().includes(query)));
        if (!item.hidden) visible++;
      }
      $("skill-count").textContent = !items.length ? "" : visible ? "显示 " + visible + " / " + items.length + " 个" : "没有匹配的技能";
      $("skill-clear").disabled = !skillSearch.value && !filter;
    }
    skillSearch.addEventListener("input", filterSkills);
    skillFilter.addEventListener("change", filterSkills);
    $("skill-clear").addEventListener("click", () => {
      skillSearch.value = skillFilter.value = "";
      filterSkills();
      skillSearch.focus();
    });

    function renderSkills(data) {
      const installed = data.installed;
      setBadge($("skills-badge"), installed ? { text: "已安装", tone: "ok" } : { text: "未安装", tone: "warn" });
      const entries = [["来源", "GitHub " + (data.source || "SparkXAI/SparkXAI-MCP")]];
      if (installed) {
        entries.push(["版本", `${installed.release || installed.ref || "—"}` + (installed.commit ? `（${installed.commit.slice(0, 7)}）` : "")],
          ["安装时间", formatTime(installed.installed_at)]);
      }
      const sync = data.sync;
      if (sync?.checked_at) entries.push(["上次检查", formatTime(sync.checked_at)]);
      const labels = { updated: "已同步官方更新", current: "已是最新", recent: "已完成最近一次检查", busy: "其他进程正在同步，稍后可再查看" };
      if (sync?.error || sync?.state === "error" || sync?.state === "failed") {
        entries.push(["同步失败", sync.error || "请稍后重试。"]);
      } else if (labels[sync?.state]) {
        entries.push(["同步状态", labels[sync.state]]);
      }
      const last = sync?.last_update;
      if (last) {
        const changes = [["新增", last.added], ["更新", last.updated], ["移除", last.removed]].filter(([, names]) => names?.length);
        if (changes.length) {
          const details = el("details");
          details.append(el("summary", changes.map(([label, names]) => `${label} ${names.length} 个`).join(" · ")));
          for (const [label, names] of changes) details.append(el("p", label + "：" + names.join("、")));
          entries.push(["上次变更", details]);
        }
      }
      if (data.latest) {
        const latest = data.latest;
        const changes = [["可新增", latest.added], ["可更新", latest.updated ?? latest.outdated],
                         ["官方已移除", latest.removed]].filter(([, names]) => names?.length);
        let version = `${latest.release || "—"}（${[latest.updated_at, latest.commit?.slice(0, 7)].filter(Boolean).join(" · ") || "—"}）`;
        if (installed && !changes.length) {
          version += latest.revision_changed ? "，官方提交已更新，待同步核对正文" : "，可用 Skills 已是最新";
        }
        entries.push(["官方最新", version]);
        for (const [label, names] of changes) entries.push([label, `${names.length} 个 · ${names.join("、")}`]);
        if (latest.blocked?.length) {
          const names = latest.blocked.map((skill) => `${skill.name}（${skill.tools.join("、")}）`);
          entries.push(["暂不可安装", `${names.length} 个需要未接入工具 · ${names.join("、")}`]);
        }
      }
      if (data.error) entries.push(["检查结果", data.error]);
      facts("skills-facts", entries);
      state.skills = data;
      const catalog = data.catalog && data.catalog.length ? data.catalog
        : (data.skills || []).map((skill) => ({ ...skill, state: "on", tools: [] }));
      fill("skills-rows", catalog.map((skill) => {
        const label = skillState(skill);
        const box = doc.createElement("input");
        box.type = "checkbox";
        box.dataset.skill = skill.name;
        // Write Skills follow the 「广告写入」 switch; only optional read Skills can be ticked here.
        const fixed = Boolean(skill.required) || Boolean(skill.write);
        box.checked = skill.state === "on" || skill.state === "missing_tools"
          || (Boolean(skill.required) && !skill.write && skill.state !== "unsupported" && skill.state !== "not_installed");
        box.disabled = fixed || skill.state === "unsupported" || skill.state === "not_installed";
        box.setAttribute("aria-label", "启用 " + skill.name);
        const name = el("div", null, "skill-name");
        name.append(el("strong", skill.name), el("span", skill.write ? "写入（随「广告写入」开关）"
          : skill.required ? "基础（始终启用）" : "选装", "muted"));
        const status = el("div", null, "skill-state");
        status.append(badge(label));
        if (label.detail) status.append(el("span", label.detail, "muted"));
        const tools = skill.mcp_tools || [], scopes = skill.scopes || [];
        const details = el("details");
        const counts = [`${tools.length} 个工具`];
        if (scopes.length) counts.push(`${scopes.length} 项权限`);
        if (skill.reference_count) counts.push(`${skill.reference_count} 份参考资料`);
        details.append(el("summary", counts.join(" · ")));
        if (tools.length) details.append(el("p", "工具：" + tools.join("、")));
        if (scopes.length) details.append(el("p", "权限：" + scopes.join("、")));
        const item = row([box, name, skill.version || "—", status, tools.length || scopes.length ? details : counts.join(" · "),
          skill.description || "—"]);
        item.dataset.kind = skill.write ? "write" : "read";
        item.dataset.usage = skill.state === "on" ? "on" : "off";
        return item;
      }), "尚无官方 Skills，可点「立即同步」获取。", 6);
      filterSkills();
      const used = catalog.filter((skill) => skill.state === "on").length;
      const present = catalog.filter((skill) => skill.state !== "unsupported" && skill.state !== "not_installed");
      const writes = present.filter((skill) => skill.write).length;
      const blocked = catalog.filter((skill) => skill.state === "unsupported").length;
      const waiting = catalog.filter((skill) => skill.state === "not_installed").length;
      $("skills-summary").textContent = catalog.length ? `已安装 ${present.length} 个（写入 ${writes} 个），使用中 ${used} 个` +
        (waiting ? `；${waiting} 个待安装` : "") + (blocked ? `；${blocked} 个需要本系统不提供的工具，未安装` : "") : "";
      $("tool-chips").replaceChildren(...(data.read_tools || []).map((name) => el("span", name, "chip mono")));
    }

    // Both saves use the same server revision. A pending edit freezes the other form.
    let grants, currentPerson, storeCatalog, savedGrantCount, grantsDirty, staleCount, writesBusy = false;
    function clearWriteSecrets() {
      for (const prefix of ["writes", "grant"]) {
        $(prefix + "-password").value = "";
        $(prefix + "-confirm").checked = false;
      }
    }

    function switchDirty() {
      return state.writes && $("writes-enabled").checked !== state.writes.enabled;
    }

    function writeControls() {
      const data = state.writes, perms = data?.permissions;
      const blocked = writesBusy || !data?.revision || data.error;
      $("writes-switch").disabled = Boolean(blocked || grantsDirty);
      $("writes-enabled").disabled = !data?.enabled && (!savedGrantCount || Boolean(perms?.error) || staleCount > 0);
      $("writes-save").disabled = !switchDirty();
      $("writes-confirm-row").hidden = !switchDirty() || !$("writes-enabled").checked;
      $("grants-editor").disabled = Boolean(blocked || switchDirty() || !perms || perms.error);
      $("grant-save").disabled = !grantsDirty || Boolean(staleCount);
      $("writes-reload").disabled = writesBusy;
    }

    function matches(filter, ...parts) {
      return parts.join(" ").toLowerCase().includes($(filter).value.trim().toLowerCase());
    }

    function renderPeople() {
      const people = state.writes.permissions.people.filter(p => matches("grant-find-person", p.name, p.role, p.id));
      if (!people.includes(currentPerson)) currentPerson = people[0];
      $("grant-people-count").textContent = `${people.length} 人`;
      const buttons = people.map(person => {
        const button = el("button"), label = el("span", person.name);
        button.type = "button";
        button.setAttribute("aria-pressed", String(person === currentPerson));
        label.append(el("span", person.available ? person.role : "人员已失效", "hint"));
        button.append(label, el("span", `${grants.get(person.id).size} 店`, "grant-total"));
        button.addEventListener("click", () => {
          currentPerson = person;
          $("grant-find-store").value = "";
          $("grant-stores").scrollTop = 0;
          for (const other of $("grant-people").children) other.setAttribute("aria-pressed", String(other === button));
          renderGrantStores();
        });
        return button;
      });
      $("grant-people").replaceChildren(...buttons);
      if (!people.length) $("grant-people").append(el("p", state.writes.permissions.people.length
        ? "没有匹配的负责人或运营" : "请先在「店铺与运营」指定运营，或在「通知与报告」选择负责人。", "muted"));
    }

    function grantStores() {
      return [...storeCatalog.values()].filter(s => matches("grant-find-store", s.short_name, s.country_label, s.profile_id));
    }

    function renderGrantStores() {
      const selected = currentPerson && grants.get(currentPerson.id);
      const stores = currentPerson ? grantStores() : [];
      $("grant-title").textContent = currentPerson ? `${currentPerson.name} · 已选 ${selected.size} 店` : "可修改的店铺";
      $("grant-clear").disabled = !selected?.size;
      const count = stores.filter(s => s.authorized && !selected.has(s.profile_id)).length;
      $("grant-select").disabled = !currentPerson?.available || !count;
      $("grant-select").textContent = count ? `全选结果（+${count}）` : "全选结果";
      const list = $("grant-stores");
      list.replaceChildren(...stores.map(store => {
        const label = el("label"), box = el("input"), name = el("span", store.short_name);
        box.type = "checkbox";
        box.value = store.profile_id;
        box.checked = selected.has(store.profile_id);
        box.disabled = !box.checked && (!currentPerson.available || !store.authorized);
        const site = store.authorized ? store.country_label : "授权已失效";
        name.append(el("span", `${site} · ${store.profile_id}`, "hint"));
        label.append(box, name);
        return label;
      }));
      if (!stores.length) list.append(el("p", !currentPerson ? "请先选择人员" :
        storeCatalog.size ? "没有匹配的店铺" : "请先在「店铺与运营」刷新店铺清单。", "muted"));
    }

    function updateGrants() {
      const p = state.writes.permissions, changes = [];
      const describe = ids => ids.map(id => storeCatalog.get(id)?.short_name || id).join("、");
      let added = 0, revoked = 0;
      staleCount = 0;
      for (const person of p.people) {
        const before = new Set(p.grants[person.id] || []), after = grants.get(person.id);
        const plus = [...after].filter(id => !before.has(id)), minus = [...before].filter(id => !after.has(id));
        staleCount += [...after].filter(id => !person.available || !storeCatalog.get(id)?.authorized).length;
        added += plus.length;
        revoked += minus.length;
        if (plus.length) changes.push(el("li", `${person.name} · 新增 ${describe(plus)}`));
        if (minus.length) changes.push(el("li", `${person.name} · 撤销 ${describe(minus)}`, "danger-text"));
      }
      grantsDirty = Boolean(changes.length);
      $("grant-delta").textContent = `待保存 · 新增 ${added} 项，撤销 ${revoked} 项`;
      $("grant-diff").replaceChildren(...changes);
      $("grant-stale").hidden = !staleCount;
      $("grant-stale").querySelector("span").textContent = `有 ${staleCount} 项授权已失效，请先清理再保存。`;
      $("grant-changes").hidden = !grantsDirty;
      const empty = ![...grants.values()].some(ids => ids.size);
      $("grant-confirm-copy").textContent = empty ? "确认撤销全部权限，所有人仅可查询。" :
        !p.configured && state.writes.enabled ? "确认替换旧规则，未勾选的负责人也将失去写入权限。" :
        "确认仅允许清单内的人员修改所选店铺，新店需另行授权。";
      clearWriteSecrets();
      writeControls();
      renderPeople();
      renderGrantStores();
    }

    function distinguish(rows, label, id) {
      const unique = new Set(), repeated = new Set();
      for (const item of rows) {
        if (unique.has(item[label])) repeated.add(item[label]);
        unique.add(item[label]);
      }
      return rows.map(item => repeated.has(item[label])
        ? { ...item, [label]: `${item[label]}（${item[id].slice(-6)}）` } : item);
    }

    function renderWrites(data) {
      state.writes = data;
      const p = { ...(data.permissions || { people: [], stores: [], grants: {}, error: "权限清单暂不可用。" }) };
      p.people = distinguish(p.people.map(person => (!person.name || person.name === person.id)
        ? { ...person, name: `未命名成员（${person.id.slice(-6)}）` } : person), "name", "id");
      p.stores = distinguish(p.stores, "short_name", "profile_id");
      data.permissions = p;
      storeCatalog = new Map(p.stores.map(store => [store.profile_id, store]));
      grants = new Map(p.people.map(person => [person.id, new Set(p.grants[person.id] || [])]));
      currentPerson = p.people.find(person => person.id === currentPerson?.id);
      const assigned = p.people.filter(person => person.available && [...grants.get(person.id)].some(id => storeCatalog.get(id)?.authorized));
      savedGrantCount = assigned.length;
      const oldMode = data.enabled && !p.configured;
      notice("writes-error", data.error || p.error, "error");
      $("writes-scope").textContent = oldMode ? "沿用旧规则，负责人可修改全部店铺。保存后仅按清单授权。" :
        savedGrantCount ? `已授权 ${savedGrantCount} 人 · ${data.enabled ? "已生效" : "总开关关闭中"}` :
        "当前无人可写。请至少保存一位人员和一家有效店铺。";
      setBadge($("writes-badge"), data.enabled ? { text: "已开启", tone: "warn" } : { text: "已关闭（只读）", tone: "" });
      const offered = data.offered_write_tools;
      const entries = [
        ["状态", data.enabled ? "已开启" + (data.enabled_at ? `（${formatTime(data.enabled_at)} 起）` : "") : "已关闭：DeepSeek 只能查询"],
        ["授权人员", (oldMode ? data.leads || [] : assigned.map(person => person.name)).join("、") || "暂无"],
        ["确认方式", `发起人核对计划后，30 分钟内在同一会话回复「${data.confirm_word || "确认执行"}」。通知、预览和测试始终只读。`],
        ["可用写入工具", offered === null || offered === undefined ? "暂时无法向 SparkX 查询"
          : offered.length ? `${offered.length} 个 · ${offered.join("、")}` : "当前没有可用的写入工具"],
        ["共享词库", "无法核实共享词库关联的全部店铺，按店铺授权时禁止写入词库。"],
        ["单次上限", `每次确认最多 ${data.max_writes || 30} 次写入调用`]];
      if (data.error) entries.push(["读取结果", data.error]);
      facts("writes-facts", entries);
      $("writes-enabled").checked = Boolean(data.enabled);
      updateGrants();
      fill("writes-rows", (data.log || []).map((item) => row([formatTime(item.at), item.requester || "—", item.tool,
        badge(writeLabel(item.status)), el("span", item.request || "—", "payload"), el("span", item.result || "—", "payload")])),
        "还没有写入记录。", 6);
    }

    async function writeRequest(body) {
      if (writesBusy) return;
      writesBusy = true;
      clearWriteSecrets();
      writeControls();
      try {
        const data = await api("/console/api/sparkx/write", body && { method: "POST", body });
        renderWrites(data);
        state.overview = null;
        return true;
      } catch (error) {
        notice("writes-error", error.status === 409 ? "设置已更新。请先核对草稿，再重新加载最新权限。" : error.message, "error");
      } finally {
        writesBusy = false;
        writeControls();
      }
      return false;
    }

    function loadWrites() {
      if (!grantsDirty && !switchDirty()) return writeRequest();
    }

    function withSkillControls(message, action) {
      if (skillsRequest) return skillsRequest;
      $("skills-actions").disabled = $("skills-choices").disabled = true;
      $("skills-progress").textContent = message;
      skillsRequest = guarded(action).finally(() => {
        $("skills-actions").disabled = $("skills-choices").disabled = false;
        $("skills-progress").textContent = "";
        skillsRequest = null;
      });
      return skillsRequest;
    }

    function syncSkills(force = false) {
      return withSkillControls("正在同步官方 Skills…", async () => {
        try {
          const data = await api("/console/api/skills/sync", { method: "POST", body: force ? { force: true } : {} });
          renderSkills(data);
        } catch (error) {
          if (error.status !== 401) {
            const installed = state.skills || await api("/console/api/skills");
            renderSkills({ ...installed, latest: null, sync: { last_update: installed.sync?.last_update, state: "error", error: error.message } });
          }
          throw error;
        }
      });
    }

    async function saveSkillChoice(box) {
      const data = state.skills;
      if (!data || !data.choices) return;
      const disabled = [...doc.querySelectorAll("#skills-rows input[data-skill]")]
        .filter((input) => !input.disabled && !input.checked).map((input) => input.dataset.skill);
      await withSkillControls("正在保存启停选择…", async () => {
        try {
          const saved = await api("/console/api/skills/choices", { method: "POST", body: { revision: data.choices.revision, disabled } });
          renderSkills(saved);
          toast(`${box.checked ? "已启用" : "已停用"} ${box.dataset.skill}，下次运行生效。`);
        } catch (error) {
          renderSkills(data);
          throw error;
        }
      });
    }

    async function loadSparkx() {
      const background = Promise.all([syncSkills(), loadWrites()]);
      const data = await guarded(() => api("/console/api/sparkx"));
      if (!data) setBadge($("sparkx-badge"), { text: "读取失败", tone: "bad" });
      if (data) {
        state.sparkx = data;
        setBadge($("sparkx-badge"), data.configured ? { text: "已配置", tone: "ok" } : { text: "未配置", tone: "warn" });
        facts("sparkx-facts", [["接口", data.endpoint], ["Token", data.configured ? (data.token_source === "console" ? "已保存（管理台）" : "来自环境变量") : "未配置"],
          ["更新时间", formatTime(data.updated_at)]]);
      }
      await background;
    }

    async function loadDeepseek() {
      const [data, overview] = await Promise.all([guarded(() => api("/console/api/deepseek")),
        state.overview ? Promise.resolve(state.overview) : guarded(() => api("/console/api/overview"))]);
      if (overview) {
        state.overview = overview;
        setBadge($("bot-badge"), overview.feishu && overview.feishu.bot_enabled ? { text: "已开启", tone: "ok" } : { text: "未开启", tone: "warn" });
      }
      if (!data) return;
      state.deepseek = data;
      setBadge($("deepseek-badge"), data.configured ? { text: "已配置", tone: "ok" } : { text: "未配置", tone: "warn" });
      facts("deepseek-facts", [["状态", data.configured ? "已配置" : "未配置"],
        ["密钥来源", data.key_source === "console" ? "管理台" : data.key_source === "environment" ? "环境变量" : data.key_source ? "私有文件" : "—"],
        ["更新时间", formatTime(data.updated_at)]]);
      $("deepseek-model").replaceChildren(...(data.models || []).map((model) => {
        const option = el("option", model); option.value = model; option.selected = model === data.model; return option;
      }));
      $("deepseek-timeout").value = data.timeout || 120;
      $("deepseek-thinking").checked = data.thinking !== false;
    }

    const deliverySearch = $("delivery-search"), deliveryStatus = $("delivery-status");
    let deliveryRows = null;

    function renderDeliveries() {
      const query = deliverySearch.value.trim().toLowerCase(), status = deliveryStatus.value;
      $("delivery-clear").disabled = !deliverySearch.value && !status;
      if (!deliveryRows) return;
      const visible = deliveryRows.filter(item => (!status || statusLabel(item.status).text === status)
        && (!query || [item.recipient, item.title, item.lane].some(value => String(value || "").toLowerCase().includes(query))));
      $("delivery-count").textContent = "显示 " + visible.length + " / " + deliveryRows.length + " 条";
      fill("delivery-rows", visible.map(item => row([formatTime(item.created_at), item.lane, item.recipient, item.title,
        badge(statusLabel(item.status)), item.error || (item.delivered_at ? "送达 " + formatTime(item.delivered_at) : "—")])),
        deliveryRows.length ? "没有符合筛选条件的发送记录。" : "还没有发送记录。", 6);
    }

    deliverySearch.addEventListener("input", renderDeliveries);
    deliveryStatus.addEventListener("change", renderDeliveries);
    $("delivery-clear").addEventListener("click", () => {
      deliverySearch.value = deliveryStatus.value = "";
      renderDeliveries();
      deliverySearch.focus();
    });

    async function loadDeliveries() {
      const [data, files] = await Promise.all([guarded(() => api("/console/api/deliveries")),
        guarded(() => api("/console/api/archive"))]);
      if (data) {
        deliveryRows = data.rows;
        // Different queue stages share a visible status, e.g. PREPARING and SUBMITTING both read 发送中.
        const selected = deliveryStatus.value;
        const statuses = new Set(deliveryRows.map(item => statusLabel(item.status).text));
        if (selected) statuses.add(selected);
        deliveryStatus.length = 1;
        for (const status of statuses) deliveryStatus.append(el("option", status));
        deliveryStatus.value = selected;
        renderDeliveries();
      }
      if (files) {
        fill("archive-rows", files.rows.map((item) => {
          const link = el("a", "下载", "button ghost small");
          link.href = "/console/api/archive/file?path=" + encodeURIComponent(item.path);
          link.setAttribute("download", item.name);
          return row([formatTime(item.saved_at), item.lane_label || item.lane, item.name, fileSize(item.size), link]);
        }), "还没有保存的 Excel 文件。", 5);
      }
    }

    // ---------------------------------------------------------------- navigation
    const loaders = { overview: loadOverview, stores: loadStores, notifications: loadNotifications, sparkx: loadSparkx,
                      deepseek: loadDeepseek, deliveries: loadDeliveries };

    const sidebar = $("sidebar"), fold = $("fold-nav"), menu = $("menu-dialog"), query = $("menu-query");
    const shortcuts = { overview: "首页 计划 调度", stores: "运营 负责人 映射 站点",
      notifications: "飞书 时间 日报 复盘 监控 预览 接收人 群聊", deliveries: "飞书 记录 送达 下载 Excel 存档",
      sparkx: "技能 Skills Token 工具 广告写入 店铺权限 人员授权", deepseek: "模型 密钥 私聊 问答 飞书" };
    const pages = [...sidebar.querySelectorAll("[data-view]")];
    const results = $("menu-results");

    function setFolded(folded) {
      doc.body.classList.toggle("folded", folded);
      fold.setAttribute("aria-expanded", String(!folded));
      fold.title = folded ? "展开侧栏" : "收起侧栏";
      fold.setAttribute("aria-label", fold.title);
    }
    setFolded(Boolean(win.history.state?.jxFolded));
    fold.addEventListener("click", () => {
      const folded = !doc.body.classList.contains("folded");
      setFolded(folded);
      win.history.replaceState({ ...win.history.state, jxFolded: folded }, "");
    });

    function menuGroup(page) {
      let node = page.previousElementSibling;
      while (node && !node.classList.contains("nav-group")) node = node.previousElementSibling;
      return node?.textContent || "";
    }

    function findPages() {
      const words = query.value.toLowerCase().trim().split(/\s+/);
      const items = pages.filter(page => {
        const ref = [page.title, menuGroup(page), shortcuts[page.dataset.view]].join(" ").toLowerCase();
        return words.every(word => ref.includes(word));
      }).map(page => {
        const item = page.cloneNode(true);
        item.removeAttribute("data-view");
        item.addEventListener("click", () => {
          menu.close();
          if (page.dataset.view !== state.view) show(page.dataset.view);
          $("page-title").focus({ preventScroll: true });
        });
        return item;
      });
      results.replaceChildren(...items);
      $("menu-empty").hidden = items.length !== 0;
    }

    function openMenu(drawer) {
      if (menu.open || doc.querySelector(".overlay:not([hidden])")) return;
      menu.classList.toggle("as-drawer", drawer);
      query.value = "";
      findPages();
      menu.showModal();
      if (drawer) results.querySelector('[aria-current="page"]')?.focus();
      else query.focus();
    }
    $("menu-search").addEventListener("click", () => openMenu(false));
    $("mobile-menu").addEventListener("click", () => openMenu(true));
    $("menu-close").addEventListener("click", () => menu.close());
    menu.addEventListener("click", event => {
      if (event.target !== menu) return;
      const r = menu.getBoundingClientRect();
      if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) menu.close();
    });
    query.addEventListener("input", findPages);
    menu.addEventListener("keydown", event => {
      if (event.isComposing) return;
      if (event.key === "Enter" && event.target === query) {
        event.preventDefault();
        results.firstElementChild?.click();
      } else if (["ArrowDown", "ArrowUp"].includes(event.key)) {
        event.preventDefault();
        const items = [query, ...results.children];
        const delta = event.key === "ArrowDown" ? 1 : -1;
        items[(items.indexOf(doc.activeElement) + delta + items.length) % items.length].focus();
      }
    });
    doc.addEventListener("keydown", event => {
      if (event.isComposing || event.altKey || !(event.ctrlKey || event.metaKey)
          || event.key.toLowerCase() !== "k" || doc.querySelector(".overlay:not([hidden])")) return;
      event.preventDefault();
      if (menu.open) query.focus();
      else openMenu(false);
    });
    const fullscreen = $("full-screen");
    fullscreen.hidden = !doc.fullscreenEnabled;
    fullscreen.addEventListener("click", () => guarded(() =>
      doc.fullscreenElement ? doc.exitFullscreen() : doc.documentElement.requestFullscreen()));
    doc.addEventListener("fullscreenchange", () => {
      fullscreen.title = doc.fullscreenElement ? "退出全屏" : "全屏";
      fullscreen.setAttribute("aria-label", fullscreen.title);
    });

    function show(view) {
      if (!Object.hasOwn(loaders, view)) return;
      if (state.view === "sparkx" && view !== "sparkx") clearWriteSecrets();
      if (state.view !== view) scrollToTop();  // a new page starts at its top, not at the old scroll position
      state.view = view;
      win.history.replaceState({ ...win.history.state, jxView: view }, "");
      for (const button of doc.querySelectorAll("[data-view]")) {
        if (button.dataset.view === view) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
      }
      let active = null;
      for (const panel of doc.querySelectorAll("[data-panel]")) {
        panel.hidden = panel.dataset.panel !== view;
        if (!panel.hidden) active = panel;
      }
      $("page-title").textContent = active.dataset.title || "";
      $("current-view").textContent = active.dataset.title;
      $("nav-group").textContent = menuGroup(pages.find(page => page.dataset.view === view));
      doc.title = active.dataset.title + " · JX 广告监控台";
      $("page-subtitle").textContent = active.dataset.subtitle || "";
      for (const button of doc.querySelectorAll("#page-actions [data-for]")) button.hidden = button.dataset.for !== view;
      notice("global-status", "");
      loaders[view]();
    }

    for (const button of doc.querySelectorAll("[data-view]")) button.addEventListener("click", () => show(button.dataset.view));
    for (const button of doc.querySelectorAll("[data-go]")) button.addEventListener("click", () => {
      if (button.dataset.go === "notifications") selectSettings(true);
      show(button.dataset.go);
    });
    for (const button of doc.querySelectorAll("[data-refresh]")) button.addEventListener("click", () => loaders[button.dataset.refresh]());
    doc.addEventListener("visibilitychange", () => {
      if (doc.visibilityState === "visible" && state.view === "sparkx") syncSkills();
    });
    $("logout").addEventListener("click", async () => {
      try {
        const response = await win.fetch("/console/logout", { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": csrf } });
        if (!response.ok && response.status !== 401) throw new Error();
        win.location.assign("/console/login?signed_out=1");
      } catch { toast("退出失败，请重试。", "error"); }
    });

    // stores
    $("store-search").addEventListener("input", renderStores);
    $("store-site").addEventListener("change", (event) => { state.site = event.currentTarget.value; renderStores(); });
    for (const button of doc.querySelectorAll("[data-filter]")) {
      button.addEventListener("click", () => { state.filter = button.dataset.filter; renderStores(); });
    }
    $("select-all").addEventListener("change", (event) => {
      for (const store of visibleStores()) {
        if (event.currentTarget.checked) state.selected.add(store.profile_id); else state.selected.delete(store.profile_id);
      }
      renderStores();
    });
    $("bulk-clear").addEventListener("click", () => { state.selected.clear(); renderStores(); });
    $("bulk-assign").addEventListener("click", () => {
      const stores = state.stores.rows.filter((store) => state.selected.has(store.profile_id));
      if (stores.length) openMembers({ mode: "operators", stores });
    });
    for (const [id, monitored] of [["bulk-include", true], ["bulk-exclude", false]]) {
      $(id).addEventListener("click", (event) => {
        const changes = {};
        for (const key of state.selected) changes[key] = { monitored };
        saveStores(changes, event.currentTarget, `${state.selected.size} 家店铺已${monitored ? "纳入" : "暂停"}通知。`);
      });
    }
    $("refresh-roster").addEventListener("click", async (event) => {
      const data = await guarded(() => api("/console/api/stores/refresh", { method: "POST" }), event.currentTarget);
      if (data) { state.stores = data; renderStores(); toast(`已从 SparkX 更新：${data.rows.length} 家店铺。`); }
    });

    // member dialog (operators and leads)
    $("member-search").addEventListener("input", renderMembers);
    $("member-save").addEventListener("click", async (event) => {
      const dialog = state.dialog;
      if (!dialog) return;
      const ids = [...dialog.selected];
      if (dialog.mode === "lead") {
        if (ids.length > MAX_LEADS) { toast(`每类负责人最多 ${MAX_LEADS} 位。`, "warn"); return; }
        const data = await guarded(() => api("/console/api/recipients/" + dialog.kind, {
          method: "POST", body: { open_ids: ids, revision: state.recipients.revision } }), event.currentTarget);
        if (data) { closeOverlay("member-dialog"); toast(ids.length > 1 ? `已保存 ${ids.length} 位负责人。` : "负责人已保存。"); loadNotifications(); }
        return;
      }
      if (ids.length > MAX_OPERATORS) { toast(`每家店最多 ${MAX_OPERATORS} 位运营。`, "warn"); return; }
      const changes = {};
      for (const store of dialog.stores) changes[store.profile_id] = { operator_ids: ids };
      const data = await saveStores(changes, event.currentTarget,
        dialog.stores.length > 1 ? `已为 ${dialog.stores.length} 家店铺指定运营。` : `已保存 ${dialog.stores[0].short_name} 的运营。`);
      if (data) { closeOverlay("member-dialog"); if (dialog.stores.length > 1) { state.selected.clear(); renderStores(); } }
    });
    $("member-clear").addEventListener("click", async (event) => {
      const dialog = state.dialog;
      if (!dialog || dialog.mode !== "lead") return;
      const data = await guarded(() => api("/console/api/recipients/" + dialog.kind, {
        method: "POST", body: { open_ids: [], revision: state.recipients.revision } }), event.currentTarget);
      if (data) { closeOverlay("member-dialog"); toast("已清空负责人。"); loadNotifications(); }
    });
    for (const button of doc.querySelectorAll("[data-lead]")) {
      button.addEventListener("click", () => openMembers({ mode: "lead", kind: button.dataset.lead, stores: [],
        current: state.recipients && state.recipients[button.dataset.lead] }));
    }

    // notifications
    $("load-groups").addEventListener("click", async (event) => {
      const data = await guarded(() => api("/console/api/groups"), event.currentTarget);
      if (!data) return;
      state.groups = data;
      $("group-select").replaceChildren(...data.chats.map((chat) => {
        const option = el("option", chat.name); option.value = chat.id; option.selected = chat.id === data.chat_id; return option;
      }));
      if (!data.chat_id) {
        const prompt = el("option", "请选择通知群");
        prompt.value = "";
        prompt.disabled = true;
        $("group-select").prepend(prompt);
        $("group-select").value = "";
      }
      $("group-confirm-text").textContent = data.chat_id
        ? "我确认更换通知群。旧群待发消息将停止发送。"
        : "我确认将通知发送到所选群聊。";
      $("group-confirm").checked = false;
      $("group-change").hidden = false;
    });
    $("group-cancel").addEventListener("click", () => { $("group-change").hidden = true; });
    $("save-group").addEventListener("click", async (event) => {
      if (!$("group-select").value) { toast("请选择通知群。", "warn"); return; }
      if (!$("group-confirm").checked) { toast("请先勾选确认通知群。", "warn"); return; }
      const body = { chat_id: $("group-select").value, revision: state.groups.revision, confirmed: true };
      const data = await guarded(() => api("/console/api/groups", { method: "POST", body }), event.currentTarget);
      if (data) { $("group-change").hidden = true; toast("通知群已保存：" + data.name); state.members = null; loadNotifications(); }
    });
    for (const tab of doc.querySelectorAll("[data-settings]")) {
      tab.addEventListener("click", () => selectSettings(tab.dataset.settings === "rules"));
    }
    $("lanes-form").addEventListener("input", (event) => {
      const section = event.target.closest("[data-lane]");
      if (section && event.target.name === "prompt") renderPromptState(section.dataset.lane);
      renderDirty();
    });
    $("lanes-form").addEventListener("change", renderDirty);
    for (const button of doc.querySelectorAll("[data-reset-prompt]")) {
      button.addEventListener("click", () => {
        const lane = button.dataset.resetPrompt;
        doc.querySelector(`#lanes-form [data-lane="${lane}"] textarea[name="prompt"]`).value = defaultPrompt(lane);
        renderPromptState(lane);
        renderDirty();
      });
    }
    $("lanes-revert").addEventListener("click", () => renderLanes());
    $("lanes-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      if ($("save-lanes").disabled) return;
      const submitted = formValues();
      let lanes;
      try { lanes = lanePayload(submitted, state.reports.default_prompts); } catch (error) { showSettingError(error); return; }
      const data = await guarded(() => api("/console/api/reports", {
        method: "POST", body: { revision: state.reports.revision, lanes } }), $("save-lanes"));
      if (data) {
        state.reports = data;
        renderLanes(submitted);
        toast($("lanes-savebar").hidden ? "通知设置已保存，下次运行生效。" : "已保存提交的设置，后续修改仍需保存。");
      }
    });
    for (const button of doc.querySelectorAll("[data-preview]")) {
      button.addEventListener("click", () => requestPreview(button.dataset.preview, { button }));
    }
    for (const button of doc.querySelectorAll("[data-test]")) {
      button.addEventListener("click", () => requestPreview(button.dataset.test, { button, test: true }));
    }
    $("preview-regenerate").addEventListener("click", (event) => {
      if (drawer.lane) requestPreview(drawer.lane, { fresh: true, button: event.currentTarget });
    });
    $("preview-operator").addEventListener("change", (event) => {
      const card = previews[drawer.lane]?.result?.cards?.[event.currentTarget.value];
      if (!$("preview-operator-field").hidden && card) $("preview-cards").replaceChildren(renderCard(card));
    });
    $("test-send-button").addEventListener("click", (event) => sendTest(event.currentTarget));

    // sparkx
    $("sparkx-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const token = $("sparkx-token").value.trim();
      if (!token) { toast("请填写新的 Token。", "warn"); return; }
      const data = await guarded(() => api("/console/api/sparkx", { method: "POST", body: { revision: state.sparkx.revision, token } }),
        event.submitter || null);
      if (data) { $("sparkx-token").value = ""; toast("Token 已保存，可以点「测试连接」。"); loadSparkx(); }
    });
    $("sparkx-clear").addEventListener("click", async (event) => {
      const data = await guarded(() => api("/console/api/sparkx", { method: "POST", body: { revision: state.sparkx.revision, clear: true } }),
        event.currentTarget);
      if (data) { toast("已清除管理台 Token（如环境变量中有 Token，将改用环境变量）。"); loadSparkx(); }
    });
    $("sparkx-test").addEventListener("click", async (event) => {
      const data = await guarded(() => api("/console/api/sparkx/test", { method: "POST" }), event.currentTarget);
      if (!data) return;
      if (data.status !== "OK") { notice("sparkx-status", data.message || ("连接失败：" + data.status), "error"); return; }
      notice("sparkx-status", `连接成功：Token 授权 ${data.profile_count} 家店铺。`);
      fill("sparkx-profiles", data.profiles.map((item) => row([item.profile_id, item.name, item.country, item.store_type || "—"])),
        "Token 没有授权任何店铺。", 4);
      $("sparkx-profiles-panel").hidden = false;
    });
    $("skills-sync").addEventListener("click", () => syncSkills(true));
    $("skills-check").addEventListener("click", () => withSkillControls("正在读取版本差异…", async () => {
      renderSkills(await api("/console/api/skills/check", { method: "POST" }));
    }));
    $("skills-rows").addEventListener("change", (event) => {
      const box = event.target.closest("input[data-skill]");
      if (box) saveSkillChoice(box);
    });
    $("goto-writes").addEventListener("click", () => {
      $("writes-title").focus({ preventScroll: true });
      $("writes-title").scrollIntoView?.({ block: "start" });
    });
    $("writes-reload").addEventListener("click", () => {
      if ((grantsDirty || switchDirty()) && !win.confirm("放弃未保存的更改，重新加载最新权限？")) return;
      writeRequest();
    });
    $("grant-find-person").addEventListener("input", () => {
      renderPeople();
      renderGrantStores();
    });
    $("grant-find-store").addEventListener("input", renderGrantStores);
    for (const id of ["grant-find-person", "grant-find-store"]) {
      $(id).addEventListener("keydown", event => { if (event.key === "Enter") event.preventDefault(); });
    }
    $("grant-stores").addEventListener("change", event => {
      const box = event.target;
      if (!currentPerson || box.disabled || box.type !== "checkbox") return;
      const selected = grants.get(currentPerson.id);
      if (box.checked) selected.add(box.value); else selected.delete(box.value);
      const top = $("grant-stores").scrollTop;
      updateGrants();
      [...$("grant-stores").querySelectorAll("input")].find(input => input.value === box.value)?.focus({ preventScroll: true });
      $("grant-stores").scrollTop = top;
    });
    $("grant-select").addEventListener("click", () => {
      if (!currentPerson?.available) return;
      for (const store of grantStores()) {
        if (store.authorized) grants.get(currentPerson.id).add(store.profile_id);
      }
      updateGrants();
    });
    $("grant-clear").addEventListener("click", () => {
      grants.get(currentPerson.id).clear();
      updateGrants();
    });
    $("grant-clean").addEventListener("click", () => {
      for (const p of state.writes.permissions.people) {
        const selected = grants.get(p.id);
        for (const id of selected) {
          if (!p.available || !storeCatalog.get(id)?.authorized) selected.delete(id);
        }
      }
      updateGrants();
    });
    $("grant-cancel").addEventListener("click", () => renderWrites(state.writes));
    $("grants-form").addEventListener("submit", async event => {
      event.preventDefault();
      if (!grantsDirty || staleCount || $("grants-editor").disabled) return;
      if (!$("grant-confirm").checked) { toast("请先核对并勾选确认。", "warn"); return; }
      if (!$("grant-password").value) { $("grant-password").focus(); toast("请输入所有者口令。", "warn"); return; }
      const entries = [...grants].filter(([, ids]) => ids.size).map(([uid, ids]) => [uid, [...ids]]);
      if (await writeRequest({ revision: state.writes.revision, grants: Object.fromEntries(entries),
                               confirmed: true, password: $("grant-password").value })) {
        toast(entries.length ? "人员和店铺权限已保存。" : "已撤销全部广告写入权限。");
        await skillsRequest;
        await withSkillControls("正在读取技能状态…", async () => renderSkills(await api("/console/api/skills")));
      }
    });
    $("writes-enabled").addEventListener("change", () => {
      clearWriteSecrets();
      writeControls();
    });
    $("writes-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!state.writes || $("writes-switch").disabled || $("writes-enabled").disabled) return;
      const enabled = $("writes-enabled").checked;
      if (enabled === Boolean(state.writes.enabled)) { toast("没有改动。", "warn"); return; }
      if (enabled && !$("writes-confirm").checked) { toast("开启前请先勾选确认。", "warn"); return; }
      const body = { enabled, revision: state.writes.revision, confirmed: enabled && $("writes-confirm").checked };
      if (enabled) {
        if (!$("writes-password").value) { $("writes-password").focus(); toast("请输入所有者口令。", "warn"); return; }
        body.password = $("writes-password").value;
      }
      if (!await writeRequest(body)) return;
      toast(enabled ? "广告写入已开启，仅已授权人员可确认修改。" : "广告写入已关闭，DeepSeek 只能查询。");
      await skillsRequest;
      await withSkillControls("正在读取技能状态…", async () => renderSkills(await api("/console/api/skills")));
    });

    // deepseek
    $("deepseek-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const body = { revision: state.deepseek.revision, api_key: $("deepseek-key").value.trim(), model: $("deepseek-model").value,
                     timeout: Number($("deepseek-timeout").value), thinking: $("deepseek-thinking").checked };
      const data = await guarded(() => api("/console/api/deepseek", { method: "POST", body }), event.submitter || null);
      if (data) { $("deepseek-key").value = ""; toast("DeepSeek 设置已保存。"); state.overview = null; loadDeepseek(); }
    });
    $("deepseek-test").addEventListener("click", async (event) => {
      const data = await guarded(() => api("/console/api/deepseek/test", { method: "POST" }), event.currentTarget);
      if (!data) return;
      const messages = { OK: "连接成功，模型可用。", NOT_CONFIGURED: "尚未配置密钥。", INVALID_KEY: "密钥无效。",
        INSUFFICIENT_BALANCE: "账户余额不足。", MODEL_UNAVAILABLE: "当前模型不可用，请更换模型。", TIMEOUT: "连接超时。",
        UNREACHABLE: "无法连接 api.deepseek.com。" };
      notice("deepseek-status", messages[data.status] || ("连接失败：" + data.status), data.status === "OK" ? "" : "error");
    });

    const previous = win.history.state?.jxView;
    show(Object.hasOwn(loaders, previous) ? previous : "overview");
  }

  return { start, statusLabel, runLabel, laneResult, runDelivery, formatTime, parseBold, cardText, filterStores, storeCounts, siteOptions, promptValue,
           lanePayload, setupSteps, formatTokens, previewStateText, mentionText, leadList, leadNames, skillState, fileSize,
           writeLabel, LANES };
});
