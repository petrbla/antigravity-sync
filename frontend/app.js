/* Antigravity Sync – vícejazyčný interaktivní frontend (i18n: cs, en + auto-rozšíření) */
(function () {
  "use strict";

  let sessionToken = window.__SYNC_TOKEN__ || "";

  const state = {
    bootstrapped: false,
    lang: localStorage.getItem("agysync-lang") || "cs",
    languages: [],
    locales: {},
    cryptoBackend: "AES-256-GCM",
    lastGitStatus: null,
    lastCloudStatus: null,
    machine: null,
    inventory: { categories: [], items: [] },
    settings: null,
    backups: [],
    autosync: null,
    selectedIds: new Set(),
    collapsedCategories: new Set(["conversations"]),
    showAllConversations: false,
    searchQuery: "",
    surfaceFilter: "all",
    activeTransport: "git",
    importContext: null,
    importSelected: new Set(),
    pickedFile: null,
  };

  let autoSaveTimer = null;
  function scheduleAutoSave() {
    if (!state.bootstrapped) return;
    if (autoSaveTimer) clearTimeout(autoSaveTimer);
    autoSaveTimer = setTimeout(() => {
      saveCurrentTransportSettings().catch(() => {});
    }, 250);
  }

  // ---------- i18n překladový motor ----------
  function t(key, vars = {}) {
    const dict = state.locales[state.lang] || {};
    const fallbackEn = state.locales.en || {};
    const fallbackCs = state.locales.cs || {};
    let str = dict[key] ?? fallbackEn[key] ?? fallbackCs[key] ?? key;
    if (typeof str !== "string") return key;
    return str.replace(/\{([a-zA-Z0-9_]+)\}/g, (_, name) =>
      vars[name] !== undefined ? String(vars[name]) : `{${name}}`
    );
  }

  function currentDateLocale() {
    const meta = (state.locales[state.lang] && state.locales[state.lang]._meta) || {};
    return meta.dateLocale || (state.lang === "en" ? "en-US" : "cs-CZ");
  }

  function populateLanguageSelector() {
    const sel = $("#lang-select");
    if (!sel || !state.languages.length) return;
    sel.innerHTML = state.languages
      .map((l) => `<option value="${escHtml(l.code)}">${escHtml(l.flag)} ${escHtml(l.label)}</option>`)
      .join("");
    if (state.locales[state.lang]) {
      sel.value = state.lang;
    } else if (state.languages[0]) {
      state.lang = state.languages[0].code;
      sel.value = state.lang;
    }
  }

  function applyStaticTranslations() {
    document.documentElement.lang = state.lang;
    document.title = t("app.title");

    $$("[data-i18n]").forEach((el) => {
      const k = el.dataset.i18n;
      if (k) el.textContent = t(k);
    });
    $$("[data-i18n-html]").forEach((el) => {
      const k = el.dataset.i18nHtml;
      if (k) el.innerHTML = t(k);
    });
    $$("[data-i18n-placeholder]").forEach((el) => {
      const k = el.dataset.i18nPlaceholder;
      if (k) el.placeholder = t(k);
    });
    $$("[data-i18n-title]").forEach((el) => {
      const k = el.dataset.i18nTitle;
      if (k) el.title = t(k);
    });

    const pkgInfo = $("#pkg-info-box");
    if (pkgInfo) {
      pkgInfo.innerHTML = t("pkg.infoHtml", { backend: escHtml(state.cryptoBackend) });
    }
  }

  async function setLanguage(langCode, persist = true) {
    if (!state.locales[langCode]) return;
    state.lang = langCode;
    localStorage.setItem("agysync-lang", langCode);
    const sel = $("#lang-select");
    if (sel) sel.value = langCode;

    applyStaticTranslations();
    renderHeader();
    renderCategories();
    renderGitStatusCard(state.lastGitStatus);
    renderCloudStatusCard(state.lastCloudStatus);
    renderCloudSuggestions();
    renderAutosyncView(false);
    renderSettingsView();
    renderBackups();
    if (state.importContext && !$("#import-modal").classList.contains("hidden")) {
      refreshImportModalLanguage();
    }

    if (persist && state.bootstrapped) {
      const res = await apiPost("/api/settings", { language: langCode });
      if (res.ok) state.settings = res.settings;
    }
  }

  // Lokalizace názvů a popisů standardních položek podle ID / kind / meta
  function localizeItem(it) {
    const id = it.id || "";
    const meta = it.meta || {};
    let name = it.name;
    let desc = it.description;

    const exactMap = {
      "core:rule:AGENTS.md": ["item.ruleAgents", null],
      "core:rule:GEMINI.md": ["item.ruleGemini", null],
      "core:legacy_rule:GEMINI.md": ["item.legacyRuleGemini", null],
      "core:file:skills.json": ["item.skillsJson", "item.skillsJsonDesc"],
      "core:file:plugins.json": ["item.pluginsJson", "item.pluginsJsonDesc"],
      "core:file:hooks.json": ["item.hooksJson", "item.hooksJsonDesc"],
      "desktop:file:mcp_oauth_tokens.json": ["item.oauthTokens", "item.oauthTokensDesc"],
      "ide:file:settings.json": ["item.ideSettings", "item.ideSettingsDesc"],
      "ide:file:keybindings.json": ["item.ideKeybindings", "item.ideKeybindingsDesc"],
      "ide:file:tasks.json": ["item.ideTasks", "item.ideTasksDesc"],
      "ide:file:syncLocalSettings.json": ["item.ideSyncLocal", "item.ideSyncLocalDesc"],
      "ide:file:argv.json": ["item.ideArgv", "item.ideArgvDesc"],
      "cli:file:settings.json": ["item.cliSettings", "item.cliSettingsDesc"],
      "cli:file:keybindings.json": ["item.cliKeybindings", "item.cliKeybindingsDesc"],
      "cli:file:history.jsonl": ["item.cliHistory", "item.cliHistoryDesc"],
      "desktop:dir:global_workflows": ["item.globalWorkflows", null],
    };

    if (exactMap[id]) {
      const [nKey, dKey] = exactMap[id];
      if (nKey) name = t(nKey);
      if (dKey) desc = t(dKey);
    } else if (id === "core:config:portable") {
      name = t("item.configPortable");
      desc = t("item.configPortableDesc", { keys: (meta.keys || []).join(", ") });
    } else if (id === "ide:dir:snippets") {
      name = t("item.ideSnippets");
      desc = t("item.ideSnippetsDesc", { count: meta.file_count || 0 });
    } else if (it.kind === "ide_extension") {
      desc = t("item.ideExtDesc", {
        version: meta.version || "",
        publisher: meta.publisher || "",
      });
    } else if (it.kind === "mcp_server") {
      const originLabel = it.surface === "desktop" ? t("item.mcpOriginDesktop") : t("item.mcpOriginCore");
      name = `${meta.server_name || it.name} (${originLabel})`;
      desc = t("item.mcpDesc", {
        transport: meta.transport || "MCP",
        endpoint: String(meta.endpoint || "").slice(0, 90),
      });
    } else if (id.startsWith("core:project:")) {
      desc = t("item.projectDesc", { file: meta.filename || "" });
    } else if (it.kind === "conversation") {
      const cid = meta.conversation_id || "";
      if (it.name && it.name.startsWith("Konverzace ")) {
        name = t("item.convFallbackTitle", { shortId: cid.slice(0, 8) });
      }
      const surf = t(`surface.${it.surface}`);
      const bits = [surf];
      if (meta.step_count) bits.push(t("item.convSteps", { count: meta.step_count }));
      if (meta.has_brain) bits.push(`brain (${meta.brain_files || 0})`);
      desc = bits.join(" · ");
    } else if (it.category === "knowledge" && it.kind === "dir" && meta.entry_name) {
      name = `${meta.entry_name} (${t(`surface.${it.surface}`)})`;
    }

    return { name, desc };
  }

  // ---------- Pomocné funkce ----------
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function escHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
    return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  function formatDate(isoOrEpoch) {
    if (!isoOrEpoch) return "—";
    const d = typeof isoOrEpoch === "number" ? new Date(isoOrEpoch * 1000) : new Date(isoOrEpoch);
    if (Number.isNaN(d.getTime())) return String(isoOrEpoch);
    return d.toLocaleString(currentDateLocale(), { dateStyle: "short", timeStyle: "short" });
  }

  function toast(msg, kind = "info") {
    const box = $("#toast-container");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 5200);
  }

  async function apiGet(url) {
    const res = await fetch(url, { cache: "no-store" });
    return await res.json();
  }

  async function refreshSessionToken() {
    try {
      const data = await apiGet("/api/bootstrap");
      if (data && data.token) {
        sessionToken = data.token;
        return true;
      }
    } catch (_) {}
    return false;
  }

  async function authFetch(url, options = {}) {
    const doFetch = () =>
      fetch(url, {
        ...options,
        headers: {
          ...(options.headers || {}),
          "X-Sync-Token": sessionToken,
        },
      });
    let res = await doFetch();
    if (res.status === 403 && (await refreshSessionToken())) {
      res = await doFetch();
    }
    return res;
  }

  async function apiPost(url, body = {}) {
    const res = await authFetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return await res.json();
  }

  function b64Utf8(str) {
    const bytes = new TextEncoder().encode(str);
    let bin = "";
    bytes.forEach((b) => { bin += String.fromCharCode(b); });
    return btoa(bin);
  }

  function setBusy(btn, busy, labelWhileBusy) {
    if (!btn) return;
    if (busy) {
      btn.dataset.origText = btn.textContent;
      btn.disabled = true;
      if (labelWhileBusy) btn.textContent = labelWhileBusy;
    } else {
      btn.disabled = false;
      if (btn.dataset.origText) btn.textContent = btn.dataset.origText;
    }
  }

  // ---------- Načtení počátečního stavu ----------
  async function loadBootstrap(preserveSelection = false) {
    const data = await apiGet("/api/bootstrap");
    if (!data.ok) {
      toast(data.message || t("toast.loadErr"), "err");
      return;
    }

    if (data.token) sessionToken = data.token;
    if (data.languages) state.languages = data.languages;
    if (data.locales) state.locales = data.locales;
    state.cryptoBackend = data.crypto_backend || "AES-256-GCM";
    state.lastGitStatus = data.git_status || null;
    state.lastCloudStatus = data.cloud_status || null;
    state.machine = data.machine;
    state.inventory = data.inventory;
    state.settings = data.settings;
    state.backups = data.backups || [];
    state.autosync = data.autosync || null;

    // Zvolit jazyk: uložený v nastavení > localStorage > jazyk prohlížeče > cs
    const savedLang = data.settings?.language;
    const localLang = localStorage.getItem("agysync-lang");
    const browserLang = (navigator.language || "cs").slice(0, 2).toLowerCase();
    const chosen = savedLang || localLang || (state.locales[browserLang] ? browserLang : "cs");
    state.lang = state.locales[chosen] ? chosen : (state.languages[0]?.code || "cs");
    localStorage.setItem("agysync-lang", state.lang);

    populateLanguageSelector();
    applyStaticTranslations();

    if (!preserveSelection) {
      const savedIds = data.settings.selected_ids || [];
      const existingSet = new Set(data.inventory.items.map((it) => it.id));
      state.selectedIds = new Set();
      if (savedIds.length > 0) {
        savedIds.forEach((id) => {
          if (existingSet.has(id)) state.selectedIds.add(id);
        });
      } else {
        data.inventory.items.forEach((it) => {
          if (it.default_selected) state.selectedIds.add(it.id);
        });
      }
    }

    renderHeader();
    renderCategories();
    renderTransportInputs(state.lastGitStatus, state.lastCloudStatus);
    renderAutosyncView(true);
    renderSettingsView();
    renderBackups();
    state.bootstrapped = true;
  }

  function renderHeader() {
    const m = state.machine;
    if (!m) return;
    $("#machine-badge").textContent = `💻 ${m.hostname} (${m.username})`;

    const procs = m.running_processes || [];
    const pBadge = $("#process-badge");
    if (procs.length > 0) {
      pBadge.className = "status-chip warn";
      const shortList = procs.slice(0, 2).join(", ") + (procs.length > 2 ? "…" : "");
      pBadge.textContent = t("top.runningProcs", { procs: shortList });
      pBadge.title = t("top.runningProcsTitle", { procs: procs.join(", ") });
    } else {
      pBadge.className = "status-chip ok";
      pBadge.textContent = t("top.notRunning");
      pBadge.title = t("top.notRunningTitle");
    }
    $("#nav-backup-count").textContent = String(state.backups.length);
    const pill = $("#nav-auto-pill");
    if (pill && state.autosync) {
      pill.textContent = state.autosync.enabled ? t("nav.autoOn") : t("nav.autoOff");
      pill.classList.toggle("on", Boolean(state.autosync.enabled));
    }
  }

  // ---------- Render seznamu kategorií a checkboxů ----------
  function filteredItemsForCategory(catKey) {
    const q = state.searchQuery.trim().toLowerCase();
    return state.inventory.items.filter((it) => {
      if (it.category !== catKey) return false;
      if (state.surfaceFilter !== "all" && it.surface !== state.surfaceFilter) return false;
      if (!q) return true;
      const loc = localizeItem(it);
      return (
        loc.name.toLowerCase().includes(q) ||
        loc.desc.toLowerCase().includes(q) ||
        it.name.toLowerCase().includes(q) ||
        it.id.toLowerCase().includes(q)
      );
    });
  }

  function updateSelectionSummary() {
    let count = 0;
    let totalSize = 0;
    let secretCount = 0;
    for (const it of state.inventory.items) {
      if (state.selectedIds.has(it.id)) {
        count++;
        totalSize += it.size_bytes || 0;
        if (it.has_secrets) secretCount++;
      }
    }
    const base = t("items.summary", {
      selected: count,
      total: state.inventory.items.length,
      size: formatBytes(totalSize),
    });
    const secTxt = secretCount > 0 ? t("items.summarySecrets", { count: secretCount }) : "";
    $("#selection-summary").textContent = base + secTxt;
  }

  function surfaceBadge(surface) {
    const clsMap = {
      core: "badge-core",
      desktop: "badge-desktop",
      ide: "badge-ide",
      cli: "badge-cli",
    };
    const cls = clsMap[surface] || "";
    const lbl = t(`surface.${surface}`);
    return `<span class="badge ${cls}">${escHtml(lbl)}</span>`;
  }

  function renderCategories() {
    const container = $("#categories-list");
    const cats = state.inventory.categories || [];
    const htmlParts = [];

    for (const cat of cats) {
      const items = filteredItemsForCategory(cat.key);
      if (items.length === 0) continue;

      const selectedInCat = items.filter((it) => state.selectedIds.has(it.id)).length;
      const allSel = selectedInCat === items.length;
      const someSel = selectedInCat > 0 && !allSel;
      const isCollapsed = state.collapsedCategories.has(cat.key) && !state.searchQuery.trim();
      const catSize = items.reduce((a, b) => a + (b.size_bytes || 0), 0);

      const catLabel = t(`cat.${cat.key}.label`) !== `cat.${cat.key}.label` ? t(`cat.${cat.key}.label`) : cat.label;
      const catDesc = t(`cat.${cat.key}.desc`) !== `cat.${cat.key}.desc` ? t(`cat.${cat.key}.desc`) : cat.description;

      let visibleItems = items;
      let moreBtnHtml = "";
      if (cat.key === "conversations" && !state.showAllConversations && !state.searchQuery.trim() && items.length > 25) {
        visibleItems = items.slice(0, 25);
        moreBtnHtml = `<button class="btn btn-secondary btn-sm full-width" data-action="show-all-convs">${escHtml(t("items.showAllConvs", { count: items.length }))}</button>`;
      }

      const convQuickHtml =
        cat.key === "conversations"
          ? `<div class="conv-quick-bar">
               <span class="bar-label">${escHtml(t("items.convsLabel"))}</span>
               <button class="chip-btn" data-conv-pick="10">${escHtml(t("items.convsLast10"))}</button>
               <button class="chip-btn" data-conv-pick="30">${escHtml(t("items.convsLast30"))}</button>
               <button class="chip-btn" data-conv-pick="all">${escHtml(t("items.convsAll", { count: items.length }))}</button>
               <button class="chip-btn" data-conv-pick="0">${escHtml(t("items.convsNone"))}</button>
             </div>`
          : "";

      const rowsHtml = visibleItems
        .map((it) => {
          const loc = localizeItem(it);
          const checked = state.selectedIds.has(it.id) ? "checked" : "";
          const secretBadge = it.has_secrets
            ? `<span class="badge ${it.risk === "sensitive" ? "badge-danger" : "badge-secret"}" title="${escHtml(t("items.secretTooltip", { fields: (it.secret_fields || []).join(", ") }))}">${escHtml(t("items.secretBadge"))}</span>`
            : "";
          const extraDate = it.kind === "conversation" && it.mtime ? `<span class="badge">${escHtml(formatDate(it.mtime))}</span>` : "";
          return `
            <div class="item-row">
              <label class="item-label">
                <input type="checkbox" class="item-cb" data-id="${escHtml(it.id)}" ${checked} />
                <div>
                  <div class="item-name">${escHtml(loc.name)}</div>
                  <div class="item-desc">${escHtml(loc.desc)}</div>
                </div>
              </label>
              <div class="item-badges">
                ${secretBadge}
                ${extraDate}
                ${surfaceBadge(it.surface)}
                <span class="badge">${formatBytes(it.size_bytes)}</span>
              </div>
            </div>`;
        })
        .join("");

      htmlParts.push(`
        <div class="cat-card ${isCollapsed ? "collapsed" : ""}" data-cat="${escHtml(cat.key)}">
          <div class="cat-header" data-toggle-cat="${escHtml(cat.key)}">
            <div class="cat-left">
              <input type="checkbox" class="cat-cb" data-cat-cb="${escHtml(cat.key)}" ${allSel ? "checked" : ""} data-indeterminate="${someSel ? "1" : "0"}" />
              <div>
                <div class="cat-title">${escHtml(catLabel)}</div>
                <div class="cat-desc">${escHtml(catDesc)}</div>
              </div>
            </div>
            <div class="cat-meta">
              <span><strong>${selectedInCat}</strong>/${items.length}</span>
              <span>${formatBytes(catSize)}</span>
              <span>${isCollapsed ? "▸" : "▾"}</span>
            </div>
          </div>
          <div class="cat-items">
            ${convQuickHtml}
            ${rowsHtml}
            ${moreBtnHtml}
          </div>
        </div>`);
    }

    container.innerHTML = htmlParts.length
      ? htmlParts.join("")
      : `<div class="empty-state">${escHtml(t("items.empty"))}</div>`;

    $$(".cat-cb").forEach((cb) => {
      cb.indeterminate = cb.dataset.indeterminate === "1";
    });

    updateSelectionSummary();
  }

  function applyPreset(preset) {
    const items = state.inventory.items;
    state.selectedIds.clear();
    if (preset === "none") {
      // empty
    } else if (preset === "all") {
      items.forEach((it) => {
        if (it.risk !== "sensitive") state.selectedIds.add(it.id);
      });
    } else if (preset === "recommended") {
      items.forEach((it) => {
        if (it.default_selected) state.selectedIds.add(it.id);
      });
    } else if (preset === "core") {
      items.forEach((it) => {
        if (["core_rules", "core_skills", "core_plugins", "core_mcp"].includes(it.category)) {
          state.selectedIds.add(it.id);
        }
      });
    } else if (preset === "ide") {
      items.forEach((it) => {
        if (it.surface === "ide" && it.category !== "conversations") {
          state.selectedIds.add(it.id);
        }
      });
    } else if (preset === "recent15") {
      items.forEach((it) => {
        if (it.default_selected) state.selectedIds.add(it.id);
      });
      const convs = items.filter((it) => it.category === "conversations").slice(0, 15);
      convs.forEach((c) => state.selectedIds.add(c.id));
    }
    renderCategories();
    scheduleAutoSave();
    toast(t("toast.presetApplied"), "ok");
  }

  function setActiveTransportTab(transport) {
    const valid = ["git", "cloud", "package"].includes(transport) ? transport : "git";
    state.activeTransport = valid;
    $$(".t-tab").forEach((b) => b.classList.toggle("active", b.dataset.transport === valid));
    $$(".transport-body").forEach((p) => p.classList.toggle("active", p.id === `transport-${valid}`));
  }

  // ---------- Pravý panel: přenosy ----------
  function renderTransportInputs(gStatus, cStatus) {
    const s = state.settings;
    if (!s) return;

    setActiveTransportTab(s.active_transport || "git");

    $("#git-repo-dir").value = s.git.repo_dir || "";
    $("#git-remote-url").value = s.git.remote_url || "";
    $("#git-branch").value = s.git.branch || "main";
    $("#git-commit-msg").value = s.git.commit_message || t("git.defaultCommitMsg");
    $("#git-redact").checked = Boolean(s.git.redact_secrets);

    $("#cloud-folder-path").value = s.cloud.folder_path || "";
    $("#cloud-redact").checked = Boolean(s.cloud.redact_secrets);

    $("#pkg-encrypt").checked = Boolean(s.package.encrypt);
    $("#pkg-redact").checked = Boolean(s.package.redact_secrets);
    $("#pkg-export-pw-wrap").classList.toggle("hidden", !$("#pkg-encrypt").checked);

    renderGitStatusCard(gStatus);
    renderCloudStatusCard(cStatus);
    renderCloudSuggestions();
  }

  function renderGitStatusCard(st) {
    state.lastGitStatus = st;
    const el = $("#git-status-card");
    if (!st) {
      el.textContent = t("git.statusUnknown");
      return;
    }
    if (!st.is_repo) {
      el.innerHTML = t("git.notInitHtml");
      return;
    }
    const ms = st.manifest_summary;
    const msLine = ms
      ? t("git.lastExportHtml", {
          host: escHtml(ms.source_machine?.hostname || "?"),
          date: escHtml(formatDate(ms.created_at)),
          count: ms.items_count || 0,
        })
      : escHtml(t("git.noManifest"));
    el.innerHTML = t("git.statusDetailsHtml", {
      branch: escHtml(st.branch || "main"),
      remote: escHtml(st.remote_url || t("git.localOnly")),
      commit: escHtml(st.last_commit || t("git.none")),
      manifestLine: msLine,
    });
  }

  function renderCloudSuggestions() {
    const wrap = $("#cloud-suggestions");
    const folders = (state.machine && state.machine.cloud_folders) || [];
    if (!folders.length) {
      wrap.innerHTML = "";
      return;
    }
    wrap.innerHTML =
      `<span class="bar-label">${escHtml(t("cloud.suggestionsLabel"))}</span>` +
      folders
        .map(
          (f) =>
            `<button class="chip-btn" data-cloud-suggest="${escHtml(f.suggested)}">📁 ${escHtml(f.label)}</button>`
        )
        .join("");
  }

  function renderCloudStatusCard(st) {
    state.lastCloudStatus = st;
    const el = $("#cloud-status-card");
    if (!st) {
      el.textContent = t("cloud.statusEmptyPrompt");
      return;
    }
    if (!st.has_manifest) {
      el.innerHTML = t("cloud.statusNoManifestHtml", { path: escHtml(st.folder_path) });
      return;
    }
    const ms = st.manifest_summary || {};
    el.innerHTML = t("cloud.statusReadyHtml", {
      count: ms.items_count || 0,
      host: escHtml(ms.source_machine?.hostname || "?"),
      date: escHtml(formatDate(ms.created_at)),
    });
  }

  async function saveCurrentTransportSettings() {
    if (!state.bootstrapped) return;
    const payload = {
      language: state.lang,
      active_transport: state.activeTransport,
      selected_ids: Array.from(state.selectedIds),
      git: {
        repo_dir: $("#git-repo-dir").value.trim(),
        remote_url: $("#git-remote-url").value.trim(),
        branch: $("#git-branch").value.trim() || "main",
        commit_message: $("#git-commit-msg").value.trim(),
        redact_secrets: $("#git-redact").checked,
      },
      cloud: {
        folder_path: $("#cloud-folder-path").value.trim(),
        redact_secrets: $("#cloud-redact").checked,
      },
      package: {
        encrypt: $("#pkg-encrypt").checked,
        redact_secrets: $("#pkg-redact").checked,
      },
    };
    const res = await apiPost("/api/settings", payload);
    if (res.ok) {
      state.settings = res.settings;
      updateAutoTargetHint();
    }
  }

  // ---------- Modál: Porovnání & Import ----------
  function refreshImportModalLanguage() {
    const context = state.importContext;
    if (!context) return;
    const insp = context.inspection;
    const src = insp.source_machine || {};
    const modeLabel = {
      git: t("import.modeGit"),
      cloud: t("import.modeCloud"),
      package: t("import.modePackage"),
    }[context.mode] || "";
    $("#import-modal-title").textContent = t("import.title", { mode: modeLabel });
    $("#import-modal-subtitle").textContent = t("import.subtitle", {
      host: src.hostname || "?",
      user: src.username || "?",
      date: formatDate(insp.created_at),
    });

    const c = insp.counts || { new: 0, modified: 0, same: 0 };
    $("#import-summary-pills").innerHTML = `
      <span class="badge badge-new">${escHtml(t("import.pillNew", { count: c.new }))}</span>
      <span class="badge badge-mod">${escHtml(t("import.pillMod", { count: c.modified }))}</span>
      <span class="badge badge-same">${escHtml(t("import.pillSame", { count: c.same }))}</span>`;

    const procs = insp.running_processes || [];
    const warnBox = $("#import-running-warning");
    if (procs.length > 0) {
      warnBox.classList.remove("hidden");
      warnBox.innerHTML = t("import.runningWarnHtml", { procs: escHtml(procs.join(", ")) });
      $("#imp-force-wrap").style.display = "inline-flex";
    } else {
      warnBox.classList.add("hidden");
      $("#imp-force-wrap").style.display = "none";
    }
    renderImportItemsList();
  }

  function openImportModal(context) {
    state.importContext = context;
    state.importSelected = new Set();
    const insp = context.inspection;

    (insp.items || []).forEach((it) => {
      if (it.sync_status === "new" || it.sync_status === "modified") {
        state.importSelected.add(it.id);
      }
    });

    $("#imp-allow-running").checked = false;
    $("#import-result-box").classList.add("hidden");
    $("#import-result-box").innerHTML = "";
    refreshImportModalLanguage();
    $("#import-modal").classList.remove("hidden");
  }

  function renderImportItemsList() {
    const ctx = state.importContext;
    if (!ctx) return;
    const hideSame = $("#imp-hide-same").checked;
    const items = (ctx.inspection.items || []).filter((it) => !hideSame || it.sync_status !== "same");

    if (!items.length) {
      $("#import-items-list").innerHTML = `<div class="empty-state">${escHtml(t("import.allUpToDate"))}</div>`;
      return;
    }

    const statusBadge = (it) => {
      if (it.sync_status === "new") return `<span class="badge badge-new">${escHtml(t("import.badgeNew"))}</span>`;
      if (it.sync_status === "modified") {
        const dir = it.newer_side === "incoming" ? t("import.dirIncoming") : t("import.dirLocal");
        return `<span class="badge badge-mod">${escHtml(t("import.badgeMod", { dir }))}</span>`;
      }
      return `<span class="badge badge-same">${escHtml(t("import.badgeSame"))}</span>`;
    };

    $("#import-items-list").innerHTML = items
      .map((it) => {
        const loc = localizeItem(it);
        const checked = state.importSelected.has(it.id) ? "checked" : "";
        const redTag = it.redacted ? `<span class="badge badge-secret">${escHtml(t("import.badgeRedacted"))}</span>` : "";
        return `
          <div class="import-item-row">
            <label class="item-label">
              <input type="checkbox" class="imp-cb" data-imp-id="${escHtml(it.id)}" ${checked} />
              <div>
                <div class="item-name">${escHtml(loc.name)}</div>
                <div class="item-desc">${escHtml(loc.desc)}</div>
              </div>
            </label>
            <div class="item-badges">
              ${statusBadge(it)}
              ${redTag}
              ${surfaceBadge(it.surface)}
              <span class="badge">${formatBytes(it.size_bytes)}</span>
              <button class="btn btn-ghost btn-sm" data-diff-id="${escHtml(it.id)}">${escHtml(t("import.btnDiff"))}</button>
            </div>
          </div>`;
      })
      .join("");
  }

  async function openDiffModal(itemId) {
    const ctx = state.importContext;
    if (!ctx) return;
    let res;
    if (ctx.mode === "git") {
      res = await apiPost("/api/git/diff", { repo_dir: ctx.repoDir, item_id: itemId });
    } else if (ctx.mode === "cloud") {
      res = await apiPost("/api/cloud/diff", { folder_path: ctx.folderPath, item_id: itemId });
    } else {
      res = await apiPost("/api/package/diff", { stage_id: ctx.stageId, item_id: itemId });
    }
    if (!res.ok) {
      toast(res.message || t("toast.diffFail"), "err");
      return;
    }
    $("#diff-modal-title").textContent = t("diff.title", { id: itemId });
    const lines = String(res.diff || "").split("\n");
    $("#diff-content").innerHTML = lines
      .map((ln) => {
        const safe = escHtml(ln);
        if (ln.startsWith("+") && !ln.startsWith("+++")) return `<span class="diff-add">${safe}</span>`;
        if (ln.startsWith("-") && !ln.startsWith("---")) return `<span class="diff-del">${safe}</span>`;
        if (ln.startsWith("@@")) return `<span class="diff-hunk">${safe}</span>`;
        return safe;
      })
      .join("\n");
    $("#diff-modal").classList.remove("hidden");
  }

  async function executeImport() {
    const ctx = state.importContext;
    if (!ctx) return;
    const selected = Array.from(state.importSelected);
    if (!selected.length) {
      toast(t("toast.pickImportItem"), "warn");
      return;
    }

    const btn = $("#btn-run-import");
    setBusy(btn, true, t("import.btnRunning"));
    try {
      const common = {
        selected_ids: selected,
        merge_mcp: $("#set-merge-mcp").checked,
        auto_remap_home: $("#set-auto-remap").checked,
        allow_while_running: $("#imp-allow-running").checked,
      };
      let res;
      if (ctx.mode === "git") {
        res = await apiPost("/api/git/import", { ...common, repo_dir: ctx.repoDir });
      } else if (ctx.mode === "cloud") {
        res = await apiPost("/api/cloud/import", { ...common, folder_path: ctx.folderPath });
      } else {
        res = await apiPost("/api/package/import", { ...common, stage_id: ctx.stageId });
      }

      if (res.blocked_by_running) {
        toast(res.message, "warn");
        $("#imp-force-wrap").style.display = "inline-flex";
        return;
      }

      const box = $("#import-result-box");
      box.classList.remove("hidden");
      const warnsHtml = (res.warnings || []).length
        ? `<ul>${res.warnings.map((w) => `<li>⚠️ ${escHtml(w)}</li>`).join("")}</ul>`
        : "";
      const errsHtml = (res.errors || []).length
        ? `<ul>${res.errors.map((e) => `<li>❌ ${escHtml(e.id)}: ${escHtml(e.error)}</li>`).join("")}</ul>`
        : "";

      let extHtml = "";
      if ((res.missing_extensions || []).length > 0) {
        const listJson = escHtml(JSON.stringify(res.missing_extensions));
        extHtml = `
          <div style="margin-top:8px;">
            <strong>${escHtml(t("import.missingExtTitle", { count: res.missing_extensions.length }))}</strong>
            <code>${escHtml(res.missing_extensions.join(", "))}</code>
            <div style="margin-top:6px;">
              <button class="btn btn-accent btn-sm" id="btn-install-missing-ext" data-exts="${listJson}">
                ${escHtml(t("import.btnInstallExt"))}
              </button>
            </div>
          </div>`;
      }

      box.innerHTML = `
        <div><strong>${escHtml(res.ok ? t("import.resOk") : t("import.resErr"))}</strong></div>
        <div>${t("import.resStatsHtml", { count: res.imported_count || 0, backup: escHtml(res.backup_id || "—") })}</div>
        ${warnsHtml}${errsHtml}${extHtml}`;

      toast(t("toast.importedCount", { count: res.imported_count || 0 }), res.ok ? "ok" : "warn");
      await loadBootstrap(true);
    } finally {
      setBusy(btn, false);
    }
  }

  // ---------- Pohled: Automatická synchronizace ----------
  function updateAutoTargetHint() {
    const tr = $("#auto-transport").value;
    const hint = $("#auto-target-hint");
    if (!state.settings) return;
    if (tr === "cloud") {
      const p = ($("#cloud-folder-path").value || state.settings.cloud?.folder_path || "").trim();
      hint.innerHTML = p ? t("auto.hintCloudSetHtml", { path: escHtml(p) }) : t("auto.hintCloudMissingHtml");
    } else {
      const p = ($("#git-repo-dir").value || state.settings.git?.repo_dir || "").trim();
      const rem = ($("#git-remote-url").value || state.settings.git?.remote_url || "").trim();
      hint.innerHTML = t("auto.hintGitHtml", {
        path: escHtml(p),
        remote: rem ? ` (${escHtml(rem)})` : ` (${escHtml(t("git.localOnly"))})`,
      });
    }
  }

  function renderAutosyncView(updateForm = true) {
    const a = state.autosync;
    if (!a) return;

    if (updateForm) {
      $("#auto-enabled").checked = Boolean(a.enabled);
      $("#auto-transport").value = a.transport || "cloud";
      $("#auto-mode").value = a.mode || "bidirectional";
      $("#auto-interval").value = String(a.interval_minutes || 15);
      $("#auto-on-startup").checked = Boolean(a.sync_on_startup);
      $("#auto-win-startup").checked = Boolean(a.windows_autostart);
    }
    updateAutoTargetHint();

    const nextEl = $("#auto-next-run");
    if (a.running_now) {
      nextEl.textContent = t("auto.runningNow");
    } else if (a.enabled && a.next_run_at) {
      nextEl.textContent = t("auto.nextRun", { date: formatDate(a.next_run_at) });
    } else if (a.enabled) {
      nextEl.textContent = t("auto.activeInterval", { min: a.interval_minutes });
    } else {
      nextEl.textContent = t("auto.disabledText");
    }

    const banner = $("#auto-status-banner");
    const last = a.last_result;
    banner.innerHTML = t("auto.bannerHtml", {
      sched: a.enabled ? t("auto.stateOn") : t("auto.stateOff"),
      win: a.windows_autostart ? t("auto.stateOn") : t("auto.stateOff"),
      last: last ? `${escHtml(formatDate(last.timestamp))} — ${escHtml(last.message)}` : escHtml(t("auto.neverRun")),
    });

    const logsEl = $("#auto-logs-list");
    const logs = a.logs || [];
    if (!logs.length) {
      logsEl.innerHTML = `<div class="empty-state">${escHtml(t("auto.emptyLogs"))}</div>`;
      return;
    }
    const trigMap = {
      timer: t("auto.trigTimer"),
      startup: t("auto.trigStartup"),
      manual: t("auto.trigManual"),
      cli: t("auto.trigCli"),
    };
    logsEl.innerHTML = logs
      .map((lg) => {
        const cls = !lg.ok ? "err" : (lg.warnings || []).length ? "warn" : "";
        const warns = (lg.warnings || []).map((w) => `<div class="muted">⚠️ ${escHtml(w)}</div>`).join("");
        const stats =
          t("auto.logStats", {
            exp: lg.exported_count || 0,
            imp: lg.imported_count || 0,
            same: lg.unchanged_count || 0,
          }) + (lg.deferred_count ? t("auto.logDeferred", { def: lg.deferred_count }) : "");
        return `
          <div class="auto-log-row ${cls}">
            <div class="auto-log-head">
              <strong>${lg.ok ? "✓" : "✕"} ${escHtml(lg.message)}</strong>
              <span class="badge">${escHtml(trigMap[lg.trigger] || lg.trigger)} · ${escHtml(lg.transport)} · ${escHtml(formatDate(lg.timestamp))}</span>
            </div>
            <div class="muted">${escHtml(stats)}</div>
            ${warns}
          </div>`;
      })
      .join("");
  }

  // ---------- Pohled: Nastavení a mapování cest ----------
  function renderSettingsView() {
    const s = state.settings;
    if (!s) return;
    $("#set-auto-remap").checked = Boolean(s.auto_remap_home);
    $("#set-merge-mcp").checked = Boolean(s.merge_mcp_on_import);
    $("#set-backups-keep").value = s.backups_keep_count || 15;
    renderMappingsList(s.path_mappings || []);

    const m = state.machine;
    if (!m) return;
    const surfaces = Object.entries(m.surfaces || {})
      .map(
        ([key, sf]) => `
          <div class="diag-item">
            <strong>${sf.exists ? "✓" : "○"} ${escHtml(t(`surface.${key}`) || sf.label)}</strong>
            <div class="diag-path">${escHtml(sf.path)}</div>
          </div>`
      )
      .join("");
    $("#diagnostics-box").innerHTML = `
      <div class="diag-item"><strong>${escHtml(t("settings.diagPc"))}</strong><div class="diag-path">${escHtml(m.hostname)} · ${escHtml(m.username)} · ${escHtml(m.os)}</div></div>
      <div class="diag-item"><strong>${escHtml(t("settings.diagHome"))}</strong><div class="diag-path">${escHtml(m.home)}</div></div>
      <div class="diag-item"><strong>${escHtml(t("settings.diagPyGit"))}</strong><div class="diag-path">Python ${escHtml(m.python)} · ${escHtml(m.git_version || t("settings.diagGitMissing"))}</div></div>
      <div class="diag-item"><strong>${escHtml(t("settings.diagIdeCli"))}</strong><div class="diag-path">${escHtml(m.ide_cli || t("settings.diagIdeCliMissing"))}</div></div>
      ${surfaces}`;
  }

  function renderMappingsList(rules) {
    const wrap = $("#mappings-list");
    if (!rules.length) {
      wrap.innerHTML = `<div class="muted">${escHtml(t("settings.noMappings"))}</div>`;
      return;
    }
    wrap.innerHTML = rules
      .map(
        (r, idx) => `
          <div class="mapping-row" data-map-idx="${idx}">
            <input type="text" class="input map-from" value="${escHtml(r.from || "")}" placeholder="${escHtml(t("settings.mapFromPlaceholder"))}" />
            <span class="mapping-arrow">→</span>
            <input type="text" class="input map-to" value="${escHtml(r.to || "")}" placeholder="${escHtml(t("settings.mapToPlaceholder"))}" />
            <button class="btn btn-danger btn-sm" data-del-map="${idx}">✕</button>
          </div>`
      )
      .join("");
  }

  function readMappingsFromDom() {
    return $$(".mapping-row")
      .map((row) => ({
        from: row.querySelector(".map-from").value.trim(),
        to: row.querySelector(".map-to").value.trim(),
        enabled: true,
      }))
      .filter((r) => r.from || r.to);
  }

  // ---------- Pohled: Zálohy ----------
  function renderBackups() {
    const wrap = $("#backups-list");
    if (!state.backups.length) {
      wrap.innerHTML = `<div class="empty-state">${escHtml(t("backups.empty"))}</div>`;
      return;
    }
    wrap.innerHTML = state.backups
      .map(
        (b) => `
          <div class="backup-row">
            <div>
              <strong>${escHtml(b.id)}</strong>
              <div class="muted">${escHtml(t("backups.meta", { date: formatDate(b.created_at), count: b.entries_count, size: formatBytes(b.size_bytes) }))}</div>
            </div>
            <button class="btn btn-secondary btn-sm" data-restore-backup="${escHtml(b.id)}">${escHtml(t("backups.btnRestore"))}</button>
          </div>`
      )
      .join("");
  }

  // ---------- Události ----------
  function wireEvents() {
    // Přepínání hlavních pohledů
    $$(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $$(".nav-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const target = btn.dataset.view;
        $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${target}`));
      });
    });

    // Přepínač jazyka
    $("#lang-select").addEventListener("change", (e) => {
      setLanguage(e.target.value, true).catch(() => {});
    });

    // Téma
    const savedTheme = localStorage.getItem("agysync-theme") || "dark";
    document.documentElement.dataset.theme = savedTheme;
    $("#btn-theme").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      localStorage.setItem("agysync-theme", next);
    });

    // Obnovit sken
    $("#btn-rescan").addEventListener("click", async () => {
      const btn = $("#btn-rescan");
      setBusy(btn, true, t("top.rescanning"));
      try {
        await loadBootstrap(true);
        toast(t("toast.rescanned"), "ok");
      } finally {
        setBusy(btn, false);
      }
    });

    // Uložit výběr
    $("#btn-save-selection").addEventListener("click", async () => {
      await saveCurrentTransportSettings();
      toast(t("toast.selectionSaved"), "ok");
    });

    // Presety
    $$("[data-preset]").forEach((btn) => {
      btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
    });
    $("#btn-expand-all").addEventListener("click", () => {
      state.collapsedCategories.clear();
      renderCategories();
    });
    $("#btn-collapse-all").addEventListener("click", () => {
      (state.inventory.categories || []).forEach((c) => state.collapsedCategories.add(c.key));
      renderCategories();
    });

    // Hledání & filtr povrchů
    $("#item-search").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      renderCategories();
    });
    $$(".pill-filter").forEach((btn) => {
      btn.addEventListener("click", () => {
        $$(".pill-filter").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.surfaceFilter = btn.dataset.surface;
        renderCategories();
      });
    });

    // Delegované události na seznamu kategorií
    $("#categories-list").addEventListener("click", (e) => {
      const showAll = e.target.closest("[data-action='show-all-convs']");
      if (showAll) {
        state.showAllConversations = true;
        renderCategories();
        return;
      }
      const convPick = e.target.closest("[data-conv-pick]");
      if (convPick) {
        const mode = convPick.dataset.convPick;
        const convs = state.inventory.items.filter((it) => it.category === "conversations");
        convs.forEach((c) => state.selectedIds.delete(c.id));
        if (mode === "all") convs.forEach((c) => state.selectedIds.add(c.id));
        else {
          const n = parseInt(mode, 10) || 0;
          convs.slice(0, n).forEach((c) => state.selectedIds.add(c.id));
        }
        renderCategories();
        scheduleAutoSave();
        return;
      }
      if (e.target.matches(".cat-cb")) return;
      const hdr = e.target.closest("[data-toggle-cat]");
      if (hdr) {
        const key = hdr.dataset.toggleCat;
        if (state.collapsedCategories.has(key)) state.collapsedCategories.delete(key);
        else state.collapsedCategories.add(key);
        renderCategories();
      }
    });

    $("#categories-list").addEventListener("change", (e) => {
      if (e.target.matches(".item-cb")) {
        const id = e.target.dataset.id;
        if (e.target.checked) state.selectedIds.add(id);
        else state.selectedIds.delete(id);
        renderCategories();
        scheduleAutoSave();
      } else if (e.target.matches(".cat-cb")) {
        const key = e.target.dataset.catCb;
        const items = filteredItemsForCategory(key);
        items.forEach((it) => {
          if (e.target.checked) state.selectedIds.add(it.id);
          else state.selectedIds.delete(it.id);
        });
        renderCategories();
        scheduleAutoSave();
      }
    });

    // Přepínání 3 přenosů (automaticky se pamatuje)
    $$(".t-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        setActiveTransportTab(btn.dataset.transport);
        scheduleAutoSave();
      });
    });

    // Automatické ukládání změn v polích a přepínačích přenosů
    ["#git-repo-dir", "#git-remote-url", "#git-branch", "#git-commit-msg", "#cloud-folder-path"].forEach((sel) => {
      $(sel).addEventListener("input", () => {
        updateAutoTargetHint();
        scheduleAutoSave();
      });
    });
    ["#git-redact", "#cloud-redact", "#pkg-encrypt", "#pkg-redact"].forEach((sel) => {
      $(sel).addEventListener("change", () => scheduleAutoSave());
    });

    // Výběr složek
    $("#btn-browse-git").addEventListener("click", async () => {
      const res = await apiPost("/api/browse-folder", { initial_dir: $("#git-repo-dir").value });
      if (res.ok && res.path) {
        $("#git-repo-dir").value = res.path;
        await saveCurrentTransportSettings();
        const st = await apiPost("/api/git/status", { repo_dir: res.path });
        if (st.ok) renderGitStatusCard(st.status);
      }
    });

    $("#btn-browse-cloud").addEventListener("click", async () => {
      const res = await apiPost("/api/browse-folder", { initial_dir: $("#cloud-folder-path").value });
      if (res.ok && res.path) {
        $("#cloud-folder-path").value = res.path;
        await saveCurrentTransportSettings();
        const st = await apiPost("/api/cloud/status", { folder_path: res.path });
        if (st.ok) renderCloudStatusCard(st.status);
      }
    });

    $("#cloud-suggestions").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-cloud-suggest]");
      if (!btn) return;
      const p = btn.dataset.cloudSuggest;
      $("#cloud-folder-path").value = p;
      await saveCurrentTransportSettings();
      const st = await apiPost("/api/cloud/status", { folder_path: p });
      if (st.ok) renderCloudStatusCard(st.status);
    });

    // ---------- Akce: GitHub / Git ----------
    function showGitLog(lines) {
      const el = $("#git-log");
      if (lines && lines.length) {
        el.textContent = lines.join("\n");
        el.classList.remove("hidden");
      }
    }

    $("#btn-git-init").addEventListener("click", async () => {
      const btn = $("#btn-git-init");
      setBusy(btn, true, t("git.btnInitBusy"));
      try {
        await saveCurrentTransportSettings();
        const res = await apiPost("/api/git/init", {
          repo_dir: $("#git-repo-dir").value.trim(),
          remote_url: $("#git-remote-url").value.trim(),
          branch: $("#git-branch").value.trim() || "main",
        });
        showGitLog(res.logs);
        if (res.status) renderGitStatusCard(res.status);
        toast(res.message || (res.ok ? t("toast.repoReady") : t("toast.gitErr")), res.ok ? "ok" : "err");
      } finally {
        setBusy(btn, false);
      }
    });

    $("#btn-git-export").addEventListener("click", async () => {
      const btn = $("#btn-git-export");
      setBusy(btn, true, t("git.btnExportBusy"));
      try {
        await saveCurrentTransportSettings();
        const res = await apiPost("/api/git/export", {
          repo_dir: $("#git-repo-dir").value.trim(),
          remote_url: $("#git-remote-url").value.trim(),
          branch: $("#git-branch").value.trim() || "main",
          commit_message: $("#git-commit-msg").value.trim(),
          redact_secrets: $("#git-redact").checked,
          selected_ids: Array.from(state.selectedIds),
          do_push: true,
        });
        showGitLog(res.logs);
        if (res.status) renderGitStatusCard(res.status);
        toast(res.message || t("toast.done"), res.ok ? "ok" : "err");
      } finally {
        setBusy(btn, false);
      }
    });

    $("#btn-git-pull").addEventListener("click", async () => {
      const btn = $("#btn-git-pull");
      setBusy(btn, true, t("git.btnPullBusy"));
      try {
        await saveCurrentTransportSettings();
        const repoDir = $("#git-repo-dir").value.trim();
        const res = await apiPost("/api/git/pull", {
          repo_dir: repoDir,
          remote_url: $("#git-remote-url").value.trim(),
          branch: $("#git-branch").value.trim() || "main",
          do_pull: true,
        });
        showGitLog(res.logs);
        if (res.status) renderGitStatusCard(res.status);
        if (!res.ok) {
          toast(res.message || t("toast.gitErr"), "err");
          return;
        }
        openImportModal({ mode: "git", repoDir, inspection: res.inspection });
      } finally {
        setBusy(btn, false);
      }
    });

    // ---------- Akce: Cloudová složka ----------
    $("#btn-cloud-export").addEventListener("click", async () => {
      const btn = $("#btn-cloud-export");
      setBusy(btn, true, t("cloud.btnExportBusy"));
      try {
        await saveCurrentTransportSettings();
        const res = await apiPost("/api/cloud/export", {
          folder_path: $("#cloud-folder-path").value.trim(),
          redact_secrets: $("#cloud-redact").checked,
          selected_ids: Array.from(state.selectedIds),
        });
        if (res.status) renderCloudStatusCard(res.status);
        const exp = res.export || {};
        const detail =
          exp.updated_count !== undefined
            ? t("toast.cloudExportDetail", { updated: exp.updated_count, reused: exp.reused_count })
            : "";
        toast((res.message || t("toast.done")) + detail, res.ok ? "ok" : "err");
      } finally {
        setBusy(btn, false);
      }
    });

    $("#btn-cloud-inspect").addEventListener("click", async () => {
      const btn = $("#btn-cloud-inspect");
      setBusy(btn, true, t("cloud.btnInspectBusy"));
      try {
        await saveCurrentTransportSettings();
        const folderPath = $("#cloud-folder-path").value.trim();
        const res = await apiPost("/api/cloud/inspect", { folder_path: folderPath });
        if (res.status) renderCloudStatusCard(res.status);
        if (!res.ok) {
          toast(res.message || t("toast.cloudEmpty"), "warn");
          return;
        }
        openImportModal({ mode: "cloud", folderPath, inspection: res.inspection });
      } finally {
        setBusy(btn, false);
      }
    });

    // ---------- Akce: ZIP / Zaheslovaný .agysync ----------
    $("#pkg-encrypt").addEventListener("change", () => {
      $("#pkg-export-pw-wrap").classList.toggle("hidden", !$("#pkg-encrypt").checked);
    });

    $("#btn-pkg-export").addEventListener("click", async () => {
      const encrypt = $("#pkg-encrypt").checked;
      const password = $("#pkg-export-password").value;
      if (encrypt && !password) {
        toast(t("toast.needExportPw"), "warn");
        $("#pkg-export-password").focus();
        return;
      }
      const btn = $("#btn-pkg-export");
      setBusy(btn, true, t("pkg.btnExportBusy"));
      try {
        await saveCurrentTransportSettings();
        const res = await authFetch("/api/package/export", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            selected_ids: Array.from(state.selectedIds),
            encrypt,
            password,
            redact_secrets: $("#pkg-redact").checked,
          }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ message: t("toast.pkgExportFail") }));
          toast(err.message || t("toast.pkgExportFail"), "err");
          return;
        }
        const blob = await res.blob();
        const filename = res.headers.get("X-Export-Filename") || (encrypt ? "antigravity-sync.agysync" : "antigravity-sync.zip");
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        toast(t("toast.pkgDownloaded", { filename, count: res.headers.get("X-Export-Count") || "?" }), "ok");
      } finally {
        setBusy(btn, false);
      }
    });

    // Drag & drop pro upload balíčku
    const dz = $("#dropzone");
    const fi = $("#pkg-file-input");
    const pickFile = (file) => {
      if (!file) return;
      state.pickedFile = file;
      const lbl = $("#pkg-file-name");
      lbl.textContent = t("pkg.filePicked", { name: file.name, size: formatBytes(file.size) });
      lbl.classList.remove("hidden");
    };
    dz.addEventListener("click", () => fi.click());
    fi.addEventListener("change", () => pickFile(fi.files[0]));
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      if (e.dataTransfer.files[0]) pickFile(e.dataTransfer.files[0]);
    });

    $("#btn-pkg-stage").addEventListener("click", async () => {
      if (!state.pickedFile) {
        toast(t("toast.pickPkgFile"), "warn");
        return;
      }
      const btn = $("#btn-pkg-stage");
      setBusy(btn, true, t("pkg.btnStageBusy"));
      try {
        const pw = $("#pkg-import-password").value;
        const headers = {};
        if (pw) headers["X-Package-Password-B64"] = b64Utf8(pw);
        const buf = await state.pickedFile.arrayBuffer();
        const res = await authFetch("/api/package/stage", {
          method: "POST",
          headers,
          body: buf,
        });
        const data = await res.json();
        if (data.needs_password) {
          toast(data.message, "warn");
          $("#pkg-import-password").focus();
          return;
        }
        if (!data.ok) {
          toast(data.message || t("toast.pkgOpenFail"), "err");
          return;
        }
        openImportModal({ mode: "package", stageId: data.stage_id, inspection: data.inspection });
      } finally {
        setBusy(btn, false);
      }
    });

    // ---------- Události modálu Import & Diff ----------
    const closeImport = () => $("#import-modal").classList.add("hidden");
    $("#btn-close-import").addEventListener("click", closeImport);
    $("#btn-cancel-import").addEventListener("click", closeImport);

    $("#btn-imp-sel-changed").addEventListener("click", () => {
      state.importSelected.clear();
      (state.importContext?.inspection.items || []).forEach((it) => {
        if (it.sync_status !== "same") state.importSelected.add(it.id);
      });
      renderImportItemsList();
    });
    $("#btn-imp-sel-all").addEventListener("click", () => {
      (state.importContext?.inspection.items || []).forEach((it) => state.importSelected.add(it.id));
      renderImportItemsList();
    });
    $("#btn-imp-sel-none").addEventListener("click", () => {
      state.importSelected.clear();
      renderImportItemsList();
    });
    $("#imp-hide-same").addEventListener("change", renderImportItemsList);

    $("#import-items-list").addEventListener("change", (e) => {
      if (e.target.matches(".imp-cb")) {
        const id = e.target.dataset.impId;
        if (e.target.checked) state.importSelected.add(id);
        else state.importSelected.delete(id);
      }
    });
    $("#import-items-list").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-diff-id]");
      if (btn) openDiffModal(btn.dataset.diffId);
    });
    $("#btn-run-import").addEventListener("click", executeImport);

    $("#import-result-box").addEventListener("click", async (e) => {
      const btn = e.target.closest("#btn-install-missing-ext");
      if (!btn) return;
      const ids = JSON.parse(btn.dataset.exts || "[]");
      setBusy(btn, true, t("import.btnInstallingExt"));
      try {
        const res = await apiPost("/api/ide/install-extensions", { extension_ids: ids });
        toast(
          res.ok ? t("toast.extInstalled", { count: ids.length }) : res.message || t("toast.extPartial"),
          res.ok ? "ok" : "warn"
        );
      } finally {
        setBusy(btn, false);
      }
    });

    const closeDiff = () => $("#diff-modal").classList.add("hidden");
    $("#btn-close-diff").addEventListener("click", closeDiff);
    $("#btn-ok-diff").addEventListener("click", closeDiff);

    // ---------- Události Automatická synchronizace ----------
    async function saveAutosyncConfig(silent = false) {
      if (!state.bootstrapped) return null;
      await saveCurrentTransportSettings();
      const res = await apiPost("/api/autosync/config", {
        enabled: $("#auto-enabled").checked,
        transport: $("#auto-transport").value,
        mode: $("#auto-mode").value,
        interval_minutes: parseInt($("#auto-interval").value, 10) || 15,
        sync_on_startup: $("#auto-on-startup").checked,
      });
      if (res.ok) {
        state.settings = res.settings;
        state.autosync = res.autosync;
        renderHeader();
        renderAutosyncView(false);
        if (!silent) toast(t("toast.autoSaved"), "ok");
      } else if (!silent) {
        toast(res.message || t("toast.autoSaveFail"), "err");
      }
      return res;
    }

    ["#auto-enabled", "#auto-transport", "#auto-mode", "#auto-interval", "#auto-on-startup"].forEach((sel) => {
      $(sel).addEventListener("change", () => {
        updateAutoTargetHint();
        saveAutosyncConfig(true).catch(() => {});
      });
    });

    $("#btn-auto-save").addEventListener("click", async () => {
      const btn = $("#btn-auto-save");
      setBusy(btn, true, t("auto.btnSaveBusy"));
      try {
        await saveAutosyncConfig(false);
      } finally {
        setBusy(btn, false);
      }
    });

    $("#btn-auto-run-now").addEventListener("click", async () => {
      if (!state.bootstrapped) {
        toast(t("toast.waitBootstrap"), "warn");
        return;
      }
      const btn = $("#btn-auto-run-now");
      setBusy(btn, true, t("auto.btnRunNowBusy"));
      try {
        await saveAutosyncConfig(true);
        const res = await apiPost("/api/autosync/run-now", {});
        if (res.autosync) state.autosync = res.autosync;
        renderHeader();
        renderAutosyncView(false);
        const msg = res.result?.message || res.message || t("toast.autoRunDone");
        toast(msg, res.ok ? "ok" : "err");
        await loadBootstrap(true);
      } finally {
        setBusy(btn, false);
      }
    });

    $("#auto-win-startup").addEventListener("change", async (e) => {
      const wanted = e.target.checked;
      const res = await apiPost("/api/autosync/autostart", { enabled: wanted });
      if (res.autosync) state.autosync = res.autosync;
      renderAutosyncView(false);
      toast(res.message || t("toast.autostartUpdated"), res.ok ? "ok" : "err");
    });

    $("#btn-auto-refresh").addEventListener("click", async () => {
      const res = await apiGet("/api/autosync/status");
      if (res.ok && res.autosync) {
        state.autosync = res.autosync;
        renderHeader();
        renderAutosyncView(false);
      }
    });

    $("#btn-shutdown-server").addEventListener("click", async () => {
      if (!confirm(t("auto.shutdownConfirm"))) {
        return;
      }
      const res = await apiPost("/api/shutdown", {});
      toast(res.message || t("toast.serverStopped"), "warn");
    });

    // Periodická tichá aktualizace stavu plánovače každých 20 sekund (nepřepisuje formulář!)
    setInterval(async () => {
      try {
        const res = await apiGet("/api/autosync/status");
        if (res.ok && res.autosync) {
          state.autosync = res.autosync;
          renderHeader();
          if ($("#view-autosync").classList.contains("active")) {
            renderAutosyncView(false);
          }
        }
      } catch (_) {}
    }, 20000);

    // ---------- Události Nastavení & Zálohy ----------
    $("#btn-add-mapping").addEventListener("click", () => {
      const cur = readMappingsFromDom();
      cur.push({ from: "", to: "", enabled: true });
      renderMappingsList(cur);
    });
    $("#mappings-list").addEventListener("click", (e) => {
      const del = e.target.closest("[data-del-map]");
      if (!del) return;
      const idx = parseInt(del.dataset.delMap, 10);
      const cur = readMappingsFromDom();
      cur.splice(idx, 1);
      renderMappingsList(cur);
    });
    $("#btn-save-settings").addEventListener("click", async () => {
      const res = await apiPost("/api/settings", {
        auto_remap_home: $("#set-auto-remap").checked,
        merge_mcp_on_import: $("#set-merge-mcp").checked,
        backups_keep_count: Math.max(1, parseInt($("#set-backups-keep").value, 10) || 15),
        path_mappings: readMappingsFromDom(),
      });
      if (res.ok) {
        state.settings = res.settings;
        toast(t("toast.settingsSaved"), "ok");
      }
    });

    $("#btn-refresh-backups").addEventListener("click", () => loadBootstrap(true));
    $("#backups-list").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-restore-backup]");
      if (!btn) return;
      const bid = btn.dataset.restoreBackup;
      if (!confirm(t("backups.restoreConfirm", { id: bid }))) {
        return;
      }
      setBusy(btn, true, t("backups.btnRestoring"));
      try {
        const res = await apiPost("/api/backups/restore", { backup_id: bid });
        toast(
          res.ok
            ? t("toast.backupRestored", { restored: res.restored_count, removed: res.removed_new_count })
            : t("toast.backupErr", { errors: (res.errors || []).join("; ") }),
          res.ok ? "ok" : "err"
        );
        await loadBootstrap(true);
      } finally {
        setBusy(btn, false);
      }
    });
  }

  wireEvents();
  loadBootstrap(false);
})();
