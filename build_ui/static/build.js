(function () {
  "use strict";

  function $(sel, root) {
    return (root || document).querySelector(sel);
  }

  function $$(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }

  let running = false;
  let saveTimer = null;
  let mode = "installer";

  const TIP_ICONS = {
    info: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="5.5"/><path d="M8 7.2V11M8 5.2h.01"/></svg>',
    success: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3.5 8.5l3 3 6-6"/></svg>',
    warning: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M8 2.5L14 13H2L8 2.5z"/><path d="M8 6.5V9M8 11h.01"/></svg>',
    error: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="5.5"/><path d="M5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4"/></svg>'
  };
  const TIP_CLOSE = '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 3l6 6M9 3l-6 6"/></svg>';

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  function apiCall(name, args) {
    const bridge = api();
    if (!bridge || typeof bridge[name] !== "function") return Promise.resolve(null);
    try {
      const result = args && args.length ? bridge[name].apply(bridge, args) : bridge[name]();
      return Promise.resolve(result);
    } catch (err) {
      return Promise.reject(err);
    }
  }

  function toast(title, type, content) {
    const host = $("#tips");
    if (!host) return;
    const kind = type || "info";
    const el = document.createElement("div");
    el.className = `tip tip-${kind}`;
    el.innerHTML = `<div class="tip-surface">`
        + `<span class="tip-icon">${TIP_ICONS[kind] || TIP_ICONS.info}</span>`
        + `<div class="tip-body">${
          title ? '<div class="tip-title"></div>' : ""
        }${content ? '<div class="tip-content"></div>' : ""
        }</div>`
        + `<button type="button" class="tip-close">${TIP_CLOSE}</button>`
      + `</div>`;
    if (title) el.querySelector(".tip-title").textContent = title;
    if (content) el.querySelector(".tip-content").textContent = content;
    host.appendChild(el);
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        el.classList.add("show");
      });
    });
    el.querySelector(".tip-close").addEventListener("click", function () {
      dismissTip(el);
    });
    setTimeout(function () {
      dismissTip(el);
    }, kind === "error" ? 8000 : 4200);
  }

  function dismissTip(el) {
    if (!el || el.classList.contains("hide")) return;
    el.classList.add("hide");
    setTimeout(function () {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, 240);
  }

  function collectConfig() {
    return {
      build_mode: mode,
      custom_version: $("#custom-version").value.trim(),
      build_path: $("#build-path").value.trim(),
      output_path: $("#output-path").value.trim(),
      clean_build: $("#clean-cb").checked,
      verify_build: $("#verify-cb").checked,
      generate_report: $("#report-cb").checked,
      keep_history: Number($("#keep-history").value) || 10,
      inno_setup_path: $("#inno-path").value.trim()
    };
  }

  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(function () {
      apiCall("save_config", [collectConfig()]).then(function (state) {
        if (!state) return;
        const preview = state.preview || {};
        $("#output-preview").textContent = preview.filename ? `将生成 ${preview.filename}${preview.mode === "installer" ? " 和 ZIP" : ""}` : "—";
        paintPathHint("#build-path-status", state.build_path_status);
        paintPathHint("#output-path-status", state.output_path_status);
        paintInno(state.inno);
      });
    }, 280);
  }

  function setBusy(on) {
    running = !!on;
    document.querySelector(".build-page").classList.toggle("is-busy", running);
    $("#btn-build").disabled = running;
    $("#btn-stop").disabled = !running;
    const pill = $("#build-pill");
    pill.className = `build-pill ${running ? "running" : "idle"}`;
    pill.textContent = running ? "构建中" : "就绪";
    const progress = $("#log-progress");
    progress.classList.toggle("hidden", !running);
    if (running) {
      $("#log-progress-fill").style.width = "0%";
      $("#log-progress-fill").className = "";
      $("#log-progress-label").textContent = "0%";
    }
  }

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme === "light" ? "light" : "dark";
    try {
      localStorage.setItem("watt.build.theme", document.documentElement.dataset.theme);
    } catch (err) {}
  }

  function restoreTheme() {
    let saved = "dark";
    try {
      saved = localStorage.getItem("watt.build.theme") || "dark";
    } catch (err) {}
    applyTheme(saved);
  }

  function syncMaxIcon(maximized) {
    document.body.classList.toggle("maximized", !!maximized);
  }

  function bindWindow() {
    $("#tb-min").addEventListener("click", function () {
      apiCall("minimize_window");
    });
    $("#tb-close").addEventListener("click", function () {
      apiCall("close_window");
    });
    $("#tb-max").addEventListener("click", function () {
      apiCall("toggle_maximize").then(function (m) {
        if (typeof m === "boolean") syncMaxIcon(m);
      });
    });
    $("#tb-theme").addEventListener("click", function () {
      applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
    });

    const bar = $("#titlebar");
    let dragging = false;
    bar.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      if (e.target.closest(".tb-btn")) return;
      apiCall("begin_drag", [e.screenX, e.screenY]).then(function (ok) {
        if (!ok) return;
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
      if (!dragging) return;
      dragging = false;
      bar.classList.remove("dragging");
      apiCall("end_drag");
    };
    bar.addEventListener("pointerup", stopDrag);
    bar.addEventListener("pointercancel", stopDrag);
    bar.addEventListener("dblclick", function (e) {
      if (e.target.closest(".tb-btn")) return;
      apiCall("toggle_maximize").then(function (m) {
        if (typeof m === "boolean") syncMaxIcon(m);
      });
    });

    const frame = $("#resize-frame");
    let resizing = false;
    frame.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      const handle = e.target.closest("[data-edge]");
      if (!handle) return;
      e.preventDefault();
      apiCall("begin_resize", [handle.dataset.edge, e.screenX, e.screenY]).then(function (ok) {
        resizing = !!ok;
        if (ok) {
          try {
            handle.setPointerCapture(e.pointerId);
          } catch (err) {}
        }
      });
    });
    frame.addEventListener("pointermove", function (e) {
      if (!resizing) return;
      apiCall("resize_to", [e.screenX, e.screenY]);
    });
    const stopResize = function () {
      if (!resizing) return;
      resizing = false;
      apiCall("end_resize");
    };
    frame.addEventListener("pointerup", stopResize);
    frame.addEventListener("pointercancel", stopResize);
  }

  function setMode(next, persist) {
    mode = ["zip", "portable"].includes(next) ? next : "installer";
    $$(".mode-card").forEach(function (card) {
      card.classList.toggle("active", card.dataset.mode === mode);
    });
    const inno = $("#inno-status");
    inno.hidden = mode !== "installer";
    if (persist) scheduleSave();
  }

  function applyState(state) {
    if (!state || !state.config) return;
    const cfg = state.config;
    $("#custom-version").value = cfg.custom_version || "";
    $("#build-path").value = cfg.build_path || "";
    $("#output-path").value = cfg.output_path || "";
    $("#clean-cb").checked = !!cfg.clean_build;
    $("#verify-cb").checked = !!cfg.verify_build;
    $("#report-cb").checked = !!cfg.generate_report;
    $("#keep-history").value = cfg.keep_history || 10;
    $("#inno-path").value = cfg.inno_setup_path || "";
    setMode(cfg.build_mode || "installer", false);

    const preview = state.preview || {};
    $("#output-preview").textContent = preview.filename
      ? `将生成 ${preview.filename}${preview.mode === "installer" ? " 和 ZIP" : ""}`
      : "—";

    paintPathHint("#build-path-status", state.build_path_status);
    paintPathHint("#output-path-status", state.output_path_status);
    paintInno(state.inno);
    paintHistory(state.history || []);
    if (typeof state.running === "boolean" && state.running !== running) {
      setBusy(state.running);
    }
  }

  function paintPathHint(sel, status) {
    const el = $(sel);
    if (!el || !status) return;
    el.textContent = status.message || "";
    el.className = `hint ${status.kind === "missing" && !status.ok ? "err" : status.kind === "missing" ? "warn" : status.kind === "ok" ? "ok" : ""}`;
  }

  function paintInno(inno) {
    const el = $("#inno-status");
    if (!el) return;
    if (!inno || !inno.found) {
      el.className = "inno-status err";
      el.innerHTML = '未找到 Inno Setup。请安装 <a href="https://jrsoftware.org/isdl.php" data-open-url>Inno Setup 6</a>，或在高级选项中指定 iscc.exe。';
    } else {
      el.className = "inno-status ok";
      el.textContent = `已找到 Inno Setup: ${inno.path}`;
    }
  }

  function paintHistory(rows) {
    const host = $("#history-list");
    host.innerHTML = "";
    if (!rows.length) {
      host.innerHTML = '<div class="history-empty">暂无构建记录</div>';
      return;
    }
    rows.forEach(function (row) {
      const item = document.createElement("div");
      item.className = `history-row ${row.success ? "ok" : "err"}`;
      const stamp = String(row.timestamp || "").replace("T", " ").slice(0, 19);
      item.innerHTML = `<span class="mark">${row.success ? "✓" : "✗"}</span>`
        + `<span class="meta"></span>`
        + `<span class="elapsed"></span>`;
      item.querySelector(".meta").textContent = `${stamp}  ${row.version || ""}`;
      item.querySelector(".elapsed").textContent = row.elapsed || "";
      host.appendChild(item);
    });
  }

  function appendLog(level, message) {
    const body = $("#log-body");
    const empty = $(".log-empty", body);
    if (empty) empty.remove();
    let cls = "info";
    if (level === "error") cls = "err";
    else if (level === "warning") cls = "warn";
    else if (level === "debug") cls = "debug";
    else if (/✓/.test(message) || /成功/.test(message)) cls = "ok";
    const line = document.createElement("div");
    line.className = `log-line ${cls}`;
    line.textContent = message;
    body.appendChild(line);
    body.scrollTop = body.scrollHeight;
  }

  function setProgress(value, done) {
    const fill = $("#log-progress-fill");
    const label = $("#log-progress-label");
    const pct = Math.max(0, Math.min(100, Number(value) || 0));
    fill.style.width = `${pct}%`;
    label.textContent = `${pct}%`;
    $("#log-progress").classList.remove("hidden");
    if (done === true) fill.className = "ok";
    else if (done === false) fill.className = "err";
  }

  function bindForm() {
    $$(".mode-card").forEach(function (card) {
      card.addEventListener("click", function () {
        setMode(card.dataset.mode, true);
      });
    });
    ["custom-version", "build-path", "output-path", "keep-history", "inno-path"].forEach(function (id) {
      $(`#${id}`).addEventListener("input", scheduleSave);
    });
    ["clean-cb", "verify-cb", "report-cb"].forEach(function (id) {
      $(`#${id}`).addEventListener("change", scheduleSave);
    });
    $("#browse-build").addEventListener("click", function () {
      apiCall("pick_directory", ["build"]).then(function (path) {
        if (path) {
          $("#build-path").value = path; scheduleSave();
        }
      });
    });
    $("#browse-output").addEventListener("click", function () {
      apiCall("pick_directory", ["output"]).then(function (path) {
        if (path) {
          $("#output-path").value = path; scheduleSave();
        }
      });
    });
    $("#browse-inno").addEventListener("click", function () {
      apiCall("pick_inno_exe").then(function (path) {
        if (path) {
          $("#inno-path").value = path; scheduleSave();
        }
      });
    });
    $("#open-output").addEventListener("click", function () {
      apiCall("open_output").then(function (res) {
        if (res && !res.ok) toast(res.error || "无法打开目录", "warning");
      });
    });
    $("#btn-build").addEventListener("click", function () {
      if (running) return;
      $("#log-body").innerHTML = "";
      setBusy(true);
      apiCall("start_build", [collectConfig()]).then(function (res) {
        if (res && res.ok === false) {
          setBusy(false);
          toast(res.error || "无法开始构建", "error");
        }
      });
    });
    $("#btn-stop").addEventListener("click", function () {
      apiCall("stop_build");
    });
    $("#btn-clear-log").addEventListener("click", function () {
      $("#log-body").innerHTML = '<span class="log-empty">暂无日志</span>';
    });
    $("#btn-save-log").addEventListener("click", function () {
      apiCall("export_log").then(function (res) {
        if (res && res.ok) toast("日志已导出", "success", res.path);
        else if (res && !res.cancelled) toast(res.error || "导出失败", "error");
      });
    });
    $("#btn-help").addEventListener("click", openHelp);
    $("#help-close").addEventListener("click", closeHelp);
    $("#help-overlay").addEventListener("click", function (e) {
      if (e.target === $("#help-overlay")) closeHelp();
    });
    document.addEventListener("click", function (e) {
      const link = e.target.closest("[data-open-url]");
      if (!link) return;
      e.preventDefault();
      apiCall("open_url", [link.getAttribute("href") || link.getAttribute("data-open-url")]);
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") closeHelp();
    });
  }

  function openHelp() {
    apiCall("get_help").then(function (html) {
      $("#help-body").innerHTML = html || "";
      $("#help-overlay").hidden = false;
    });
  }

  function closeHelp() {
    $("#help-overlay").hidden = true;
  }

  window.wattOnBuildLog = function (payload) {
    if (!payload) return;
    appendLog(payload.level || "info", payload.message || "");
  };
  window.wattOnBuildProgress = function (value) {
    setProgress(value);
  };
  window.wattOnBuildDone = function (payload) {
    setBusy(false);
    const ok = !!(payload && payload.success);
    setProgress(100, ok);
    const pill = $("#build-pill");
    pill.className = `build-pill ${ok ? "ok" : "err"}`;
    pill.textContent = ok ? "成功" : "失败";
    const title = ok ? "构建成功" : "构建失败";
    const detail = ((payload && payload.message) || "") + (payload && payload.elapsed ? `\n耗时: ${payload.elapsed}` : "");
    toast(title, ok ? "success" : "error", detail);
    apiCall("get_state").then(applyState);
  };

  function boot() {
    restoreTheme();
    bindWindow();
    bindForm();
    apiCall("is_maximized").then(function (m) {
      if (typeof m === "boolean") syncMaxIcon(m);
    });
    apiCall("get_state").then(applyState);
  }

  if (window.pywebview && window.pywebview.api) boot();
  else window.addEventListener("pywebviewready", boot);
}());
