/* WATT WebUI shell — UI demo logic (visual prototype, no internal tool logic) */
(function () {
  "use strict";

  function $(sel, root) {
    return (root || document).querySelector(sel);
  }

  function $$(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }


  const historyState = {
    page: 1,
    pageSize: 20,
    kind: "",
    status: "",
    tool_id: "",
    search: "",
    pages: 1,
    total: 0,
    items: [],
    lastStats: null,
    loaded: false,
    gen: 0,
    searchTimer: null,
    detailItem: null,
    detailLog: "",
    suppressFilter: false
  };

  const state = {
    page: "home",
    toolId: null,
    connected: false,
    connecting: false,
    connectionId: null,
    preferredPort: null,
    wwiseInstances: [],
    project: null,
    wwiseVersion: null,
    transport: null,
    endpoint: null,
    selected: [],
    catalog: [],
    theme: "dark",
    running: false,
    runSerial: 0,
    lang: "zh",
    i18n: {},
    toolI18n: {},
    toolMeta: {},
    snapshot: null,
    platformRequest: null,
    platformSerial: 0,
    filePaths: [],
    assetDiffRows: [],
    assetDiffScanned: false,
    assetDiffEpoch: 0,
    assetDiffRequestEpoch: 0,
    assetHistory: null,
    assetHistorySerial: 0,
    capabilities: [],
    capabilitiesLang: "",
    version: "",
    buildTime: "",
    cacheStats: null
  };

  function t(key, a, b) {
    let s = (state.i18n && state.i18n[key]) || (state.toolI18n && state.toolI18n[key]) || key;
    if (a !== undefined && a !== null && typeof a === "object" && !Array.isArray(a)) {
      Object.keys(a).forEach(function (k) {
        s = s.split(`{${k}}`).join(String(a[k]));
      });
      return s;
    }
    if (a !== undefined) s = s.replace("{}", a).replace("{0}", a);
    if (b !== undefined) s = s.replace("{}", b).replace("{1}", b);
    return s;
  }

  function applyI18n(opts) {
    opts = opts || {};
    $$("[data-i18n]").forEach(function (el) {
      if (el.closest("#tool-ui-host")) return;
      if (el.id === "conn-pill-text") return;
      if (opts.skipNav && el.closest("#nav")) return;
      const key = el.getAttribute("data-i18n");
      const text = (state.i18n && state.i18n[key]) || (state.toolI18n && state.toolI18n[key]);
      if (text) el.textContent = text;
    });
    $$("[data-i18n-title]").forEach(function (el) {
      if (el.closest("#tool-ui-host")) return;
      el.setAttribute("data-tip", t(el.getAttribute("data-i18n-title")));
      el.removeAttribute("title");
    });
    if (isWebMode()) {
      const webCloseBtn = $("#tb-close");
      if (webCloseBtn) {
        webCloseBtn.setAttribute("data-tip", state.lang === "en" ? "Stop WATT Server" : "关闭 WATT 服务");
        webCloseBtn.removeAttribute("title");
      }
    }
    $$("[data-i18n-placeholder]").forEach(function (el) {
      if (el.closest("#tool-ui-host")) return;
      const text = t(el.getAttribute("data-i18n-placeholder"));
      if (text && !el.value) el.setAttribute("placeholder", text);
    });
    document.documentElement.lang = state.lang === "en" ? "en" : "zh-CN";
    const sel = $("#set-lang");
    if (sel) sel.value = state.lang;
    setConn(state.connected ? "connected" : state.connecting ? "connecting" : "idle", null, {
      skipPill: !!opts.skipPill
    });
    const delay = $("#set-delay"), delayVal = $("#set-delay-val");
    if (delay && delayVal) delayVal.textContent = t("seconds", (delay.value / 10).toFixed(1));
    const timeout = $("#set-timeout"), timeoutVal = $("#set-timeout-val");
    if (timeout && timeoutVal) timeoutVal.textContent = t("seconds", timeout.value);
    renderCacheStats(state.cacheStats);
    refreshSelects();
    applyAboutMeta();
    renderUpdateState();
  }

  function pickBuildTime(data) {
    if (!data || typeof data !== "object") return "";
    const value = data.build_time || data.buildTime || data.BUILD_TIME || "";
    return String(value || "").trim();
  }

  function applyAboutMeta(data) {
    if (data) {
      if (data.version) state.version = String(data.version);
      const built = pickBuildTime(data);
      if (built) state.buildTime = built;
    }
    const ver = $("#about-version");
    const time = $("#about-build-time");
    if (ver && state.version) ver.textContent = state.version;
    if (time && state.buildTime) time.textContent = state.buildTime;
  }

  const updateView = { status: "idle", previous: null, offer: null, action: "" };

  function updateLabel(status) {
    const key = "update_" + status;
    return t(key) === key ? t("update_error") : t(key);
  }

  function updateVersion(version, build) {
    return [version, build].filter(Boolean).join(" · ");
  }

  function renderUpdateState() {
    const u = updateView, offer = u.offer;
    const previous = $("#update-previous");
    previous.hidden = !u.previous;
    if (u.previous) previous.textContent = updateLabel(u.previous.status === "error" ? "failed" : u.previous.status) + " " +
      updateVersion(u.previous.current_version || state.version, u.previous.current_build || state.buildTime);
    $("#update-notice").hidden = !u.previous || u.previous.notify === false;
    $("#update-notice").textContent = previous.textContent;
    $("#update-status").textContent = updateLabel(u.status) +
      (offer ? " " + updateVersion(offer.latest_version, offer.latest_build || offer.build_id) : "");
    const locked = u.status === "preparing" || u.status === "pending";
    $("#update-check").disabled = locked || u.status === "checking";
    $("#update-review").hidden = !offer || locked;
    const dot = $("#update-dot");
    dot.hidden = !offer || locked;
    dot.ariaLabel = dot.title = t("update_available");
    $("#update-later").disabled = locked;
    $("#update-install").disabled = !offer || locked;
    $("#update-action-status").textContent = u.action ? updateLabel(u.action) : "";
    if (offer) {
      $("#update-current").textContent = t("update_from") + " " +
        updateVersion(offer.current_version || state.version, offer.current_build || state.buildTime);
      $("#update-latest").textContent = t("update_to") + " " +
        updateVersion(offer.latest_version, offer.latest_build || offer.build_id);
      $("#update-notes").textContent = offer.notes || t("update_no_notes");
    }
  }

  function reviewUpdate() {
    const dialog = $("#update-dialog");
    if (!updateView.offer || dialog.open) return;
    if (state.running || state.activeWorkerDialogId) {
      toast(t("update_busy"), "warning");
      return;
    }
    updateView.action = "";
    renderUpdateState();
    dialog.showModal();
  }

  async function checkForUpdate(force) {
    const u = updateView;
    if ($("#update-check").disabled || $("#update-dialog").open) return;
    u.status = "checking";
    u.offer = null;
    renderUpdateState();
    if (!force) {
      const previous = await apiCall("update_status", []);
      if (previous && previous.status === "pending") {
        u.status = "pending";
        renderUpdateState();
        return;
      }
      if (previous && ["installed", "rolled_back", "error"].includes(previous.status)) {
        u.previous = previous;
        renderUpdateState();
        if (previous.notify !== false) {
          toast($("#update-previous").textContent, previous.status === "installed" ? "success" : "warning");
        }
      }
    }
    const reply = await apiCall("check_update", [force]);
    u.status = (reply && reply.status) || "error";
    if (u.status === "available") {
      if (reply.ok === true && reply.offer_id && reply.build_id && reply.latest_version) u.offer = reply;
      else u.status = "error";
    }
    renderUpdateState();
    // A cached or background result must never interrupt the current task.
    if (force && u.offer) reviewUpdate();
  }

  async function confirmUpdate(event) {
    const u = updateView;
    if (!event.isTrusted || !$("#update-dialog").open || !u.offer || $("#update-install").disabled) return;
    if (state.running || state.activeWorkerDialogId) {
      u.action = "busy";
      renderUpdateState();
      return;
    }
    u.action = u.status = "preparing";
    renderUpdateState();
    const result = await apiCall("request_install", [u.offer.build_id, true, u.offer.offer_id]);
    if (result && result.ok === true && result.status === "pending") {
      // The host performs a final idle check and shuts down after sending the reply.
      u.action = u.status = "pending";
    } else if (result && result.status === "busy") {
      u.status = "available";
      u.action = "busy";
    } else {
      u.offer = null;
      u.action = u.status = result && result.status === "expired" ? "expired" : "error";
    }
    renderUpdateState();
  }

  function bindUpdates() {
    $("#update-check").addEventListener("click", function () { checkForUpdate(true); });
    $("#update-review").addEventListener("click", reviewUpdate);
    $("#update-later").addEventListener("click", function () { $("#update-dialog").close(); });
    $("#update-dialog").addEventListener("cancel", function (event) {
      if ($("#update-later").disabled) event.preventDefault();
    });
    $("#update-install").addEventListener("click", confirmUpdate);
    setTimeout(function () { checkForUpdate(false); }, 0);
  }

  function restoreLang() {
    try {
      const saved = localStorage.getItem("watt.lang");
      if (saved === "en" || saved === "zh") state.lang = saved;
    } catch (e) {}
    document.documentElement.lang = state.lang === "en" ? "en" : "zh-CN";
  }

  let langSwapGen = 0;

  function setLang(lang) {
    const next = String(lang || "zh").toLowerCase().indexOf("en") === 0 ? "en" : "zh";
    state.lang = next;
    state.toolI18n = {};
    try {
      localStorage.setItem("watt.lang", state.lang);
    } catch (e) {}
    const gen = ++langSwapGen;
    const page = $(`#page-${state.page}`);
    loadI18nAndCatalog().then(function () {
      if (gen !== langSwapGen) return;
      applyI18n({ skipNav: true, skipPill: true });
      if (!navStructureMatches()) renderNavTools({ blank: true });
      else syncNavToolTitles();
      renderHome();
      renderPluginManager();
      if (historyState.loaded) refreshHistoryView();
      let toolReady = Promise.resolve();
      if (state.toolId) {
        const tool = findTool(state.toolId);
        if (tool) {
          $("#tool-title").textContent = tool.name;
          $("#tool-subtitle").textContent = tool.description || "";
        }
        toolReady = loadToolUi(state.toolId, { animate: false });
      }
      persistSettings();
      toast({ type: "success", title: t("lang_changed"), content: t("lang_changed_content") });
      replayPageAnim(page || $(`#page-${state.page}`));
      const navReady = beginNavTypewriterErase().then(function () {
        if (gen !== langSwapGen) return;
        return replayNavTypewriter();
      });
      return Promise.all([toolReady, navReady]);
    });
  }

  function loadI18nOverHttp(lang) {
    const files = ["common", "navigation", "connection", "settings", "messages", "categories"];
    const reqs = files.map(function (f) {
      return fetch(`/i18n/${lang}/${f}.json`).then(function (r) {
        return r.ok ? r.json() : {};
      }).catch(function () {
        return {};
      });
    });
    reqs.push(fetch(`/webui/i18n/${lang}.json`).then(function (r) {
      return r.ok ? r.json() : {};
    }).catch(function () {
      return {};
    }));
    return Promise.all(reqs).then(function (parts) {
      const merged = {};
      parts.forEach(function (p) {
        Object.keys(p || {}).forEach(function (k) {
          merged[k] = p[k];
        });
      });
      state.i18n = merged;
      return merged;
    });
  }

  function loadI18nAndCatalog() {
    return apiCall("get_bootstrap", [state.lang]).then(function (data) {
      if (data && data.i18n) {
        state.i18n = data.i18n;
        if (data.catalog || data.categories) {
          state.catalog = normalizeCatalog(data.catalog || data.categories);
        }
        if (data.settings) applyServerSettings(data.settings);
        if (data.notifications) applyNotificationForm(data.notifications);
        if (data.connection) applyConnection(data.connection, { skipPill: true });
        if (data.plugins) state.pluginCatalog = normalizeCatalog(data.plugins);
        applyAboutMeta(data);
        let ready = Promise.resolve(data);
        if (!state.buildTime) {
          ready = apiCall("get_about_meta").then(function (meta) {
            applyAboutMeta(meta);
            return data;
          });
        }
        return ready.then(function () {
          return loadPlatformCapabilities().then(function () {
            return data;
          });
        });
      }
      return loadI18nOverHttp(state.lang).then(function () {
        return loadCatalogOverHttp(state.lang).then(function (cats) {
          state.catalog = cats;
        });
      });
    });
  }

  function loadPlatformCapabilities() {
    if (state.capabilitiesLang === state.lang && Array.isArray(state.capabilities) && state.capabilities.length) {
      return Promise.resolve(state.capabilities);
    }
    return apiCall("get_platform_capabilities", [state.lang]).then(function (caps) {
      let list = [];
      if (Array.isArray(caps)) list = caps;
      else if (caps && typeof caps === "object") {
        Object.keys(caps).sort(function (a, b) {
          return Number(a) - Number(b);
        }).forEach(function (k) {
          if (caps[k] && typeof caps[k] === "object") list.push(caps[k]);
        });
      }
      if (!list.length) return state.capabilities || [];
      state.capabilities = list;
      state.capabilitiesLang = state.lang;
      return state.capabilities;
    });
  }

  /* ---------------- API bridge ---------------- */
  const WEB_TOKEN_STORAGE_KEY = "watt.web.token";
  let webToken = "";
  let webEventSource = null;
  let webServerStopped = false;

  function initWebBridgeToken() {
    try {
      const hash = String(window.location.hash || "");
      const match = hash.match(/(?:^|[#&])watt_token=([^&]+)/);
      if (match && match[1]) {
        webToken = decodeURIComponent(match[1]);
        try {
          sessionStorage.setItem(WEB_TOKEN_STORAGE_KEY, webToken);
        } catch (e) {}
        try {
          if (window.history && typeof window.history.replaceState === "function") {
            window.history.replaceState(null, "", window.location.pathname + window.location.search);
          }
        } catch (e) {}
        return webToken;
      }
      try {
        webToken = sessionStorage.getItem(WEB_TOKEN_STORAGE_KEY) || "";
      } catch (e) {
        webToken = "";
      }
    } catch (e) {
      webToken = "";
    }
    return webToken;
  }
  initWebBridgeToken();

  function isWebMode() {
    return !(window.pywebview && window.pywebview.api) && !!webToken;
  }

  function handleWebServerStopped() {
    if (webServerStopped) return;
    webServerStopped = true;
    if (webEventSource) {
      try {
        webEventSource.close();
      } catch (e) {}
      webEventSource = null;
    }
    const msg = state.lang === "en"
      ? "WATT local server stopped. You may close this browser tab."
      : "WATT 本地服务已停止，可直接关闭此浏览器标签页。";
    toast({ type: "info", title: "WATT", content: msg, duration: 0 });
  }

  function connectWebEventStream() {
    if (!isWebMode() || webEventSource || typeof window.EventSource !== "function") return;
    const es = new EventSource(`/api/events?token=${encodeURIComponent(webToken)}`);
    webEventSource = es;
    es.onerror = function () {
      if (state.activeWorkerDialogId) {
        apiCall("dialog_respond", [state.activeWorkerDialogId, "cancel"]);
        dismissWorkerDialog();
      }
    };
    es.onopen = function () {
      // tool_done may have been sent while this stream was disconnected.
      if (!state.running) return;
      const serial = state.runSerial;
      apiCall("is_tool_running").then(function (running) {
        if (running === false && serial === state.runSerial && state.running) {
          finishToolRun();
          maybeShowPendingToolResult();
        }
      });
    };
    es.onmessage = function (ev) {
      if (!ev || !ev.data) return;
      let item = null;
      try {
        item = JSON.parse(ev.data);
      } catch (e) {
        return;
      }
      if (!item || typeof item !== "object") return;
      if (item.kind === "log" && typeof window.wattOnLog === "function") {
        window.wattOnLog(item.message);
      } else if (item.kind === "progress" && typeof window.wattOnProgress === "function") {
        window.wattOnProgress(item.current, item.total);
      } else if (item.kind === "dialog" && typeof window.wattOnDialog === "function") {
        window.wattOnDialog(item.payload);
      } else if (item.kind === "event" && typeof window.wattOnEvent === "function") {
        window.wattOnEvent(item.name, item.payload);
      }
    };
    es.addEventListener("shutdown", function () {
      handleWebServerStopped();
    });
  }

  function api() {
    if (window.pywebview && window.pywebview.api) return window.pywebview.api;
    return null;
  }

  function apiCall(name, args) {
    const bridge = api();
    if (bridge && typeof bridge[name] === "function") {
      return new Promise(function (resolve) {
        try {
          const ret = bridge[name].apply(bridge, args || []);
          if (ret && typeof ret.then === "function") {
            ret.then(function (v) {
              resolve(typeof v === "string" ? safeParse(v) : v);
            }, function () {
              resolve(null);
            });
          } else {
            resolve(typeof ret === "string" ? safeParse(ret) : ret);
          }
        } catch (e) {
          resolve(null);
        }
      });
    }
    if (!isWebMode() || webServerStopped) {
      return Promise.resolve(null);
    }
    return fetch(`/api/${encodeURIComponent(name)}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-WATT-Token": webToken
      },
      body: JSON.stringify({ args: args || [] })
    }).then(function (resp) {
      if (!resp.ok) return null;
      return resp.json().then(function (data) {
        if (!data || !data.ok) return null;
        const val = data.result;
        return typeof val === "string" ? safeParse(val) : val;
      });
    }).catch(function () {
      return null;
    });
  }

  function safeParse(s) {
    if (typeof s !== "string") return s;
    const t = s.trim();
    if (!t || (t[0] !== "{" && t[0] !== "[")) return s;
    try {
      return JSON.parse(t);
    } catch (e) {
      return s;
    }
  }

  /* ---------------- Tips (glass toast, top-center) ---------------- */
  const TIP_MAX = 5;
  const TIP_SLIDE_MS = 260;
  const TIP_DURATION = { success: 5000, info: 5000, warning: 6000, error: 8000 };
  const TIP_ICONS = {
    success: '<svg viewBox="0 0 20 20" aria-hidden="true"><path fill="currentColor" d="M10 2a8 8 0 1 1 0 16 8 8 0 0 1 0-16Zm3.36 5.65a.75.75 0 0 0-1.06-.03L9.1 10.7 7.74 9.35a.75.75 0 1 0-1.06 1.06l1.89 1.89c.3.29.77.29 1.06 0l3.76-3.62a.75.75 0 0 0-.03-1.03Z"/></svg>',
    warning: '<svg viewBox="0 0 20 20" aria-hidden="true"><path fill="currentColor" d="M8.68 2.79a1.5 1.5 0 0 1 2.64 0l6.5 12A1.5 1.5 0 0 1 16.5 17h-13a1.5 1.5 0 0 1-1.32-2.21l6.5-12ZM10 6.5a.75.75 0 0 0-.75.75v4a.75.75 0 0 0 1.5 0v-4A.75.75 0 0 0 10 6.5Zm0 8a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z"/></svg>',
    error: '<svg viewBox="0 0 20 20" aria-hidden="true"><path fill="currentColor" d="M10 2a8 8 0 1 1 0 16 8 8 0 0 1 0-16ZM7.8 7.8a.75.75 0 0 0 0 1.06L8.94 10 7.8 11.14a.75.75 0 1 0 1.06 1.06L10 11.06l1.14 1.14a.75.75 0 0 0 1.06-1.06L11.06 10l1.14-1.14a.75.75 0 0 0-1.06-1.06L10 8.94 8.86 7.8a.75.75 0 0 0-1.06 0Z"/></svg>',
    info: '<svg viewBox="0 0 20 20" aria-hidden="true"><path fill="currentColor" d="M10 2a8 8 0 1 1 0 16 8 8 0 0 1 0-16Zm0 3.25a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5ZM9.25 8.5a.75.75 0 0 1 1.5 0v5a.75.75 0 0 1-1.5 0v-5Z"/></svg>'
  };
  const TIP_CLOSE = '<svg viewBox="0 0 20 20" aria-hidden="true"><path fill="currentColor" d="m4.22 4.22.06-.07a.75.75 0 0 1 .98-.07l.08.07L10 8.94l4.66-4.66a.75.75 0 0 1 1.13.98l-.07.08L11.06 10l4.66 4.66a.75.75 0 0 1-.98 1.13l-.08-.07L10 11.06l-4.66 4.66a.75.75 0 0 1-1.13-.98l.07-.08L8.94 10 4.28 5.34a.75.75 0 0 1-.06-1.12Z"/></svg>';

  function normalizeTipType(type) {
    type = String(type || "info").toLowerCase();
    if (type === "err" || type === "danger" || type === "fail" || type === "failed") return "error";
    if (type === "warn") return "warning";
    if (type === "ok") return "success";
    if (type === "success" || type === "warning" || type === "error" || type === "info") return type;
    return "info";
  }

  function defaultTipTitle(type) {
    const key = `tip_${type}`;
    const label = t(key);
    if (label && label !== key) return label;
    if (state.lang === "en") {
      return { success: "Success", warning: "Warning", error: "Error", info: "Tip" }[type] || "Tip";
    }
    return { success: "成功", warning: "警告", error: "错误", info: "提示" }[type] || "提示";
  }

  function normalizeToastArgs(msg, type) {
    if (msg && typeof msg === "object") {
      return {
        type: normalizeTipType(msg.type || type),
        title: String(msg.title || "").trim(),
        content: String(msg.content == null ? "" : msg.content).trim(),
        duration: msg.duration
      };
    }
    return {
      type: normalizeTipType(type),
      title: "",
      content: String(msg == null ? "" : msg).trim(),
      duration: undefined
    };
  }

  function dismissTip(el, immediate) {
    if (!el || el._tipClosing) return;
    el._tipClosing = true;
    if (el._tipTimer) clearTimeout(el._tipTimer);
    if (immediate || !el.parentNode) {
      if (el.parentNode) el.parentNode.removeChild(el);
      return;
    }
    el.classList.remove("show");
    el.classList.add("hide");
    setTimeout(function () {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, TIP_SLIDE_MS);
  }

  function toast(msg, type) {
    const host = $("#tips");
    if (!host) return;
    const opts = normalizeToastArgs(msg, type);
    const barType = opts.type;
    let title = opts.title;
    let content = opts.content;
    if (!title && !content) return;
    if (!title) title = defaultTipTitle(barType);
    if (title === content) content = "";

    let duration = opts.duration;
    if (duration == null || duration === "") duration = TIP_DURATION[barType] || 5000;

    while (host.children.length >= TIP_MAX) dismissTip(host.firstElementChild, true);

    const el = document.createElement("div");
    el.className = `tip tip-${barType}`;
    el.setAttribute("role", barType === "error" || barType === "warning" ? "alert" : "status");
    el.innerHTML = `<div class="tip-surface">`
        + `<span class="tip-icon">${TIP_ICONS[barType] || TIP_ICONS.info}</span>`
        + `<div class="tip-body">${
          title ? '<div class="tip-title"></div>' : ""
        }${content ? '<div class="tip-content"></div>' : ""
        }</div>`
        + `<button type="button" class="tip-close" aria-label="${t("close")}">${TIP_CLOSE}</button>`
      + `</div>`;
    if (title) el.querySelector(".tip-title").textContent = title;
    if (content) el.querySelector(".tip-content").textContent = content;
    host.appendChild(el);
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        el.classList.add("show");
      });
    });
    if (duration > 0) {
      el._tipTimer = setTimeout(function () {
        dismissTip(el);
      }, duration);
    }
    el.querySelector(".tip-close").addEventListener("click", function () {
      dismissTip(el);
    });
  }

  /* ---------------- Logging (raw lines, 80ms batch, no extra timestamp) ---------------- */
  let logBuffer = [];
  let logFlushTimer = null;

  function inferLogLevel(msg) {
    if (/\[Error\]|✗/.test(msg)) return "err";
    if (/\[Warning\]/.test(msg)) return "warn";
    if (/✓/.test(msg)) return "ok";
    return "info";
  }

  function debugEnabled() {
    const el = $("#set-debug");
    return !!(el && el.checked);
  }

  function log(level, msg) {
    if (level === "debug" && !debugEnabled()) return;
    const text = String(msg == null ? "" : msg).replace(/\s+$/g, "");
    if (!text) return;
    logBuffer.push({ level: level === "debug" ? "info" : (level || inferLogLevel(text)), text: text });
    if (!logFlushTimer) logFlushTimer = setTimeout(flushLog, 80);
  }

  function flushLog() {
    if (logFlushTimer) {
      clearTimeout(logFlushTimer);
      logFlushTimer = null;
    }
    if (!logBuffer.length) return;
    const body = $("#log-body");
    if (!body) {
      logBuffer = []; return;
    }
    const empty = $(".log-empty", body);
    if (empty) empty.remove();
    const frag = document.createDocumentFragment();
    logBuffer.forEach(function (item) {
      item.text.split(/\r?\n/).forEach(function (part) {
        if (!part) return;
        const line = document.createElement("span");
        line.className = `log-line ${item.level || inferLogLevel(part)}`;
        line.textContent = part;
        frag.appendChild(line);
      });
    });
    logBuffer = [];
    body.appendChild(frag);
    body.scrollTop = body.scrollHeight;
  }

  function clearLog() {
    logBuffer = [];
    if (logFlushTimer) {
      clearTimeout(logFlushTimer);
      logFlushTimer = null;
    }
    const body = $("#log-body");
    if (body) body.innerHTML = `<span class="log-empty">${t("log_empty")}</span>`;
    updateProgress(0, 0);
  }

  function updateProgress(current, total) {
    const wrap = $("#log-progress");
    const fill = $("#log-progress-fill");
    const label = $("#log-progress-label");
    if (!wrap) return;
    current = Number(current) || 0;
    total = Number(total) || 0;
    if (total > 0) {
      wrap.classList.remove("hidden");
      if (fill) fill.style.width = `${Math.max(0, Math.min(100, (current / total) * 100))}%`;
      if (label) label.textContent = `${current}/${total}`;
    } else {
      wrap.classList.add("hidden");
      if (fill) fill.style.width = "0";
      if (label) label.textContent = "";
    }
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function escapeAttr(s) {
    return escapeHtml(s);
  }

  function isResultPathHeader(name) {
    const n = String(name || "").trim().toLowerCase();
    return n === "path" || n === "路径";
  }

  function itemPathValue(item) {
    if (!item || typeof item !== "object") return "";
    if (item.Path != null && String(item.Path)) return String(item.Path);
    if (item.path != null && String(item.path)) return String(item.path);
    if (item["路径"] != null && String(item["路径"])) return String(item["路径"]);
    return "";
  }

  function renderPreviewTable(hostOrEl, opts) {
    opts = opts || {};
    const el = typeof hostOrEl === "string" ? $(hostOrEl) : hostOrEl;
    if (!el) return null;
    const columns = opts.columns || [];
    const rows = opts.rows || [];
    let html = '<table class="preview-table"><thead><tr>';
    columns.forEach(function (col) {
      let label = "";
      if (col && typeof col === "object") label = col.label || col.title || col.name || col.key || "";
      else if (col != null) label = String(col);
      html += `<th>${escapeHtml(label)}</th>`;
    });
    html += "</tr></thead><tbody>";
    rows.forEach(function (row) {
      html += "<tr>";
      columns.forEach(function (col, i) {
        let key = "";
        let value = "";
        if (col && typeof col === "object") key = col.key || col.id || col.field || "";
        else if (typeof col === "string") key = col;
        if (Array.isArray(row)) value = row[i];
        else if (row && typeof row === "object") value = key ? row[key] : "";
        html += `<td>${escapeHtml(value == null ? "" : String(value))}</td>`;
      });
      html += "</tr>";
    });
    html += "</tbody></table>";
    el.innerHTML = html;
    return el.querySelector("table.preview-table");
  }

  /* ---------------- Navigation / pages ---------------- */
  let pageLock = false;
  let pagePending = null;

  function reducedMotion() {
    return document.body.classList.contains("no-fx")
      || (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function beginPageExit(page) {
    if (page) page.classList.remove("page-enter");
    return Promise.resolve();
  }

  function navItemIsActive(btn, page, toolId) {
    if (page === "tool") return btn.dataset.tool === toolId;
    return btn.dataset.page === page;
  }

  function syncNavActive(page, toolId) {
    page = page || state.page;
    toolId = arguments.length > 1 ? toolId : state.toolId;
    $$(".nav-item").forEach(function (b) {
      b.classList.toggle("active", navItemIsActive(b, page, toolId));
    });
  }

  function setStageMode(on) {
    const page = $("#page-tool");
    const content = $("#content");
    if (page) page.classList.toggle("stage-mode", !!on);
    if (content) content.classList.toggle("stage-mode", !!on);
  }

  function setAssetDiffLayout(on) {
    const page = $("#page-tool");
    const content = $("#content");
    const results = $("#tool-results-host");
    const body = $("#tool-results-body");
    const help = $("#btn-tool-help");
    if (page) page.classList.toggle("asset-diff-mode", !!on);
    if (content) content.classList.toggle("asset-diff-mode", !!on);
    if (body) body.innerHTML = "";
    if (results) results.hidden = !on;
    if (help) help.classList.toggle("hidden", !!on);
  }

  function activatePage(name) {
    state.page = name;
    if (name !== "tool") {
      state.toolId = null;
      setStageMode(false);
      setAssetDiffLayout(false);
      closeToolResultModal();
      state.lastToolResult = null;
      updateViewResultBtn();
    }
    if (name !== "history") closeHistoryDetail();
    $$(".page").forEach(function (p) {
      const on = p.id === `page-${name}`;
      p.classList.toggle("active", on);
      if (!on) p.classList.remove("page-enter", "page-exit");
    });
    syncNavActive(name, state.toolId);
    const content = $("#content");
    if (content) {
      const prev = content.style.scrollBehavior;
      content.style.scrollBehavior = "auto";
      content.scrollTop = 0;
      content.style.scrollBehavior = prev;
    }
  }

  function showPage(name) {
    if (pageLock) {
      pagePending = name;
      return;
    }
    const current = $(`#page-${state.page}`);
    const next = $(`#page-${name}`);
    if (!next) return;
    if (current === next) {
      activatePage(name);
      onPageShown(name);
      return;
    }
    pageLock = true;
    beginPageExit(current).then(function () {
      try {
        activatePage(name);
        replayPageAnim(next);
        onPageShown(name);
      } finally {
        pageLock = false;
        if (pagePending && pagePending !== name) {
          const pending = pagePending;
          pagePending = null;
          showPage(pending);
        } else {
          pagePending = null;
        }
      }
    });
  }

  const typewriterTokens = new WeakMap();
  const typewriterDesired = new WeakMap();

  function nextTypeToken(el) {
    const n = (typewriterTokens.get(el) || 0) + 1;
    typewriterTokens.set(el, n);
    return n;
  }

  function isTypeToken(el, token) {
    return typewriterTokens.get(el) === token;
  }

  function waitMs(ms) {
    return new Promise(function (resolve) {
      setTimeout(resolve, ms);
    });
  }

  function typePace(len, budget, minMs, maxMs) {
    if (len <= 0) return minMs;
    return Math.max(minMs, Math.min(maxMs, Math.round(budget / len)));
  }

  function navCollapsed() {
    const nav = $("#nav");
    return !!(nav && nav.classList.contains("collapsed"));
  }

  function navTypewriterEls() {
    const els = $$("#nav .nav-label, #nav .nav-section");
    const pill = $("#conn-pill-text");
    if (pill) els.push(pill);
    return els;
  }

  function connPillLabel() {
    if (state.connected) return state.project || t("connected");
    if (state.connecting) return t("connecting");
    return t("not_connected");
  }

  function typewriterErase(el, opts) {
    opts = opts || {};
    if (!el) return Promise.resolve();
    const token = nextTypeToken(el);
    return waitMs(opts.delay || 0).then(function () {
      if (!isTypeToken(el, token)) return;
      if (reducedMotion()) {
        el.classList.remove("is-typing");
        el.textContent = "";
        return;
      }
      el.classList.add("is-typing");
      const chars = Array.from(el.textContent || "");
      const ms = typePace(chars.length, 150, 12, 32);
      return new Promise(function (resolve) {
        function step() {
          if (!isTypeToken(el, token)) {
            resolve(); return;
          }
          if (!chars.length) {
            el.textContent = ""; resolve(); return;
          }
          chars.pop();
          el.textContent = chars.join("");
          setTimeout(step, ms);
        }
        step();
      });
    });
  }

  function typewriterType(el, text, opts) {
    opts = opts || {};
    if (!el) return Promise.resolve();
    const next = text == null ? "" : String(text);
    if (!opts.force && (el.textContent || "") === next) {
      typewriterDesired.set(el, next);
      el.classList.remove("is-typing");
      return Promise.resolve();
    }
    if (!opts.force && typewriterDesired.get(el) === next && el.classList.contains("is-typing")) {
      return Promise.resolve();
    }
    typewriterDesired.set(el, next);
    const token = nextTypeToken(el);
    return waitMs(opts.delay || 0).then(function () {
      if (!isTypeToken(el, token) || typewriterDesired.get(el) !== next) return;
      if (reducedMotion()) {
        el.classList.remove("is-typing");
        el.textContent = next;
        return;
      }
      el.classList.add("is-typing");
      const chars = Array.from(next);
      let i = 0;
      el.textContent = "";
      const ms = typePace(chars.length, 200, 14, 36);
      return new Promise(function (resolve) {
        function step() {
          if (!isTypeToken(el, token) || typewriterDesired.get(el) !== next) {
            el.classList.remove("is-typing");
            resolve();
            return;
          }
          if (i >= chars.length) {
            el.textContent = next;
            el.classList.remove("is-typing");
            resolve();
            return;
          }
          i += 1;
          el.textContent = chars.slice(0, i).join("");
          setTimeout(step, ms);
        }
        step();
      });
    });
  }

  function typewriterSwap(el, text) {
    if (!el) return Promise.resolve();
    const next = text == null ? "" : String(text);
    if (typewriterDesired.get(el) === next) return Promise.resolve();
    if ((el.textContent || "") === next) {
      typewriterDesired.set(el, next);
      return Promise.resolve();
    }
    typewriterDesired.set(el, next);
    if (reducedMotion()) {
      nextTypeToken(el);
      el.classList.remove("is-typing");
      el.textContent = next;
      return Promise.resolve();
    }
    return typewriterErase(el).then(function () {
      if (typewriterDesired.get(el) !== next) return;
      return typewriterType(el, next, { force: true });
    });
  }

  function navStructureMatches() {
    const host = $("#nav-tools");
    if (!host) return false;
    const sections = $$(".nav-section", host);
    const items = $$(".nav-item", host);
    let expSec = 0, expItems = 0;
    state.catalog.forEach(function (cat) {
      if (!cat.tools || !cat.tools.length) return;
      expSec += 1;
      expItems += cat.tools.length;
    });
    return sections.length === expSec && items.length === expItems;
  }

  function syncNavToolTitles() {
    state.catalog.forEach(function (cat) {
      (cat.tools || []).forEach(function (tool) {
        const btn = $(`.nav-item[data-tool="${tool.id}"]`);
        if (btn) {
          btn.setAttribute("data-tip", tool.name);
          btn.removeAttribute("title");
        }
      });
    });
  }

  function collectNavLangPairs() {
    const textByEl = new Map();
    $$("#nav .nav-label[data-i18n]").forEach(function (el) {
      textByEl.set(el, t(el.getAttribute("data-i18n")));
    });
    const host = $("#nav-tools");
    const sectionEls = $$(".nav-section", host);
    const itemEls = $$(".nav-item", host);
    let si = 0, ii = 0;
    state.catalog.forEach(function (cat) {
      if (!cat.tools || !cat.tools.length) return;
      const section = sectionEls[si++];
      if (section) textByEl.set(section, cat.name);
      cat.tools.forEach(function (tool) {
        const btn = itemEls[ii++];
        if (!btn) return;
        const label = $(".nav-label", btn);
        if (label) textByEl.set(label, tool.name);
        btn.setAttribute("data-tip", tool.name);
        btn.removeAttribute("title");
      });
    });
    const pill = $("#conn-pill-text");
    if (pill) textByEl.set(pill, connPillLabel());
    return navTypewriterEls().map(function (el) {
      return { el: el, text: textByEl.has(el) ? textByEl.get(el) : (el.textContent || "") };
    });
  }

  function beginNavTypewriterErase() {
    if (reducedMotion() || navCollapsed()) return Promise.resolve();
    return Promise.all(navTypewriterEls().map(function (el, i) {
      return typewriterErase(el, { delay: Math.min(i * 16, 160) });
    }));
  }

  function replayNavTypewriter() {
    const pairs = collectNavLangPairs();
    if (reducedMotion() || navCollapsed()) {
      pairs.forEach(function (p) {
        nextTypeToken(p.el);
        p.el.classList.remove("is-typing");
        p.el.textContent = p.text;
      });
      return Promise.resolve();
    }
    return Promise.all(pairs.map(function (p, i) {
      return typewriterType(p.el, p.text, { delay: Math.min(i * 18, 200), force: true });
    }));
  }

  function retriggerAnim(el) {
    if (!el || reducedMotion()) return;
    el.style.animation = "none";
    void el.offsetWidth;
    el.style.animation = "";
  }

  /* Replay the same top-to-bottom cascade on every page. */
  function replayPageAnim(page) {
    if (!page) return;
    if (reducedMotion()) {
      page.classList.remove("page-enter", "page-exit");
      return;
    }
    const items = page.id === "page-home"
      ? $$(".hero .card, .section-head, .tool-card", page)
      : $$(".enter-item, #tool-ui-host", page);
    page.classList.remove("page-enter", "page-exit");
    items.forEach(function (el) {
      el.style.animation = "none";
    });
    void page.offsetWidth;
    items.forEach(function (el, i) {
      el.style.animation = "";
      el.style.animationDelay = `${Math.min(i * 40, 480)}ms`;
    });
    page.classList.add("page-enter");
  }

  function bindNav() {
    $$(".nav-item[data-page]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.toolId = null;
        syncNavActive(btn.dataset.page, null);
        showPage(btn.dataset.page);
      });
    });
  }

  /* ---------------- Catalog rendering ---------------- */
  function renderNavTools(opts) {
    const blank = !!(opts && opts.blank);
    const host = $("#nav-tools");
    host.innerHTML = "";
    state.catalog.forEach(function (cat) {
      if (!cat.tools || !cat.tools.length) return;
      const section = document.createElement("div");
      section.className = "nav-section";
      section.textContent = blank ? "" : cat.name;
      host.appendChild(section);
      cat.tools.forEach(function (tool) {
        const b = document.createElement("button");
        b.className = "nav-item";
        b.dataset.tool = tool.id;
        b.setAttribute("data-tip", tool.name);
        b.removeAttribute("title");
        b.innerHTML = `<span class="nav-icon">${iconHtml(tool.icon)}</span>`
          + `<span class="nav-label">${blank ? "" : escapeHtml(tool.name)}</span>`;
        b.addEventListener("click", function () {
          openTool(tool.id);
        });
        host.appendChild(b);
      });
    });
    syncNavActive();
  }

  function iconHtml(src) {
    if (src) return `<img src="${escapeAttr(src)}" alt="">`;
    return '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><rect x="3" y="3" width="10" height="10" rx="2"/></svg>';
  }

  function renderHome() {
    const host = $("#home-catalog");
    host.innerHTML = "";
    let total = 0;
    let cardIdx = 0;

    state.catalog.forEach(function (cat) {
      total += cat.tools.length;
      const head = document.createElement("div");
      head.className = "section-head";
      head.innerHTML = `<h2>${escapeHtml(cat.name)}</h2><span class="count">${t("tools_count", cat.tools.length)}</span>`;
      host.appendChild(head);

      const grid = document.createElement("div");
      grid.className = "tool-grid";
      cat.tools.forEach(function (tool) {
        const card = document.createElement("div");
        card.className = "card tool-card hoverable";
        card.style.animationDelay = `${Math.min(cardIdx++ * 40, 480)}ms`;
        card.innerHTML = `<div class="tc-head">`
            + `<div class="tc-icon">${iconHtml(tool.icon)}</div>`
            + `<div class="tc-name">${escapeHtml(tool.name)}</div>`
          + `</div>`
          + `<div class="tc-desc">${escapeHtml(tool.description || "")}</div>`
          + `<div class="tc-foot">`
            + `<span class="tc-tag">${escapeHtml(tool.id)}</span>`
            + `<span class="tc-open">${t("open")} <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M6 3l5 5-5 5"/></svg></span>`
          + `</div>`;
        card.addEventListener("click", function () {
          openTool(tool.id);
        });
        grid.appendChild(card);
      });
      host.appendChild(grid);
    });

    let allTotal = 0;
    (state.pluginCatalog && state.pluginCatalog.length ? state.pluginCatalog : state.catalog).forEach(function (cat) {
      allTotal += (cat.tools || []).length;
    });
    $("#nav-tool-count").textContent = total;
    $("#pm-count").innerHTML = `<span class="dot"></span>${t("plugin_manager_tools_count", { enabled: total, total: allTotal || total })}`;
  }

  function capCardId(id) {
    return `pm-cap-${String(id || "").replace(/[^a-zA-Z0-9_.-]/g, "-")}`;
  }

  function capabilityById(id) {
    const caps = state.capabilities || [];
    for (let i = 0; i < caps.length; i++) if (caps[i].id === id) return caps[i];
    return null;
  }

  function capabilityLabel(id) {
    const cap = capabilityById(id);
    return (cap && cap.name) || id;
  }

  function renderCapabilities() {
    const host = $("#pm-capabilities");
    if (!host) return;
    const caps = state.capabilities || [];
    let html = `<div class="group-title enter-item">${escapeHtml(t("plugin_manager_caps_title"))}</div>`
      + `<div class="pm-caps-grid enter-item">`;
    caps.forEach(function (cap) {
      const id = cap.id || "";
      html += `<div class="card hoverable pm-cap-card" id="${escapeHtml(capCardId(id))}" data-cap-id="${escapeHtml(id)}">`
        + `<div class="pm-cap-name">${escapeHtml(cap.name || id)}</div>`
        + `<div class="pm-cap-summary">${escapeHtml(cap.summary || "")}</div>`
        + `</div>`;
    });
    html += "</div>";
    host.innerHTML = html;
  }

  function scrollToCapability(id) {
    const el = document.getElementById(capCardId(id));
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    el.classList.add("pm-cap-flash");
    setTimeout(function () {
      el.classList.remove("pm-cap-flash");
    }, 1200);
  }

  function coerceUses(raw) {
    if (raw == null || raw === "") return [];
    if (typeof raw === "string") {
      const s = raw.trim();
      if (!s) return [];
      if (s.charAt(0) === "[") {
        try {
          return coerceUses(JSON.parse(s));
        } catch (e) { /* fall through */ }
      }
      return s.split(/[,]+/).map(function (part) {
        return part.trim();
      }).filter(Boolean);
    }
    if (Array.isArray(raw)) return raw.map(String).filter(Boolean);
    if (typeof raw.length === "number" && raw.length >= 0) {
      const listed = [];
      for (let i = 0; i < raw.length; i++) if (raw[i]) listed.push(String(raw[i]));
      if (listed.length) return listed;
    }
    if (typeof raw === "object") {
      return Object.keys(raw).sort(function (a, b) {
        const na = Number(a), nb = Number(b);
        if (Number.isFinite(na) && Number.isFinite(nb) && na !== nb) return na - nb;
        return String(a).localeCompare(String(b));
      }).map(function (k) {
        return String(raw[k] || "");
      }).filter(Boolean);
    }
    return [];
  }

  function usesPillsHtml(uses) {
    uses = coerceUses(uses).filter(function (id) {
      const cap = capabilityById(id);
      if (cap && cap.show_tag === false) return false;
      if (!cap && (id === "runtime.chrome" || id === "waapi.session" || id === "i18n.packs")) return false;
      return true;
    });
    if (!uses.length) return "";
    return `<div class="pm-uses">${uses.map(function (id) {
      return `<span class="pill pm-use-pill" role="button" tabindex="0" data-cap="${escapeHtml(id)}">${escapeHtml(capabilityLabel(id))}</span>`;
    }).join("")}</div>`;
  }

  function renderPluginManager() {
    renderCapabilities();
    if (state.capabilitiesLang !== state.lang) {
      loadPlatformCapabilities().then(function () {
        renderCapabilities();
      });
    }
    const host = $("#pm-list");
    if (!host) return;
    host.innerHTML = "";
    const groups = state.pluginCatalog && state.pluginCatalog.length ? state.pluginCatalog : state.catalog;
    groups.forEach(function (cat) {
      const head = document.createElement("div");
      head.className = "group-title enter-item";
      head.textContent = cat.name;
      host.appendChild(head);

      const card = document.createElement("div");
      card.className = "card enter-item";
      cat.tools.forEach(function (tool) {
        const row = document.createElement("div");
        row.className = "pm-row";
        row.innerHTML = `<div class="pm-icon">${iconHtml(tool.icon)}</div>`
          + `<div class="pm-text">`
            + `<div class="pm-name">${escapeHtml(tool.name)} <span class="pm-id">${escapeHtml(tool.id)}</span></div>`
            + `<div class="pm-desc">${escapeHtml(tool.description || "")}</div>${
              usesPillsHtml(tool.uses)
            }</div>`
          + `<div class="pm-actions">`
            + `<button class="btn sm ghost pm-uninstall">${t("plugin_manager_uninstall")}</button>`
            + `<label class="switch"><input type="checkbox" checked><span class="track"></span></label>`
          + `</div>`;
        const uninstall = row.querySelector(".pm-uninstall");
        if (uninstall) uninstall.classList.add("hidden");
        const toggle = row.querySelector("input");
        toggle.checked = tool.enabled !== false;
        toggle.addEventListener("change", function (e) {
          const target = e.target;
          target.disabled = true;
          apiCall("set_tool_enabled", [tool.id, target.checked]).then(function (res) {
            target.disabled = false;
            if (!res || !res.ok) {
              target.checked = tool.enabled !== false;
              toast((res && res.error) || t("tip_error"), "error");
              return;
            }
            if (res && res.catalog) state.catalog = normalizeCatalog(res.catalog);
            if (res && res.plugins) state.pluginCatalog = normalizeCatalog(res.plugins);
            renderNavTools();
            renderHome();
            renderPluginManager();
            toast(t(e.target.checked ? "tool_enabled" : "tool_disabled", tool.name), e.target.checked ? "success" : "info");
          });
        });
        row.querySelectorAll(".pm-use-pill").forEach(function (pill) {
          pill.addEventListener("click", function () {
            scrollToCapability(pill.getAttribute("data-cap"));
          });
        });
        card.appendChild(row);
      });
      host.appendChild(card);
    });
  }

  /* ---------------- Operation history ---------------- */
  function formatCacheBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n <= 0) return "0 MB";
    if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
    return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  function renderCacheStats(stats) {
    const el = $("#set-cache-val");
    if (!el) return;
    if (!stats || !stats.ok) {
      el.textContent = "—";
      return;
    }
    const count = Number(stats.file_count) || 0;
    if (count <= 0) {
      el.textContent = t("settings_cache_empty_val");
      return;
    }
    el.textContent = t("settings_cache_usage", {
      size: formatCacheBytes(stats.total_bytes),
      count: count
    });
  }

  function loadCacheStats() {
    apiCall("get_cache_stats").then(function (res) {
      if (res && res.ok) {
        state.cacheStats = res;
        renderCacheStats(res);
      }
    }).catch(function () {});
  }

  function onPageShown(name) {
    if (name === "history") loadHistoryPage();
    if (name === "settings") loadCacheStats();
  }

  function coerceHistoryPayload(res) {
    if (res == null) return null;
    if (typeof res === "string") res = safeParse(res);
    return res && typeof res === "object" ? res : null;
  }

  function historyFilterJson(forExport) {
    const f = {};
    try {
      if (historyState.kind) f.kind = historyState.kind;
      if (historyState.status) f.status = historyState.status;
      if (historyState.tool_id) f.tool_id = historyState.tool_id;
      if (historyState.search) f.search = historyState.search;
      if (!forExport) {
        f.page = historyState.page || 1;
        f.page_size = historyState.pageSize || 20;
      }
      return JSON.stringify(f);
    } catch (e) {
      return "{}";
    }
  }

  function historyKindLabel(kind) {
    const key = `history_kind_${String(kind || "")}`;
    const label = t(key);
    return label === key ? (kind || "—") : label;
  }

  function historyStatusLabel(status) {
    const key = `history_status_${String(status || "")}`;
    const label = t(key);
    return label === key ? (status || "—") : label;
  }

  function formatHistoryTime(ts) {
    const n = Number(ts);
    if (!isFinite(n) || n <= 0) return "—";
    const d = new Date(n * 1000);
    if (isNaN(d.getTime())) return "—";
    const pad = function (v) {
      v = Math.floor(v); return v < 10 ? `0${v}` : String(v);
    };
    const y = d.getFullYear();
    const m = pad(d.getMonth() + 1);
    const day = pad(d.getDate());
    const h = pad(d.getHours());
    const min = pad(d.getMinutes());
    const s = pad(d.getSeconds());
    const now = new Date();
    if (y === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) {
      return `${m}-${day} ${h}:${min}:${s}`;
    }
    return `${y}-${m}-${day} ${h}:${min}`;
  }

  function formatHistoryElapsed(item) {
    if (!item || item.kind !== "tool_run") return "";
    const n = Number(item.elapsed);
    if (!isFinite(n)) return "";
    return `${n.toFixed(1)}s`;
  }

  function historyStatusPill(status) {
    const s = String(status || "");
    let cls = "pill";
    if (s === "success") cls += " ok";
    else if (s === "failed") cls += " danger";
    else if (s === "cancelled") cls += " warn";
    return `<span class="${cls}"><span class="dot"></span>${escapeHtml(historyStatusLabel(s))}</span>`;
  }

  function prettyHistoryJson(value) {
    if (value == null || value === "") return "";
    let obj = value;
    if (typeof obj === "string") {
      const parsed = safeParse(obj);
      if (parsed && typeof parsed === "object") obj = parsed;
      else return obj.trim() ? obj : "";
    }
    if (typeof obj !== "object") return String(obj);
    try {
      if (Array.isArray(obj)) {
        if (!obj.length) return "";
      } else if (!Object.keys(obj).length) {
        return "";
      }
      return JSON.stringify(obj, null, 2);
    } catch (e) {
      return String(obj);
    }
  }

  function historyFail(res) {
    toast({
      type: "error",
      title: t("history_title"),
      content: (res && res.error) ? String(res.error) : ""
    });
  }

  function renderHistoryStats(stats) {
    const set = function (id, text) {
      const el = $(id);
      if (el) el.textContent = text;
    };
    if (!stats) {
      set("#history-stat-total", "—");
      set("#history-stat-today", "—");
      set("#history-stat-failed", "—");
      set("#history-stat-rate", "—");
      return;
    }
    const num = function (v) {
      const n = Number(v);
      return isFinite(n) ? String(n) : "—";
    };
    set("#history-stat-total", num(stats.total));
    set("#history-stat-today", num(stats.today));
    set("#history-stat-failed", num(stats.failures));
    const rate = Number(stats.success_rate);
    set("#history-stat-rate", isFinite(rate) ? `${(rate * 100).toFixed(1)}%` : "—");
  }

  function fillHistoryToolSelect(stats) {
    const sel = $("#history-filter-tool");
    if (!sel) return;
    historyState.suppressFilter = true;
    try {
      const current = historyState.tool_id || "";
      const tools = (stats && stats.by_tool) || [];
      sel.innerHTML = "";
      const all = document.createElement("option");
      all.value = "";
      all.setAttribute("data-i18n", "history_filter_all");
      all.textContent = t("history_filter_all");
      sel.appendChild(all);
      let found = !current;
      tools.forEach(function (row) {
        if (!row) return;
        const id = String(row.tool_id || "");
        if (!id) return;
        const opt = document.createElement("option");
        opt.value = id;
        opt.textContent = row.tool_name || id;
        sel.appendChild(opt);
        if (id === current) found = true;
      });
      if (!found) historyState.tool_id = "";
      sel.value = found ? current : "";
      refreshSelects();
    } finally {
      historyState.suppressFilter = false;
    }
  }

  function renderHistoryPager() {
    const info = $("#history-page-info");
    const prev = $("#history-prev");
    const next = $("#history-next");
    const pages = Math.max(1, Number(historyState.pages) || 1);
    const page = Math.max(1, Number(historyState.page) || 1);
    let total = Number(historyState.total);
    if (!isFinite(total)) total = 0;
    if (info) info.textContent = t("history_page_info", { page: page, pages: pages, total: total });
    if (prev) prev.disabled = page <= 1;
    if (next) next.disabled = page >= pages;
  }

  function renderHistoryTable(items) {
    const body = $("#history-tbody");
    if (!body) return;
    items = Array.isArray(items) ? items : [];
    if (!items.length) {
      body.innerHTML = `<tr class="history-empty-row"><td colspan="7">${escapeHtml(t("history_empty"))}</td></tr>`;
      return;
    }
    let html = "";
    items.forEach(function (item) {
      if (!item) return;
      const id = item.id == null ? "" : String(item.id);
      html += `<tr data-id="${escapeAttr(id)}">`
        + `<td>${escapeHtml(formatHistoryTime(item.ts))}</td>`
        + `<td><span class="history-kind">${escapeHtml(historyKindLabel(item.kind))}</span></td>`
        + `<td>${escapeHtml(item.tool_name || "—")}</td>`
        + `<td>${escapeHtml(item.project || "—")}</td>`
        + `<td>${historyStatusPill(item.status)}</td>`
        + `<td>${escapeHtml(formatHistoryElapsed(item))}</td>`
        + `<td class="history-msg" title="${escapeAttr(item.message || "")}">${escapeHtml(item.message || "")}</td>`
        + `</tr>`;
    });
    body.innerHTML = html;
    $$("#history-tbody tr[data-id]").forEach(function (row) {
      row.addEventListener("click", function () {
        openHistoryDetail(row.getAttribute("data-id"));
      });
    });
    $$("#history-tbody [title]").forEach(function (el) {
      el.setAttribute("data-tip", el.getAttribute("title"));
      el.removeAttribute("title");
    });
  }

  function refreshHistoryView() {
    renderHistoryStats(historyState.lastStats);
    fillHistoryToolSelect(historyState.lastStats);
    renderHistoryTable(historyState.items);
    renderHistoryPager();
    const overlay = $("#history-detail-overlay");
    if (historyState.detailItem && overlay && !overlay.hasAttribute("hidden")) {
      renderHistoryDetail(historyState.detailItem);
    }
  }

  function loadHistoryPage() {
    const page = $("#page-history");
    if (!page) return;
    const gen = ++historyState.gen;
    let filter;
    try {
      filter = historyFilterJson(false);
    } catch (e) {
      historyFail({ error: e && e.message });
      return;
    }
    Promise.all([
      apiCall("get_history_stats"),
      apiCall("get_history", [filter])
    ]).then(function (pair) {
      if (gen !== historyState.gen) return;
      const stats = coerceHistoryPayload(pair[0]);
      const list = coerceHistoryPayload(pair[1]);
      try {
        if (stats && stats.ok !== false) {
          historyState.lastStats = stats;
          renderHistoryStats(stats);
          fillHistoryToolSelect(stats);
        } else if (stats && stats.ok === false) {
          historyFail(stats);
          renderHistoryStats(null);
        } else {
          renderHistoryStats(null);
        }
      } catch (e) {
        historyFail({ error: e && e.message });
      }
      try {
        if (list && list.ok !== false) {
          historyState.total = Number(list.total) || 0;
          historyState.page = Math.max(1, Number(list.page) || historyState.page || 1);
          historyState.pages = Math.max(1, Number(list.pages) || 1);
          historyState.items = Array.isArray(list.items) ? list.items : [];
        } else {
          if (list && list.ok === false) historyFail(list);
          historyState.total = 0;
          historyState.pages = 1;
          historyState.items = [];
        }
        renderHistoryTable(historyState.items);
        renderHistoryPager();
      } catch (e) {
        historyFail({ error: e && e.message });
      }
      historyState.loaded = true;
    }).catch(function (err) {
      if (gen !== historyState.gen) return;
      historyFail({ error: err && err.message });
    });
  }

  function historyReadFilters() {
    const kind = $("#history-filter-kind");
    const status = $("#history-filter-status");
    const tool = $("#history-filter-tool");
    const search = $("#history-filter-search");
    historyState.kind = kind ? String(kind.value || "") : "";
    historyState.status = status ? String(status.value || "") : "";
    historyState.tool_id = tool ? String(tool.value || "") : "";
    historyState.search = search ? String(search.value || "").trim() : "";
  }

  function historyFiltersChanged() {
    if (historyState.suppressFilter) return;
    historyReadFilters();
    historyState.page = 1;
    loadHistoryPage();
  }

  function historyGoPage(delta) {
    const pages = Math.max(1, Number(historyState.pages) || 1);
    const next = Math.min(pages, Math.max(1, (Number(historyState.page) || 1) + delta));
    if (next === historyState.page) return;
    historyState.page = next;
    loadHistoryPage();
  }

  function closeHistoryDetail() {
    const overlay = $("#history-detail-overlay");
    if (!overlay || overlay.hasAttribute("hidden")) return;
    overlay.classList.remove("is-open");
    setTimeout(function () {
      if (overlay && !overlay.classList.contains("is-open")) overlay.setAttribute("hidden", "");
    }, 200);
  }

  function openHistoryDetailOverlay() {
    const overlay = $("#history-detail-overlay");
    if (!overlay) return;
    overlay.removeAttribute("hidden");
    overlay.classList.add("is-open");
  }

  function renderHistoryDetail(item) {
    item = item || {};
    historyState.detailItem = item;
    historyState.detailLog = item.log == null ? "" : String(item.log);
    const title = $("#history-detail-title");
    const name = item.tool_name || historyKindLabel(item.kind);
    if (title) title.textContent = `${name} · ${formatHistoryTime(item.ts)}`;
    const meta = $("#history-detail-meta");
    if (meta) {
      const cells = [
        [t("history_col_kind"), historyKindLabel(item.kind)],
        [t("history_col_status"), historyStatusLabel(item.status)],
        [t("history_col_elapsed"), formatHistoryElapsed(item) || "—"],
        [t("history_col_project"), item.project || "—"],
        [t("history_col_tool"), item.tool_id || "—"]
      ];
      meta.innerHTML = cells.map(function (pair) {
        return `<div><div class="k">${escapeHtml(pair[0])}</div><div class="v">${escapeHtml(pair[1])}</div></div>`;
      }).join("");
    }
    const paramsEl = $("#history-detail-params");
    if (paramsEl) {
      const outcome = item.kind === "tool_run" && item.extra && "tool_success" in item.extra;
      const pretty = prettyHistoryJson(outcome ? { params: item.params, outcome: item.extra } : item.params);
      paramsEl.textContent = pretty || "—";
      paramsEl.classList.toggle("is-empty", !pretty);
    }
    const logEl = $("#history-detail-log");
    if (logEl) logEl.textContent = historyState.detailLog || "—";
    const trunc = $("#history-log-truncated");
    if (trunc) trunc.classList.toggle("hidden", !item.log_truncated);
    const exportBtn = $("#history-export-log");
    if (exportBtn) exportBtn.classList.toggle("hidden", !historyState.detailLog);
  }

  function openHistoryDetail(recordId) {
    if (recordId == null || recordId === "") return;
    try {
      apiCall("get_history_detail", [recordId]).then(function (res) {
        res = coerceHistoryPayload(res);
        if (!res || res.ok === false || !res.item) {
          historyFail(res || { error: "not found" });
          return;
        }
        try {
          renderHistoryDetail(res.item);
          openHistoryDetailOverlay();
        } catch (e) {
          historyFail({ error: e && e.message });
        }
      }).catch(function (err) {
        historyFail({ error: err && err.message });
      });
    } catch (e) {
      historyFail({ error: e && e.message });
    }
  }

  function bindHistory() {
    if (!$("#page-history")) return;
    const kind = $("#history-filter-kind");
    const status = $("#history-filter-status");
    const tool = $("#history-filter-tool");
    const search = $("#history-filter-search");
    if (kind) kind.addEventListener("change", historyFiltersChanged);
    if (status) status.addEventListener("change", historyFiltersChanged);
    if (tool) tool.addEventListener("change", historyFiltersChanged);
    if (search) {
      search.addEventListener("input", function () {
        if (historyState.searchTimer) clearTimeout(historyState.searchTimer);
        historyState.searchTimer = setTimeout(historyFiltersChanged, 300);
      });
    }
    const refresh = $("#history-refresh");
    if (refresh) refresh.addEventListener("click", function () {
      loadHistoryPage();
    });
    const prev = $("#history-prev");
    const next = $("#history-next");
    if (prev) prev.addEventListener("click", function () {
      historyGoPage(-1);
    });
    if (next) next.addEventListener("click", function () {
      historyGoPage(1);
    });
    const exportBtn = $("#history-export");
    if (exportBtn) {
      exportBtn.addEventListener("click", function () {
        try {
          apiCall("export_history", [historyFilterJson(true)]).then(function (res) {
            if (!res || res.cancelled) return;
            if (res.ok) toast({ type: "success", content: t("history_exported_toast", { path: res.path || "" }) });
            else historyFail(res);
          }).catch(function (err) {
            historyFail({ error: err && err.message });
          });
        } catch (e) {
          historyFail({ error: e && e.message });
        }
      });
    }
    const clearBtn = $("#history-clear");
    if (clearBtn) {
      clearBtn.addEventListener("click", function () {
        promptConfirm({
          title: t("history_clear"),
          body: t("history_clear_confirm"),
          danger: true
        }).then(function (ok) {
          if (!ok) return;
          try {
            apiCall("clear_history").then(function (res) {
              if (!res || res.ok !== true) {
                if (res && res.cleared > 0) {
                  historyState.page = 1;
                  loadHistoryPage();
                }
                historyFail(res);
                return;
              }
              toast({ type: "success", content: t("history_cleared_toast", { count: res.cleared || 0 }) });
              historyState.page = 1;
              loadHistoryPage();
            }).catch(function (err) {
              historyFail({ error: err && err.message });
            });
          } catch (e) {
            historyFail({ error: e && e.message });
          }
        });
      });
    }
    const closeBtn = $("#history-detail-close");
    if (closeBtn) closeBtn.addEventListener("click", closeHistoryDetail);
    const overlay = $("#history-detail-overlay");
    if (overlay) {
      overlay.addEventListener("click", function (e) {
        if (e.target === overlay) closeHistoryDetail();
      });
    }
    const exportLog = $("#history-export-log");
    if (exportLog) {
      exportLog.addEventListener("click", function () {
        const log = historyState.detailLog;
        if (!log) return;
        const item = historyState.detailItem || {};
        const filename = `${String(item.id == null ? "history" : item.id)}.log`;
        try {
          apiCall("save_log", [log, filename]).then(function (res) {
            if (!res || res.cancelled) return;
            if (res.ok) toast({ type: "success", content: t("history_exported_toast", { path: res.path || "" }) });
            else historyFail(res);
          }).catch(function (err) {
            historyFail({ error: err && err.message });
          });
        } catch (e) {
          historyFail({ error: e && e.message });
        }
      });
    }
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      if (overlay && !overlay.hasAttribute("hidden")) closeHistoryDetail();
    });
  }

  /* ---------------- Tool view ---------------- */
  function findTool(id) {
    for (let i = 0; i < state.catalog.length; i++) {
      const tools = state.catalog[i].tools;
      for (let j = 0; j < tools.length; j++) if (tools[j].id === id) return tools[j];
    }
    return null;
  }

  function setLogVisible(visible) {
    const layout = $(".tool-layout");
    if (layout) layout.classList.toggle("hide-log", !visible);
  }

  function openTool(id, audioSeed) {
    const tool = findTool(id);
    if (!tool) return;
    const switching = state.page === "tool" && state.toolId && state.toolId !== id;
    // A one-click write belongs to the current tool only, even via the home page.
    if (state.toolId !== id || tool.show_auto_fix === false) $("#autofix-cb").checked = false;
    state.toolId = id;
    syncNavActive("tool", id);
    $("#tool-title").textContent = tool.name;
    $("#tool-subtitle").textContent = tool.description || "";
    $("#autofix-wrap").classList.toggle("hidden", tool.show_auto_fix === false);
    setLogVisible(tool.hide_log !== true);
    updateExecState();
    if (switching) {
      const page = $("#page-tool");
      beginPageExit(page).then(function () {
        return loadToolUi(id, { animate: false, audioSeed: audioSeed });
      }).then(function () {
        replayPageAnim(page);
      });
    } else {
      showPage("tool");
      loadToolUi(id, { animate: "host", audioSeed: audioSeed });
    }
  }

  function loadToolUi(id, opts) {
    opts = opts || {};
    setStageMode(id === "sound_position_preview");
    setAssetDiffLayout(id === "p4_asset_diff");
    const host = $("#tool-ui-host");
    if (typeof state.posCleanup === "function" && id !== "sound_position_preview") {
      try {
        state.posCleanup();
      } catch (e) {}
      state.posCleanup = null;
    }
    host.innerHTML = `<div style="color:var(--text-3);font-size:12.5px;padding:8px 0">${t("loading_ui")}</div>`;
    const done = function (html) {
      if (state.toolId !== id) return;
      if (typeof html === "string" && html.trim()) {
        host.innerHTML = html;
        afterToolUiMounted(host, id);
      } else {
        host.innerHTML = genericPanel(id);
        afterToolUiMounted(host, id);
      }
      if (opts.audioSeed) prefillAudioTool(host, id, opts.audioSeed);
      if (opts.animate === "host") {
        retriggerAnim(host);
        if (id === "p4_asset_diff") retriggerAnim($("#tool-results-host"));
      } else if (opts.animate !== false) replayPageAnim($("#page-tool"));
    };
    return apiCall("load_tool_ui", [id, state.lang]).then(function (html) {
      if (state.toolId !== id) return;
      if (html && typeof html === "object") {
        state.toolMeta = html;
        state.toolI18n = html.i18n || {};
        $("#autofix-wrap").classList.toggle("hidden", html.show_auto_fix === false);
        $("#btn-exec").classList.toggle("hidden", !!html.hide_execute);
        setLogVisible(html.hide_log !== true);
        updateExecState();
        const af = $("#autofix-wrap [data-i18n='auto_fix']");
        if (af && html.auto_fix_text) af.textContent = html.auto_fix_text;
        const execLabel = $("#btn-exec [data-i18n='execute']");
        if (execLabel && html.execute_text) execLabel.textContent = html.execute_text;
        if (typeof html.html === "string" && html.html.trim()) {
          done(html.html); return;
        }
      }
      if (typeof html === "string" && html.trim()) {
        done(html); return;
      }
      return fetch(`/tools/${id}/ui/index.html`).then(function (r) {
        return r.ok ? r.text() : "";
      }).then(function (text) {
        done(text || genericPanel(id));
      }).catch(function () {
        done(genericPanel(id));
      });
    });
  }

  function genericPanel(id) {
    const tool = findTool(id) || { name: id, description: "" };
    return `<div class="fallback-panel">`
      + `<p style="color:var(--text-2);font-size:12.5px;line-height:1.7">${escapeHtml(tool.description)}</p>`
      + `<div class="field"><label>${t("scope")}</label>`
      + `<select><option>${t("scope_selected")}</option><option>${t("scope_children")}</option><option>${t("scope_project")}</option></select></div>`
      + `<div class="field"><label>${t("exec_options")}</label>`
      + `<label class="check"><input type="checkbox" checked><span class="box"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2"><path d="M2 6.5L5 9.5 10 3"/></svg></span>${t("gen_report")}</label></div>`
      + `</div>`;
  }

  function usesProjectWwuScope(id) {
    return id === "scan_unreferenced" || id === "export_list";
  }

  function afterToolUiMounted(host, id) {
    if (state.toolMeta && state.toolMeta.supports_wwu) {
      const panel = $("#wwu-preview-panel").content.cloneNode(true);
      if (usesProjectWwuScope(id) || id === "find_bank" || id === "event_audio_query") {
        $("[data-wwu-ids]", panel).closest("p").remove();
      }
      if (id === "event_audio_query") {
        $("[data-tool-action='preview-wwu']", panel).setAttribute("data-i18n", "audio_query_offline");
      }
      if (id === "find_bank") {
        $("summary", panel).setAttribute("data-i18n", "find_bank_media_panel");
        $("[data-tool-action='preview-wwu']", panel).setAttribute("data-i18n", "find_bank_media_run");
        $("[data-wwu-read-only]", panel).setAttribute("data-i18n", "find_bank_media_hint");
      }
      const options = $("template[data-wwu-options]", host);
      if (options) {
        const targetLabel = options.getAttribute("data-wwu-target-label");
        if (targetLabel) $("[data-i18n='wwu_direct_sounds']", panel).setAttribute("data-i18n", targetLabel);
        $("[data-tool-action='preview-wwu']", panel).before(options.content.cloneNode(true));
        const modeField = $("[data-wwu-mode]", panel);
        if (modeField) {
          const roots = $("[data-wwu-ids]", panel).closest("p");
          roots.before(modeField.closest("p"));
          const section = $("details", panel);
          const syncMode = function () {
            const mode = modeField.value;
            roots.hidden = mode === "project" || mode === "pending";
            $$("[data-wwu-show]", section).forEach(function (group) {
              group.hidden = !group.getAttribute("data-wwu-show").split(" ").includes(mode);
            });
          };
          syncMode();
          modeField.addEventListener("change", syncMode);
        }
      }
      if (state.toolMeta.wwu_can_fix) $("[data-wwu-read-only]", panel).remove();
      host.appendChild(panel);
    }
    applyToolI18n(host);
    bindToolPanelActions(host, id);
    bindAudioLinks(host, id);
    if (id === "check_loudness") bindLoudnessPanel(host);
    if (id === "smart_reference_copy") bindReferenceWizard(host);
    enhanceSelects(host);
    if (id === "sound_position_preview") initPosPreview(host);
    if (id === "file_drop_detect") {
      initDropZone(host);
      bindBankInspectOverlay();
    }
    if (id === "property_copy") renderPropertyTree(host, state.snapshot);
    if (id === "platform_unrandomize") bindPlatformPanel(host);
    if (id === "p4_asset_diff") {
      mountAssetDiffResults(host);
      syncAssetDiffVcsFields(host);
      resetAssetDiff(host);
      bindAssetDiffPanel(host);
      bindBankInspectOverlay();
    }
    filterPositioningOptions(host);
  }

  function applyToolI18n(host) {
    const pack = state.toolI18n || {};
    const shell = state.i18n || {};
    const has = function (obj, key) {
      return Object.prototype.hasOwnProperty.call(obj, key);
    };
    $$("[data-i18n]", host).forEach(function (el) {
      const key = el.getAttribute("data-i18n");
      const text = has(pack, key) ? pack[key] : shell[key];
      if (text != null) el.textContent = text;
    });
    $$("[data-i18n-placeholder]", host).forEach(function (el) {
      const key = el.getAttribute("data-i18n-placeholder");
      const text = has(pack, key) ? pack[key] : shell[key];
      if (text != null) el.setAttribute("placeholder", text);
    });
    $$("[data-i18n-title]", host).forEach(function (el) {
      const key = el.getAttribute("data-i18n-title");
      const text = has(pack, key) ? pack[key] : shell[key];
      if (text != null) el.setAttribute("title", text);
    });
  }

  /* Sound position preview: stage, chips, inspector, transport */
  function initPosPreview(host) {
    const canvas = $("#pos-canvas", host);
    if (!canvas) return;
    if (typeof state.posCleanup === "function") {
      try {
        state.posCleanup();
      } catch (e) {}
      state.posCleanup = null;
    }

    const connectionId = state.connectionId || 0;
    const wrap = $("#pos-canvas-wrap", host);
    const root = $("#pos-root", host) || host;
    const ctx = canvas.getContext("2d");
    const COLOR_POOL = ["#0078D4", "#FF8C00", "#4CAF50", "#9C27B0", "#F44336", "#00BCD4", "#FFC107", "#E91E63"];
    const LISTENER_COLOR = "#4CAF50";
    const GRID_RANGE = 10000;
    const MIN_ZOOM = 0.1, MAX_ZOOM = 10;
    const RANGE_RINGS = [1, 5, 10, 25, 50, 100, 250, 500];

    const P = {
      objects: [], byName: {}, colors: {}, colorIdx: 0,
      selected: null,
      view: { cx: 0, cy: 0, zoom: 1, locked: true, w: 0, h: 0 },
      z: 0,
      pathMode: false,
      path: [],
      pathRunning: false,
      pathAnimName: "",
      rtpcs: [], switchGroups: [], events: [],
      timers: { stop: null, multi: null, rtpc: null, path: null },
      playback: { active: false, start: 0, triggered: 0, total: 0 },
      drag: null, pan: null, lastSend: 0,
      infoCache: "",
      inspLock: false,
      destroyed: false
    };

    function isDark() {
      return document.documentElement.dataset.theme === "dark";
    }
    // A response from a retired view must not edit its replacement or issue a follow-up command.
    function previewCall(method, args, done) {
      if (P.destroyed) return;
      apiCall(method, (args || []).concat(connectionId)).then(function (result) {
        if (!P.destroyed && done) done(result);
      });
    }
    function num(input, fallback) {
      const v = Number(input && input.value); return isFinite(v) ? v : (fallback || 0);
    }
    function isMulti() {
      const btn = $('[data-mode="multi"]', host);
      return !!(btn && btn.classList.contains("active"));
    }
    function gridUnit() {
      const eq = GRID_RANGE / P.view.zoom;
      return eq <= 5000 ? 10 : eq <= 25000 ? 50 : eq <= 125000 ? 250 : 1250;
    }
    function s2s(x, y) {
      const v = P.view;
      return { x: (x - v.cx) * v.zoom + v.w / 2, y: v.h / 2 - (y - v.cy) * v.zoom };
    }
    function p2s(px, py) {
      const v = P.view;
      return { x: (px - v.w / 2) / v.zoom + v.cx, y: (v.h / 2 - py) / v.zoom + v.cy };
    }
    function objAt(px, py) {
      let best = null, bestD = 1e9;
      P.objects.forEach(function (o) {
        const s = s2s(o.x, o.y);
        const d = Math.hypot(s.x - px, s.y - py);
        const hitR = Math.max((o.name === P.selected ? 10 : 8) * P.view.zoom + 5, 14);
        if (d <= hitR && d < bestD) {
          best = o; bestD = d;
        }
      });
      return best;
    }
    function colorOf(name) {
      if (name === "Listener") return LISTENER_COLOR;
      if (!P.colors[name]) {
        P.colors[name] = COLOR_POOL[P.colorIdx % COLOR_POOL.length];
        P.colorIdx += 1;
      }
      return P.colors[name];
    }
    function hexRgb(hex) {
      const n = parseInt(hex.slice(1), 16);
      return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }
    function rgba(hex, a) {
      const c = hexRgb(hex); return `rgba(${c[0]},${c[1]},${c[2]},${a})`;
    }
    function gameObjects() {
      return P.objects.filter(function (o) {
        return !o.is_listener;
      });
    }
    function pathTarget() {
      if (P.selected && P.byName[P.selected] && !P.byName[P.selected].is_listener) return P.selected;
      const list = gameObjects();
      return list.length ? list[0].name : "";
    }

    function draw() {
      const w = wrap.clientWidth, h = wrap.clientHeight;
      if (!w || !h) return;
      const dpr = window.devicePixelRatio || 1;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      P.view.w = w; P.view.h = h;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const dark = isDark();
      drawGrid(w, h, dark);
      drawRangeRings(dark);
      drawPathPreview();
      drawSelectedLink(dark);
      drawObjects(dark);
      drawEdgeLabels(w, h, dark);
      updateInfoPanel();
      updateProgress();
    }

    function drawGrid(w, h, dark) {
      const unit = gridUnit();
      const tl = p2s(0, 0), br = p2s(w, h);
      const x0 = Math.max(-GRID_RANGE, tl.x), x1 = Math.min(GRID_RANGE, br.x);
      const y0 = Math.max(-GRID_RANGE, br.y), y1 = Math.min(GRID_RANGE, tl.y);
      const sub = unit / 5;
      let v, s;

      if (sub * P.view.zoom > 5) {
        ctx.strokeStyle = dark ? "rgba(255,255,255,0.035)" : "rgba(0,0,0,0.04)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (v = Math.ceil(x0 / sub) * sub; v <= x1; v += sub) {
          s = s2s(v, 0); ctx.moveTo(s.x, s2s(0, y0).y); ctx.lineTo(s.x, s2s(0, y1).y);
        }
        for (v = Math.ceil(y0 / sub) * sub; v <= y1; v += sub) {
          s = s2s(0, v); ctx.moveTo(s2s(x0, 0).x, s.y); ctx.lineTo(s2s(x1, 0).x, s.y);
        }
        ctx.stroke();
      }

      ctx.strokeStyle = dark ? "rgba(255,255,255,0.09)" : "rgba(0,0,0,0.08)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (v = Math.ceil(x0 / unit) * unit; v <= x1; v += unit) {
        s = s2s(v, 0); ctx.moveTo(s.x, s2s(0, y0).y); ctx.lineTo(s.x, s2s(0, y1).y);
      }
      for (v = Math.ceil(y0 / unit) * unit; v <= y1; v += unit) {
        s = s2s(0, v); ctx.moveTo(s2s(x0, 0).x, s.y); ctx.lineTo(s2s(x1, 0).x, s.y);
      }
      ctx.stroke();

      const xAxis = dark ? "rgba(255,107,107,0.55)" : "rgba(200,60,60,0.7)";
      const yAxis = dark ? "rgba(0,212,170,0.55)" : "rgba(16,124,16,0.7)";
      const o = s2s(0, 0);
      ctx.lineWidth = 1.6;
      if (o.y >= 0 && o.y <= h) {
        ctx.strokeStyle = xAxis;
        ctx.beginPath(); ctx.moveTo(s2s(x0, 0).x, o.y); ctx.lineTo(s2s(x1, 0).x, o.y); ctx.stroke();
      }
      if (o.x >= 0 && o.x <= w) {
        ctx.strokeStyle = yAxis;
        ctx.beginPath(); ctx.moveTo(o.x, s2s(0, y0).y); ctx.lineTo(o.x, s2s(0, y1).y); ctx.stroke();
      }

      const pretty = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000];
      const required = 100 / P.view.zoom;
      let tick = pretty[pretty.length - 1];
      for (let i = 0; i < pretty.length; i++) {
        if (pretty[i] >= required) {
          tick = pretty[i]; break;
        }
      }
      ctx.font = "11px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
      ctx.fillStyle = dark ? "rgba(255,255,255,0.38)" : "rgba(80,80,80,0.55)";
      for (v = tick; v <= GRID_RANGE; v += tick) {
        const sp = s2s(v, 0), sn = s2s(-v, 0);
        if (o.y >= 0 && o.y <= h) {
          if (sp.x >= 0 && sp.x <= w) ctx.fillText(String(v), sp.x - 8, o.y + 14);
          if (sn.x >= 0 && sn.x <= w) ctx.fillText(String(-v), sn.x - 12, o.y + 14);
        }
        const tp = s2s(0, v), tn = s2s(0, -v);
        if (o.x >= 0 && o.x <= w) {
          if (tp.y >= 0 && tp.y <= h) ctx.fillText(String(v), o.x - 28, tp.y + 4);
          if (tn.y >= 0 && tn.y <= h) ctx.fillText(String(-v), o.x - 28, tn.y + 4);
        }
      }
      if (o.x >= 0 && o.x <= w && o.y >= 0 && o.y <= h) {
        ctx.fillText(`${tick}m`, o.x + tick * P.view.zoom + 5, o.y - 8);
      }
    }

    function drawRangeRings(dark) {
      const o = s2s(0, 0);
      const maxPx = Math.max(P.view.w, P.view.h) * 0.92;
      RANGE_RINGS.forEach(function (r) {
        const px = r * P.view.zoom;
        if (px < 22 || px > maxPx) return;
        ctx.beginPath();
        ctx.arc(o.x, o.y, px, 0, Math.PI * 2);
        ctx.strokeStyle = dark ? "rgba(76,194,255,0.14)" : "rgba(0,120,212,0.16)";
        ctx.lineWidth = (r === 10 || r === 50) ? 1.4 : 1;
        ctx.setLineDash(r >= 50 ? [3, 5] : []);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = dark ? "rgba(200,220,235,0.4)" : "rgba(60,90,120,0.42)";
        ctx.font = "10px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
        ctx.fillText(`${r} m`, o.x + px * 0.707 + 4, o.y - px * 0.707 - 2);
      });
    }

    function drawSelectedLink(dark) {
      const sel = P.selected && P.byName[P.selected];
      if (!sel || sel.is_listener) return;
      const o = s2s(0, 0), s = s2s(sel.x, sel.y);
      ctx.save();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = dark ? "rgba(255,152,0,0.55)" : "rgba(202,80,16,0.55)";
      ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(s.x, s.y); ctx.stroke();
      ctx.setLineDash([]);
      const dist = Math.hypot(sel.x, sel.y);
      const mx = (o.x + s.x) / 2, my = (o.y + s.y) / 2;
      const label = `${dist.toFixed(1)} m`;
      ctx.font = "11px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
      const tw = ctx.measureText(label).width;
      ctx.fillStyle = dark ? "rgba(0,0,0,0.62)" : "rgba(255,255,255,0.88)";
      if (ctx.roundRect) {
        ctx.beginPath(); ctx.roundRect(mx - tw / 2 - 6, my - 11, tw + 12, 16, 4); ctx.fill();
      } else ctx.fillRect(mx - tw / 2 - 6, my - 11, tw + 12, 16);
      ctx.fillStyle = dark ? "#ffcc80" : "#ca5010";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(label, mx, my - 2);
      ctx.restore();
    }

    function drawPathPreview() {
      if (!P.path.length) return;
      const mover = P.pathRunning && P.pathAnimName ? P.byName[P.pathAnimName] : null;
      let activeSeg = -1;
      if (mover && P.path.length >= 2) {
        let best = 1e9;
        for (let i = 0; i < P.path.length - 1; i++) {
          const ax = P.path[i].x, ay = P.path[i].y, bx = P.path[i + 1].x, by = P.path[i + 1].y;
          const dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy || 1;
          const t = Math.max(0, Math.min(1, ((mover.x - ax) * dx + (mover.y - ay) * dy) / len2));
          const d = Math.hypot(mover.x - (ax + dx * t), mover.y - (ay + dy * t));
          if (d < best) {
            best = d; activeSeg = i;
          }
        }
      }
      ctx.save();
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      if (P.path.length >= 2) {
        ctx.strokeStyle = "rgba(255,165,0,0.22)";
        ctx.lineWidth = 7;
        ctx.beginPath();
        P.path.forEach(function (pt, i) {
          const s = s2s(pt.x, pt.y);
          if (i === 0) ctx.moveTo(s.x, s.y); else ctx.lineTo(s.x, s.y);
        });
        ctx.stroke();
        ctx.strokeStyle = "rgba(255,165,0,0.9)";
        ctx.lineWidth = 2;
        ctx.setLineDash([7, 5]);
        ctx.beginPath();
        P.path.forEach(function (pt, i) {
          const s = s2s(pt.x, pt.y);
          if (i === 0) ctx.moveTo(s.x, s.y); else ctx.lineTo(s.x, s.y);
        });
        ctx.stroke();
        ctx.setLineDash([]);
        if (activeSeg >= 0) {
          const a = s2s(P.path[activeSeg].x, P.path[activeSeg].y);
          const b = s2s(P.path[activeSeg + 1].x, P.path[activeSeg + 1].y);
          ctx.strokeStyle = "rgba(255,200,80,1)";
          ctx.lineWidth = 3;
          ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
        }
      }
      ctx.font = "bold 9px 'Segoe UI', sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      P.path.forEach(function (pt, i) {
        const s = s2s(pt.x, pt.y);
        const r = i === 0 ? 7 : 5;
        ctx.fillStyle = i === activeSeg || i === activeSeg + 1 ? "#FFD54F" : "#FFA500";
        ctx.beginPath(); ctx.arc(s.x, s.y, r, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = "#1b1b1b";
        ctx.fillText(String(i + 1), s.x, s.y + 0.5);
      });
      ctx.restore();
    }

    function drawObjects(dark) {
      const now = Date.now();
      P.objects.forEach(function (o) {
        const s = s2s(o.x, o.y);
        if (s.x < -80 || s.x > P.view.w + 80 || s.y < -80 || s.y > P.view.h + 80) return;
        const sel = o.name === P.selected;
        const col = colorOf(o.name);

        if (o.is_listener) {
          ctx.fillStyle = rgba(LISTENER_COLOR, 0.18);
          ctx.beginPath(); ctx.arc(s.x, s.y, 16, 0, Math.PI * 2); ctx.fill();
          ctx.strokeStyle = rgba(LISTENER_COLOR, 0.85);
          ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.arc(s.x, s.y, 9, 0, Math.PI * 2); ctx.stroke();
          ctx.strokeStyle = LISTENER_COLOR;
          ctx.lineWidth = 1.2;
          ctx.beginPath();
          ctx.moveTo(s.x - 7, s.y); ctx.lineTo(s.x + 7, s.y);
          ctx.moveTo(s.x, s.y - 7); ctx.lineTo(s.x, s.y + 7);
          ctx.stroke();
          ctx.fillStyle = LISTENER_COLOR;
          ctx.beginPath(); ctx.arc(s.x, s.y, 3, 0, Math.PI * 2); ctx.fill();
          if (sel) {
            ctx.strokeStyle = "rgba(255,152,0,0.9)";
            ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(s.x, s.y, 18, 0, Math.PI * 2); ctx.stroke();
          }
          return;
        }

        const R = (sel ? 10 : 8) * Math.max(0.7, Math.min(1.6, P.view.zoom));
        if (sel) {
          const g = ctx.createRadialGradient(s.x, s.y, R * 0.4, s.x, s.y, 28);
          g.addColorStop(0, "rgba(255,152,0,0.38)");
          g.addColorStop(1, "rgba(255,152,0,0)");
          ctx.fillStyle = g;
          ctx.beginPath(); ctx.arc(s.x, s.y, 28, 0, Math.PI * 2); ctx.fill();
        }
        ctx.fillStyle = rgba(col, sel ? 0.45 : 0.18);
        ctx.beginPath(); ctx.arc(s.x, s.y, R + 6, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = col;
        ctx.beginPath(); ctx.arc(s.x, s.y, R, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.arc(s.x, s.y, Math.max(1, R - 3), 0, Math.PI * 2); ctx.stroke();

        const rad = (o.orientation == null ? 270 : o.orientation) * Math.PI / 180;
        const dx = Math.cos(rad), dy = -Math.sin(rad);
        const len = R + 8;
        const ex = s.x + dx * len, ey = s.y + dy * len;
        ctx.strokeStyle = col;
        ctx.lineWidth = sel ? 2.5 : 2;
        ctx.beginPath(); ctx.moveTo(s.x, s.y); ctx.lineTo(ex, ey); ctx.stroke();
        const hs = sel ? 6 : 5;
        const px = -dy, py = dx;
        const bx = ex - dx * hs, by = ey - dy * hs;
        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.moveTo(ex, ey);
        ctx.lineTo(bx + px * hs * 0.6, by + py * hs * 0.6);
        ctx.lineTo(bx - px * hs * 0.6, by - py * hs * 0.6);
        ctx.closePath(); ctx.fill();

        if (o.is_playing) {
          for (let i = 0; i < 3; i++) {
            const phase = ((now / 900) + i / 3) % 1;
            const wr = 16 + phase * 18;
            ctx.strokeStyle = rgba(col, (1 - phase) * 0.5);
            ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(s.x, s.y, wr, 0, Math.PI * 2); ctx.stroke();
          }
        }

        ctx.font = "11px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
        let label = o.name;
        let tw = ctx.measureText(label).width;
        if (tw > 110) {
          while (label.length > 1 && ctx.measureText(`${label}…`).width > 110) label = label.slice(0, -1);
          label += "…";
          tw = ctx.measureText(label).width;
        }
        const lw = tw + 12, lh = 18;
        const lx = s.x - lw / 2, ly = s.y - R - 12 - lh;
        ctx.fillStyle = dark ? "rgba(0,0,0,0.72)" : "rgba(27,27,27,0.78)";
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(lx, ly, lw, lh, 9); else ctx.rect(lx, ly, lw, lh);
        ctx.fill();
        ctx.fillStyle = "#ffffff";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(label, s.x, ly + lh / 2 + 0.5);
        ctx.textAlign = "left";
        ctx.textBaseline = "alphabetic";
      });
    }

    function drawEdgeLabels(w, h, dark) {
      const o = s2s(0, 0);
      ctx.font = "bold 11px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
      const xCol = dark ? "#FF6B6B" : "#C83C3C";
      const yCol = dark ? "#00D4AA" : "#107c10";
      function pill(text, x, y, color) {
        const tw = ctx.measureText(text).width;
        ctx.fillStyle = dark ? "rgba(0,0,0,0.55)" : "rgba(255,255,255,0.8)";
        if (ctx.roundRect) {
          ctx.beginPath(); ctx.roundRect(x - 5, y - 11, tw + 10, 16, 4); ctx.fill();
        } else ctx.fillRect(x - 5, y - 11, tw + 10, 16);
        ctx.fillStyle = color;
        ctx.fillText(text, x, y);
      }
      const xLabelY = (o.y >= 0 && o.y <= h) ? Math.max(30, Math.min(h - 30, o.y)) + 15 : h / 2;
      pill("X+", w - 42, xLabelY, xCol);
      pill("X-", 18, xLabelY, xCol);
      const yLabelX = (o.x >= 0 && o.x <= w) ? Math.max(18, Math.min(w - 36, o.x + 6)) : 18;
      pill("Y+", yLabelX, 18, yCol);
      pill("Y-", yLabelX, h - 12, yCol);
    }

    function updateInfoPanel(mouse) {
      const el = $("#pos-info", host);
      if (!el) return;
      let x, y;
      const sel = P.selected && P.byName[P.selected];
      if (mouse) {
        x = mouse.x; y = mouse.y;
      } else if (sel) {
        x = sel.x; y = sel.y;
      } else {
        x = 0; y = 0;
      }
      let dir = Math.atan2(y, x) * 180 / Math.PI;
      if (dir < 0) dir += 360;
      const z = sel ? sel.z : P.z;
      const html = `<div><b>X</b><span>${x.toFixed(1)}</span></div>`
        + `<div><b>Y</b><span>${y.toFixed(1)}</span></div>`
        + `<div><b>Z</b><span>${z.toFixed(1)}</span></div>`
        + `<div><b>Dir</b><span>${Math.round(dir)}°</span></div>`
        + `<div class="pos-info-grid">Grid: ${gridUnit()}m · Scale: 1:${Math.round(GRID_RANGE / P.view.zoom)}</div>`;
      if (html !== P.infoCache) {
        P.infoCache = html; el.innerHTML = html;
      }
    }

    function updateProgress() {
      const bar = $("#pos-progress", host);
      const fill = $("#pos-progress-fill", host);
      if (!bar || !fill) return;
      if (!P.playback.active) {
        bar.hidden = true; fill.style.width = "0%"; return;
      }
      bar.hidden = false;
      let pct = 0;
      if (isMulti()) {
        pct = P.playback.total ? (P.playback.triggered / P.playback.total) * 100 : 0;
      } else {
        const dur = Math.max(0.1, num($("#pos-duration", host), 10));
        pct = Math.min(100, ((Date.now() - P.playback.start) / 1000 / dur) * 100);
      }
      fill.style.width = `${pct}%`;
    }

    function setZ(v, applyToObject) {
      v = Math.max(-100, Math.min(100, Number(v) || 0));
      P.z = v;
      const slider = $("#pos-z-slider", host), input = $("#pos-z-input", host);
      if (slider && Number(slider.value) !== v) slider.value = v;
      if (input && Number(input.value) !== v) input.value = Math.round(v * 10) / 10;
      const sel = P.selected && P.byName[P.selected];
      if (applyToObject !== false && sel && !sel.is_listener) {
        sel.z = v;
        previewCall("preview_set_position", [sel.name, sel.x, sel.y, v]);
        syncInspectorCoords(sel);
      }
    }

    const PLAY_SVG = '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M4.5 3.3v9.4c0 .8.9 1.3 1.6.9l7.2-4.7c.6-.4.6-1.4 0-1.8L6.1 2.4c-.7-.4-1.6.1-1.6.9z"/></svg>';
    const PAUSE_SVG = '<svg viewBox="0 0 16 16" fill="currentColor"><rect x="3.5" y="3" width="3" height="10" rx="1"/><rect x="9.5" y="3" width="3" height="10" rx="1"/></svg>';
    const EDIT_SVG = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M11.2 2.3a1.6 1.6 0 0 1 2.5 2.5l-8 8L2.5 13.5l.7-3.2 8-8z"/></svg>';
    const TRASH_SVG = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 4h11M6.5 4V2.8a.8.8 0 0 1 .8-.8h1.4a.8.8 0 0 1 .8.8V4M4 4l.6 9a1.5 1.5 0 0 0 1.5 1.4h3.8A1.5 1.5 0 0 0 11.4 13L12 4"/></svg>';

    function renderList() {
      const list = $("#pos-obj-list", host);
      if (!list) return;
      const items = gameObjects();
      const empty = $("#pos-empty", host);
      if (empty) empty.hidden = items.length > 0;
      if (!items.length) {
        list.innerHTML = `<div class="pos-chip-empty">${escapeHtml(t("objects_empty"))}</div>`;
        return;
      }
      list.innerHTML = items.map(function (o) {
        let cls = "pos-chip";
        if (o.name === P.selected) cls += " selected";
        if (o.is_playing) cls += " playing";
        return `<div class="${cls}" data-name="${escapeHtml(o.name)}">`
          + `<span class="pos-chip-dot" style="background:${colorOf(o.name)}"></span>`
          + `<span class="pos-chip-name">${escapeHtml(o.name)}</span>`
          + `<span class="pos-chip-actions">`
          + `<button class="pos-icon-btn${o.is_playing ? " active" : ""}" data-act="play" title="${escapeHtml(t("tip_play"))}">${o.is_playing ? PAUSE_SVG : PLAY_SVG}</button>`
          + `<button class="pos-icon-btn" data-act="edit" title="${escapeHtml(t("tip_edit"))}">${EDIT_SVG}</button>`
          + `<button class="pos-icon-btn danger" data-act="remove" title="${escapeHtml(t("tip_remove"))}">${TRASH_SVG}</button>`
          + `</span></div>`;
      }).join("");
    }

    function fillInspEvent(current) {
      const sel = $("#pos-insp-event", host);
      if (!sel) return;
      sel.innerHTML = `<option value="">${escapeHtml(t("event_none"))}</option>${
        P.events.map(function (e) {
          return `<option value="${escapeHtml(e.name)}">${escapeHtml(e.name)}</option>`;
        }).join("")}`;
      sel.value = current || "";
      refreshNativeSelect(sel);
    }

    function syncInspectorCoords(o) {
      if (P.inspLock || !o) return;
      const x = $("#pos-insp-x", host), y = $("#pos-insp-y", host), z = $("#pos-insp-z", host);
      if (x && document.activeElement !== x) x.value = Number(o.x).toFixed(1);
      if (y && document.activeElement !== y) y.value = Number(o.y).toFixed(1);
      if (z && document.activeElement !== z) z.value = Number(o.z).toFixed(1);
    }

    function syncInspector() {
      const empty = $("#pos-insp-empty", host);
      const fields = $("#pos-insp-fields", host);
      const o = P.selected && P.byName[P.selected];
      if (!o || o.is_listener) {
        if (empty) empty.hidden = false;
        if (fields) fields.hidden = true;
        return;
      }
      if (empty) empty.hidden = true;
      if (fields) fields.hidden = false;
      const nameEl = $("#pos-insp-name", host);
      if (nameEl && document.activeElement !== nameEl) nameEl.value = o.name;
      syncInspectorCoords(o);
      const done = function () {
        fillInspEvent(o.event || "");
      };
      if (P.events.length) done();
      else previewCall("preview_events", [], function (res) {
        P.events = (res && res.events) || []; done();
      });
    }

    function applyPayload(res) {
      if (!res || !res.ok) return;
      P.objects = res.objects || [];
      P.byName = {};
      P.objects.forEach(function (o) {
        P.byName[o.name] = o; colorOf(o.name);
      });
      if (P.selected && !P.byName[P.selected]) P.selected = null;
      if (P.pathRunning && !P.byName[P.pathAnimName]) resetPathAnim();
      renderList();
      syncInspector();
    }

    function refreshState() {
      previewCall("preview_state", [], function (res) {
        if (res && res.ok) applyPayload(res);
        else if (res && res.connected === false && !P.objects.length) renderList();
      });
    }

    function selectObject(name) {
      P.selected = name || null;
      renderList();
      const o = name && P.byName[name];
      if (o && !o.is_listener) setZ(o.z, false);
      syncInspector();
    }

    function postAll() {
      previewCall("preview_play_all", [], applyPayload);
    }

    function playToggle(name) {
      previewCall("preview_play", [name], function (res) {
        if (res && res.error) {
          toast(t(res.error, name), "error"); return;
        }
        applyPayload(res);
      });
    }

    function applyRtpcMod(progress) {
      const cb = $("#pos-rtpc-mod", host);
      if (!cb || !cb.checked) return;
      const combo = $("#pos-rtpc-combo", host);
      const idx = combo ? combo.selectedIndex : -1;
      if (idx < 0 || idx >= P.rtpcs.length) return;
      const rtpc = P.rtpcs[idx];
      const rMin = rtpc.min == null ? 0 : rtpc.min, rMax = rtpc.max == null ? 100 : rtpc.max;
      const start = num($("#pos-rtpc-start", host), 0), end = num($("#pos-rtpc-end", host), 100);
      progress = Math.max(0, Math.min(1, progress));
      let value = start + (end - start) * progress;
      value = Math.max(rMin, Math.min(rMax, value));
      previewCall("preview_set_rtpc", [rtpc.name, value, P.selected || ""]);
      const slider = $("#pos-rtpc-slider", host);
      if (slider && rMax !== rMin) {
        slider.value = Math.round((value - rMin) / (rMax - rMin) * 1000) / 10;
      }
      const lbl = $("#pos-rtpc-val", host);
      if (lbl) lbl.textContent = value.toFixed(1);
    }

    function applySwitchRotation(triggerIndex) {
      const cb = $("#pos-switch-cycle", host);
      if (!cb || !cb.checked) return;
      const gc = $("#pos-switch-group", host);
      const gi = gc ? gc.selectedIndex : -1;
      if (gi < 0 || gi >= P.switchGroups.length) return;
      const switches = P.switchGroups[gi].switches || [];
      if (!switches.length) return;
      const si = triggerIndex % switches.length;
      previewCall("preview_set_switch", [P.switchGroups[gi].name, switches[si].name, ""]);
      const sc = $("#pos-switch-state", host);
      if (sc) {
        sc.selectedIndex = si; refreshNativeSelect(sc);
      }
    }

    function triggerProgress(i, total) {
      return total <= 1 ? 0 : i / (total - 1);
    }

    function syncPathBtn() {
      const btn = $("#pos-path-play", host);
      if (!btn) return;
      btn.textContent = P.pathRunning ? t("btn_stop_animation") : t("btn_start_animation");
    }

    function startPathAnim() {
      if (P.path.length < 2) {
        toast(t("msg_need_two_points"), "warning"); return false;
      }
      const target = pathTarget();
      if (!target) {
        toast(t("msg_no_valid_objects"), "warning"); return false;
      }
      exitPathMode();
      const pts = P.path.map(function (p) {
        return [p.x, p.y, p.z];
      });
      const dur = num($("#pos-path-duration", host), 5);
      const loop = !!($("#pos-path-loop", host) || {}).checked;
      previewCall("preview_start_path", [target, pts, dur, loop], function (res) {
        if (!res || !res.ok) {
          if (res && res.error) toast(t(res.error), "error");
          resetPathAnim();
          return;
        }
        P.pathRunning = true;
        P.pathAnimName = target;
        clearTimeout(P.timers.path);
        P.timers.path = loop ? null : setTimeout(resetPathAnim, Math.max(0.1, dur) * 1000 + 80);
        syncPathBtn();
      });
      return true;
    }

    function resetPathAnim() {
      clearTimeout(P.timers.path);
      P.timers.path = null;
      P.pathRunning = false;
      P.pathAnimName = "";
      syncPathBtn();
    }

    function stopPathAnim() {
      resetPathAnim();
      previewCall("preview_stop_path");
    }

    function autoStartPath() {
      if (P.path.length < 2) return;
      startPathAnim();
    }

    function playAll() {
      if (!gameObjects().length) {
        toast(t("msg_no_valid_objects"), "warning"); return;
      }
      stopTimers();
      P.playback.active = true;
      P.playback.start = Date.now();
      if (isMulti()) {
        const interval = Math.max(0.1, num($("#pos-interval", host), 3));
        const count = Math.max(1, Math.round(num($("#pos-times", host), 5)));
        P.playback.triggered = 0;
        P.playback.total = count;
        applyRtpcMod(triggerProgress(0, count));
        applySwitchRotation(0);
        postAll();
        P.playback.triggered = 1;
        if (count > 1) P.timers.multi = setInterval(multiTick, interval * 1000);
        else P.timers.stop = setTimeout(stopPlayback, interval * 1000);
        autoStartPath();
      } else {
        const dur = Math.max(0.1, num($("#pos-duration", host), 10));
        applyRtpcMod(0);
        postAll();
        const modCb = $("#pos-rtpc-mod", host);
        if (modCb && modCb.checked) P.timers.rtpc = setInterval(rtpcTick, 100);
        autoStartPath();
        P.timers.stop = setTimeout(stopPlayback, dur * 1000);
      }
    }

    function multiTick() {
      if (!P.playback.active || P.playback.triggered >= P.playback.total) {
        stopPlayback(); return;
      }
      applyRtpcMod(triggerProgress(P.playback.triggered, P.playback.total));
      applySwitchRotation(P.playback.triggered);
      postAll();
      P.playback.triggered += 1;
      if (P.playback.triggered >= P.playback.total) stopPlayback();
    }

    function rtpcTick() {
      if (!P.playback.active) {
        clearInterval(P.timers.rtpc); P.timers.rtpc = null; return;
      }
      const dur = Math.max(0.1, num($("#pos-duration", host), 10));
      const progress = Math.min((Date.now() - P.playback.start) / 1000 / dur, 1);
      applyRtpcMod(progress);
      if (progress >= 1) {
        clearInterval(P.timers.rtpc); P.timers.rtpc = null;
      }
    }

    function stopTimers() {
      if (P.timers.stop) {
        clearTimeout(P.timers.stop); P.timers.stop = null;
      }
      if (P.timers.multi) {
        clearInterval(P.timers.multi); P.timers.multi = null;
      }
      if (P.timers.rtpc) {
        clearInterval(P.timers.rtpc); P.timers.rtpc = null;
      }
    }

    function stopPlayback() {
      stopTimers();
      P.playback.active = false;
      resetPathAnim();
      previewCall("preview_stop_all", [], applyPayload);
    }

    function refreshNativeSelect(sel) {
      const w = sel && sel.closest(".ui-select");
      if (w && w._uiSelect) refreshSelectMenu(w._uiSelect);
    }

    function fillSelect(sel, names, keepValue) {
      if (!sel) return;
      const prev = keepValue ? sel.value : "";
      sel.innerHTML = names.map(function (n) {
        return `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`;
      }).join("");
      if (keepValue && names.indexOf(prev) >= 0) sel.value = prev;
      refreshNativeSelect(sel);
    }

    function currentTab() {
      const active = $(".pos-seg-btn.active[data-tab]", host);
      return active ? active.getAttribute("data-tab") : "rtpc";
    }

    function importTabData() {
      if (currentTab() === "switch") {
        previewCall("preview_switch_groups", [], function (res) {
          P.switchGroups = (res && res.groups) || [];
          fillSelect($("#pos-switch-group", host), P.switchGroups.map(function (g) {
            return g.name;
          }), true);
          onSwitchGroup();
          toast(P.switchGroups.length ? t("msg_switches_loaded", P.switchGroups.length) : t("msg_no_switches"), P.switchGroups.length ? "success" : "warning");
        });
      } else {
        previewCall("preview_rtpcs", [], function (res) {
          P.rtpcs = (res && res.rtpcs) || [];
          fillSelect($("#pos-rtpc-combo", host), P.rtpcs.map(function (r) {
            return r.name;
          }), true);
          onRtpcSelect();
          toast(P.rtpcs.length ? t("msg_rtpcs_loaded", P.rtpcs.length) : t("msg_no_rtpcs"), P.rtpcs.length ? "success" : "warning");
        });
      }
    }

    function onRtpcSelect() {
      const combo = $("#pos-rtpc-combo", host);
      const idx = combo ? combo.selectedIndex : -1;
      if (idx < 0 || idx >= P.rtpcs.length) return;
      const rtpc = P.rtpcs[idx];
      const rMin = rtpc.min == null ? 0 : rtpc.min, rMax = rtpc.max == null ? 100 : rtpc.max;
      const def = rtpc.default_value == null ? 0 : rtpc.default_value;
      const slider = $("#pos-rtpc-slider", host);
      if (slider) slider.value = rMax !== rMin ? Math.round((def - rMin) / (rMax - rMin) * 1000) / 10 : 50;
      const lbl = $("#pos-rtpc-val", host);
      if (lbl) lbl.textContent = def.toFixed(1);
    }

    function onRtpcSlider() {
      const combo = $("#pos-rtpc-combo", host);
      const idx = combo ? combo.selectedIndex : -1;
      if (idx < 0 || idx >= P.rtpcs.length) return;
      const rtpc = P.rtpcs[idx];
      const rMin = rtpc.min == null ? 0 : rtpc.min, rMax = rtpc.max == null ? 100 : rtpc.max;
      const pct = num($("#pos-rtpc-slider", host), 0);
      const value = rMin + (pct / 100) * (rMax - rMin);
      const lbl = $("#pos-rtpc-val", host);
      if (lbl) lbl.textContent = value.toFixed(1);
      previewCall("preview_set_rtpc", [rtpc.name, value, P.selected || ""]);
    }

    function onSwitchGroup() {
      const gc = $("#pos-switch-group", host);
      const gi = gc ? gc.selectedIndex : -1;
      const states = (gi >= 0 && gi < P.switchGroups.length) ? (P.switchGroups[gi].switches || []) : [];
      fillSelect($("#pos-switch-state", host), states.map(function (s) {
        return s.name;
      }), false);
    }

    function onSwitchState() {
      const gc = $("#pos-switch-group", host), sc = $("#pos-switch-state", host);
      const gi = gc ? gc.selectedIndex : -1, si = sc ? sc.selectedIndex : -1;
      if (gi < 0 || gi >= P.switchGroups.length || si < 0) return;
      const switches = P.switchGroups[gi].switches || [];
      if (si >= switches.length) return;
      if (!P.selected) {
        toast(t("msg_no_object_selected"), "warning"); return;
      }
      previewCall("preview_set_switch", [P.switchGroups[gi].name, switches[si].name, P.selected]);
    }

    function renderPathList() {
      const list = $("#pos-path-list", host);
      if (!list) return;
      list.innerHTML = P.path.map(function (p, i) {
        return `<div class="pos-path-row"><span class="pos-path-idx">#${i + 1}</span>`
          + `<span>X ${p.x.toFixed(1)}  Y ${p.y.toFixed(1)}  Z ${p.z.toFixed(1)}</span>`
          + `<button class="pos-icon-btn danger" data-idx="${i}" title="${escapeHtml(t("tip_remove"))}">${TRASH_SVG}</button></div>`;
      }).join("");
    }

    function showInspTab(id) {
      $$(".pos-insp-tab", host).forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-insp") === id);
      });
      const objectTab = $("#pos-tab-object", host);
      const modTab = $("#pos-tab-mod", host);
      const pathTab = $("#pos-tab-path", host);
      if (objectTab) objectTab.hidden = id !== "object";
      if (modTab) modTab.hidden = id !== "mod";
      if (pathTab) pathTab.hidden = id !== "path";
    }

    function enterPathMode() {
      P.pathMode = true;
      wrap.classList.add("path-mode");
      const hint = $("#pos-path-hint", host);
      if (hint) hint.hidden = false;
      const btn = $("#pos-path-add", host);
      if (btn) btn.classList.add("active");
      showInspTab("path");
    }

    function exitPathMode() {
      P.pathMode = false;
      wrap.classList.remove("path-mode");
      const hint = $("#pos-path-hint", host);
      if (hint) hint.hidden = true;
      const btn = $("#pos-path-add", host);
      if (btn) btn.classList.remove("active");
    }

    const modal = $("#pos-modal", host);
    let editTarget = null;

    function fillEventSelect(current) {
      const sel = $("#pos-modal-event", host);
      if (!sel) return;
      sel.innerHTML = `<option value="">${escapeHtml(t("event_none"))}</option>${
        P.events.map(function (e) {
          return `<option value="${escapeHtml(e.name)}">${escapeHtml(e.name)}</option>`;
        }).join("")}`;
      sel.value = current || "";
      refreshNativeSelect(sel);
    }

    function openModal(name) {
      editTarget = name || null;
      const o = name && P.byName[name];
      $("#pos-modal-title", host).textContent = name ? `${t("dlg_edit_object")}: ${name}` : t("btn_add_object");
      $("#pos-modal-name", host).value = name || nextObjectName();
      $("#pos-modal-name", host).disabled = false;
      $("#pos-modal-x", host).value = o ? o.x : (Math.random() * 60 - 30).toFixed(1);
      $("#pos-modal-y", host).value = o ? o.y : (Math.random() * 60 - 30).toFixed(1);
      $("#pos-modal-z", host).value = o ? o.z : P.z;
      modal.hidden = false;
      const done = function () {
        fillEventSelect(o ? o.event : "");
      };
      if (P.events.length) done();
      else previewCall("preview_events", [], function (res) {
        P.events = (res && res.events) || []; done();
      });
      setTimeout(function () {
        $("#pos-modal-name", host).focus();
      }, 30);
    }

    function nextObjectName() {
      let i = Object.keys(P.byName).length + 1, name = `Sound_${i}`;
      while (P.byName[name]) {
        i += 1; name = `Sound_${i}`;
      }
      return name;
    }

    function closeModal() {
      modal.hidden = true; editTarget = null;
    }

    function saveModal() {
      const name = $("#pos-modal-name", host).value.trim();
      if (!name) {
        toast(t("msg_object_name_empty"), "warning"); return;
      }
      const ev = $("#pos-modal-event", host).value || "";
      const x = num($("#pos-modal-x", host)), y = num($("#pos-modal-y", host)), z = num($("#pos-modal-z", host));
      if (editTarget) {
        previewCall("preview_update_object", [editTarget, name, ev, x, y, z], function (res) {
          if (res && res.error) {
            toast(t(res.error, name), "error"); return;
          }
          if (editTarget === P.selected && name !== editTarget) P.selected = name;
          applyPayload(res);
          closeModal();
          toast(t("msg_object_updated"), "success");
        });
      } else {
        previewCall("preview_add_object", [ev, z], function (res) {
          if (!res || !res.ok) {
            toast(t("msg_object_create_failed"), "error"); return;
          }
          const created = res.created;
          applyPayload(res);
          if (created && (name !== created || x !== P.byName[created].x || y !== P.byName[created].y)) {
            previewCall("preview_update_object", [created, name, ev, x, y, z], applyPayload);
          }
          closeModal();
          toast(t("msg_object_created", name), "success");
        });
      }
    }

    function commitInspector() {
      const o = P.selected && P.byName[P.selected];
      if (!o || o.is_listener) return;
      const name = ($("#pos-insp-name", host).value || "").trim() || o.name;
      const ev = $("#pos-insp-event", host).value || "";
      const x = num($("#pos-insp-x", host), o.x);
      const y = num($("#pos-insp-y", host), o.y);
      const z = num($("#pos-insp-z", host), o.z);
      P.inspLock = true;
      previewCall("preview_update_object", [o.name, name, ev, x, y, z], function (res) {
        P.inspLock = false;
        if (res && res.error) {
          toast(t(res.error, name), "error"); return;
        }
        if (P.selected === o.name && name !== o.name) P.selected = name;
        applyPayload(res);
      });
    }

    function canvasPos(e) {
      const r = canvas.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    }

    canvas.addEventListener("mousedown", function (e) {
      wrap.focus();
      const p = canvasPos(e);
      const wp = p2s(p.x, p.y);
      if (e.button === 0 && P.pathMode) {
        P.path.push({ x: Math.round(wp.x * 10) / 10, y: Math.round(wp.y * 10) / 10, z: P.z });
        renderPathList();
        return;
      }
      if ((e.button === 1) || (e.button === 0 && e.ctrlKey)) {
        if (P.view.locked) return;
        P.pan = { x: p.x, y: p.y };
        wrap.classList.add("dragging");
        e.preventDefault();
        return;
      }
      if (e.button === 0) {
        const o = objAt(p.x, p.y);
        if (o) {
          selectObject(o.name);
          if (!o.is_listener) {
            P.drag = { name: o.name, dx: wp.x - o.x, dy: wp.y - o.y, moved: false };
          }
        } else {
          selectObject(null);
        }
      }
    });

    canvas.addEventListener("mousemove", function (e) {
      const p = canvasPos(e);
      const wp = p2s(p.x, p.y);
      updateInfoPanel(P.selected ? null : wp);
      if (P.pan) {
        const dx = p.x - P.pan.x, dy = p.y - P.pan.y;
        P.pan = { x: p.x, y: p.y };
        P.view.cx -= dx / P.view.zoom;
        P.view.cy += dy / P.view.zoom;
        return;
      }
      if (P.drag) {
        const o = P.byName[P.drag.name];
        if (o) {
          o.x = Math.round((wp.x - P.drag.dx) * 10) / 10;
          o.y = Math.round((wp.y - P.drag.dy) * 10) / 10;
          P.drag.moved = true;
          syncInspectorCoords(o);
          const now = Date.now();
          if (now - P.lastSend >= 40) {
            P.lastSend = now;
            previewCall("preview_set_position", [o.name, o.x, o.y, o.z]);
          }
        }
      }
    });

    function endDrag() {
      if (P.pan) {
        P.pan = null; wrap.classList.remove("dragging"); return;
      }
      if (P.drag) {
        const o = P.byName[P.drag.name];
        if (o && P.drag.moved) previewCall("preview_set_position", [o.name, o.x, o.y, o.z]);
        P.drag = null;
      }
    }
    canvas.addEventListener("mouseup", endDrag);
    canvas.addEventListener("mouseleave", function () {
      endDrag(); updateInfoPanel();
    });

    canvas.addEventListener("dblclick", function (e) {
      const p = canvasPos(e);
      const o = objAt(p.x, p.y);
      if (o && !o.is_listener) playToggle(o.name);
    });

    canvas.addEventListener("contextmenu", function (e) {
      if (P.pathMode) {
        e.preventDefault();
        P.path.pop();
        renderPathList();
      }
    });

    canvas.addEventListener("wheel", function (e) {
      e.preventDefault();
      const factor = e.deltaY > 0 ? 1 / 1.15 : 1.15;
      const newZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, P.view.zoom * factor));
      if (newZoom === P.view.zoom) return;
      if (!P.view.locked) {
        const p = canvasPos(e);
        const wp = p2s(p.x, p.y);
        P.view.zoom = newZoom;
        P.view.cx = wp.x - (p.x - P.view.w / 2) / newZoom;
        P.view.cy = wp.y + (p.y - P.view.h / 2) / newZoom;
      } else {
        P.view.zoom = newZoom;
      }
    }, { passive: false });

    function zoomStep(dir) {
      const factor = dir > 0 ? 1.15 : 1 / 1.15;
      P.view.zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, P.view.zoom * factor));
      if (P.view.locked) {
        P.view.cx = 0; P.view.cy = 0;
      }
    }

    wrap.tabIndex = 0;
    wrap.style.outline = "none";
    wrap.addEventListener("keydown", function (e) {
      const tag = (e.target.tagName || "").toLowerCase();
      if (tag === "input" || tag === "select" || tag === "textarea") return;
      if (e.ctrlKey || e.metaKey) {
        if (e.key.toLowerCase() !== "l") return;
      }
      if (e.key === "Delete") {
        if (P.selected && P.selected !== "Listener") {
          const name = P.selected;
          previewCall("preview_remove", [name], function (res) {
            applyPayload(res);
            if (P.selected === name) P.selected = null;
            renderList();
            syncInspector();
          });
        }
      } else if (e.key === "Escape") {
        if (P.pathMode) exitPathMode(); else selectObject(null);
      } else if (e.key === "r" || e.key === "R") {
        resetView();
      } else if (e.key === "+" || e.key === "=") {
        zoomStep(1);
      } else if (e.key === "-") {
        zoomStep(-1);
      } else if (e.key.toLowerCase() === "l" && e.ctrlKey) {
        e.preventDefault();
        toggleLock();
      }
    });

    function resetView() {
      P.view.zoom = 1;
      P.view.cx = 0;
      P.view.cy = 0;
    }

    function toggleLock() {
      P.view.locked = !P.view.locked;
      if (P.view.locked) {
        P.view.cx = 0; P.view.cy = 0;
      }
      syncLockBtn();
    }

    function syncLockBtn() {
      const btn = $("#pos-lock", host);
      if (!btn) return;
      btn.classList.toggle("active", !P.view.locked);
      btn.title = P.view.locked ? t("unlock_canvas") : t("lock_canvas");
    }

    function on(id, ev, fn) {
      const el = $(id, host);
      if (el) el.addEventListener(ev, fn);
    }

    on("#pos-reset", "click", resetView);
    on("#pos-lock", "click", toggleLock);
    syncLockBtn();

    on("#pos-z-slider", "input", function () {
      setZ(this.value);
    });
    on("#pos-z-input", "change", function () {
      setZ(this.value);
    });

    on("#pos-import", "click", function () {
      previewCall("preview_import_selected", [P.z], function (res) {
        if (!res) return;
        if (res.error === "not connected") {
          toast(t("msg_not_connected"), "warning"); return;
        }
        applyPayload(res);
        if (res.message) toast(t(res.message, res.imported != null ? res.imported : undefined), "success");
      });
    });
    on("#pos-add", "click", function () {
      openModal(null);
    });
    on("#pos-cleanup", "click", function () {
      stopPlayback();
      previewCall("preview_cleanup", [], function (res) {
        P.colors = {}; P.colorIdx = 0; P.selected = null;
        applyPayload(res);
      });
    });
    on("#pos-insp-toggle", "click", function () {
      root.classList.toggle("insp-collapsed");
    });
    on("#pos-help", "click", function () {
      const tool = findTool(state.toolId);
      const help = (state.toolMeta && state.toolMeta.help) || (tool && (tool.help || tool.description)) || t("no_help");
      toast({ type: "info", title: (tool && tool.name) || t("tip_info"), content: help });
    });

    const objList = $("#pos-obj-list", host);
    if (objList) objList.addEventListener("click", function (e) {
      const row = e.target.closest(".pos-chip");
      if (!row) return;
      const name = row.getAttribute("data-name");
      const actBtn = e.target.closest("[data-act]");
      if (actBtn) {
        e.stopPropagation();
        const act = actBtn.getAttribute("data-act");
        if (act === "play") playToggle(name);
        else if (act === "edit") openModal(name);
        else if (act === "remove") {
          previewCall("preview_remove", [name], function (res) {
            applyPayload(res);
            if (P.selected === name) P.selected = null;
            renderList();
            syncInspector();
          });
        }
        return;
      }
      selectObject(name);
    });

    $$("#pos-mode-seg .pos-seg-btn", host).forEach(function (btn) {
      btn.addEventListener("click", function () {
        $$("#pos-mode-seg .pos-seg-btn", host).forEach(function (b) {
          b.classList.remove("active");
        });
        btn.classList.add("active");
        const multi = btn.getAttribute("data-mode") === "multi";
        $("#pos-single-row", host).hidden = multi;
        $("#pos-multi-rows", host).hidden = !multi;
        if (!multi) stopTimers();
      });
    });
    on("#pos-play-all", "click", playAll);
    on("#pos-stop-all", "click", stopPlayback);

    $$(".pos-insp-tab", host).forEach(function (btn) {
      btn.addEventListener("click", function () {
        showInspTab(btn.getAttribute("data-insp"));
      });
    });

    $$(".pos-seg-btn[data-tab]", host).forEach(function (btn) {
      btn.addEventListener("click", function () {
        $$(".pos-seg-btn[data-tab]", host).forEach(function (b) {
          b.classList.remove("active");
        });
        btn.classList.add("active");
        const tab = btn.getAttribute("data-tab");
        $("#pos-tab-rtpc", host).hidden = tab !== "rtpc";
        $("#pos-tab-switch", host).hidden = tab !== "switch";
      });
    });
    on("#pos-tab-refresh", "click", importTabData);
    on("#pos-rtpc-combo", "change", onRtpcSelect);
    on("#pos-rtpc-slider", "input", onRtpcSlider);
    on("#pos-rtpc-mod", "change", function () {
      $("#pos-rtpc-range-row", host).hidden = !this.checked;
    });
    on("#pos-switch-group", "change", onSwitchGroup);
    on("#pos-switch-state", "change", onSwitchState);

    on("#pos-insp-name", "change", commitInspector);
    on("#pos-insp-event", "change", commitInspector);
    on("#pos-insp-x", "change", commitInspector);
    on("#pos-insp-y", "change", commitInspector);
    on("#pos-insp-z", "change", commitInspector);

    on("#pos-path-add", "click", function () {
      if (P.pathMode) exitPathMode(); else enterPathMode();
    });
    on("#pos-path-play", "click", function () {
      if (P.pathRunning) stopPathAnim(); else startPathAnim();
    });
    on("#pos-path-clear", "click", function () {
      exitPathMode();
      P.path = [];
      renderPathList();
      stopPathAnim();
    });
    const pathList = $("#pos-path-list", host);
    if (pathList) pathList.addEventListener("click", function (e) {
      const btn = e.target.closest("[data-idx]");
      if (!btn) return;
      const idx = Number(btn.getAttribute("data-idx"));
      if (idx >= 0 && idx < P.path.length) {
        P.path.splice(idx, 1);
        renderPathList();
      }
    });

    on("#pos-modal-cancel", "click", closeModal);
    on("#pos-modal-save", "click", saveModal);
    if (modal) {
      modal.addEventListener("click", function (e) {
        if (e.target === modal) closeModal();
      });
      modal.addEventListener("keydown", function (e) {
        if (e.key === "Escape") {
          e.stopPropagation(); closeModal();
        }
        if (e.key === "Enter" && (e.target.tagName || "").toLowerCase() === "input") saveModal();
      });
    }

    const posHandler = function (p) {
      if (!p || P.destroyed || p.connection_id !== connectionId) return;
      const o = P.byName[p.name];
      if (!o) return;
      o.x = p.x; o.y = p.y; o.z = p.z;
      if (o.name === P.selected) syncInspectorCoords(o);
    };
    state.posPosHandler = posHandler;

    function frame() {
      if (P.destroyed || !document.body.contains(canvas)) {
        P.destroyed = true; return;
      }
      draw();
      requestAnimationFrame(frame);
    }

    state.posCleanup = function (stopRemote) {
      P.destroyed = true;
      stopTimers();
      clearTimeout(P.timers.path);
      if (state.posPosHandler === posHandler) state.posPosHandler = null;
      if (stopRemote !== false) apiCall("preview_stop_all", [connectionId]);
    };

    renderList();
    renderPathList();
    syncPathBtn();
    refreshState();
    frame();
  }

  function asPathList(value) {
    if (!value) return [];
    if (Array.isArray(value)) {
      return value.reduce(function (acc, item) {
        return acc.concat(asPathList(item));
      }, []);
    }
    if (typeof value === "string") {
      const text = value.trim();
      if (!text) return [];
      if (text.charAt(0) === "[" || text.charAt(0) === "{") {
        try {
          return asPathList(JSON.parse(text));
        } catch (e) {}
      }
      return [text];
    }
    if (typeof value === "object" && typeof value.length === "number") {
      return Array.prototype.slice.call(value).reduce(function (acc, item) {
        return acc.concat(asPathList(item));
      }, []);
    }
    return [String(value)];
  }

  function isAbsPath(path) {
    const s = String(path || "");
    return /^([a-zA-Z]:[\\/]|\\\\|\/)/.test(s);
  }

  function samePaths(a, b) {
    if (!a || !b || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) {
      if (String(a[i]) !== String(b[i])) return false;
    }
    return true;
  }

  function isDropBatchMode(host) {
    const mode = $("#drop-mode", host || $("#tool-ui-host"));
    return !!(mode && mode.value === "batch");
  }

  function isBatchListPath(path) {
    return /\.(txt|csv)$/i.test(String(path || ""));
  }

  function countDropBatchEntries(text) {
    let n = 0;
    String(text || "").split(/[\n;,]/).forEach(function (line) {
      line = String(line || "").trim().replace(/^["']+/, "").replace(/["']+$/, "").trim();
      if (line) n += 1;
    });
    return n;
  }

  function updateDropBatchCount(host) {
    host = host || $("#tool-ui-host");
    const el = $("#drop-batch-count", host);
    if (!el) return;
    const batch = $("#drop-batch", host);
    const n = countDropBatchEntries(batch && batch.value);
    el.textContent = n ? t("file_drop_detect_batch_count", n) : t("file_drop_detect_batch_count_zero");
  }

  function importBatchListFiles(host, paths) {
    host = host || $("#tool-ui-host");
    paths = asPathList(paths).filter(Boolean);
    if (!paths.length) return;
    paths.reduce(function (chain, path) {
      return chain.then(function (chunks) {
        return apiCall("read_text_file", [path]).then(function (res) {
          if (res && res.ok) chunks.push(res.content || "");
          else chunks._error = (res && res.error) || chunks._error || "not a file";
          return chunks;
        });
      });
    }, Promise.resolve([])).then(function (chunks) {
      const batch = $("#drop-batch", host);
      if (!batch) return;
      if (!chunks.length) {
        toast(chunks._error || "not a file", "error");
        log("err", chunks._error || "not a file");
        return;
      }
      batch.value = chunks.join("\n");
      updateDropBatchCount(host);
      const msg = t("file_drop_detect_batch_imported", countDropBatchEntries(batch.value));
      toast(msg, "success");
      log("info", msg);
    });
  }

  function applyDroppedPaths(paths, host) {
    host = host || $("#tool-ui-host");
    paths = asPathList(paths).filter(Boolean);
    if (isDropBatchMode(host) && paths.length && paths.every(isBatchListPath)) {
      importBatchListFiles(host, paths);
      return false;
    }
    const changed = !samePaths(state.filePaths, paths);
    state.filePaths = paths;
    const hidden = $("#drop-file-path", host);
    if (hidden) {
      hidden.value = paths[0] || "";
      if (changed) hidden.dispatchEvent(new Event("input"));
    }
    const label = $("#drop-label", host);
    if (label) label.textContent = paths.length ? paths.join("\n") : t("file_drop_detect_no_file_selected");
    const hint = $("#drop-hint", host);
    if (hint) hint.textContent = paths.length ? paths.map(function (p) {
      return p.replace(/^.*[\\/]/, "");
    }).join(", ") : t("file_drop_detect_no_file_selected");
    return changed;
  }

  function confirmDroppedPaths(paths, host) {
    paths = asPathList(paths).filter(Boolean);
    if (!paths.length) return;
    if (applyDroppedPaths(paths, host)) {
      log("debug", t("files_received", paths.length));
    }
  }

  function browseDropFiles(host) {
    host = host || $("#tool-ui-host");
    if (isDropBatchMode(host)) {
      apiCall("pick_open_paths", ["Text Files (*.txt;*.csv)"]).then(function (paths) {
        paths = asPathList(paths);
        if (!paths.length) return;
        importBatchListFiles(host, paths);
      });
      return;
    }
    apiCall("pick_open_paths", ["Wwise Files (*.wem;*.bnk)"]).then(function (paths) {
      paths = asPathList(paths);
      if (!paths.length) return;
      confirmDroppedPaths(paths, host);
    });
  }

  function resolveDroppedFiles(host, files) {
    const native = files.map(function (f) {
      return f.pywebviewFullPath || f.path || "";
    }).filter(isAbsPath);
    if (native.length) {
      confirmDroppedPaths(native, host);
      return;
    }
    const names = files.map(function (f) {
      return f.name;
    }).filter(Boolean);
    const label = $("#drop-label", host);
    if (label && names.length) label.textContent = names.join("\n");
    const tryConsume = function (left) {
      apiCall("consume_dropped_paths").then(function (paths) {
        paths = asPathList(paths).filter(isAbsPath);
        if (paths.length) {
          confirmDroppedPaths(paths, host);
          return;
        }
        if (left > 0) setTimeout(function () {
          tryConsume(left - 1);
        }, 60);
      });
    };
    tryConsume(8);
  }

  function initDropZone(host) {
    const dz = $(".drop-zone", host);
    if (!dz) return;
    ["dragenter", "dragover"].forEach(function (ev) {
      dz.addEventListener(ev, function (e) {
        e.preventDefault(); dz.classList.add("over");
      });
    });
    ["dragleave", "drop"].forEach(function (ev) {
      dz.addEventListener(ev, function (e) {
        e.preventDefault(); dz.classList.remove("over");
      });
    });
    dz.addEventListener("drop", function (e) {
      const files = e.dataTransfer && e.dataTransfer.files ? Array.prototype.slice.call(e.dataTransfer.files) : [];
      resolveDroppedFiles(host, files);
    });
    dz.addEventListener("click", function () {
      browseDropFiles(host);
    });
    const browse = $("#drop-browse", host);
    if (browse) {
      browse.addEventListener("click", function (e) {
        e.preventDefault();
        e.stopPropagation();
        browseDropFiles(host);
      });
    }
    const clearBtn = $("#drop-clear", host);
    if (clearBtn) {
      clearBtn.addEventListener("click", function (e) {
        e.preventDefault();
        e.stopPropagation();
        applyDroppedPaths([], host);
        const batch = $("#drop-batch", host);
        if (batch) batch.value = "";
        updateDropBatchCount(host);
      });
    }
    if (state.filePaths && state.filePaths.length) applyDroppedPaths(state.filePaths, host);
    const mode = $("#drop-mode", host);
    const batch = $("#drop-batch", host);
    const countEl = $("#drop-batch-count", host);
    const fileLabelEl = $("#drop-label", host);
    function syncDropMode() {
      const isBatch = mode && mode.value === "batch";
      if (batch) batch.hidden = !isBatch;
      if (countEl) countEl.hidden = !isBatch;
      if (fileLabelEl) fileLabelEl.hidden = !!isBatch;
      const fileLabel = $("#drop-file-label", host);
      if (fileLabel) fileLabel.textContent = t(isBatch ? "file_drop_detect_batch_input_hint" : "file_drop_detect_current_file");
      const execBtn = $("#drop-exec", host);
      if (execBtn) execBtn.textContent = t(isBatch ? "file_drop_detect_batch_execute" : "execute");
      if (isBatch) updateDropBatchCount(host);
    }
    if (batch) {
      batch.addEventListener("input", function () {
        updateDropBatchCount(host);
      });
    }
    if (mode) {
      mode.addEventListener("change", syncDropMode);
      syncDropMode();
    }
  }

  /* ---------------- Event and source lookup ---------------- */
  function audioInputs(host) {
    const field = $("#audio-inputs", host);
    return field ? field.value.split(/\r?\n/).map(function (s) {
      return s.trim();
    }).filter(Boolean) : [];
  }

  function addAudioInputs(host, values) {
    const field = $("#audio-inputs", host);
    if (!field) return;
    const current = audioInputs(host);
    const seen = new Set(current);
    values.forEach(function (value) {
      if (value && !seen.has(value)) {
        current.push(value);
        seen.add(value);
      }
    });
    field.value = current.join("\n");
    field.dispatchEvent(new Event("input"));
  }

  function addAudioFiles(host, paths) {
    addAudioInputs(host, asPathList(paths).filter(function (path) {
      return isAbsPath(path) && /\.(wav|uasset)$/i.test(path);
    }));
  }

  function prefillAudioTool(host, id, seed) {
    if (id === "event_audio_query") addAudioInputs(host, seed.inputs || []);
    if (id === "find_bank" && seed.shortid) {
      $("[data-param='shortid']", host).value = seed.shortid;
      const scope = $("[data-param='scope']", host);
      scope.value = seed.scope;
      scope.dispatchEvent(new Event("change"));
    }
    if (id === "file_drop_detect") applyDroppedPaths(seed.file ? [seed.file] : [], host);
    let project = $("[data-wwu-project]", host);
    if (id === "file_drop_detect" && /\.bnk$/i.test(seed.file || "")) project = $("[data-param='project_file']", host);
    if (project && seed.project_file) {
      project.value = seed.project_file;
      project.closest("details").open = true;
    }
  }

  function bindAudioLinks(host, id) {
    $$("[data-audio-nav]", host).forEach(function (button) {
      const target = button.getAttribute("data-audio-nav");
      if (!findTool(target)) {
        button.hidden = true; return;
      }
      button.addEventListener("click", function () {
        if (state.running || state.connecting) return;
        const project = $("[data-wwu-project]", host) || $("[data-param='project_file']", host);
        let seed = { project_file: project && project.value.trim() };
        if (id === "file_drop_detect" && button.audioSeed
            && button.audioSeed.project_file === seed.project_file
            && button.audioSeed.bank_file === $("#drop-file-path", host).value) seed = button.audioSeed;
        openTool(target, seed);
      });
    });
    if (id === "file_drop_detect") {
      const nav = $("[data-audio-nav]", host);
      const reset = function () {
        nav.audioSeed = null;
        nav.textContent = t("audio_query_open");
      };
      $$("input, textarea, select", host).forEach(function (field) {
        field.addEventListener("input", reset);
      });
      $("#drop-mode", host).addEventListener("change", reset);
    }
    if (id !== "event_audio_query") return;
    const field = $("#audio-inputs", host);
    function count() {
      $("#audio-count", host).textContent = t("audio_query_count", audioInputs(host).length);
    }
    count();
    field.addEventListener("input", count);
    $("#audio-clear", host).onclick = function () {
      field.value = ""; count(); field.focus();
    };
    $("#audio-browse", host).onclick = function () {
      apiCall("pick_open_paths", ["WAV / UE (*.wav;*.uasset)"]).then(function (paths) {
        if (field.isConnected) addAudioFiles(host, paths);
      });
    };
    $("#audio-selection", host).onclick = function () {
      ensureConnected().then(function (ok) {
        if (!ok || !field.isConnected) return;
        apiCall("get_connection").then(function (connection) {
          if (!field.isConnected) return;
          const ids = coerceList(connection && connection.selected).filter(function (obj) {
            return obj.type === "Event" && obj.id;
          }).map(function (obj) {
            return obj.id;
          });
          if (ids.length) addAudioInputs(host, ids);
          else toast(t("audio_query_no_selection"), "warning");
        });
      });
    };
    field.addEventListener("dragover", function (e) {
      e.preventDefault(); field.classList.add("over");
    });
    field.addEventListener("dragleave", function () {
      field.classList.remove("over");
    });
    field.addEventListener("drop", function (e) {
      e.preventDefault();
      field.classList.remove("over");
      // WebView2 also forwards OS file drops via files_dropped. De-duplicate both deliveries.
      const files = Array.from(e.dataTransfer.files || []);
      addAudioFiles(host, files.map(function (file) {
        return file.pywebviewFullPath || file.path;
      }));
    });
  }

  /* ---------------- Loudness ---------------- */
  function bindLoudnessPanel(host) {
    const mode = $("#loudness-mode", host);
    const event = $("#loudness-event", host);
    const offline = $(".wwu-preview", host);
    function sync() {
      $$("[data-loudness-modes]", host).forEach(function (section) {
        section.hidden = !section.getAttribute("data-loudness-modes").split(" ").includes(mode.value);
      });
      if (offline) offline.hidden = mode.value === "render";
    }
    sync();
    mode.addEventListener("change", sync);
    $("#loudness-selected", host).onclick = function () {
      event.value = "";
      ensureConnected().then(function (ok) {
        if (!ok || !event.isConnected || mode.value !== "render") return;
        apiCall("get_connection").then(function (connection) {
          if (!event.isConnected || event.value || mode.value !== "render") return;
          const selected = coerceList(connection && connection.selected);
          if (selected.length === 1 && selected[0].type === "Event" && selected[0].id) {
            event.value = selected[0].id;
          } else toast(t("check_loudness_one_event"), "warning");
        });
      });
    };
  }

  function loudnessRequest(host, extra) {
    const mode = $("#loudness-mode", host).value;
    const params = Object.assign({}, extra.tool_params, { mode: mode });
    const offline = extra.behavior && extra.behavior.backend === "wwu";
    if (mode !== "static" || !offline) delete params.platform;
    if (mode === "render") {
      if (offline) return null;
      const id = $("#loudness-event", host).value.trim().replace(/^\{(.+)\}$/, "$1");
      if (!/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(id)) {
        toast(t("check_loudness_one_event"), "warning");
        return null;
      }
      extra.target = { mode: "ids", ids: [`{${id.toUpperCase()}}`] };
    }
    const valid = $$("[data-loudness-param]", host).every(function (field) {
      if (field.closest("[data-loudness-modes]").hidden) return true;
      if (!field.reportValidity()) return false;
      params[field.getAttribute("data-loudness-param")] = Number(field.value);
      return true;
    });
    return valid ? Object.assign({}, extra, { tool_params: params, auto_fix: false }) : null;
  }

  /* ---------------- Connection ---------------- */
  const CONNECT_SVG = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M5 3l7 5-7 5V3z" stroke-linejoin="round"/></svg> ';
  const DISCONNECT_SVG = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M4 4l8 8M12 4l-8 8"/></svg> ';

  function setConn(status, detail, opts) {
    const card = $("#conn-card");
    if (card) {
      card.classList.toggle("connected", status === "connected");
      card.classList.toggle("connecting", status === "connecting");
    }
    const statusText = status === "connected" ? t("connected") : status === "connecting" ? t("connecting") : t("not_connected");
    const action = status === "connected" ? t("disconnect") : t("connect_wwise");
    let connectedDetail = state.project
      ? (state.wwiseVersion ? t("connected_project_version", state.project, state.wwiseVersion) : t("connected_project", state.project))
      : t("connected");
    if (status === "connected" && state.transport) {
      connectedDetail = `${connectedDetail} · ${String(state.transport).toUpperCase()}`;
    }

    $("#conn-status").textContent = statusText;
    $("#conn-detail").textContent = detail || (status === "connected" ? connectedDetail : t("home_connect_hint"));
    $("#btn-connect").innerHTML = `${status === "connected" ? DISCONNECT_SVG : CONNECT_SVG}<span>${action}</span>`;

    const pill = $("#conn-pill");
    pill.classList.toggle("connected", status === "connected");
    pill.classList.toggle("connecting", status === "connecting");
    const pillText = status === "connected" ? (state.project || t("connected"))
      : status === "connecting" ? t("connecting") : t("not_connected");
    if (!(opts && opts.skipPill)) typewriterSwap($("#conn-pill-text"), pillText);

    const popState = $("#pop-state");
    popState.textContent = status === "connected" ? t("connected") : status === "connecting" ? t("connecting_short") : t("not_connected");
    popState.classList.toggle("ok", status === "connected");
    const transportLabel = state.transport ? String(state.transport).toUpperCase() : "";
    $("#pop-detail").textContent = status === "connected"
      ? [(state.project || ""), (state.wwiseVersion ? `Wwise ${state.wwiseVersion}` : ""), (transportLabel ? transportLabel + (state.endpoint ? ` ${state.endpoint}` : "") : "")].filter(Boolean).join(" · ")
      : t("conn_pop_hint");
    $("#btn-pop-connect").innerHTML = `${status === "connected" ? DISCONNECT_SVG : CONNECT_SVG}<span>${action}</span>`;
    syncVersionSelects(status);
    filterPositioningOptions($("#tool-ui-host"));
  }

  function versionYear(raw) {
    const s = String(raw || "").trim();
    if (/^\d{4}$/.test(s)) return s;
    const m = s.match(/(?:^|\D)(20\d{2})(?:\D|$)/);
    return m ? m[1] : "";
  }

  function setSelectYear(sel, year) {
    if (!sel || !year) return;
    let found = false;
    Array.prototype.forEach.call(sel.options, function (o) {
      if ((o.value || o.textContent) === year) found = true;
    });
    if (!found) {
      const opt = document.createElement("option");
      opt.value = year;
      opt.textContent = year;
      sel.insertBefore(opt, sel.firstChild);
    }
    sel.value = year;
  }

  function syncVersionSelects(status) {
    const locked = status === "connected" || status === "connecting";
    const year = status === "connected" ? versionYear(state.wwiseVersion) : "";
    if (locked && typeof closeSelect === "function") closeSelect();
    ["#conn-version", "#pop-version"].forEach(function (id) {
      const sel = $(id);
      if (!sel) return;
      if (year) setSelectYear(sel, year);
      sel.disabled = locked;
      const wrap = sel.closest(".ui-select");
      if (!wrap) return;
      wrap.classList.toggle("is-locked", locked);
      if (wrap._uiSelect) {
        wrap._uiSelect.btn.disabled = locked;
        refreshSelectMenu(wrap._uiSelect);
      }
    });
  }

  function bindConnPopover() {
    const pill = $("#conn-pill"), pop = $("#conn-pop");
    pill.addEventListener("click", function (e) {
      e.stopPropagation();
      const open = pop.hasAttribute("hidden");
      if (open) {
        pop.removeAttribute("hidden");
        pill.classList.add("open");
      } else {
        closeConnPop();
      }
    });
    pop.addEventListener("click", function (e) {
      e.stopPropagation();
    });
    document.addEventListener("click", function (e) {
      if (e.target.closest(".ui-select-menu, .ui-select-btn")) return;
      closeConnPop();
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") closeConnPop();
    });
    $("#btn-pop-connect").addEventListener("click", function () {
      toggleConnect();
    });
    const scanBtn = $("#btn-scan-instances");
    if (scanBtn) scanBtn.addEventListener("click", function () {
      scanInstances();
    });
    const instanceList = $("#conn-instance-list");
    if (instanceList) {
      instanceList.addEventListener("click", function (e) {
        const row = e.target.closest(".conn-pop-instance");
        if (!row) return;
        const port = row.getAttribute("data-port");
        connectToInstance(port === "auto" ? "auto" : Number(port));
      });
    }
    function pairVersion(from, to) {
      if (!from || !to) return;
      from.addEventListener("change", function () {
        if (to.value === from.value) return;
        to.value = from.value;
        const wrap = to.closest(".ui-select");
        if (wrap && wrap._uiSelect) refreshSelectMenu(wrap._uiSelect);
      });
    }
    pairVersion($("#pop-version"), $("#conn-version"));
    pairVersion($("#conn-version"), $("#pop-version"));
  }

  function closeConnPop() {
    $("#conn-pop").setAttribute("hidden", "");
    $("#conn-pill").classList.remove("open");
  }

  /* ---------------- Instance picker ---------------- */

  function renderInstanceList() {
    const list = $("#conn-instance-list");
    if (!list || !state.wwiseInstances.length) return;
    let html = "";
    // “自动”入口：清除固定端口后走默认发现逻辑
    const autoActive = !state.preferredPort;
    html += `<button type="button" class="conn-pop-instance${autoActive ? " active" : ""}" data-port="auto">`
      + `<span class="conn-pop-instance-name">${escapeHtml(t("conn_instance_auto"))}</span>`
      + `<span class="conn-pop-instance-meta">${escapeHtml(t("conn_instance_auto_meta"))}</span></button>`;
    state.wwiseInstances.forEach(function (item) {
      const active = item.port === state.preferredPort;
      const current = active && state.connected;
      const name = current ? state.project : (item.project_name || t("conn_instance_unknown"));
      const meta = [];
      if (item.wwise_version) meta.push(`Wwise ${item.wwise_version}`);
      meta.push(`${String(item.transport || "wamp").toUpperCase()} :${item.port}`);
      html += `<button type="button" class="conn-pop-instance${active ? " active" : ""}" data-port="${item.port}">`
        + `<span class="conn-pop-instance-name">${escapeHtml(name)
        }${current ? `<span class="conn-pop-instance-badge">${escapeHtml(t("conn_instance_current"))}</span>` : ''
        }</span>`
        + `<span class="conn-pop-instance-meta">${escapeHtml(meta.join(" · "))}</span></button>`;
    });
    list.innerHTML = html;
  }

  function scanInstances(opts) {
    opts = opts || {};
    const list = $("#conn-instance-list");
    const btn = $("#btn-scan-instances");
    if (!list || (btn && btn.disabled)) return Promise.resolve([]);
    if (btn) {
      btn.disabled = true; btn.classList.add("spin");
    }
    list.innerHTML = `<div class="conn-pop-instance-empty">${escapeHtml(t("conn_scanning"))}</div>`;
    return apiCall("scan_wwise_instances", []).then(function (res) {
      const instances = (res && res.ok && res.instances) || [];
      state.wwiseInstances = instances;
      state.preferredPort = (res && res.preferred_port) || null;
      if (!instances.length) {
        list.innerHTML = `<div class="conn-pop-instance-empty">${escapeHtml(t("conn_scan_none"))}</div>`;
        if (!opts.quiet) log("info", t("conn_scan_none"));
        return [];
      }
      renderInstanceList();
      if (!opts.quiet) log("info", t("conn_scan_found", instances.length));
      return instances;
    }, function () {
      list.innerHTML = `<div class="conn-pop-instance-empty">${escapeHtml(t("conn_scan_failed"))}</div>`;
      return [];
    }).then(function (instances) {
      if (btn) {
        btn.disabled = false; btn.classList.remove("spin");
      }
      return instances;
    });
  }

  function connectToInstance(port) {
    if (state.connecting) return;
    if (state.connected) {
      toast({ type: "info", title: t("connected"), content: t("conn_instance_switch_hint") });
      return;
    }
    if (port === "auto") {
      apiCall("set_waapi_auto", []).then(function () {
        ensureConnected();
      });
      return;
    }
    state.connecting = true;
    setConn("connecting");
    updateExecState();
    log("info", t("connecting_waapi"));
    let settled = false;
    const finish = function (res) {
      if (settled) return;
      settled = true;
      state.connecting = false;
      applyConnectResult(res);
    };
    apiCall("connect_wwise", [Number(port)]).then(finish, function () {
      finish(null);
    });
  }

  function applyConnectResult(res) {
    if (res && res.ok) {
      applyConnection(res);
      if (state.wwiseVersion) {
        log("info", t("wwise_version_detected", state.wwiseVersion));
        log("info", t("wwise_version_switched", state.wwiseVersion));
      } else {
        log("info", t("wwise_version_failed"));
      }
      if (state.project) log("ok", t("connect_success_project", state.project));
      else log("ok", t("connect_success_log"));
      const transport = String((res && res.transport) || "").toUpperCase();
      const endpoint = (res && res.endpoint) || "";
      if (transport || endpoint) log("info", t("connect_transport_log", transport || "?", endpoint));
      if (transport === "HTTP") log("info", t("connect_transport_http_hint"));
      toast({
        type: "success",
        title: t("connect_success"),
        content: state.project ? t("connect_success_content", state.project) : t("connect_success_wwise")
      });
      return true;
    }
    applyConnection({});
    const msg = (res && res.error) || t("connect_failed_hint");
    log("err", t("connect_failed_log", msg));
    const locked = /lock|无响应|not responding/i.test(String(msg));
    toast({
      type: locked ? "warning" : "error",
      title: locked ? t("wwise_locked_error") : t("connect_failed"),
      content: locked ? t("wwise_locked_error_detail") : msg
    });
    return false;
  }

  function ensureConnected() {
    if (state.connected) return Promise.resolve(true);
    if (state._connectPromise) return state._connectPromise;
    state.connecting = true;
    setConn("connecting");
    updateExecState();
    log("info", t("connecting_waapi"));
    toast({ type: "info", title: t("connecting"), content: t("connecting_toast") });
    let settled = false;
    const finish = function (res) {
      if (settled) return state.connected;
      settled = true;
      state.connecting = false;
      state._connectPromise = null;
      return applyConnectResult(res);
    };
    state._connectPromise = apiCall("connect_wwise", []).then(finish, function () {
      return finish(null);
    });
    return state._connectPromise;
  }

  function toggleConnect() {
    if (state.connecting) return;
    if (state.connected) {
      apiCall("disconnect_wwise", []).then(function (res) {
        if (!res || res.error || res.connected !== false) {
          toast((res && res.error) || t("tip_error"), "error");
          return;
        }
        applyConnection(res);
        log("info", t("disconnected_log"));
        toast({ type: "info", title: t("disconnected"), content: t("disconnected_content") });
      });
      return;
    }
    // 多实例检测：未固定端口时先扫描，发现多个实例则展开选择器
    if (!state.preferredPort) {
      setConn("connecting");
      scanInstances({ quiet: true }).then(function (instances) {
        setConn("idle");
        if (instances.length > 1) {
          const pop = $("#conn-pop"), pill = $("#conn-pill");
          if (pop && pop.hasAttribute("hidden")) {
            pop.removeAttribute("hidden");
            pill.classList.add("open");
          }
          toast({ type: "info", title: t("conn_multi_title"), content: t("conn_multi_hint", instances.length) });
          return;
        }
        ensureConnected();
      });
      return;
    }
    ensureConnected();
  }

  function updateExecState() {
    const hide = !!(state.toolMeta && state.toolMeta.hide_execute) || state.running;
    $("#btn-exec").classList.toggle("hidden", hide);
    $("#btn-exec").disabled = !(state.toolId && !state.running && !state.connecting);
    $("#btn-stop").classList.toggle("hidden", !state.running);
    const execBar = $("#page-tool .exec-bar");
    if (execBar) {
      execBar.classList.toggle("hidden", state.toolId === "p4_asset_diff" && !state.running);
    }
    const help = $("#btn-tool-help");
    if (help) help.classList.toggle("hidden", state.toolId === "p4_asset_diff");
  }

  function collectParams(host, mode) {
    const params = {};
    $$("[data-param]", host || document).forEach(function (el) {
      const key = el.getAttribute("data-param");
      if (!key) return;
      if (el.type === "checkbox") params[key] = !!el.checked;
      else if (el.type === "number" || el.type === "range") params[key] = el.value === "" ? 0 : Number(el.value);
      else params[key] = el.value;
    });
    const fix = $("#autofix-cb");
    params.auto_fix = !!(fix && fix.checked && !fix.disabled
      && !$("#autofix-wrap").classList.contains("hidden") && state.toolMeta && state.toolMeta.show_auto_fix !== false);
    params.output_all = !!($("#output-all") && $("#output-all").checked);
    params.auto_clear = !!($("#auto-clear") && $("#auto-clear").checked);
    if (state.toolId === "property_copy") {
      params.snapshot = state.snapshot;
      params.checked_fields = $$("#prop-field-tree input[data-field]:checked").map(function (el) {
        return el.getAttribute("data-field");
      });
    }
    if (state.toolId === "platform_unrandomize") {
      params.platforms = $$("#platform-list input[data-platform]:checked").map(function (el) {
        return { id: el.getAttribute("data-platform"), name: el.getAttribute("data-name") || el.getAttribute("data-platform") };
      });
    }
    if (state.toolId === "file_drop_detect") {
      let paths = asPathList(state.filePaths);
      if (!paths.length) paths = asPathList(params.file_path);
      if (paths.length) {
        params.file_paths = paths;
        params.file_path = paths[0];
      }
    }
    if (state.toolId === "p4_asset_diff") return assetDiffParams(params, mode);
    return params;
  }

  function toolRequiresWwise() {
    return !(state.toolMeta && state.toolMeta.requires_wwise === false);
  }

  function toolPrefersWwise() {
    return !!(state.toolMeta && state.toolMeta.prefers_wwise);
  }

  function isOfflineExecuteMode(mode) {
    const modes = (state.toolMeta && state.toolMeta.offline_execute_modes) || [];
    return modes.indexOf(String(mode || "").trim().toLowerCase()) >= 0;
  }

  function startToolRun(extra, forceConnect) {
    if (!state.toolId || state.running) return;
    extra = extra || {};
    if (state.toolId === "check_loudness") {
      extra = loudnessRequest($("#tool-ui-host"), extra);
      if (!extra) return;
    }
    if (state.toolId === "event_audio_query") {
      const inputs = audioInputs($("#tool-ui-host"));
      if (!inputs.length) {
        toast(t("audio_query_empty"), "warning"); return;
      }
      extra.tool_params = Object.assign({}, extra.tool_params || {}, { inputs: inputs });
      extra.behavior = extra.behavior || { backend: "waapi" };
      delete extra.target;
    }
    const requestedTool = state.toolId;
    const assetEpoch = state.toolId === "p4_asset_diff" ? state.assetDiffEpoch : null;
    const revisions = assetEpoch !== null && assetDiffIsRevisions($("#tool-ui-host"));
    const offline = revisions || isOfflineExecuteMode(extra.mode) || (extra.behavior && extra.behavior.backend === "wwu");
    const platformRequest = state.toolId === "platform_unrandomize" && !offline
      ? beginPlatformRequest($("#tool-ui-host"), extra.mode) : null;
    const requireConnect = !offline && toolRequiresWwise();
    const tryConnect = !offline && (forceConnect || requireConnect || toolPrefersWwise());
    const launch = function (connectTried) {
      if (state.toolId !== requestedTool || state.running) return;
      if (!state.connected && requireConnect) return;
      if (isWebMode() && (!webEventSource || webEventSource.readyState !== EventSource.OPEN)) {
        toast(t("web_events_unavailable"), "warning");
        return;
      }
      // A connection attempt may finish after the user edited or switched the comparison.
      if (assetEpoch !== null && !assetDiffIsCurrent(assetEpoch)) return;
      if (platformRequest && !currentPlatformRequest(platformRequest)) return;
      let params = collectParams($("#tool-ui-host"), extra.mode);
      if (state.toolId === "smart_reference_copy" && offline) {
        params = { auto_clear: params.auto_clear, output_all: params.output_all };
      }
      if (state.toolId === "find_bank" && offline) {
        delete params.shortid;
        delete params.scope;
      }
      Object.keys(extra).forEach(function (k) {
        params[k] = extra[k];
      });
      if (platformRequest) {
        params.platform_request_id = platformRequest.id;
        params.auto_fix = false;
      }
      if (assetEpoch !== null) {
        if (params.mode === "history" && !revisions) return;
        if (params.mode === "export" && !state.assetDiffRows.length) return;
        if (revisions) {
          const error = assetDiffRevisionError(params);
          if (error) {
            toast({ type: "warning", title: t("p4_asset_diff_compare_revisions"), content: t(error) });
            return;
          }
        }
        if (params.mode === "history") {
          resetAssetHistory($("#tool-ui-host"));
          params.history_request_id = ++state.assetHistorySerial;
          state.assetHistory = { requestId: params.history_request_id, key: assetHistoryKey(params), rows: [] };
        } else {
          if (!params.mode || params.mode === "scan" || params.mode === "refresh") {
            resetAssetDiff($("#tool-ui-host"), revisions);
            const history = $("#asset-diff-history");
            if (history) history.open = false;
          }
          state.assetDiffRequestEpoch = state.assetDiffEpoch;
        }
      }
      if (connectTried) params.waapi_connect_tried = true;
      state.runSerial++;
      state.running = true;
      // A fast result can arrive over SSE before run_tool returns.
      state.lastToolResult = null;
      updateViewResultBtn();
      updateExecState();
      closeToolResultModal();
      if ($("#auto-clear") && $("#auto-clear").checked) clearLog();
      apiCall("run_tool", [state.toolId, params]).then(function (res) {
        if (!res || !res.ok) {
          if (platformRequest && currentPlatformRequest(platformRequest)) state.platformRequest = null;
          state.running = false;
          updateExecState();
          updateProgress(0, 0);
          log("err", (res && res.error) || t("connect_failed_hint"));
        }
      });
    };
    if (state.connected || !tryConnect) {
      launch(false);
      return;
    }
    ensureConnected().then(function (ok) {
      if (ok || !requireConnect) {
        if (!ok) log("info", t("waapi_optional_fallback"));
        launch(true);
      }
    });
  }

  /* ---------------- Tool result modal (tool_result event) ---------------- */
  const RESULT_TABLE_LIMIT = 300;

  function coerceList(value, jsonStr) {
    if (Array.isArray(value) && value.length) return value;
    if (typeof jsonStr === "string" && jsonStr) {
      try {
        const parsed = JSON.parse(jsonStr);
        if (Array.isArray(parsed)) return parsed;
        value = parsed;
      } catch (e) {}
    }
    if (value && typeof value === "object" && !Array.isArray(value)) {
      const keys = Object.keys(value);
      if (keys.length && keys.every(function (k) {
        return String(Number(k)) === k;
      })) {
        return keys.sort(function (a, b) {
          return Number(a) - Number(b);
        }).map(function (k) {
          return value[k];
        });
      }
    }
    return Array.isArray(value) ? value : [];
  }

  function normalizeToolResult(payload) {
    if (!payload) return null;
    if (typeof payload === "string") {
      try {
        payload = JSON.parse(payload);
      } catch (e) {
        return null;
      }
    }
    if (payload.payload_json && typeof payload.payload_json === "string") {
      try {
        const parsed = JSON.parse(payload.payload_json);
        if (parsed && typeof parsed === "object") payload = parsed;
      } catch (e) {}
    }
    payload.headers = coerceList(payload.headers, payload.headers_json);
    payload.items = coerceList(payload.items, payload.items_json);
    return payload;
  }

  function closeToolResultModal() {
    const overlay = $("#result-overlay");
    if (!overlay) return;
    overlay.classList.remove("is-open");
    // Fast queries can open the next result before the previous fade-out ends.
    setTimeout(function () {
      if (!overlay.classList.contains("is-open")) overlay.setAttribute("hidden", "");
    }, 200);
  }

  function updateViewResultBtn() {
    const btn = $("#btn-view-result");
    if (!btn) return;
    const has = !!(state.lastToolResult && state.lastToolResult.tool_id === state.toolId);
    btn.classList.toggle("hidden", !has);
  }

  function showAudioActions(payload, index, bar) {
    bar.replaceChildren();
    const link = payload.audio_links[index] || {};
    function button(label, action) {
      const btn = document.createElement("button");
      btn.className = "btn";
      btn.textContent = label;
      btn.addEventListener("click", action);
      bar.appendChild(btn);
    }
    function go(id, seed) {
      if (!findTool(id) || state.running || state.connecting) return;
      closeToolResultModal();
      openTool(id, seed);
    }
    function activate(action) {
      apiCall("activate_audio_row", [payload.run_id, index, action]).then(function (result) {
        if (!result || !result.ok) {
          toast(t(action === "wav" ? "audio_query_wav_failed" : "audio_query_pick_failed"), "warning");
        }
      });
    }
    if (payload.tool_id === "find_bank") {
      const ids = coerceList(link.inputs);
      if (ids.length) button(t("audio_query_related", ids.length), function () {
        go("event_audio_query", { inputs: ids, project_file: payload.project_file });
      });
    } else {
      ["event", "sound"].forEach(function (kind) {
        if (link[`${kind}_id`] && payload.project_file) {
          button(t(`audio_query_${kind}`), function () {
            activate(kind);
          });
        }
      });
      if (link.wav_path && link.source_id) button(t("audio_query_wav"), function () {
        activate("wav");
      });
      ["event", "source"].forEach(function (kind) {
        const shortid = link[`${kind}_short_id`];
        if (shortid && findTool("find_bank")) button(t(`audio_query_${kind}_id`), function () {
          go("find_bank", { shortid: shortid, scope: kind === "event" ? "event" : "actor_mixer" });
        });
      });
      const file = link.bank_file || link.wem_path;
      if (file && findTool("file_drop_detect")) button(t("audio_query_media"), function () {
        go("file_drop_detect", { file: file, project_file: payload.project_file });
      });
    }
    if (!bar.childElementCount) bar.textContent = t("audio_query_no_link");
  }

  function showToolResultModal(payload, isStale) {
    payload = normalizeToolResult(payload);
    if (!payload || state.toolId === "p4_asset_diff") return;
    state.lastToolResult = payload;
    updateViewResultBtn();
    const overlay = $("#result-overlay");
    const title = $("#result-title");
    const message = $("#result-message");
    const table = $("#result-table");
    const actions = $("#result-actions");
    if (!overlay || !table || !actions) return;
    const headers = coerceList(payload.headers);
    const items = coerceList(payload.items);
    if (!headers.length || !items.length) return;
    let displayHeaders = headers.filter(function (h) {
      return !isResultPathHeader(h);
    });
    if (!displayHeaders.length) displayHeaders = headers;
    if (title) {
      title.textContent = isStale
        ? `${t("tool_result_title")} · ${t("tool_result_stale_suffix")}`
        : t("tool_result_title");
    }
    if (message) message.textContent = payload.message ? String(payload.message) : "";
    const visible = items.slice(0, RESULT_TABLE_LIMIT);
    const total = payload.item_count || items.length;
    const links = $("#result-links");
    const hasLinks = links && payload.audio_links && (
      payload.tool_id === "event_audio_query"
      || (payload.tool_id === "find_bank" && findTool("event_audio_query")
       && payload.audio_links.some(function (row) {
         return row.inputs && row.inputs.length;
       })));
    if (links) {
      links.hidden = !hasLinks; links.replaceChildren();
    }
    table.classList.toggle("preserve-notes", payload.tool_id === "add_note");
    let html = "<thead><tr>";
    if (hasLinks) html += `<th>${escapeHtml(t("audio_query_row"))}</th>`;
    displayHeaders.forEach(function (h) {
      html += `<th>${escapeHtml(String(h))}</th>`;
    });
    html += "</tr></thead><tbody>";
    visible.forEach(function (item, index) {
      const pathHint = itemPathValue(item);
      html += "<tr>";
      if (hasLinks) html += `<td><button type="button" class="btn audio-row">${index + 1}</button></td>`;
      displayHeaders.forEach(function (h) {
        const v = item && item[h] != null ? String(item[h]) : "";
        const isNameCol = String(h) === "Name" || String(h) === "名称" || String(h).toLowerCase() === "object";
        const tip = pathHint && isNameCol ? pathHint : v;
        html += `<td data-col="${escapeAttr(String(h))}"${
          tip ? ` title="${escapeAttr(tip)}"` : ""}>${escapeHtml(v)}</td>`;
      });
      html += "</tr>";
    });
    if (total > visible.length) {
      html += `<tr><td colspan="${displayHeaders.length + (hasLinks ? 1 : 0)}" class="hint">+${
        escapeHtml(String(total - visible.length))}</td></tr>`;
    }
    html += "</tbody>";
    table.innerHTML = html;
    if (hasLinks) {
      const rowButtons = $$(".audio-row", table);
      function selectAudioRow(index) {
        rowButtons.forEach(function (btn, i) {
          btn.setAttribute("aria-pressed", String(index === i));
          btn.closest("tr").classList.toggle("audio-selected", index === i);
        });
        showAudioActions(payload, index, links);
      }
      rowButtons.forEach(function (btn, index) {
        btn.closest("tr").onclick = function () {
          selectAudioRow(index);
        };
      });
      selectAudioRow(0);
    }
    actions.innerHTML = "";
    const count = document.createElement("span");
    count.className = "hint";
    count.textContent = t("selected_n", total);
    actions.appendChild(count);
    // A saved report can outlive its targets. Only the active worker dialog can approve edits.
    const formats = payload.tool_id === "event_audio_query" ? ["csv", "xlsx"] : [""];
    if (payload.tool_id === "smart_reference_copy" && payload.has_manifest) formats.push("manifest");
    formats.forEach(function (format) {
      const exportBtn = document.createElement("button");
      exportBtn.className = "btn";
      exportBtn.textContent = format === "manifest" ? t("refwizard_export")
        : (format ? t("audio_query_format", format.toUpperCase()) : t("dialog_export"));
      exportBtn.addEventListener("click", function () {
        apiCall("export_tool_result", format ? [payload.run_id, format] : [payload.run_id]).then(function (res) {
          if (res && res.ok) toast({ type: "success", title: t("dialog_export"), content: res.path || "" });
          else if (res && !res.cancelled) toast({ type: "error", title: t("dialog_export"), content: res.error || "" });
        });
      });
      actions.appendChild(exportBtn);
    });
    const closeBtn = document.createElement("button");
    closeBtn.className = "btn ghost";
    closeBtn.textContent = t("dialog_close");
    closeBtn.addEventListener("click", closeToolResultModal);
    actions.appendChild(closeBtn);
    overlay.removeAttribute("hidden");
    overlay.classList.add("is-open");
  }

  function maybeShowPendingToolResult() {
    const overlay = $("#result-overlay");
    if (overlay && overlay.classList.contains("is-open")) return;
    if (state.lastToolResult && state.lastToolResult.tool_id === state.toolId) {
      updateViewResultBtn();
      return;
    }
    const serial = state.runSerial;
    apiCall("last_tool_result_json").then(function (res) {
      if (serial !== state.runSerial || state.running) return;
      const raw = res && res.payload_json;
      if (!raw) return;
      const data = normalizeToolResult({ payload_json: raw });
      if (!data || (data.tool_id && data.tool_id !== state.toolId)) return;
      showToolResultModal(data, true);
    });
  }

  /* ---------------- Execute ---------------- */
  function executeTool() {
    startToolRun({});
  }

  function dismissWorkerDialog() {
    if (state.activeWorkerDialogId) {
      state.activeWorkerDialogId = null;
      const ov = $("#dialog-overlay");
      if (ov) {
        ov.classList.remove("is-open");
        ov.setAttribute("hidden", "");
      }
    }
  }

  function finishToolRun() {
    flushLog();
    state.running = false;
    dismissWorkerDialog();
    updateExecState();
    updateProgress(0, 0);
  }

  function applyConnection(res, opts) {
    if (!res) return;
    const previous = state.connectionId;
    state.connectionId = res.connection_id || null;
    if (res.preferred_port !== undefined) state.preferredPort = res.preferred_port;
    state.connected = !!res.connected || !!res.ok;
    state.project = res.project || (state.connected ? "Wwise" : null);
    state.wwiseVersion = res.wwise_version || res.wwise || "";
    state.transport = res.transport || "";
    state.endpoint = res.endpoint || "";
    state.selected = res.selected || [];
    setConn(state.connected ? "connected" : "idle", null, opts);
    renderInstanceList();
    updateExecState();
    if (previous !== state.connectionId && state.posCleanup) {
      // Drop timers, selection, paths and cached Wwise choices as a unit. The
      // previous client owns teardown. A stop request here would target the new one.
      state.posCleanup(false);
      state.posCleanup = null;
      if (state.toolId === "sound_position_preview") loadToolUi(state.toolId, { animate: false });
    }
  }

  function setReveal(el, open, opts) {
    if (!el) return;
    const instant = (opts && opts.instant) || reducedMotion();
    if (instant) {
      el.style.transition = "none";
      el.classList.toggle("is-open", !!open);
      void el.offsetWidth;
      el.style.transition = "";
      return;
    }
    el.classList.toggle("is-open", !!open);
  }

  function applyServerSettings(settings) {
    if (!settings) return;
    if (settings.theme) applyTheme(settings.theme);
    if (settings.debug) {
      const debug = $("#set-debug");
      if (debug) debug.checked = true;
    }
    applyFxMode(settings.fx_mode || (settings.no_fx ? "off" : "simple"));
    if (settings.waapi_delay != null && $("#set-delay")) {
      $("#set-delay").value = Math.round(Number(settings.waapi_delay) * 10);
      $("#set-delay-val").textContent = t("seconds", Number(settings.waapi_delay).toFixed(1));
    }
    if (settings.connect_timeout != null && $("#set-timeout")) {
      $("#set-timeout").value = settings.connect_timeout;
      $("#set-timeout-val").textContent = t("seconds", settings.connect_timeout);
    }
  }

  function persistSettings() {
    apiCall("save_settings", [{
      lang: state.lang,
      theme: state.theme,
      debug: !!($("#set-debug") && $("#set-debug").checked),
      fx_mode: currentFxMode(),
      no_fx: currentFxMode() === "off",
      waapi_delay: $("#set-delay") ? Number($("#set-delay").value) / 10 : 0,
      connect_timeout: $("#set-timeout") ? Number($("#set-timeout").value) : 30
    }]);
  }

  function applyNotificationForm(cfg) {
    if (!cfg) return;
    const master = $("#notif-master");
    if (master) master.checked = !!cfg.enabled;
    setReveal($("#notif-extra"), !!cfg.enabled, { instant: true });
    if ($("#notif-verbose")) $("#notif-verbose").checked = !!cfg.verbose;
    const enabled = cfg.enabled_providers || [];
    if ($("#notif-bark")) $("#notif-bark").checked = enabled.indexOf("Bark") >= 0;
    if ($("#notif-wecom")) $("#notif-wecom").checked = enabled.indexOf("WeCom") >= 0;
    if ($("#notif-webhook")) $("#notif-webhook").checked = enabled.indexOf("Custom Webhook") >= 0;
    const providers = cfg.providers || {};
    if (providers.Bark) {
      if ($("#bark-server")) $("#bark-server").value = providers.Bark.server_url || "";
      if ($("#bark-key")) $("#bark-key").value = providers.Bark.device_key || "";
    }
    if (providers.WeCom) {
      if ($("#wecom-url")) $("#wecom-url").value = providers.WeCom.webhook_url || "";
      if ($("#wecom-type")) $("#wecom-type").value = providers.WeCom.msg_type || "markdown";
    }
    if (providers["Custom Webhook"]) {
      if ($("#webhook-url")) $("#webhook-url").value = providers["Custom Webhook"].url || "";
      const body = $("#webhook-body");
      if (body) body.value = providers["Custom Webhook"].body_template || body.defaultValue || "";
    }
  }

  let notificationWrites = Promise.resolve();
  let notificationVersion = 0;

  function persistNotifications() {
    const revision = ++notificationVersion;
    const enabled = [];
    if ($("#notif-bark") && $("#notif-bark").checked) enabled.push("Bark");
    if ($("#notif-wecom") && $("#notif-wecom").checked) enabled.push("WeCom");
    if ($("#notif-webhook") && $("#notif-webhook").checked) enabled.push("Custom Webhook");
    const payload = {
      enabled: !!($("#notif-master") && $("#notif-master").checked),
      verbose: !!($("#notif-verbose") && $("#notif-verbose").checked),
      enabled_providers: enabled,
      providers: {
        Bark: { server_url: ($("#bark-server") && $("#bark-server").value) || "", device_key: ($("#bark-key") && $("#bark-key").value) || "" },
        WeCom: { webhook_url: ($("#wecom-url") && $("#wecom-url").value) || "", msg_type: ($("#wecom-type") && $("#wecom-type").value) || "markdown" },
        "Custom Webhook": { url: ($("#webhook-url") && $("#webhook-url").value) || "", body_template: ($("#webhook-body") && $("#webhook-body").value) || "" }
      }
    };
    // The browser bridge can dispatch changes concurrently. Keep submission order,
    // and never let an old response reset a newer edit or authorize a test send.
    notificationWrites = notificationWrites.then(async function () {
      const result = await apiCall("save_notifications", [payload]);
      if (result && result.ok === true) return revision === notificationVersion;
      if (result && result.saved) {
        toast(t("notification_apply_failed"), "error");
      } else if (revision === notificationVersion) {
        const previous = await apiCall("get_notifications");
        if (revision === notificationVersion) {
          if (previous) applyNotificationForm(previous);
          toast(t("notification_save_failed"), "error");
        }
      }
      return false;
    }).catch(function () {
      toast(t("notification_save_failed"), "error");
      return false;
    });
    return notificationWrites;
  }

  async function testNotification(channel) {
    if (!await persistNotifications()) return;
    const res = await apiCall("test_notification", [channel]);
    toast(
      res && res.ok ? t("test_sent", channel) : ((res && res.error) || t("tip_error")),
      res && res.ok ? "success" : "error"
    );
  }

  let dialogLocalResolver = null;

  function promptConfirm(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      const overlay = $("#dialog-overlay");
      if (!overlay || state.activeWorkerDialogId) {
        resolve(false); return;
      }
      if (typeof dialogLocalResolver === "function") {
        const prev = dialogLocalResolver;
        dialogLocalResolver = null;
        prev(false);
      }
      dialogLocalResolver = resolve;
      overlay.classList.remove("is-selecting");
      $("#dialog-title").textContent = opts.title || "";
      $("#dialog-body").textContent = opts.body || "";
      const list = $("#dialog-items");
      if (list) {
        list.innerHTML = "";
        list.classList.remove("selectable");
      }
      const actions = $("#dialog-actions");
      actions.innerHTML = "";
      function finish(ok) {
        if (dialogLocalResolver !== resolve) return;
        dialogLocalResolver = null;
        overlay.classList.remove("is-open");
        overlay.setAttribute("hidden", "");
        resolve(!!ok);
      }
      const cancel = document.createElement("button");
      cancel.className = "btn ghost";
      cancel.textContent = t("dialog_cancel");
      cancel.addEventListener("click", function () {
        finish(false);
      });
      const okBtn = document.createElement("button");
      okBtn.className = opts.danger ? "btn danger" : "btn primary";
      okBtn.textContent = opts.okText || t("dialog_ok");
      okBtn.addEventListener("click", function () {
        finish(true);
      });
      actions.appendChild(cancel);
      actions.appendChild(okBtn);
      overlay.removeAttribute("hidden");
      overlay.classList.add("is-open");
    });
  }

  function mountDialogSelection(list, items, actions, reportOnly, confirmAll) {
    const pageSize = 100;
    const selected = new Set();
    const enabled = items.filter(function (row) {
      return !row.disabled;
    });
    // Keep the small-dialog default. Never preselect rows on unseen pages.
    if (!reportOnly && items.length <= pageSize) enabled.forEach(function (row) {
      selected.add(row.id);
    });
    const units = new Map();
    items.forEach(function (row) {
      const unit = row.work_unit || "";
      if (!units.has(unit)) units.set(unit, []);
      units.get(unit).push(row);
    });
    const grouped = units.size > 1 || (units.size === 1 && !units.has(""));
    let matches = [], page = 0, visible = [];

    function add(parent, tag, className, text) {
      const el = document.createElement(tag);
      if (className) el.className = className;
      if (text != null) el.textContent = text;
      parent.appendChild(el);
      return el;
    }
    function button(parent, key, click) {
      const el = add(parent, "button", "btn sm", t(key));
      el.type = "button";
      el.addEventListener("click", click);
      return el;
    }
    const panel = add(list, "li", "dialog-check-panel");
    const filters = add(panel, "div", "dialog-check-filters");
    const search = add(filters, "input");
    search.type = "text";
    search.placeholder = t("dialog_check_search");
    search.setAttribute("aria-label", search.placeholder);
    search.addEventListener("input", filter);
    let group;
    if (grouped) {
      group = add(filters, "select");
      group.setAttribute("aria-label", t("dialog_check_units"));
      add(group, "option", "", t("dialog_check_units")).value = "";
      units.forEach(function (rows, unit) {
        add(group, "option", "", `${unit || t("dialog_check_no_unit")} (${rows.length})`).value = unit;
      });
      group.addEventListener("change", filter);
    }
    const toolbar = add(panel, "div", "dialog-check-toolbar");
    const selectPage = button(toolbar, "dialog_check_page", function () {
      select(visible);
    });
    const selectMatch = button(toolbar, "dialog_check_matching", function () {
      selected.clear();
      select(matches);
    });
    const clear = button(toolbar, "dialog_check_none", function () {
      selected.clear(); sync();
    });
    const pager = add(toolbar, "div", "dialog-check-pager");
    const prev = button(pager, "dialog_check_prev", function () {
      page--; render();
    });
    const pages = add(pager, "span");
    const next = button(pager, "dialog_check_next", function () {
      page++; render();
    });
    const counts = add(panel, "div", "dialog-check-count");
    const results = add(panel, "ul", "dialog-check-results");
    const summary = add(panel, "div", "dialog-check-summary");
    summary.setAttribute("aria-live", "polite");
    if (reportOnly) {
      [selectPage, selectMatch, clear, summary].forEach(function (el) {
        el.hidden = true;
      });
    }

    function select(rows) {
      rows.forEach(function (row) {
        if (!row.disabled) selected.add(row.id);
      });
      sync();
    }
    function sync() {
      if (reportOnly) return;
      $$("input[data-row-id]", results).forEach(function (box) {
        box.checked = !box.disabled && selected.has(box.getAttribute("data-row-id"));
      });
      let hidden = selected.size;
      matches.forEach(function (row) {
        if (selected.has(row.id)) hidden--;
      });
      summary.textContent = t("dialog_check_summary", { count: selected.size, hidden: hidden });
      summary.classList.toggle("has-hidden", hidden > 0);
      clear.disabled = !selected.size;
      actions.forEach(function (btn) {
        btn.disabled = !selected.size;
      });
    }
    function filter() {
      const query = search.value.trim().toLowerCase();
      matches = [];
      units.forEach(function (rows, unit) {
        if (group && group.selectedIndex > 0 && group.value !== unit) return;
        rows.forEach(function (row) {
          if (!query || [row.label, row.id, unit].join(" ").toLowerCase().includes(query)) matches.push(row);
        });
      });
      page = 0;
      render();
    }
    function render() {
      const totalPages = Math.max(1, Math.ceil(matches.length / pageSize));
      prev.disabled = page === 0;
      next.disabled = page + 1 >= totalPages;
      pages.textContent = `${page + 1} / ${totalPages}`;
      pager.hidden = totalPages === 1;
      const countKey = confirmAll ? "dialog_check_apply_all" : (reportOnly ? "dialog_check_report" : "dialog_check_counts");
      counts.textContent = t(countKey, {
        total: items.length, enabled: enabled.length, skipped: items.length - enabled.length, matches: matches.length
      });
      visible = matches.slice(page * pageSize, (page + 1) * pageSize);
      selectPage.disabled = !visible.some(function (row) {
        return !row.disabled;
      });
      selectMatch.disabled = !matches.some(function (row) {
        return !row.disabled;
      });
      results.innerHTML = "";
      let lastUnit;
      visible.forEach(function (item) {
        const unit = item.work_unit || "";
        if (grouped && unit !== lastUnit) {
          add(results, "li", "dialog-check-unit", unit || t("dialog_check_no_unit"));
          lastUnit = unit;
        }
        const li = add(results, "li", `dialog-check-item${item.disabled ? " is-disabled" : ""}`);
        if (reportOnly) {
          add(li, "span", "", item.label);
          return;
        }
        const label = add(li, "label");
        const box = add(label, "input");
        box.type = "checkbox";
        box.setAttribute("data-row-id", item.id);
        box.disabled = item.disabled;
        box.addEventListener("change", function () {
          if (!item.disabled && box.checked) selected.add(item.id);
          else selected.delete(item.id);
          sync();
        });
        add(label, "span", "", item.label);
      });
      if (!visible.length) add(results, "li", "dialog-check-empty", t("dialog_check_empty"));
      results.scrollTop = 0;
      sync();
    }
    filter();
    return function () {
      // Preserve scan order even after grouping, paging and rechecking a row.
      return enabled.filter(function (row) {
        return selected.has(row.id);
      }).map(function (row) {
        return row.id;
      });
    };
  }

  function showDialog(payload) {
    if (!payload) return;
    if (typeof dialogLocalResolver === "function") {
      const pending = dialogLocalResolver;
      dialogLocalResolver = null;
      pending(false);
    }
    if (payload.type === "save_file") {
      apiCall("pick_save_path", [payload.filename || "Report.csv", payload.file_types || "CSV Files (*.csv)"]).then(function (path) {
        apiCall("dialog_respond", [payload.id, path || ""]);
      });
      return;
    }
    const overlay = $("#dialog-overlay");
    state.activeWorkerDialogId = payload.id || null;
    const paged = !!(payload.selectable || payload.paged_report);
    overlay.classList.toggle("is-selecting", paged);
    $("#dialog-title").textContent = payload.title || "";
    $("#dialog-body").textContent = payload.content || "";
    const list = $("#dialog-items");
    list.innerHTML = "";
    list.classList.toggle("preserve-notes", state.toolId === "add_note");
    list.classList.toggle("selectable", paged);
    let checkedIds;
    const selectionActions = [];
    if (!paged) {
      coerceList(payload.items).forEach(function (item) {
        const li = document.createElement("li");
        li.textContent = item;
        list.appendChild(li);
      });
    }
    const actions = $("#dialog-actions");
    actions.innerHTML = "";
    let buttons = coerceList(payload.buttons);
    if (!buttons.length) buttons = [{ key: "ok", text: "OK", primary: true }];
    buttons.forEach(function (btn) {
      const b = document.createElement("button");
      b.className = `btn${btn.primary ? " primary" : ""}`;
      b.textContent = btn.text || btn.key;
      if (btn.key === "fix" || btn.key === "export") selectionActions.push(b);
      b.addEventListener("click", function () {
        state.activeWorkerDialogId = null;
        overlay.classList.remove("is-open");
        overlay.setAttribute("hidden", "");
        if (payload.selectable) {
          apiCall("dialog_respond", [payload.id, { choice: btn.key, selected_ids: checkedIds() }]);
          list.innerHTML = "";
          actions.innerHTML = "";
        } else {
          apiCall("dialog_respond", [payload.id, btn.key]);
        }
      });
      actions.appendChild(b);
    });
    if (paged) {
      const hasApply = payload.paged_report && buttons.some(function (btn) {
        return btn.key === "apply";
      });
      checkedIds = mountDialogSelection(
        list, coerceList(payload.items), selectionActions, !!payload.paged_report, hasApply
      );
    }
    overlay.removeAttribute("hidden");
    overlay.classList.add("is-open");
  }

  function wwuPreviewRequest(host, id) {
    const idField = $("[data-wwu-ids]", host);
    const modeField = $("[data-wwu-mode]", host);
    const mode = modeField ? modeField.value : "";
    const splitIds = function (value) {
      return value.trim().split(/[\s,;]+/).filter(Boolean);
    };
    let target = { mode: "ids", ids: idField ? splitIds(idField.value) : [] };
    if (usesProjectWwuScope(id) || (id === "check_empty_structures" && mode === "project")
        || (id === "check_mono" && mode === "pending")) target = { mode: "project" };
    if (id === "find_bank") target = {};
    const options = { project_file: $("[data-wwu-project]", host).value.trim() };
    if (id === "smart_review_suite") {
      options.include_selected = true;
      options.include_children = false;
    }
    if (id === "check_volume") {
      options.check_selected = true;
      options.check_children = false;
    }
    if (id === "check_mono" && (mode === "pending" || mode === "restore")) options.recover_wav = true;
    else if (["check_mono", "check_loudness", "check_bus", "add_note"].includes(id)) options.include_descendants = false;
    if (id === "property_copy" || id === "smart_reference_copy") options.mode = mode;
    if (id === "property_copy") {
      options.fields = $$("[data-wwu-field]:checked", host).map(function (field) {
        return field.getAttribute("data-wwu-field");
      });
    }
    $$("[data-wwu-option]", host).forEach(function (field) {
      const key = field.getAttribute("data-wwu-option");
      if (modeField && field.closest("[data-wwu-show][hidden]")) return;
      if ((key === "soundbanks_info" || field.hasAttribute("data-wwu-optional")) && !field.value.trim()) return;
      options[key] = key === "search" || key === "replace" ? field.value : field.value.trim();
    });
    $$("[data-wwu-list]", host).forEach(function (field) {
      if (modeField && field.closest("[data-wwu-show][hidden]")) return;
      const key = field.getAttribute("data-wwu-list");
      if (key === "event_scope_ids" || key === "bank_scope_ids") {
        const values = splitIds(field.value);
        if (mode === "clone" || values.length) options[key] = values;
      } else {
        options[key] = field.value.split(/[\r\n]+/).map(function (value) {
          return value.trim();
        }).filter(Boolean);
      }
    });
    if (options.bank_scope_ids) delete options.bank_scope;
    if (mode === "wizard") {
      const reuse = $("#refwizard-bank-mode", host).value === "reuse";
      if (options.search && !("replace" in options)) options.replace = "";
      if (reuse) {
        delete options.target_dir;
        delete options.bank_parent;
        delete options.bank_unit;
      } else delete options.reuse_bank;
    }
    return { behavior: { backend: "wwu", apply_fix: false }, auto_fix: false, target: target, tool_params: options };
  }

  function bindToolPanelActions(host, id) {
    $$("[data-tool-action]", host).forEach(function (btn) {
      btn.addEventListener("click", function () {
        const action = btn.getAttribute("data-tool-action");
        if (action === "browse-wwu-project") {
          const projectField = $("[data-wwu-project]", host);
          apiCall("pick_open_paths", ["Wwise Project (*.wproj)"]).then(function (paths) {
            if (!projectField || projectField !== $("[data-wwu-project]", host) || !paths || !paths[0]) return;
            projectField.value = paths[0];
            if (id === "platform_unrandomize" || id === "smart_reference_copy") {
              projectField.dispatchEvent(new Event("input"));
            }
          });
          return;
        }
        if (action === "browse-wwu-manifest") {
          const manifest = $("[data-wwu-option='manifest_file']", host);
          apiCall("pick_open_paths", ["JSON (*.json)"]).then(function (paths) {
            if (manifest && manifest === $("[data-wwu-option='manifest_file']", host) && paths && paths[0]) {
              manifest.value = paths[0];
            }
          });
          return;
        }
        if (action === "browse-wwu-bank" || action === "browse-wwu-info") {
          const isBank = action === "browse-wwu-bank";
          const field = $(isBank ? "[data-wwu-option='bank_file']" : "[data-wwu-option='soundbanks_info']", host);
          apiCall("pick_open_paths", [isBank ? "SoundBank (*.bnk)" : "SoundbanksInfo (*.xml)"]).then(function (paths) {
            if (paths && paths[0]) field.value = paths[0];
          });
          return;
        }
        if (action === "preview-wwu") {
          const request = wwuPreviewRequest(host, id);
          if (id === "smart_reference_copy" && request.tool_params.mode === "wizard"
              && !checkWizardRequest(host, request)) return;
          startToolRun(request);
          return;
        }
        if (id === "property_copy") {
          if (action === "check-all") {
            $$("#prop-field-tree input[data-field]").forEach(function (el) {
              el.checked = true;
            }); return;
          }
          if (action === "check-none") {
            $$("#prop-field-tree input[data-field]").forEach(function (el) {
              el.checked = false;
            }); return;
          }
          if (action === "check-changed") {
            $$("#prop-field-tree input[data-field]").forEach(function (el) {
              const row = el.closest("tr") || el.closest("[data-changed]");
              el.checked = !!(row && row.getAttribute("data-changed") === "1");
            });
            return;
          }
          startToolRun({ mode: action });
          return;
        }
        if (id === "platform_unrandomize") {
          if (action === "select-all" || action === "clear") {
            $$("#platform-list input[data-platform]", host).forEach(function (el) {
              el.checked = action === "select-all";
            });
            invalidatePlatformPreview(host);
            return;
          }
          if (action === "browse-project") {
            const onlineProject = $("#platform-project-file", host);
            apiCall("pick_open_paths", [t("platform_unrandomize_project_file_dialog_filter")]).then(function (paths) {
              if (!onlineProject || onlineProject !== $("#platform-project-file", host) || !paths || !paths[0]) return;
              onlineProject.value = paths[0];
              onlineProject.dispatchEvent(new Event("input"));
            });
            return;
          }
          if (action === "scan" || action === "refresh") startToolRun({ mode: action });
          return;
        }
        if (id === "smart_reference_copy") {
          if (action === "get-path") {
            fillParentPathFromSelection(host, btn.getAttribute("data-target"));
            return;
          }
          if (action === "full-info") {
            showReferenceCopyFullInfo(host);
            return;
          }
          if (action === "apply") {
            updateReferenceCopyApplyState(host);
            if (btn.disabled || !state.referenceScanned) return;
            startToolRun({ mode: "apply", execute_copy: true });
            return;
          }
          startToolRun({ mode: action, execute_copy: false });
          return;
        }
        if (id === "file_drop_detect") {
          startToolRun({ mode: ($("#drop-mode") && $("#drop-mode").value) || "single" });
        }
        if (id === "p4_asset_diff") {
          const epoch = state.assetDiffEpoch;
          if (assetDiffIsRevisions(host) && ["refresh", "unpack", "browse-wproj"].indexOf(action) >= 0) return;
          if (action === "help") {
            const tool = findTool(state.toolId);
            const help = (state.toolMeta && state.toolMeta.help) || (tool && (tool.help || tool.description)) || t("no_help");
            if (tool) toast({ type: "info", title: tool.name, content: help });
            return;
          }
          if (action === "browse-workspace") {
            apiCall("pick_directory").then(function (path) {
              const input = $('[data-param="p4_workspace"]', host);
              if (Array.isArray(path)) path = path[0];
              if (input && path && assetDiffIsCurrent(epoch)) {
                input.value = path;
                resetAssetDiff(host);
              }
            });
            return;
          }
          if (action === "browse-wproj") {
            apiCall("pick_open_paths", ["Wwise Project (*.wproj)"]).then(function (paths) {
              const input = $('[data-param="wwise_project"]', host);
              if (input && paths && paths[0] && assetDiffIsCurrent(epoch)) {
                input.value = paths[0];
                resetAssetDiff(host);
              }
            });
            return;
          }
          if (action === "clear") {
            resetAssetDiff(host);
            return;
          }
          if (action === "history") {
            if (assetDiffIsRevisions(host)) startToolRun({ mode: "history" });
            return;
          }
          if (action === "export") {
            startToolRun({ mode: "export" });
            return;
          }
          if (action === "refresh") {
            startToolRun({ mode: "refresh" }, true);
            return;
          }
          if (action === "unpack") {
            apiCall("pick_open_paths", ["SoundBank (*.bnk)"]).then(function (paths) {
              if (paths && paths[0] && assetDiffIsCurrent(epoch)) startToolRun({ mode: "unpack", bnk_path: paths[0] });
            });
            return;
          }
          if (action === "run") {
            startToolRun({ mode: "scan" }, true);
          }
        }
      });
    });
    if (id === "property_copy") {
      const combo = $("#prop-snapshot-combo", host);
      if (combo && !combo._boundPropCopy) {
        combo._boundPropCopy = true;
        combo.addEventListener("change", function () {
          const name = combo.value;
          const saved = state.savedSnapshots || [];
          let found = null;
          for (let i = 0; i < saved.length; i++) {
            if (saved[i] && saved[i].name === name) {
              found = saved[i]; break;
            }
          }
          if (!found) return;
          state.snapshot = found;
          const nameInput = $("#prop-snapshot-name", host) || $("#prop-snapshot-name");
          if (nameInput) nameInput.value = found.name || "";
          renderPropertyTree(host, found);
        });
      }
    }
  }

  function assetDiffIsRevisions(host) {
    const comparison = $('[data-param="compare_mode"]', host);
    return !!comparison && comparison.value === "revisions";
  }

  function assetDiffParams(params, mode) {
    if (params.compare_mode !== "revisions") {
      delete params.depot_file;
      delete params.manifest_depot_file;
      delete params.base_rev;
      delete params.target_rev;
      delete params.history_limit;
      return params;
    }
    function revision(text) {
      text = String(text || "").trim();
      return /^[0-9]{1,10}$/.test(text) && Number(text) <= 2147483647 ? Number(text) : 0;
    }
    const request = {
      compare_mode: "revisions", vcs: "p4",
      depot_file: String(params.depot_file || "").trim(),
      p4_workspace: params.p4_workspace, p4_port: params.p4_port, p4_client: params.p4_client,
      technical: params.technical, auto_clear: params.auto_clear
    };
    if (mode === "history") {
      request.history_limit = params.history_limit == null ? 50 : revision(params.history_limit);
    } else {
      request.base_rev = revision(params.base_rev);
      request.target_rev = revision(params.target_rev);
      const manifest = String(params.manifest_depot_file || "").trim();
      if (manifest && (!mode || mode === "scan" || mode === "export")) request.manifest_depot_file = manifest;
    }
    return request;
  }

  function assetDepotParts(path) {
    if (!path || path.slice(0, 2) !== "//" || path.length > 4096
        || path.includes("...") || /[\x00-\x1f\x7f@#*%\\]/.test(path)) return null;
    const parts = path.slice(2).split("/");
    return parts.length >= 2 && parts.every(function (part) {
      return part && part !== "." && part !== ".." && part.trim() === part;
    }) ? parts : null;
  }

  function assetManifestMatches(bankParts, manifest) {
    const parts = assetDepotParts(manifest);
    if (!parts || parts.length < 3 || parts[0] !== bankParts[0]
        || parts[parts.length - 1].toLowerCase() !== "soundbanksinfo.xml") return false;
    // The manifest lives in the platform root. Localized Banks can be nested.
    // Test against the Python KNOWN_PLATFORMS list to keep these names in sync.
    const platform = /^(windows|mac|linux|android|ios|ps4|ps5|xboxone|switch|xboxseriesx|stadia|openharmony|harmonyos)(?:_high|_low)?$/i;
    for (let i = bankParts.length - 2; i > 0; i--) {
      if (platform.test(bankParts[i])) return bankParts[i].toLowerCase() === parts[parts.length - 2].toLowerCase();
    }
    return false;
  }

  function assetDiffRevisionError(params) {
    if (params.mode && !["scan", "export", "history"].includes(params.mode)) return "p4_asset_diff_history_actions";
    const parts = assetDepotParts(params.depot_file);
    if (!parts || !/\.bnk$/i.test(params.depot_file)) return "p4_asset_diff_invalid_depot";
    if (params.mode === "history") {
      return Number.isInteger(params.history_limit) && params.history_limit > 0 && params.history_limit <= 200
        ? "" : "p4_asset_diff_history_invalid_limit";
    }
    if (params.manifest_depot_file && !assetManifestMatches(parts, params.manifest_depot_file)) {
      return "p4_asset_diff_invalid_manifest_depot";
    }
    if (!params.base_rev || !params.target_rev || params.base_rev === params.target_rev) {
      return "p4_asset_diff_invalid_pair";
    }
    if (params.mode !== "export" && state.assetHistory && state.assetHistory.rows.some(function (row) {
      return (row.rev === params.base_rev || row.rev === params.target_rev) && row.selectable !== true;
    })) return "p4_asset_diff_history_unavailable";
    return "";
  }

  function assetHistoryKey(params) {
    return JSON.stringify(["depot_file", "p4_workspace", "p4_port", "p4_client", "history_limit"]
      .map(function (key) {
        return String(params[key] || "").trim();
      }));
  }

  function resetAssetHistory(host, clearPicked) {
    state.assetHistory = null;
    const panel = $("#asset-diff-history");
    if (panel) panel.hidden = true;
    const tbody = $("#asset-diff-history-rows");
    if (tbody) tbody.innerHTML = "";
    const filter = $("#asset-diff-history-filter");
    if (filter) filter.value = "";
    if (clearPicked) ["base_rev", "target_rev"].forEach(function (side) {
      const input = $(`[data-param="${side}"]`, host);
      if (input && input._pickedRevision) {
        input.value = "";
        input._pickedRevision = false;
      }
    });
  }

  function applyAssetHistory(host, payload) {
    const history = state.assetHistory, panel = $("#asset-diff-history");
    if (!panel || !history || !history.requestId || !payload || state.toolId !== "p4_asset_diff"
        || !assetDiffIsRevisions(host) || payload.request_id !== history.requestId
        || assetHistoryKey(payload) !== history.key || assetHistoryKey(collectParams(host, "history")) !== history.key) return;
    history.requestId = null;
    if (payload.success && Array.isArray(payload.rows)) {
      history.rows = payload.rows.filter(function (row) {
        return row && row.depot_file === payload.depot_file && Number.isInteger(row.rev)
          && row.rev > 0 && row.rev <= 2147483647;
      });
    }
    $("#asset-diff-history-message").textContent = payload.message || "";
    $("#asset-diff-history-content").hidden = !history.rows.length;
    panel.hidden = false;
    panel.open = true;
    renderAssetHistory(host);
    syncAssetDiffEmptyState();
  }

  function renderAssetHistory(host) {
    const history = state.assetHistory, tbody = $("#asset-diff-history-rows");
    if (!history || !tbody) return;
    const pair = collectParams(host);
    const query = $("#asset-diff-history-filter").value.trim().toLowerCase();
    function radio(row, side, label) {
      return `<td><input type="radio" name="history-${side}" data-side="${side}" value="${row.rev
      }" aria-label="${escapeAttr(`${t(label)} #${row.rev}`)}"${
        row.selectable !== true ? " disabled" : pair[side] === row.rev ? " checked" : ""}></td>`;
    }
    tbody.innerHTML = history.rows.filter(function (row) {
      return !query || [`#${row.rev}`, row.change, row.date, row.user, row.action, row.tapd, row.description]
        .join(" ").toLowerCase().indexOf(query) >= 0;
    }).map(function (row) {
      const meta = [row.date, row.user, row.action, row.tapd].filter(Boolean).join(" · ");
      return `<tr>${radio(row, "base_rev", "p4_asset_diff_pick_base")
      }${radio(row, "target_rev", "p4_asset_diff_pick_target")
      }<td>#${row.rev}<div class="history-meta">CL ${escapeHtml(row.change)
      }</div></td><td><div class="history-meta">${escapeHtml(meta)}</div>${
        escapeHtml(row.description || "")}</td></tr>`;
    }).join("") || `<tr><td colspan="4">${escapeHtml(t("p4_asset_diff_history_no_match"))}</td></tr>`;
  }

  function assetDiffIsCurrent(epoch) {
    return state.toolId === "p4_asset_diff" && state.assetDiffEpoch === epoch;
  }

  function resetAssetDiff(host, keepHistory) {
    if (!keepHistory) resetAssetHistory(host, true);
    state.assetDiffEpoch++;
    state.assetDiffRows = [];
    state.assetDiffScanned = false;
    const status = $("#asset-diff-status");
    if (status) status.textContent = t("p4_asset_diff_status_idle");
    renderAssetDiffTable(host, []);
  }

  function assetDiffShowTechnical(host) {
    const el = host && $('[data-param="technical"]', host);
    return !!(el && el.checked);
  }

  function assetDiffCell(row, key, fallbackKey) {
    let value = row && row[key];
    if (value == null || value === "") value = fallbackKey ? row[fallbackKey] : "";
    return value == null ? "" : String(value);
  }

  function syncAssetDiffEmptyState() {
    const workspace = $("#asset-diff-workspace");
    if (!workspace) return;
    const rows = state.assetDiffRows || [];
    const hasRows = rows.length > 0;
    const scanned = !!state.assetDiffScanned;
    const empty = $("#asset-diff-empty");
    const table = $("#asset-diff-table");
    const locate = $("#asset-diff-locate");
    const status = $("#asset-diff-status");
    const idleText = t("p4_asset_diff_status_idle");
    const statusText = status ? String(status.textContent || "").trim() : "";
    const isIdleStatus = !statusText || statusText === idleText;
    workspace.classList.toggle("is-empty", !hasRows);
    workspace.classList.toggle("has-rows", hasRows);
    workspace.classList.toggle("is-idle", !hasRows && !scanned);
    if (empty) empty.hidden = hasRows || !!(state.assetHistory && state.assetHistory.rows.length);
    if (table) table.hidden = !hasRows;
    if (locate) locate.hidden = !hasRows || !!rows[0].base_rev;
    const exportButton = $('[data-tool-action="export"]', $("#tool-ui-host"));
    if (exportButton) exportButton.disabled = !hasRows;
    if (status) status.hidden = !hasRows && !scanned && isIdleStatus;
  }

  function formatAssetDiffParser(parser) {
    const raw = String(parser || "structural");
    if (raw.indexOf("native-") === 0) return raw.replace("native-", "WATT Native ");
    return raw;
  }

  function renderAssetDiffTable(host, rows) {
    host = host || $("#tool-ui-host");
    const mount = (host && $("#asset-diff-table", host)) || $("#asset-diff-table");
    rows = rows || [];
    syncAssetDiffEmptyState();
    if (!mount) return;
    if (!rows.length) {
      const idleTable = $("table.preview-table", mount);
      if (idleTable) idleTable.innerHTML = "<thead></thead><tbody></tbody>";
      return;
    }
    const technical = assetDiffShowTechnical(host);
    let headers = technical
      ? [t("p4_asset_diff_col_summary"), t("p4_asset_diff_col_base"), t("p4_asset_diff_col_local")]
      : [t("p4_asset_diff_col_summary"), t("p4_asset_diff_col_base_short"), t("p4_asset_diff_col_local_short")];
    if (rows[0].base_rev && rows[0].target_rev) {
      headers = [headers[0], `#${rows[0].base_rev}`, `#${rows[0].target_rev}`];
    }
    const grouped = [];
    const seen = {};
    rows.forEach(function (row) {
      const asset = String((row && row.asset) || "");
      if (!Object.prototype.hasOwnProperty.call(seen, asset)) {
        seen[asset] = grouped.length;
        grouped.push({ asset: asset, rows: [] });
      }
      grouped[seen[asset]].rows.push(row);
    });
    let html = `<thead><tr>${headers.map(function (label) {
      return `<th>${escapeHtml(label)}</th>`;
    }).join("")}</tr></thead><tbody>`;
    grouped.forEach(function (group) {
      const assetRows = group.rows;
      const first = assetRows[0] || {};
      const visible = assetRows.filter(function (row) {
        return technical || !row.technical;
      });
      const changed = visible.filter(function (row) {
        return row.status_code === "changed";
      });
      const truncated = assetRows.filter(function (row) {
        return row.status_code === "truncated";
      });
      const name = first.asset_name || group.asset;
      const failed = first.status_code === "error";
      const status = failed ? t("p4_asset_diff_status_error")
        : first.status_code === "unchanged" ? t("p4_asset_diff_status_unchanged") : "";
      const summary = status ? `${name} · ${status}` : t("p4_asset_diff_group_summary", name, changed.length);
      const meta = t("p4_asset_diff_group_meta", first.base_rev ? t("p4_asset_diff_compare_revisions") : first.action || "", first.revision || "");
      html += `<tr class="asset-diff-group${failed ? " asset-diff-error" : ""}"><td>${
        escapeHtml(summary)}</td><td>${escapeHtml(meta)}</td><td></td></tr>`;
      // A Bank diagnostic may be attached to a hash row hidden in normal view.
      const details = new Set();
      assetRows.forEach(function (row) {
        if (row.detail && row.status_code !== "truncated") details.add(row.detail);
      });
      details.forEach(function (detail) {
        html += `<tr class="asset-diff-detail"><td colspan="3">${escapeHtml(detail)}</td></tr>`;
      });
      changed.forEach(function (row) {
        const c0 = technical
          ? assetDiffCell(row, "summary_display")
          : assetDiffCell(row, "normal_summary_display", "summary_display");
        const c1 = technical
          ? assetDiffCell(row, "base_display")
          : assetDiffCell(row, "normal_base_display", "base_display");
        const c2 = technical
          ? assetDiffCell(row, "local_display")
          : assetDiffCell(row, "normal_local_display", "local_display");
        const evidence = (row.wwise_evidence || []).map(function (record) {
          const candidates = (record.candidates || []).map(function (entry) {
            return [entry.project_file, entry.path, entry.object_type, entry.source].filter(Boolean).join(" · ");
          });
          return [`${record.role} #${record.short_id} · ${record.status}`].concat(candidates).join("\n");
        }).join("\n");
        const more = evidence ? `<details class="asset-diff-evidence"><summary>${
          escapeHtml(t("p4_asset_diff_col_candidates"))} · ${escapeHtml(row.wwise_status || "")
        }</summary><div style="white-space:pre-wrap;overflow-wrap:anywhere">${escapeHtml(evidence)
        }</div></details>` : "";
        const source = String(row.wwise_resolution_source || "");
        const guid = String(row.wwise_guid || "").trim();
        const locatable = !row.base_rev && !!(guid && (source === "waapi" || source === "wwu_connected"));
        html += `<tr data-asset-diff-child="1"${
          locatable ? ` data-wwise-guid="${escapeHtml(guid)}"` : ""
        }><td>${escapeHtml(c0)}${more}</td><td>${escapeHtml(c1)}</td><td>${escapeHtml(c2)}</td></tr>`;
      });
      if (truncated.length) {
        html += `<tr data-asset-diff-child="1"><td>${
          escapeHtml(t("p4_asset_diff_status_truncated"))}</td><td>${
          escapeHtml(String(truncated[0].detail || t("p4_asset_diff_truncated_detail")))
        }</td><td></td></tr>`;
      }
      if (!changed.length && assetRows.some(function (row) {
        return row.status_code === "changed";
      })) {
        html += `<tr data-asset-diff-child="1"><td>${
          escapeHtml(t("p4_asset_diff_only_technical"))}</td><td></td><td></td></tr>`;
      }
    });
    html += "</tbody>";
    const table = $("table.preview-table", mount);
    if (!table) {
      mount.innerHTML = `<table class="preview-table">${html}</table>`;
    } else {
      table.innerHTML = html;
    }
  }

  function applyAssetDiffFields(host, fields) {
    host = host || $("#tool-ui-host");
    if (!host || !fields || assetDiffIsRevisions(host)) return;
    ["p4_workspace", "p4_port", "p4_client", "wwise_project", "vcs"].forEach(function (key) {
      const input = $(`[data-param="${key}"]`, host);
      if (!input || fields[key] == null) return;
      input.value = String(fields[key] || "");
    });
    syncAssetDiffVcsFields(host);
  }

  function bindBankInspectOverlay() {
    const overlay = $("#bank-inspect-overlay");
    if (!overlay || overlay._bound) return;
    overlay._bound = true;
    function closeInspect() {
      overlay.setAttribute("hidden", "");
    }
    const closeBtn = $("#bank-inspect-close");
    if (closeBtn) closeBtn.addEventListener("click", closeInspect);
    overlay.addEventListener("click", function (ev) {
      if (ev.target === overlay) closeInspect();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !overlay.hasAttribute("hidden")) closeInspect();
    });
  }

  function groupInspectTitle(group) {
    const kind = String((group && group.kind) || "");
    const count = (group && group.items && group.items.length) || 0;
    if (kind === "header") return t("p4_asset_diff_inspect_group_header");
    if (kind === "hirc") return t("p4_asset_diff_inspect_group_hirc", count);
    if (kind === "media") return t("p4_asset_diff_inspect_group_media", count);
    if (kind === "stmg") return t("p4_asset_diff_inspect_group_stmg", count);
    if (kind === "envs") return `ENVS (${count})`;
    if (kind === "stid") return `STID (${count})`;
    if (kind === "plat") return `PLAT (${count})`;
    if (kind === "init") return `INIT (${count})`;
    if (kind === "chunk") return t("p4_asset_diff_inspect_group_chunk", count);
    return kind || t("p4_asset_diff_inspect_title");
  }

  function renderBankInspect(payload) {
    bindBankInspectOverlay();
    const overlay = $("#bank-inspect-overlay");
    const tree = $("#bank-inspect-tree");
    const detail = $("#bank-inspect-detail");
    const title = $("#bank-inspect-title");
    const summary = $("#bank-inspect-summary");
    if (!overlay || !tree || !detail) return;
    payload = payload || {};
    const groups = Array.isArray(payload.groups) ? payload.groups : [];
    const header = payload.header || {};
    if (title) title.textContent = t("p4_asset_diff_inspect_title");
    if (summary) {
      const bits = [];
      if (payload.path) bits.push(String(payload.path));
      if (header.BankName) bits.push(`Bank=${header.BankName}`);
      bits.push(t("p4_asset_diff_inspect_parser", formatAssetDiffParser(payload.parser || header.HircParser || "structural")));
      if (header.Version != null) bits.push(`Version=${header.Version}`);
      if (header.BankId != null) bits.push(`BankId=${header.BankId}`);
      if (header.HircFallbackCount) bits.push(`Fallback=${header.HircFallbackCount}`);
      if (header.StmgDecodeError) bits.push("STMG=fallback");
      if (header.ChunkDecodeErrors && typeof header.ChunkDecodeErrors === "object") {
        const errChunks = Object.keys(header.ChunkDecodeErrors);
        if (errChunks.length) bits.push(`ChunkErrors=${errChunks.join(",")}`);
      }
      summary.textContent = bits.join(" · ");
    }
    tree.innerHTML = "";
    detail.innerHTML = `<div class='hint'>${escapeHtml(t("p4_asset_diff_inspect_empty"))}</div>`;

    const entries = new Map();
    let selected;

    const searchInput = document.createElement("input");

    function showItem(item) {
      if (selected) selected.btn.classList.remove("is-active");
      selected = entries.get(item.id);
      selected.btn.classList.add("is-active");
      const fields = Array.isArray(item.fields) ? item.fields : [];
      let html = `<div class='bank-inspect-item-title'>${escapeHtml(item.title || "")}</div>`;
      if (item.subtitle) html += `<div class='hint'>${escapeHtml(item.subtitle)}</div>`;
      if (!fields.length) {
        html += `<div class='hint'>${escapeHtml(t("p4_asset_diff_inspect_empty"))}</div>`;
      } else {
        html += "<table class='preview-table'><tbody>";
        fields.forEach(function (field) {
          const rawVal = field.value == null ? "" : String(field.value);
          const link = entries.get(field.target_id);
          const target = link && link.item;
          const cellHtml = target
            ? `<button type='button' class='btn ghost' data-jump-id='${escapeHtml(target.id)}'>${
              escapeHtml(`${rawVal} → ${target.object_type || target.title || ""}`)}</button>`
            : escapeHtml(rawVal);
          html += `<tr><th>${escapeHtml(field.name || "")}</th><td class='mono'>${cellHtml}</td></tr>`;
        });
        html += "</tbody></table>";
      }
      detail.innerHTML = html;
      $$("[data-jump-id]", detail).forEach(function (btn) {
        btn.addEventListener("click", function () {
          const hit = entries.get(btn.getAttribute("data-jump-id"));
          if (!hit) return;
          if (hit.btn.hidden) {
            searchInput.value = "";
            filterItems();
          }
          showItem(hit.item);
          hit.wrap.open = true;
          hit.btn.scrollIntoView({ block: "nearest" });
        });
      });
    }

    searchInput.type = "search";
    searchInput.placeholder = t("p4_asset_diff_inspect_filter");
    searchInput.setAttribute("aria-label", searchInput.placeholder);
    tree.appendChild(searchInput);

    const groupNodes = [];
    groups.forEach(function (group) {
      const wrap = document.createElement("details");
      wrap.open = group.kind === "hirc" || group.kind === "header";
      const head = document.createElement("summary");
      head.textContent = groupInspectTitle(group);
      wrap.appendChild(head);
      const itemButtons = [];
      (group.items || []).forEach(function (item) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "bank-inspect-item";
        btn.setAttribute("data-id", item.id || "");
        btn.textContent = item.title || item.subtitle || item.id || "";
        btn.addEventListener("click", function () {
          showItem(item);
        });
        wrap.appendChild(btn);
        const parts = [item.title, item.subtitle, item.object_id, item.object_type];
        (item.fields || []).forEach(function (field) {
          parts.push(field.name, field.value);
        });
        const entry = { item: item, btn: btn, wrap: wrap, hay: parts.join("\n").toLowerCase() };
        entries.set(item.id, entry);
        itemButtons.push(entry);
      });
      tree.appendChild(wrap);
      groupNodes.push({ wrap: wrap, items: itemButtons });
    });

    function filterItems() {
      const q = searchInput.value.trim().toLowerCase();
      groupNodes.forEach(function (group) {
        group.items.forEach(function (entry) {
          entry.btn.hidden = !entry.hay.includes(q);
        });
        group.wrap.hidden = group.items.every(function (entry) {
          return entry.btn.hidden;
        });
        if (q && !group.wrap.hidden) group.wrap.open = true;
      });
    }
    searchInput.addEventListener("input", filterItems);

    const firstGroup = groups[0];
    const firstItem = firstGroup && firstGroup.items && firstGroup.items[0];
    if (firstItem) showItem(firstItem);
    overlay.removeAttribute("hidden");
  }

  function mountAssetDiffResults(host) {
    const results = $("#tool-results-host");
    const body = $("#tool-results-body");
    const title = $("#tool-results-title");
    const block = host && $("#asset-diff-workspace", host);
    if (title) title.textContent = t("p4_asset_diff_results_title");
    if (results) results.hidden = false;
    if (block && body && block.parentElement !== body) {
      body.innerHTML = "";
      body.appendChild(block);
    }
    if (results) applyToolI18n(results);
  }

  function assetDiffVcs(host) {
    const el = host && $('[data-param="vcs"]', host);
    return String((el && el.value) || "auto").toLowerCase();
  }

  function syncAssetDiffVcsFields(host) {
    host = host || $("#tool-ui-host");
    if (!host) return;
    const revisions = assetDiffIsRevisions(host);
    const vcs = revisions ? "p4" : assetDiffVcs(host);
    $$(".asset-diff-workspace-only").forEach(function (el) {
      el.hidden = revisions;
    });
    $$(".asset-diff-revisions-only").forEach(function (el) {
      el.hidden = !revisions;
    });
    const workspaceLabel = $('label[for="asset-diff-workspace-path"]', host);
    const workspace = $('[data-param="p4_workspace"]', host);
    const run = $('[data-tool-action="run"]', host);
    if (workspaceLabel) workspaceLabel.setAttribute("data-i18n", revisions ? "p4_asset_diff_history_workspace" : "p4_asset_diff_workspace");
    if (workspace) workspace.setAttribute("data-i18n-placeholder", revisions ? "p4_asset_diff_history_workspace_placeholder" : "p4_asset_diff_workspace_placeholder");
    if (run) run.setAttribute("data-i18n", revisions ? "p4_asset_diff_compare" : "p4_asset_diff_scan");
    const showP4 = vcs === "p4" || vcs === "auto";
    $$(".asset-diff-p4-only", host).forEach(function (el) {
      el.hidden = !showP4;
    });
    const head = $('[data-param="baseline"] option[value="head"]', host);
    const have = $('[data-param="baseline"] option[value="have"]', host);
    if (head) {
      head.setAttribute("data-i18n", vcs === "git" ? "p4_asset_diff_baseline_git_head" : vcs === "svn" ? "p4_asset_diff_baseline_svn_head" : "p4_asset_diff_baseline_head");
    }
    if (have) {
      have.setAttribute("data-i18n", vcs === "git" ? "p4_asset_diff_baseline_git_have" : vcs === "svn" ? "p4_asset_diff_baseline_svn_have" : "p4_asset_diff_baseline_have");
    }
    const hint = $(".asset-diff-hint", host);
    if (hint) {
      hint.setAttribute("data-i18n", revisions ? "p4_asset_diff_history_hint" : vcs === "git" ? "p4_asset_diff_auto_scope_git" : vcs === "svn" ? "p4_asset_diff_auto_scope_svn" : vcs === "p4" ? "p4_asset_diff_auto_scope_p4" : "p4_asset_diff_auto_scope");
    }
    applyToolI18n(host);
    $$("select[data-param]", host).forEach(function (sel) {
      const wrap = sel.closest(".ui-select");
      if (wrap && wrap._uiSelect) refreshSelectMenu(wrap._uiSelect);
    });
  }

  function bindAssetDiffPanel(host) {
    host = host || $("#tool-ui-host");
    if (!host) return;
    $$(".asset-diff-fields [data-param]", host).forEach(function (field) {
      if (field._assetDiffBound) return;
      field._assetDiffBound = true;
      field.addEventListener(field.tagName === "SELECT" ? "change" : "input", function () {
        if (field.tagName === "SELECT") syncAssetDiffVcsFields(host);
        const key = field.getAttribute("data-param");
        if (key === "compare_mode") {
          const manifest = $('[data-param="manifest_depot_file"]', host);
          if (manifest) manifest.value = "";
        }
        const isRevision = ["base_rev", "target_rev"].includes(key);
        if (isRevision) field._pickedRevision = false;
        resetAssetDiff(host, isRevision || key === "manifest_depot_file");
        if (isRevision) renderAssetHistory(host);
      });
    });
    const history = $("#asset-diff-history");
    if (history && !history._assetDiffBound) {
      history._assetDiffBound = true;
      $("#asset-diff-history-limit", host).addEventListener("input", function () {
        resetAssetHistory(host);
        syncAssetDiffEmptyState();
      });
      const filter = $("#asset-diff-history-filter");
      filter.setAttribute("aria-label", t("p4_asset_diff_history_filter"));
      filter.addEventListener("input", function () {
        renderAssetHistory(host);
      });
      $("#asset-diff-history-rows").addEventListener("change", function (ev) {
        const radio = ev.target, side = radio.getAttribute("data-side");
        const source = state.assetHistory;
        if (!source || radio.disabled || !radio.checked || !["base_rev", "target_rev"].includes(side)
            || !assetDiffIsRevisions(host) || assetHistoryKey(collectParams(host, "history")) !== source.key
            || !source.rows.some(function (row) {
              return row.rev === Number(radio.value) && row.selectable === true;
            })) return;
        const input = $(`[data-param="${side}"]`, host);
        input.value = radio.value;
        input._pickedRevision = true;
        resetAssetDiff(host, true);
      });
    }
    const tech = $('[data-param="technical"]', host);
    if (tech && !tech._assetDiffBound) {
      tech._assetDiffBound = true;
      tech.addEventListener("change", function () {
        renderAssetDiffTable(host, state.assetDiffRows);
      });
    }
    const mount = $("#asset-diff-table", host) || $("#asset-diff-table");
    if (mount && !mount._assetDiffBound) {
      mount._assetDiffBound = true;
      mount.addEventListener("dblclick", function (ev) {
        if (assetDiffIsRevisions(host)) return;
        const tr = ev.target && ev.target.closest ? ev.target.closest("tr") : null;
        if (!tr) return;
        if (ev.target.closest("details.asset-diff-evidence")) return;
        const guid = (tr.getAttribute("data-wwise-guid") || "").trim();
        if (guid) {
          startToolRun({ mode: "locate", wwise_guid: guid });
          return;
        }
        if (tr.getAttribute("data-asset-diff-child") === "1") {
          const status = $("#asset-diff-status", host) || $("#asset-diff-status");
          if (status) status.textContent = t("p4_asset_diff_locate_unavailable");
        }
      });
    }
  }

  function renderPropertyTree(host, snapshot) {
    const tree = $("#prop-field-tree", host) || $("#prop-field-tree");
    const meta = $("#prop-snapshot-meta", host) || $("#prop-snapshot-meta");
    const combo = $("#prop-snapshot-combo", host) || $("#prop-snapshot-combo");
    if (combo) {
      const saved = state.savedSnapshots || [];
      const selected = (snapshot && snapshot.name) || combo.value || "";
      combo.innerHTML = "";
      if (!saved.length) {
        const empty = document.createElement("option");
        empty.value = "";
        empty.textContent = t("property_copy_no_snapshots");
        combo.appendChild(empty);
      } else {
        saved.forEach(function (item) {
          const opt = document.createElement("option");
          opt.value = item.name || "";
          opt.textContent = item.name || "";
          combo.appendChild(opt);
        });
        if (selected) combo.value = selected;
      }
      const wrap = combo.closest(".ui-select");
      if (wrap && wrap._uiSelect) refreshSelectMenu(wrap._uiSelect);
    }
    if (!tree) return;
    const checkedMap = {};
    $$("input[data-field]", tree).forEach(function (el) {
      checkedMap[el.getAttribute("data-field")] = !!el.checked;
    });
    const hasCheckedMap = Object.keys(checkedMap).length > 0;
    tree.innerHTML = "";
    const compare = state.propertyCompare || null;
    const currentMap = (compare && compare.values) || {};
    const hasCompare = !!(compare && compare.values);
    if (hasCompare && compare.name && meta) {
      meta.textContent = t("property_copy_preview_target_label", compare.name);
    } else if (snapshot && meta) {
      meta.textContent = t("property_copy_preview_target_label", snapshot.source_name || snapshot.name || "");
    } else if (meta) {
      meta.textContent = t("property_copy_preview_target_none");
    }
    if (!snapshot) return;

    function displayValue(value) {
      if (value == null) return "";
      if (typeof value === "object") {
        if (Array.isArray(value)) return value.map(displayValue).join(", ");
        return String(value.name || value.path || value.id || JSON.stringify(value));
      }
      return String(value);
    }
    function valueIdentity(value) {
      if (value == null) return "";
      if (typeof value === "object") {
        if (Array.isArray(value)) return value.map(valueIdentity).join("|");
        return String(value.id || value.path || value.name || JSON.stringify(value));
      }
      return String(value);
    }

    const rows = [];
    Object.keys(snapshot.properties || {}).forEach(function (name) {
      rows.push({ key: `property:${name}`, name: name, value: snapshot.properties[name] });
    });
    Object.keys(snapshot.references || {}).forEach(function (name) {
      rows.push({ key: `reference:${name}`, name: name, value: snapshot.references[name] });
    });
    const box = '<span class="box"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2"><path d="M2 6.5L5 9.5 10 3"/></svg></span>';
    rows.forEach(function (row) {
      const currentVal = currentMap[row.key];
      const changed = hasCompare && valueIdentity(row.value) !== valueIdentity(currentVal);
      const checked = hasCheckedMap ? checkedMap[row.key] !== false : true;
      const tr = document.createElement("tr");
      tr.setAttribute("data-changed", changed ? "1" : "0");
      if (changed) tr.classList.add("changed");
      const tdCheck = document.createElement("td");
      tdCheck.innerHTML = `<label class="check"><input type="checkbox" data-field="${escapeHtml(row.key)}"${checked ? " checked" : ""}>${box}</label>`;
      const tdField = document.createElement("td");
      tdField.className = "field";
      tdField.textContent = row.name;
      const tdSnap = document.createElement("td");
      tdSnap.className = "snapshot";
      tdSnap.textContent = displayValue(row.value);
      const tdCur = document.createElement("td");
      tdCur.className = "current";
      tdCur.textContent = hasCompare ? displayValue(currentVal) : "";
      tr.appendChild(tdCheck);
      tr.appendChild(tdField);
      tr.appendChild(tdSnap);
      tr.appendChild(tdCur);
      tree.appendChild(tr);
    });
  }

  function platformWwuFields(host) {
    return [$("[data-wwu-project]", host), $("[data-wwu-ids]", host), $("[data-wwu-list='platforms']", host)];
  }

  function clearPlatformPrefill(host) {
    platformWwuFields(host).forEach(function (field) {
      if (!field) return;
      if (field.value === field.dataset.platformPrefill) field.value = "";
      delete field.dataset.platformPrefill;
    });
  }

  function invalidatePlatformPreview(host) {
    state.platformRequest = null;
    clearPlatformPrefill(host);
    renderPlatformPlans(host, []);
  }

  function bindPlatformPanel(host) {
    state.platformRequest = null;
    const source = $("#platform-project-file", host);
    if (!source) return;
    source.addEventListener("input", function () {
      delete source.dataset.platformPrefill;
      invalidatePlatformPreview(host);
      renderPlatformList(host, []);
    });
    platformWwuFields(host).forEach(function (field, index) {
      if (!field) return;
      field.addEventListener("input", function () {
        delete field.dataset.platformPrefill;
        if (state.platformRequest) state.platformRequest.edited = true;
        // Never carry automatically selected containers over to a different project.
        if (index === 0) clearPlatformPrefill(host);
      });
    });
  }

  function beginPlatformRequest(host, mode) {
    invalidatePlatformPreview(host);
    const source = $("#platform-project-file", host);
    if (source && mode === "refresh") {
      // Refresh can discover a newly opened project, but an explicit path remains a constraint.
      if (source.value === source.dataset.platformPrefill) source.value = "";
      delete source.dataset.platformPrefill;
      renderPlatformList(host, []);
    }
    state.platformRequest = { id: ++state.platformSerial, source: source };
    return state.platformRequest;
  }

  function currentPlatformRequest(request) {
    return !!request && state.platformRequest === request && state.toolId === "platform_unrandomize"
      && !!request.source && request.source === $("#platform-project-file");
  }

  function handlePlatformEvent(name, payload) {
    const request = state.platformRequest;
    if (!currentPlatformRequest(request)) return;
    const host = $("#tool-ui-host");
    if (name === "platform_project_file") {
      if (!request.source.value.trim() && typeof payload === "string") {
        request.source.dataset.platformPrefill = payload;
        request.source.value = payload;
      }
    } else if (name === "platform_platforms") {
      renderPlatformList(host, Array.isArray(payload) ? payload : []);
    } else if (name === "platform_plans") {
      renderPlatformPlans(host, Array.isArray(payload) ? payload : []);
    } else if (name === "platform_wwu_preview" && payload && payload.request_id === request.id) {
      state.platformRequest = null;
      const preview = payload.preview || {};
      const options = preview.tool_params || {};
      const target = preview.target || {};
      if (request.edited || !options.project_file || !Array.isArray(options.platforms) || !options.platforms.length
          || target.mode !== "ids" || !Array.isArray(target.ids) || !target.ids.length) return;
      const fields = platformWwuFields(host);
      const values = [options.project_file, target.ids.join("\n"), options.platforms.join("\n")];
      // Fill the request as a unit. Never combine another scan with a user's manual request.
      if (fields.some(function (field, i) {
        return !field || (field.value && field.value !== values[i]);
      })) return;
      fields.forEach(function (field, i) {
        if (!field.value) {
          const value = values[i];
          field.dataset.platformPrefill = value;
          field.value = value;
        }
      });
      const details = fields[0].closest("details");
      if (details) details.open = true;
    }
  }

  function renderPlatformList(host, platforms) {
    const list = $("#platform-list", host) || $("#platform-list");
    if (!list) return;
    list.innerHTML = "";
    (platforms || []).forEach(function (p) {
      const label = document.createElement("label");
      label.className = "check";
      label.innerHTML = `<input type="checkbox" data-platform="${escapeHtml(p.id || p.name)}" data-name="${escapeHtml(p.name || p.id)}"><span class="box"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2"><path d="M2 6.5L5 9.5 10 3"/></svg></span>${escapeHtml(p.name || p.id)}`;
      list.appendChild(label);
      const input = label.querySelector("input");
      if (input) input.addEventListener("change", function () {
        invalidatePlatformPreview(host);
      });
    });
  }

  function renderPlatformPlans(host, plans) {
    const box = $("#platform-plans", host) || $("#platform-plans");
    if (!box) return;
    plans = plans || [];
    if (!plans.length) {
      box.className = "mono hint";
      box.textContent = "—";
      return;
    }
    box.className = "";
    let html = `<table class="preview-table"><thead><tr>`
      + `<th>${escapeHtml(t("platform_unrandomize_preview_col_container"))}</th>`
      + `<th>${escapeHtml(t("platform_unrandomize_preview_col_path"))}</th>`
      + `<th>${escapeHtml(t("platform_unrandomize_preview_col_kept"))}</th>`
      + `<th>${escapeHtml(t("platform_unrandomize_preview_col_disabled_count"))}</th>`
      + `</tr></thead><tbody>`;
    plans.forEach(function (p) {
      html += `<tr><td>${escapeHtml(p.container_name || "")}</td>`
        + `<td>${escapeHtml(p.container_path || "")}</td>`
        + `<td>${escapeHtml(p.kept || "")}</td>`
        + `<td>${escapeHtml(String(p.disable_count != null ? p.disable_count : 0))}</td></tr>`;
    });
    html += "</tbody></table>";
    box.innerHTML = html;
  }

  /* Saved template wizard. Only the worker's signed-plan dialog can apply. */
  function addWizardFiles(host, paths) {
    const mode = $("[data-wwu-mode]", host);
    const field = $("#refwizard [data-wwu-list='inputs']", host);
    if (!field || !mode || mode.value !== "wizard" || !mode.closest("details").open) return;
    const lines = field.value.split(/\r?\n/).map(function (s) {
      return s.trim();
    }).filter(Boolean);
    const known = new Set(lines);
    asPathList(paths).forEach(function (value) {
      if (isAbsPath(value) && /\.(wav|csv|uasset)$/i.test(value) && !known.has(value)) {
        known.add(value);
        lines.push(value);
      }
    });
    field.value = lines.join("\n");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function bindReferenceWizard(host) {
    const panel = $("#refwizard", host);
    if (!panel) return;
    const mode = $("[data-wwu-mode]", host), offline = mode.closest("details");
    const roots = $("[data-wwu-ids]", host), rootLabel = roots.closest("label").querySelector("span");
    const bank = $("#refwizard-bank-mode", panel), inputs = $("[data-wwu-list='inputs']", panel);
    const preview = $("[data-tool-action='preview-wwu']", host);
    const originalTitle = preview.textContent;
    function refresh() {
      const wizard = mode.value === "wizard";
      rootLabel.textContent = t(wizard ? "refwizard_reference" : "smart_reference_copy_wwu_roots");
      roots.rows = wizard ? 1 : 3;
      preview.textContent = wizard ? t("refwizard_preview") : originalTitle;
      $$("[data-wizard-bank]", panel).forEach(function (label) {
        label.hidden = label.getAttribute("data-wizard-bank") !== bank.value;
      });
    }
    function invalidate() {
      panel.request = null;
      $("#refwizard-choices", panel).replaceChildren();
      $("#refwizard-count", panel).textContent = t("refwizard_count", inputs.value.split(/\r?\n/).filter(function (s) {
        return s.trim();
      }).length);
    }
    offline.addEventListener("input", invalidate, true);
    offline.addEventListener("change", invalidate, true);
    mode.addEventListener("change", refresh);
    bank.addEventListener("change", refresh);
    refresh();
    invalidate();
    $("#refwizard-start", host).onclick = function () {
      offline.open = true;
      mode.value = "wizard";
      mode.dispatchEvent(new Event("change", { bubbles: true }));
      offline.scrollIntoView({ block: "start" });
      $("[data-wwu-project]", offline).focus({ preventScroll: true });
    };
    $("#refwizard-browse", panel).onclick = function () {
      apiCall("pick_open_paths", ["WAV / CSV / UE (*.wav;*.csv;*.uasset)"]).then(function (paths) {
        if (inputs.isConnected && paths && paths.length) addWizardFiles(host, paths);
      });
    };
    inputs.addEventListener("dragover", function (e) {
      e.preventDefault(); inputs.classList.add("over");
    });
    inputs.addEventListener("dragleave", function () {
      inputs.classList.remove("over");
    });
    inputs.addEventListener("drop", function (e) {
      e.preventDefault();
      inputs.classList.remove("over");
      addWizardFiles(host, Array.from(e.dataTransfer.files || []).map(function (f) {
        return f.pywebviewFullPath || f.path;
      }));
    });
  }

  function checkWizardRequest(host, request) {
    const panel = $("#refwizard", host);
    const ids = request.target.ids;
    const options = request.tool_params;
    if (!options.project_file || ids.length !== 1 || !options.name || !options.inputs.length
        || !(options.reuse_bank || options.target_dir)) {
      toast(t("refwizard_required"), "warning");
      return false;
    }
    panel.request = JSON.stringify(request);
    $("#refwizard-choices", panel).replaceChildren();
    return true;
  }

  function offerWizardChoices(payload) {
    const host = $("#tool-ui-host"), panel = $("#refwizard", host);
    if (!panel || !panel.request || state.toolId !== "smart_reference_copy"
        || JSON.stringify(wwuPreviewRequest(host, state.toolId)) !== panel.request) return;
    const box = $("#refwizard-choices", panel);
    box.replaceChildren();
    coerceList(payload.wizard_choices).forEach(function (choice) {
      if (!["template_sound", "template_container", "event_folder", "bank"].includes(choice.field)) return;
      const field = $(`[data-wwu-option='${choice.field}']`, panel);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn";
      button.textContent = `${t(`refwizard_${choice.field}`)} · ${choice.path} · ${choice.id}`;
      button.onclick = function () {
        field.value = choice.id;
        field.focus();
      };
      box.appendChild(button);
    });
    if (box.childElementCount) $("#refwizard-template", panel).open = true;
  }

  /* Reference copy preview tables (objects / events / banks). */
  function referenceCopyFmt(key) {
    const args = Array.prototype.slice.call(arguments, 1);
    let s = t(key);
    args.forEach(function (val, i) {
      s = s.split(`{${i}}`).join(String(val));
    });
    return s;
  }

  function referenceCopyTargetSpec(target) {
    let key = String(target || "").toLowerCase();
    if (target && typeof target === "object") {
      key = String(target.target || target.kind || target.name || "").toLowerCase();
    }
    if (key === "events" || key === "event_parent") key = "event";
    if (key === "banks" || key === "soundbank" || key === "soundbanks" || key === "bank_parent") key = "bank";
    if (key === "objects" || key === "actors" || key === "actor_parent") key = "actor";
    return {
      actor: { param: "actor_parent_path", root: Number(versionYear(state.wwiseVersion)) >= 2025
        ? "\\Containers" : "\\Actor-Mixer Hierarchy" },
      event: { param: "event_parent_path", root: "\\Events" },
      bank: { param: "bank_parent_path", root: "\\SoundBanks" }
    }[key] || null;
  }

  function referenceCopyRows(payload) {
    payload = payload || {};
    return {
      objects: payload.objects || [],
      events: payload.events || [],
      banks: payload.banks || []
    };
  }

  function bindReferenceCopyPathInputs(host) {
    if (!host) return;
    ["actor_parent_path", "event_parent_path", "bank_parent_path"].forEach(function (key) {
      const input = $(`[data-param='${key}']`, host);
      if (input) input.oninput = function () {
        updateReferenceCopyApplyState(host);
      };
    });
  }

  function updateReferenceCopyApplyState(host) {
    host = host || $("#tool-ui-host");
    const btn = (host && $("#refcopy-apply", host)) || $("#refcopy-apply") || (host && $("[data-tool-action='apply']", host));
    if (!btn) return;
    const rows = referenceCopyRows(state.referenceScanPayload);
    const actorEl = host && $("[data-param='actor_parent_path']", host);
    const eventEl = host && $("[data-param='event_parent_path']", host);
    const bankEl = host && $("[data-param='bank_parent_path']", host);
    const needActor = !!(state.referenceScanned && rows.objects.length);
    const needEvent = !!(state.referenceScanned && rows.events.length);
    const needBank = !!(state.referenceScanned && rows.banks.length);
    const ok = !!state.referenceScanned
      && (!needActor || !!(actorEl && actorEl.value.trim()))
      && (!needEvent || !!(eventEl && eventEl.value.trim()))
      && (!needBank || !!(bankEl && bankEl.value.trim()));
    btn.disabled = !ok;
  }

  function renderReferenceCopyTable(mount, rows) {
    if (!mount) return;
    let html = `<table class="preview-table"><thead><tr>`
      + `<th>${escapeHtml(t("smart_reference_copy_table_name"))}</th>`
      + `<th>${escapeHtml(t("smart_reference_copy_table_type"))}</th>`
      + `<th>${escapeHtml(t("smart_reference_copy_table_source_path"))}</th>`
      + `<th>${escapeHtml(t("smart_reference_copy_table_target_path"))}</th>`
      + `</tr></thead><tbody>`;
    (rows || []).forEach(function (row) {
      html += `<tr><td>${escapeHtml((row && row.name) || "")}</td><td>${
        escapeHtml((row && row.type) || "")}</td><td>${
        escapeHtml((row && row.source_path) || "")}</td><td>${
        escapeHtml((row && row.target_path) || "")}</td></tr>`;
    });
    html += "</tbody></table>";
    mount.innerHTML = html;
  }

  function renderReferenceCopyTables(host, payload) {
    host = host || $("#tool-ui-host");
    if (!host) return;
    payload = payload || { objects: [], events: [], banks: [] };
    state.referenceScanPayload = payload;
    state.referenceScanned = true;
    const rows = referenceCopyRows(payload);
    const summary = $("#refcopy-summary", host);
    if (summary) {
      summary.textContent = referenceCopyFmt(
        "smart_reference_copy_tables_summary",
        rows.objects.length,
        rows.events.length,
        rows.banks.length
      );
    }
    const objectsTitle = $("#refcopy-objects-title", host);
    if (objectsTitle) objectsTitle.textContent = referenceCopyFmt("smart_reference_copy_objects_table_title", rows.objects.length);
    const eventsTitle = $("#refcopy-events-title", host);
    if (eventsTitle) eventsTitle.textContent = referenceCopyFmt("smart_reference_copy_events_table_title", rows.events.length);
    const banksTitle = $("#refcopy-banks-title", host);
    if (banksTitle) banksTitle.textContent = referenceCopyFmt("smart_reference_copy_banks_table_title", rows.banks.length);
    renderReferenceCopyTable($("#refcopy-objects", host), rows.objects);
    renderReferenceCopyTable($("#refcopy-events", host), rows.events);
    renderReferenceCopyTable($("#refcopy-banks", host), rows.banks);
    bindReferenceCopyPathInputs(host);
    updateReferenceCopyApplyState(host);
  }

  function showReferenceCopyFullInfo(host) {
    const rows = referenceCopyRows(state.referenceScanPayload);
    const items = [];
    const pushRows = function (list) {
      (list || []).forEach(function (row) {
        items.push(
          `${(row && row.name) || ""} | ${
            (row && row.type) || ""} | ${
            (row && row.source_path) || ""} | ${
            (row && row.target_path) || ""}`
        );
      });
    };
    pushRows(rows.objects);
    pushRows(rows.events);
    pushRows(rows.banks);
    showDialog({
      type: "result",
      title: t("smart_reference_copy_full_info"),
      content: items.length
        ? referenceCopyFmt("smart_reference_copy_tables_summary", rows.objects.length, rows.events.length, rows.banks.length)
        : t("smart_reference_copy_no_scan_results"),
      items: items,
      buttons: [{ key: "ok", text: t("close"), primary: true }]
    });
  }

  /* Stream D owns this: fill actor/event/bank parent path from Wwise selection. */
  function fillParentPathFromSelection(host, target) {
    host = host || $("#tool-ui-host");
    const spec = referenceCopyTargetSpec(target);
    const title = t("tool.smart_reference_copy.name");
    if (!spec) return;
    apiCall("get_connection").then(function (conn) {
      if (!conn || !(conn.connected || conn.ok)) {
        toast({ type: "warning", title: title, content: t("smart_reference_copy_error_waapi_not_connected") });
        return;
      }
      const selected = conn.selected || [];
      const path = selected[0] && selected[0].path;
      if (!path) {
        toast({ type: "warning", title: title, content: t("smart_reference_copy_error_no_path_selection") });
        return;
      }
      if (path !== spec.root && String(path).indexOf(`${spec.root}\\`) !== 0) {
        toast({
          type: "warning",
          title: title,
          content: t("smart_reference_copy_error_path_selection_root", spec.root)
        });
        return;
      }
      const input = host && $(`[data-param='${spec.param}']`, host);
      if (input) input.value = path;
      bindReferenceCopyPathInputs(host);
      updateReferenceCopyApplyState(host);
    });
  }

  /* Stream E owns this: hide positioning options the connected Wwise year does not support. */
  function filterPositioningOptions(host) {
    host = host || $("#tool-ui-host");
    if (!host) return;
    const sel = $("select[data-param='pos']", host);
    if (!sel) return;
    // 未连接时尚无探测版本，保守按最早年份 2017 过滤：
    // 只保留所有版本都支持的定位选项（2017 是 data-wwise-min/max 区间的下界）。
    // 连接后使用 versionYear() 得到的真实年份；下面的 parseInt 数值比较
    // 对各年份均成立，
    // 无需按 ">=2022" 之类的封闭档位分支。
    let year = state.connected ? versionYear(state.wwiseVersion) : "2017";
    if (!year) year = "2017";
    const y = parseInt(year, 10);
    let firstVisible = -1;
    Array.prototype.forEach.call(sel.options, function (opt, i) {
      const min = opt.getAttribute("data-wwise-min");
      const max = opt.getAttribute("data-wwise-max");
      let ok = true;
      if (min && y < parseInt(min, 10)) ok = false;
      if (max && y > parseInt(max, 10)) ok = false;
      opt.hidden = !ok;
      opt.disabled = !ok;
      if (ok && firstVisible < 0) firstVisible = i;
    });
    const current = sel.options[sel.selectedIndex];
    if ((!current || current.hidden) && firstVisible >= 0) {
      sel.selectedIndex = firstVisible;
    }
    const wrap = sel.closest(".ui-select");
    if (wrap && wrap._uiSelect) refreshSelectMenu(wrap._uiSelect);
  }

  /* ---------------- Theme ---------------- */
  function applyTheme(t, opts) {
    opts = opts || {};
    state.theme = t;
    let eff = t;
    if (t === "auto") eff = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    const apply = function () {
      document.documentElement.dataset.theme = eff;
      const sel = $("#set-theme");
      if (sel) sel.value = t;
    };
    const reduced = document.body.classList.contains("no-fx")
      || (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    if (opts.animate && !reduced && document.startViewTransition) {
      document.startViewTransition(apply);
    } else if (opts.animate && !reduced) {
      document.documentElement.classList.add("theme-switching");
      apply();
      clearTimeout(applyTheme._tid);
      applyTheme._tid = setTimeout(function () {
        document.documentElement.classList.remove("theme-switching");
      }, 380);
    } else {
      apply();
    }
  }

  /* ---------------- Window controls ---------------- */
  function syncMaxIcon(maximized) {
    document.body.classList.toggle("maximized", !!maximized);
    const maxTip = maximized ? t("restore") : t("maximize");
    $("#tb-max").setAttribute("data-tip", maxTip);
    $("#tb-max").removeAttribute("title");
  }

  function bindWindow() {
    const webMode = isWebMode();
    if (webMode) {
      document.body.classList.add("watt-web-mode");
    }
    $("#tb-min").addEventListener("click", function () {
      apiCall("minimize_window");
    });
    $("#tb-close").addEventListener("click", function () {
      if (webMode) {
        apiCall("close_window").then(function () {
          handleWebServerStopped();
        });
        return;
      }
      apiCall("close_window");
    });
    $("#tb-max").addEventListener("click", function () {
      apiCall("toggle_maximize").then(function (m) {
        if (typeof m === "boolean") syncMaxIcon(m);
      });
    });
    $("#tb-pin").addEventListener("click", function () {
      const btn = $("#tb-pin");
      const on = !btn.classList.contains("active");
      btn.disabled = true;
      apiCall("set_always_on_top", [on]).then(function (actual) {
        btn.disabled = false;
        if (actual !== on) {
          toast(t("tip_error"), "error");
          return;
        }
        btn.classList.toggle("active", on);
        toast(on ? t("always_on_top_enabled") : t("unpinned"), "info");
        btn.setAttribute("data-tip", on ? t("always_on_top_enabled") : t("always_on_top_disabled"));
        btn.removeAttribute("title");
      });
    });
    $("#tb-theme").addEventListener("click", function () {
      applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark", { animate: true });
      persistSettings();
    });
    $("#tb-lang").addEventListener("click", function () {
      setLang(state.lang === "zh" ? "en" : "zh");
    });
    $("#tb-menu").addEventListener("click", function () {
      toggleNav();
    });

    if (webMode) return;

    /* Manual drag: WebView2 frameless windows ignore -webkit-app-region */
    const bar = $("#titlebar");
    let dragging = false;
    let pointerDown = false;

    bar.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      if (e.target.closest(".tb-btn, .conn-pill")) return;
      pointerDown = true;
      apiCall("begin_drag", [e.screenX, e.screenY]).then(function (ok) {
        if (!ok) return; /* maximized or no bridge */
        if (!pointerDown) {
          apiCall("end_drag");
          return;
        }
        dragging = true;
        bar.classList.add("dragging");
        try {
          bar.setPointerCapture(e.pointerId);
        } catch (err) {}
      });
    });
    bar.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      apiCall("drag_to", [e.screenX, e.screenY]);
    });
    const stopDrag = function () {
      pointerDown = false;
      if (!dragging) return;
      dragging = false;
      bar.classList.remove("dragging");
      apiCall("end_drag");
    };
    bar.addEventListener("pointerup", stopDrag);
    bar.addEventListener("pointercancel", stopDrag);
    bar.addEventListener("dblclick", function (e) {
      if (e.target.closest(".tb-btn, .conn-pill")) return;
      apiCall("toggle_maximize").then(function (m) {
        if (typeof m === "boolean") syncMaxIcon(m);
      });
    });

    /* Keep the maximize icon in sync when the window is resized by other means */
    window.addEventListener("resize", function () {
      const max = window.screen.availWidth - window.outerWidth < 8
                && window.screen.availHeight - window.outerHeight < 8;
      syncMaxIcon(max);
    });

    bindResize();
  }

  function bindResize() {
    const frame = $("#resize-frame");
    if (!frame) return;
    let resizing = false;
    let resizeDown = false;
    frame.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      const handle = e.target.closest("[data-edge]");
      if (!handle) return;
      e.preventDefault();
      e.stopPropagation();
      resizeDown = true;
      try {
        handle.setPointerCapture(e.pointerId);
      } catch (err) {}
      apiCall("begin_resize", [handle.dataset.edge, e.screenX, e.screenY]).then(function (ok) {
        if (!ok || !resizeDown) {
          if (ok) apiCall("end_resize");
          try {
            handle.releasePointerCapture(e.pointerId);
          } catch (err) {}
          return;
        }
        resizing = true;
      });
    });
    frame.addEventListener("pointermove", function (e) {
      if (!resizing) return;
      apiCall("resize_to", [e.screenX, e.screenY]);
    });
    const stop = function () {
      resizeDown = false;
      if (!resizing) return;
      resizing = false;
      apiCall("end_resize");
    };
    frame.addEventListener("pointerup", stop);
    frame.addEventListener("pointercancel", stop);
  }

  /* ---------------- Sidebar collapse ---------------- */
  function toggleNav(force) {
    const nav = $("#nav");
    const collapsed = typeof force === "boolean" ? force : !nav.classList.contains("collapsed");
    nav.classList.toggle("collapsed", collapsed);
    try {
      localStorage.setItem("watt.nav.collapsed", collapsed ? "1" : "0");
    } catch (e) {}
  }

  function restoreNav() {
    try {
      if (localStorage.getItem("watt.nav.collapsed") === "1") toggleNav(true);
    } catch (e) {}
  }

  function currentFxMode() {
    if (document.body.classList.contains("no-fx")) return "off";
    if (document.body.classList.contains("fx-simple")) return "simple";
    return "flow";
  }

  function applyFxMode(mode) {
    mode = (mode === "off" || mode === "flow") ? mode : "simple";
    document.body.classList.toggle("no-fx", mode === "off");
    document.body.classList.toggle("fx-simple", mode === "simple");
    document.body.classList.toggle("fx-flow", mode === "flow");
    const sel = $("#set-fx");
    if (sel) {
      sel.value = mode;
      const wrap = sel.closest(".ui-select");
      if (wrap && wrap._uiSelect) refreshSelectMenu(wrap._uiSelect);
    }
    try {
      localStorage.setItem("watt.fxMode", mode);
    } catch (err) {}
  }

  function restoreFx() {
    let mode = "simple";
    try {
      const stored = localStorage.getItem("watt.fxMode");
      if (stored === "off" || stored === "simple" || stored === "flow") mode = stored;
      else if (localStorage.getItem("watt.noFx") === "1") mode = "off";
    } catch (e) {}
    applyFxMode(mode);
  }

  /* ---------------- Settings bindings (visual only) ---------------- */
  function bindSettings() {
    $("#set-theme").addEventListener("change", function (e) {
      applyTheme(e.target.value, { animate: true }); persistSettings();
    });
    $("#set-debug").addEventListener("change", function (e) {
      const on = e.target.checked;
      log("info", t(on ? "debug_enabled" : "debug_disabled"));
      persistSettings();
    });
    document.addEventListener("click", function (e) {
      const link = e.target.closest("[data-open-url]");
      if (!link) return;
      e.preventDefault();
      const url = link.getAttribute("data-open-url");
      if (url) apiCall("open_url", [url]);
    });
    const fxSel = $("#set-fx");
    if (fxSel) fxSel.addEventListener("change", function (e) {
      const prev = currentFxMode();
      applyFxMode(e.target.value);
      if (currentFxMode() !== prev) log("debug", t(`fx_${currentFxMode()}`));
      persistSettings();
    });
    $("#set-delay").addEventListener("input", function (e) {
      $("#set-delay-val").textContent = t("seconds", (e.target.value / 10).toFixed(1));
    });
    $("#set-delay").addEventListener("change", persistSettings);
    $("#set-timeout").addEventListener("input", function (e) {
      $("#set-timeout-val").textContent = t("seconds", e.target.value);
    });
    $("#set-timeout").addEventListener("change", persistSettings);
    $("#notif-master").addEventListener("change", function (e) {
      setReveal($("#notif-extra"), e.target.checked);
      persistNotifications();
    });
    ["#notif-verbose", "#notif-bark", "#notif-wecom", "#notif-webhook", "#bark-server", "#bark-key", "#wecom-url", "#wecom-type", "#webhook-url", "#webhook-body"].forEach(function (sel) {
      const el = $(sel);
      if (!el) return;
      el.addEventListener("change", persistNotifications);
    });
    $$(".notif-test").forEach(function (b) {
      b.addEventListener("click", function () {
        testNotification(b.dataset.ch);
      });
    });
    $("#set-lang").addEventListener("change", function (e) {
      setLang(e.target.value);
    });
    const clearCacheBtn = $("#btn-clear-cache");
    if (clearCacheBtn) clearCacheBtn.addEventListener("click", function () {
      clearCacheBtn.disabled = true;
      apiCall("clear_cache").then(function (res) {
        if (res && res.ok) {
          if (res.usage) {
            state.cacheStats = res.usage;
            renderCacheStats(res.usage);
          } else {
            loadCacheStats();
          }
          const locked = Number(res.skipped_locked) || 0;
          const removed = Number(res.removed_files) || 0;
          if (locked > 0) {
            toast(t("settings_cache_partial", { size: formatCacheBytes(res.freed_bytes), locked: locked }), "warning");
          } else if (removed > 0) {
            toast(t("settings_cache_cleared", { size: formatCacheBytes(res.freed_bytes) }), "success");
          } else {
            toast(t("settings_cache_empty"), "info");
          }
        } else {
          toast((res && res.error) || t("tip_error"), "error");
        }
      }).catch(function () {
        toast(t("tip_error"), "error");
      }).finally(function () {
        clearCacheBtn.disabled = false;
      });
    });
  }

  /* ---------------- Toolbar / log bindings ---------------- */
  function bindToolActions() {
    $("#btn-back-home").addEventListener("click", function () {
      state.toolId = null;
      syncNavActive("home", null);
      showPage("home");
    });
    $("#btn-connect").addEventListener("click", toggleConnect);
    $("#btn-exec").addEventListener("click", executeTool);
    $("#btn-view-result").addEventListener("click", function () {
      if (state.lastToolResult) showToolResultModal(state.lastToolResult, true);
    });
    $("#btn-stop").addEventListener("click", function () {
      apiCall("stop_tool").then(function (res) {
        if (!res || !res.ok) toast((res && res.error) || t("tip_error"), "error");
      });
    });
    $("#btn-tool-help").addEventListener("click", function () {
      const tool = findTool(state.toolId);
      const help = (state.toolMeta && state.toolMeta.help) || (tool && (tool.help || tool.description)) || t("no_help");
      if (tool) toast({ type: "info", title: tool.name, content: help });
    });
    $("#btn-clear-log").addEventListener("click", clearLog);
    $("#btn-save-log").addEventListener("click", function () {
      flushLog();
      const text = $$("#log-body .log-line").map(function (el) {
        return el.textContent;
      }).join("\n");
      apiCall("save_log", [text, "watt-log.txt"]).then(function (res) {
        if (!res || res.cancelled) return;
        if (res.ok) log("info", t("log_saved", res.path));
        else toast(res.error || t("tip_error"), "error");
      });
    });
    $("#btn-import-tool").addEventListener("click", function () {
      apiCall("import_plugin_zip").then(function (res) {
        if (res && res.cancelled) return;
        if (res && res.catalog) {
          state.catalog = normalizeCatalog(res.catalog);
          if (res.plugins) state.pluginCatalog = normalizeCatalog(res.plugins);
          renderNavTools();
          renderHome();
          renderPluginManager();
        }
        toast(res && res.ok ? t("tool_enabled", res.tool_id) : ((res && res.error) || t("import_zip_toast")), res && res.ok ? "success" : "error");
      });
    });
  }

  /* ---------------- Tooltips & custom selects ---------------- */
  let uiTip = null;
  let uiTipTimer = null;
  let uiTipAnchor = null;
  let openSelect = null;
  const SELECT_CARET = '<svg class="ui-select-caret" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M4 6l4 4 4-4"/></svg>';

  function bindTooltips() {
    uiTip = document.createElement("div");
    uiTip.className = "ui-tip";
    uiTip.hidden = true;
    document.body.appendChild(uiTip);
    $$("[title]").forEach(function (el) {
      el.setAttribute("data-tip", el.getAttribute("title"));
      el.removeAttribute("title");
    });

    function hideTip() {
      clearTimeout(uiTipTimer);
      uiTipTimer = null;
      uiTipAnchor = null;
      uiTip.hidden = true;
    }

    function armNativeTitle(el) {
      if (el.hasAttribute("title")) {
        el.setAttribute("data-tip", el.getAttribute("title"));
        el.removeAttribute("title");
      }
    }

    function tipFor(el) {
      armNativeTitle(el);
      return (el.getAttribute("data-tip") || "").trim();
    }

    function allowTip(el, text) {
      if (!text) return false;
      if (el.closest(".ui-select-btn, .ui-select-menu, .ui-tip")) return false;
      const item = el.closest(".nav-item");
      if (item && !navCollapsed()) {
        const label = $(".nav-label", item);
        if (label && (label.textContent || "").trim() === text) return false;
      }
      return true;
    }

    function placeTip(anchor) {
      const r = anchor.getBoundingClientRect();
      uiTip.hidden = false;
      const tw = uiTip.offsetWidth;
      const th = uiTip.offsetHeight;
      let left = r.left + (r.width - tw) / 2;
      left = Math.max(8, Math.min(left, window.innerWidth - tw - 8));
      let top = r.bottom + 8;
      if (top + th > window.innerHeight - 8) top = r.top - th - 8;
      uiTip.style.left = `${left}px`;
      uiTip.style.top = `${Math.max(8, top)}px`;
    }

    function showTip(el) {
      const text = tipFor(el);
      if (!allowTip(el, text)) return;
      uiTip.textContent = text;
      uiTipAnchor = el;
      placeTip(el);
    }

    document.addEventListener("mouseover", function (e) {
      const el = e.target.closest("[title], [data-tip]");
      if (!el || el === uiTipAnchor) return;
      armNativeTitle(el);
      const text = (el.getAttribute("data-tip") || "").trim();
      if (!allowTip(el, text)) {
        hideTip(); return;
      }
      clearTimeout(uiTipTimer);
      uiTipTimer = setTimeout(function () {
        showTip(el);
      }, 280);
    });
    document.addEventListener("mouseout", function (e) {
      const el = e.target.closest("[title], [data-tip]");
      if (!el) return;
      const to = e.relatedTarget;
      if (to && el.contains(to)) return;
      hideTip();
    });
    document.addEventListener("focusin", function (e) {
      const el = e.target.closest("[title], [data-tip]");
      if (el) showTip(el);
    });
    document.addEventListener("focusout", hideTip);
    document.addEventListener("scroll", hideTip, true);
    window.addEventListener("blur", hideTip);
  }

  function closeSelect() {
    if (!openSelect) return;
    openSelect.wrap.classList.remove("open");
    openSelect.menu.hidden = true;
    if (openSelect.menu.parentNode === document.body) {
      openSelect.wrap.appendChild(openSelect.menu);
    }
    openSelect.menu.style.top = "";
    openSelect.menu.style.left = "";
    openSelect.menu.style.width = "";
    openSelect = null;
  }

  function refreshSelectMenu(ui) {
    if (!ui) return;
    const sel = ui.sel;
    const label = $(".ui-select-label", ui.btn);
    const opt = sel.options[sel.selectedIndex];
    if (label) label.textContent = opt ? opt.textContent : "";
    ui.menu.innerHTML = "";
    Array.prototype.forEach.call(sel.options, function (o, i) {
      if (o.hidden) return;
      const item = document.createElement("button");
      item.type = "button";
      item.className = `ui-select-option${i === sel.selectedIndex ? " selected" : ""}`;
      item.setAttribute("role", "option");
      item.textContent = o.textContent;
      item.disabled = !!o.disabled;
      item.addEventListener("click", function (e) {
        e.preventDefault();
        e.stopPropagation();
        sel.selectedIndex = i;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        refreshSelectMenu(ui);
        closeSelect();
      });
      ui.menu.appendChild(item);
    });
  }

  function openSelectMenu(ui) {
    closeSelect();
    refreshSelectMenu(ui);
    document.body.appendChild(ui.menu);
    ui.wrap.classList.add("open");
    ui.menu.hidden = false;
    const r = ui.btn.getBoundingClientRect();
    ui.menu.style.position = "fixed";
    ui.menu.style.left = `${r.left}px`;
    ui.menu.style.width = `${Math.max(r.width, 120)}px`;
    const h = ui.menu.offsetHeight;
    const below = window.innerHeight - r.bottom - 8;
    if (below < h && r.top > below) {
      ui.menu.style.top = `${Math.max(8, r.top - h - 4)}px`;
    } else {
      ui.menu.style.top = `${r.bottom + 4}px`;
    }
    openSelect = ui;
    const selected = $(".ui-select-option.selected", ui.menu);
    if (selected) selected.scrollIntoView({ block: "nearest" });
  }

  function enhanceSelect(sel) {
    if (!sel || sel.classList.contains("ui-select-native") || sel.closest(".ui-select")) return;
    const wrap = document.createElement("div");
    wrap.className = "ui-select";
    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(sel);
    sel.classList.add("ui-select-native");
    sel.tabIndex = -1;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ui-select-btn";
    btn.innerHTML = `<span class="ui-select-label"></span>${SELECT_CARET}`;
    wrap.appendChild(btn);
    const menu = document.createElement("div");
    menu.className = "ui-select-menu";
    menu.hidden = true;
    wrap.appendChild(menu);
    const ui = { sel: sel, btn: btn, menu: menu, wrap: wrap };
    wrap._uiSelect = ui;
    refreshSelectMenu(ui);
    sel.addEventListener("change", function () {
      refreshSelectMenu(ui);
    });
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (sel.disabled || wrap.classList.contains("is-locked") || btn.disabled) return;
      if (openSelect && openSelect.wrap === wrap) closeSelect();
      else openSelectMenu(ui);
    });
  }

  function enhanceSelects(root) {
    $$("select", root || document).forEach(enhanceSelect);
  }

  function refreshSelects() {
    enhanceSelects();
    $$(".ui-select").forEach(function (wrap) {
      if (wrap._uiSelect) refreshSelectMenu(wrap._uiSelect);
    });
  }

  document.addEventListener("click", function (e) {
    if (openSelect && !e.target.closest(".ui-select-menu, .ui-select-btn")) closeSelect();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeSelect();
  });
  document.addEventListener("scroll", function (e) {
    if (openSelect && !e.target.closest(".ui-select-menu")) closeSelect();
  }, true);
  window.addEventListener("resize", closeSelect);

  /* ---------------- Boot ---------------- */
  let bootStarted = false;
  function onToolResult(payload) {
    const data = normalizeToolResult(payload || {});
    if (!data) return;
    if (data.tool_id === "smart_reference_copy" && data.wizard_choices) offerWizardChoices(data);
    state.lastToolResult = data;
    updateViewResultBtn();
    /* can_fix scans are confirmed by the worker dialog; auto-open only on the owning tool page. */
    if (!data.can_fix && state.page === "tool" && (!data.tool_id || data.tool_id === state.toolId)) {
      showToolResultModal(data, false);
    }
  }

  function onFilesDropped(payload) {
    if (state.toolId === "smart_reference_copy") addWizardFiles($("#tool-ui-host"), payload);
    if (state.toolId === "event_audio_query") addAudioFiles($("#tool-ui-host"), payload);
    if (state.toolId === "file_drop_detect") {
      const dropped = asPathList(payload).filter(isAbsPath);
      if (dropped.length) confirmDroppedPaths(dropped);
    }
  }

  function onAudioQueryInputs(payload) {
    if (state.toolId !== "file_drop_detect" || !payload) return;
    const link = $("#tool-ui-host [data-audio-nav]");
    const bank = $("#drop-file-path");
    const project = $("#tool-ui-host [data-param='project_file']");
    const inputs = coerceList(payload.inputs);
    if (!link || !bank || !project || !inputs.length) return;
    if (payload.bank_file !== bank.value || payload.project_file !== project.value.trim()) return;
    link.audioSeed = { inputs: inputs, project_file: payload.project_file, bank_file: payload.bank_file };
    link.textContent = t("audio_query_related", inputs.length);
  }

  function onConnectionLost() {
    state.connecting = false;
    state._connectPromise = null;
    state.referenceScanned = false;
    state.referenceScanPayload = null;
    state.propertyCompare = null;
    applyConnection({});
    toast({ type: "warning", title: t("waapi_connection_lost"), content: t("waapi_connection_lost_detail") });
  }

  function propertySnapshot(payload) {
    if (!payload) return null;
    const properties = payload.properties || {};
    const references = payload.references || {};
    if (!payload.name && !Object.keys(properties).length && !Object.keys(references).length) return null;
    return {
      name: payload.name || "",
      source_name: payload.source_name || "",
      source_type: payload.source_type || "",
      source_id: payload.source_id || "",
      source_path: payload.source_path || "",
      properties: properties,
      references: references,
      created_at: payload.created_at || ""
    };
  }

  function onPropertySnapshot(payload) {
    if (payload && Array.isArray(payload.saved_snapshots)) state.savedSnapshots = payload.saved_snapshots;
    const snap = propertySnapshot(payload);
    state.snapshot = snap;
    state.propertyCompare = null;
    const nameInput = $("#prop-snapshot-name");
    if (nameInput && snap && snap.name) nameInput.value = snap.name;
    renderPropertyTree($("#tool-ui-host"), snap);
  }

  function onAssetDiffResults(payload) {
    const result = payload && typeof payload === "object" ? payload : {};
    state.assetDiffRows = Array.isArray(result.rows) ? result.rows : (Array.isArray(payload) ? payload : []);
    state.assetDiffScanned = true;
    if (result.message) {
      const resultStatus = $("#asset-diff-status");
      if (resultStatus) resultStatus.textContent = result.message;
    }
    if (state.toolId === "p4_asset_diff") renderAssetDiffTable($("#tool-ui-host"), state.assetDiffRows);
  }

  function onAssetDiffStatus(payload) {
    const statusEl = $("#asset-diff-status");
    const statusText = typeof payload === "string" ? payload : (payload && payload.message) || "";
    if (statusEl) statusEl.textContent = statusText;
    syncAssetDiffEmptyState();
  }

  function createShellEventHandler() {
    const events = new Map([
      ["tool_done", function (payload) {
        finishToolRun(payload || {});
        maybeShowPendingToolResult();
      }],
      ["tool_result", onToolResult],
      ["toast", function (payload) {
        toast(payload || {});
      }],
      ["pos-preview-pos", function (payload) {
        if (typeof state.posPosHandler === "function") state.posPosHandler(payload);
      }],
      ["files_dropped", onFilesDropped],
      ["audio_query_inputs", onAudioQueryInputs],
      ["wwise_connection", function (payload) {
        applyConnection(payload && typeof payload === "object" ? payload : {});
      }],
      ["connection_lost", onConnectionLost],
      ["property_snapshot", onPropertySnapshot],
      ["property_compare", function (payload) {
        state.propertyCompare = payload || {};
        renderPropertyTree($("#tool-ui-host"), state.snapshot);
      }],
      ["reference_scan", function (payload) {
        renderReferenceCopyTables($("#tool-ui-host"), payload);
      }],
      ["reference_path", function (payload) {
        fillParentPathFromSelection($("#tool-ui-host"), payload);
      }],
      ["asset_diff_history", function (payload) {
        applyAssetHistory($("#tool-ui-host"), payload);
      }],
      ["asset_diff_results", onAssetDiffResults],
      ["asset_diff_status", onAssetDiffStatus],
      ["asset_diff_fields", function (payload) {
        applyAssetDiffFields($("#tool-ui-host"), payload && typeof payload === "object" ? payload : {});
      }],
      ["bank_inspect", function (payload) {
        renderBankInspect(payload && typeof payload === "object" ? payload : {});
      }]
    ]);
    return function wattOnEvent(name, payload) {
      if (typeof name !== "string") return;
      if (name.indexOf("platform_") === 0) {
        handlePlatformEvent(name, payload);
        return;
      }
      if (/^asset_diff_(results|status|fields)$/.test(name) && !assetDiffIsCurrent(state.assetDiffRequestEpoch)) return;
      const handle = events.get(name);
      if (handle) handle(payload);
    };
  }

  function boot() {
    if (bootStarted) return;
    bootStarted = true;
    restoreLang();
    bindNav();
    bindWindow();
    bindSettings();
    bindToolActions();
    bindHistory();
    bindConnPopover();
    bindTooltips();
    enhanceSelects();
    restoreNav();
    restoreFx();
    applyTheme("dark");
    const resultOverlay = $("#result-overlay");
    if (resultOverlay) {
      resultOverlay.addEventListener("click", function (e) {
        if (e.target === resultOverlay) closeToolResultModal();
      });
    }
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      if (resultOverlay && !resultOverlay.hasAttribute("hidden")) {
        e.stopPropagation();
        closeToolResultModal();
      }
    });
    try {
      document.addEventListener("drop", function (e) {
        if (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
        if (window.chrome && window.chrome.webview && window.chrome.webview.postMessageWithAdditionalObjects) {
          window.chrome.webview.postMessageWithAdditionalObjects("FilesDropped", e.dataTransfer.files);
        }
      }, true);
    } catch (err) {}

    window.wattOnLog = function (message) {
      log("", String(message || ""));
    };
    window.wattOnProgress = function (current, total) {
      updateProgress(current, total);
    };
    window.wattOnDialog = showDialog;
    window.wattOnEvent = createShellEventHandler();

    loadI18nAndCatalog().then(function () {
      applyI18n();
      if (isWebMode()) {
        connectWebEventStream();
      }
      renderNavTools();
      renderHome();
      renderPluginManager();
      bindUpdates();
    });
  }

  function loadCatalogOverHttp(lang) {
    lang = lang || state.lang || "zh";
    const j = function (url) {
      return fetch(url).then(function (r) {
        return r.ok ? r.json() : {};
      }).catch(function () {
        return {};
      });
    };
    const ICONS = {
      check_concurrency: "concurrency", check_bus: "bus", export_list: "export",
      sound_position_preview: "pospreview", add_note: "note", check_loudness: "meter",
      auto_group_sfx: "group", check_streaming: "stream", clean_redundant: "trash",
      file_drop_detect: "target", property_copy: "propcopy", check_volume: "fader",
      smart_review_suite: "review", smart_reference_copy: "refcopy",
      check_empty_structures: "empty_box", find_bank: "bank", check_mono: "speaker",
      check_positioning: "axes3d", platform_unrandomize: "unrandom", scan_unreferenced: "scanwav",
      p4_asset_diff: "git-compare"
    };
    return Promise.all([j("/tools/display_config.json"), j(`/i18n/${lang}/categories.json`)]).then(function (res) {
      const cfg = res[0], labels = res[1];
      const hidden = cfg.hidden_tools || [];
      const mapping = cfg.tool_categories || {};
      const orders = cfg.tool_orders || {};
      const catIds = Object.keys(cfg.categories || {}).sort(function (a, b) {
        return (cfg.categories[a].order || 100) - (cfg.categories[b].order || 100);
      });
      return Promise.all(catIds.map(function (cid) {
        const tids = Object.keys(mapping).filter(function (t) {
          return mapping[t] === cid && hidden.indexOf(t) < 0;
        });
        tids.sort(function (a, b) {
          return (orders[a] || 999) - (orders[b] || 999);
        });
        return Promise.all(tids.map(function (tid) {
          return j(`/tools/${tid}/i18n/${lang}.json`).then(function (pack) {
            return {
              id: tid,
              name: pack[`tool.${tid}.name`] || tid,
              description: pack[`tool.${tid}.desc`] || "",
              icon: ICONS[tid] ? `/tools/${tid}/resources/icons/${ICONS[tid]}.svg` : ""
            };
          });
        })).then(function (tools) {
          return { id: cid, name: labels[cfg.categories[cid].display_name] || cid, tools: tools };
        });
      })).then(function (cats) {
        return cats.filter(function (c) {
          return c.tools.length;
        });
      });
    }).catch(function () {
      return fallbackCatalog();
    });
  }

  function normalizeCatalog(cats) {
    return (cats || []).map(function (c) {
      return {
        id: c.id,
        name: c.name || c.id,
        tools: (c.tools || []).map(function (t) {
          return {
            id: t.id || t.tool_id,
            name: t.name || t.id || t.tool_id,
            description: t.description || "",
            icon: t.icon || "",
            enabled: t.enabled !== false,
            hide_execute: !!t.hide_execute,
            hide_log: !!t.hide_log,
            show_auto_fix: t.show_auto_fix !== false,
            requires_wwise: t.requires_wwise !== false,
            prefers_wwise: !!t.prefers_wwise,
            offline_execute_modes: Array.isArray(t.offline_execute_modes) ? t.offline_execute_modes : [],
            help: t.help || t.description || "",
            uses: coerceUses(t.uses).length ? coerceUses(t.uses) : coerceUses(t.uses_csv),
          };
        })
      };
    }).filter(function (c) {
      return c.tools.length;
    });
  }

  /* Offline fallback so the page still renders when opened without pywebview */
  function fallbackCatalog() {
    return [];
  }

  function tryBoot() {
    if (bootStarted) return;
    if ((window.pywebview && window.pywebview.api) || isWebMode()) boot();
  }
  window.addEventListener("pywebviewready", tryBoot);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", tryBoot);
  else tryBoot();
  setTimeout(tryBoot, 0);
  setTimeout(function () {
    if (!bootStarted) boot();
  }, 800);
}());
