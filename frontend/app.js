/* Antigravity Sync – interaktivní frontend */
(function () {
  "use strict";

  let sessionToken = window.__SYNC_TOKEN__ || "";

  const state = {
    bootstrapped: false,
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
    // Stav modálu pro import
    importContext: null, // { mode: "git"|"cloud"|"package", stageId?, repoDir?, folderPath?, inspection }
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
    return d.toLocaleString("cs-CZ", { dateStyle: "short", timeStyle: "short" });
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
      toast(data.message || "Nepodařilo se načíst data.", "err");
      return;
    }

    if (data.token) sessionToken = data.token;
    state.machine = data.machine;
    state.inventory = data.inventory;
    state.settings = data.settings;
    state.backups = data.backups || [];
    state.autosync = data.autosync || null;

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

    $("#crypto-backend-label").textContent = data.crypto_backend || "AES-256-GCM";
    renderHeader();
    renderCategories();
    renderTransportInputs(data.git_status, data.cloud_status);
    renderAutosyncView();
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
      pBadge.textContent = `⚠️ Běží: ${procs.slice(0, 2).join(", ")}${procs.length > 2 ? "…" : ""}`;
      pBadge.title = `Běžící procesy: ${procs.join(", ")}. Export je bezpečný; před importem konverzací doporučujeme Antigravity zavřít.`;
    } else {
      pBadge.className = "status-chip ok";
      pBadge.textContent = "✓ Antigravity neběží";
      pBadge.title = "Bezpečné pro import i konverzací.";
    }
    $("#nav-backup-count").textContent = String(state.backups.length);
    const pill = $("#nav-auto-pill");
    if (pill && state.autosync) {
      pill.textContent = state.autosync.enabled ? "ZAP" : "VYP";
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
      return (
        it.name.toLowerCase().includes(q) ||
        it.description.toLowerCase().includes(q) ||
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
    const secTxt = secretCount > 0 ? ` · 🔑 ${secretCount} obsahuje klíč/token` : "";
    $("#selection-summary").textContent =
      `Vybráno ${count} z ${state.inventory.items.length} položek (${formatBytes(totalSize)})${secTxt}`;
  }

  function surfaceBadge(surface) {
    const map = {
      core: ["Jádro", "badge-core"],
      desktop: ["Desktop", "badge-desktop"],
      ide: ["IDE", "badge-ide"],
      cli: ["CLI", "badge-cli"],
    };
    const [lbl, cls] = map[surface] || [surface, ""];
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

      let visibleItems = items;
      let moreBtnHtml = "";
      if (cat.key === "conversations" && !state.showAllConversations && !state.searchQuery.trim() && items.length > 25) {
        visibleItems = items.slice(0, 25);
        moreBtnHtml = `<button class="btn btn-secondary btn-sm full-width" data-action="show-all-convs">Zobrazit všechny konverzace (${items.length})</button>`;
      }

      const convQuickHtml =
        cat.key === "conversations"
          ? `<div class="conv-quick-bar">
               <span class="bar-label">Konverzace:</span>
               <button class="chip-btn" data-conv-pick="10">Posledních 10</button>
               <button class="chip-btn" data-conv-pick="30">Posledních 30</button>
               <button class="chip-btn" data-conv-pick="all">Všechny (${items.length})</button>
               <button class="chip-btn" data-conv-pick="0">Žádné</button>
             </div>`
          : "";

      const rowsHtml = visibleItems
        .map((it) => {
          const checked = state.selectedIds.has(it.id) ? "checked" : "";
          const secretBadge = it.has_secrets
            ? `<span class="badge ${it.risk === "sensitive" ? "badge-danger" : "badge-secret"}" title="Nalezené citlivé položky: ${escHtml((it.secret_fields || []).join(", "))}">🔑 Klíč/token</span>`
            : "";
          const extraDate = it.kind === "conversation" && it.mtime ? `<span class="badge">${escHtml(formatDate(it.mtime))}</span>` : "";
          return `
            <div class="item-row">
              <label class="item-label">
                <input type="checkbox" class="item-cb" data-id="${escHtml(it.id)}" ${checked} />
                <div>
                  <div class="item-name">${escHtml(it.name)}</div>
                  <div class="item-desc">${escHtml(it.description)}</div>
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
                <div class="cat-title">${escHtml(cat.label)}</div>
                <div class="cat-desc">${escHtml(cat.description)}</div>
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
      : `<div class="empty-state">Žádné položky neodpovídají filtru.</div>`;

    // Nastavit indeterminate stav u checkboxů kategorií
    $$(".cat-cb").forEach((cb) => {
      cb.indeterminate = cb.dataset.indeterminate === "1";
    });

    updateSelectionSummary();
  }

  function applyPreset(preset) {
    const items = state.inventory.items;
    state.selectedIds.clear();
    if (preset === "none") {
      // prázdné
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
    toast("Výběr byl aktualizován a uložen.", "ok");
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
    $("#git-commit-msg").value = s.git.commit_message || "údržba: synchronizace konfigurace Antigravity";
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
    const el = $("#git-status-card");
    if (!st) {
      el.textContent = "Stav repozitáře zatím není načten.";
      return;
    }
    if (!st.is_repo) {
      el.innerHTML = `<strong>Repozitář není inicializován</strong><br>Klikni na <em>Připravit / Naklonovat</em> nebo rovnou na <em>Exportovat</em>.`;
      return;
    }
    const ms = st.manifest_summary;
    const msLine = ms
      ? `Poslední export: <strong>${escHtml(ms.source_machine?.hostname || "?")}</strong> · ${escHtml(formatDate(ms.created_at))} (${ms.items_count} položek)`
      : "V repozitáři zatím není soubor manifest.json.";
    el.innerHTML = `
      <div><strong>Větev:</strong> ${escHtml(st.branch || "main")} &nbsp;·&nbsp; <strong>Remote:</strong> ${escHtml(st.remote_url || "jen lokální")}</div>
      <div><strong>Poslední commit:</strong> ${escHtml(st.last_commit || "žádný")}</div>
      <div>${msLine}</div>`;
  }

  function renderCloudSuggestions() {
    const wrap = $("#cloud-suggestions");
    const folders = (state.machine && state.machine.cloud_folders) || [];
    if (!folders.length) {
      wrap.innerHTML = "";
      return;
    }
    wrap.innerHTML =
      `<span class="bar-label">Nalezené cloud složky:</span>` +
      folders
        .map(
          (f) =>
            `<button class="chip-btn" data-cloud-suggest="${escHtml(f.suggested)}">📁 ${escHtml(f.label)}</button>`
        )
        .join("");
  }

  function renderCloudStatusCard(st) {
    const el = $("#cloud-status-card");
    if (!st) {
      el.textContent = "Vyber cloudovou složku (OneDrive, Google Drive, Dropbox nebo NAS).";
      return;
    }
    if (!st.has_manifest) {
      el.innerHTML = `Složka: <code>${escHtml(st.folder_path)}</code><br>Zatím prázdná (žádný export Antigravity Sync).`;
      return;
    }
    const ms = st.manifest_summary || {};
    el.innerHTML = `
      <div><strong>Složka připravena</strong> (${ms.items_count || 0} položek)</div>
      <div>Poslední export z PC <strong>${escHtml(ms.source_machine?.hostname || "?")}</strong> (${escHtml(formatDate(ms.created_at))})</div>`;
  }

  async function saveCurrentTransportSettings() {
    if (!state.bootstrapped) return;
    const payload = {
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
  function openImportModal(context) {
    state.importContext = context;
    state.importSelected = new Set();
    const insp = context.inspection;

    // Automaticky zaškrtnout nové a změněné položky
    (insp.items || []).forEach((it) => {
      if (it.sync_status === "new" || it.sync_status === "modified") {
        state.importSelected.add(it.id);
      }
    });

    const src = insp.source_machine || {};
    const modeLabel = { git: "GitHub / Git", cloud: "Cloudová složka", package: "Přenosný balíček" }[context.mode] || "";
    $("#import-modal-title").textContent = `Porovnání a import (${modeLabel})`;
    $("#import-modal-subtitle").textContent =
      `Zdroj: ${src.hostname || "neznámý PC"} (${src.username || "?"}) · Exportováno: ${formatDate(insp.created_at)}`;

    const c = insp.counts || { new: 0, modified: 0, same: 0 };
    $("#import-summary-pills").innerHTML = `
      <span class="badge badge-new">+ ${c.new} nových</span>
      <span class="badge badge-mod">~ ${c.modified} změněných</span>
      <span class="badge badge-same">= ${c.same} shodných</span>`;

    const procs = insp.running_processes || [];
    const warnBox = $("#import-running-warning");
    if (procs.length > 0) {
      warnBox.classList.remove("hidden");
      warnBox.innerHTML =
        `⚠️ Na tomto PC právě běží <strong>${escHtml(procs.join(", "))}</strong>. ` +
        `Pravidla, skilly, pluginy a MCP lze importovat hned, ale před importem <strong>konverzací (SQLite DB)</strong> Antigravity raději zavři.`;
      $("#imp-force-wrap").style.display = "inline-flex";
    } else {
      warnBox.classList.add("hidden");
      $("#imp-force-wrap").style.display = "none";
    }

    $("#imp-allow-running").checked = false;
    $("#import-result-box").classList.add("hidden");
    $("#import-result-box").innerHTML = "";
    renderImportItemsList();
    $("#import-modal").classList.remove("hidden");
  }

  function renderImportItemsList() {
    const ctx = state.importContext;
    if (!ctx) return;
    const hideSame = $("#imp-hide-same").checked;
    const items = (ctx.inspection.items || []).filter((it) => !hideSame || it.sync_status !== "same");

    if (!items.length) {
      $("#import-items-list").innerHTML = `<div class="empty-state">Všechny položky jsou na tomto PC již aktuální.</div>`;
      return;
    }

    const statusBadge = (it) => {
      if (it.sync_status === "new") return `<span class="badge badge-new">Nové</span>`;
      if (it.sync_status === "modified") {
        const dir = it.newer_side === "incoming" ? "příchozí novější" : "lokální novější";
        return `<span class="badge badge-mod">Změněno (${dir})</span>`;
      }
      return `<span class="badge badge-same">Shodné</span>`;
    };

    $("#import-items-list").innerHTML = items
      .map((it) => {
        const checked = state.importSelected.has(it.id) ? "checked" : "";
        const redTag = it.redacted ? `<span class="badge badge-secret">Redigované klíče</span>` : "";
        return `
          <div class="import-item-row">
            <label class="item-label">
              <input type="checkbox" class="imp-cb" data-imp-id="${escHtml(it.id)}" ${checked} />
              <div>
                <div class="item-name">${escHtml(it.name)}</div>
                <div class="item-desc">${escHtml(it.description)}</div>
              </div>
            </label>
            <div class="item-badges">
              ${statusBadge(it)}
              ${redTag}
              ${surfaceBadge(it.surface)}
              <span class="badge">${formatBytes(it.size_bytes)}</span>
              <button class="btn btn-ghost btn-sm" data-diff-id="${escHtml(it.id)}">Diff</button>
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
      toast(res.message || "Nepodařilo se načíst diff.", "err");
      return;
    }
    $("#diff-modal-title").textContent = `Rozdíly: ${itemId}`;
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
      toast("Vyber alespoň jednu položku k importu.", "warn");
      return;
    }

    const btn = $("#btn-run-import");
    setBusy(btn, true, "⏳ Importuji a zálohuji…");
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
            <strong>Chybějící rozšíření Antigravity IDE (${res.missing_extensions.length}):</strong>
            <code>${escHtml(res.missing_extensions.join(", "))}</code>
            <div style="margin-top:6px;">
              <button class="btn btn-accent btn-sm" id="btn-install-missing-ext" data-exts="${listJson}">
                🧩 Doinstalovat chybějící rozšíření do IDE
              </button>
            </div>
          </div>`;
      }

      box.innerHTML = `
        <div><strong>${res.ok ? "✓ Import úspěšně dokončen!" : "Import dokončen s chybami"}</strong></div>
        <div>Importováno položek: <strong>${res.imported_count || 0}</strong> · Automatická záloha: <code>${escHtml(res.backup_id || "—")}</code></div>
        ${warnsHtml}${errsHtml}${extHtml}`;

      toast(`Importováno ${res.imported_count || 0} položek.`, res.ok ? "ok" : "warn");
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
      hint.innerHTML = p
        ? `Použije cloudovou složku: <code>${escHtml(p)}</code>`
        : `<span style="color: var(--warn);">⚠️ Nejdříve nastav cestu v záložce Synchronizace → Cloud složka.</span>`;
    } else {
      const p = ($("#git-repo-dir").value || state.settings.git?.repo_dir || "").trim();
      const rem = ($("#git-remote-url").value || state.settings.git?.remote_url || "").trim();
      hint.innerHTML = `Použije Git repo: <code>${escHtml(p)}</code>${rem ? ` (${escHtml(rem)})` : " (jen lokální)"}`;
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
      nextEl.textContent = "⏳ Právě probíhá synchronizace…";
    } else if (a.enabled && a.next_run_at) {
      nextEl.textContent = `Příští automatická kontrola: ${formatDate(a.next_run_at)}`;
    } else if (a.enabled) {
      nextEl.textContent = `Aktivní (interval každých ${a.interval_minutes} min)`;
    } else {
      nextEl.textContent = "Automatická synchronizace je momentálně vypnutá.";
    }

    const banner = $("#auto-status-banner");
    const last = a.last_result;
    banner.innerHTML = `
      <div><strong>Stav plánovače:</strong> ${a.enabled ? "🟢 Zapnuto" : "⚪ Vypnuto"} &nbsp;·&nbsp; <strong>Start s Windows:</strong> ${a.windows_autostart ? "🟢 Zapnuto" : "⚪ Vypnuto"}</div>
      <div><strong>Poslední běh:</strong> ${last ? `${escHtml(formatDate(last.timestamp))} — ${escHtml(last.message)}` : "zatím nespouštěno"}</div>`;

    const logsEl = $("#auto-logs-list");
    const logs = a.logs || [];
    if (!logs.length) {
      logsEl.innerHTML = `<div class="empty-state">Zatím žádná historie automatické synchronizace.</div>`;
      return;
    }
    const trigMap = { timer: "Plánovač", startup: "Po startu", manual: "Ručně", cli: "CLI" };
    logsEl.innerHTML = logs
      .map((lg) => {
        const cls = !lg.ok ? "err" : (lg.warnings || []).length ? "warn" : "";
        const warns = (lg.warnings || []).map((w) => `<div class="muted">⚠️ ${escHtml(w)}</div>`).join("");
        return `
          <div class="auto-log-row ${cls}">
            <div class="auto-log-head">
              <strong>${lg.ok ? "✓" : "✕"} ${escHtml(lg.message)}</strong>
              <span class="badge">${escHtml(trigMap[lg.trigger] || lg.trigger)} · ${escHtml(lg.transport)} · ${escHtml(formatDate(lg.timestamp))}</span>
            </div>
            <div class="muted">Odesláno: ${lg.exported_count || 0} · Staženo: ${lg.imported_count || 0} · Shodných: ${lg.unchanged_count || 0}${lg.deferred_count ? ` · Odloženo chatů: ${lg.deferred_count}` : ""}</div>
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
    const surfaces = Object.values(m.surfaces || {})
      .map(
        (sf) => `
          <div class="diag-item">
            <strong>${sf.exists ? "✓" : "○"} ${escHtml(sf.label)}</strong>
            <div class="diag-path">${escHtml(sf.path)}</div>
          </div>`
      )
      .join("");
    $("#diagnostics-box").innerHTML = `
      <div class="diag-item"><strong>Počítač &amp; Uživatel</strong><div class="diag-path">${escHtml(m.hostname)} · ${escHtml(m.username)} · ${escHtml(m.os)}</div></div>
      <div class="diag-item"><strong>Domovská složka</strong><div class="diag-path">${escHtml(m.home)}</div></div>
      <div class="diag-item"><strong>Python &amp; Git</strong><div class="diag-path">Python ${escHtml(m.python)} · ${escHtml(m.git_version || "Git nenalezen")}</div></div>
      <div class="diag-item"><strong>Antigravity IDE CLI</strong><div class="diag-path">${escHtml(m.ide_cli || "Nenalezeno v PATH (rozšíření lze doinstalovat ručně)")}</div></div>
      ${surfaces}`;
  }

  function renderMappingsList(rules) {
    const wrap = $("#mappings-list");
    if (!rules.length) {
      wrap.innerHTML = `<div class="muted">Zatím žádná vlastní pravidla (stačí výchozí automatické mapování domovské složky).</div>`;
      return;
    }
    wrap.innerHTML = rules
      .map(
        (r, idx) => `
          <div class="mapping-row" data-map-idx="${idx}">
            <input type="text" class="input map-from" value="${escHtml(r.from || "")}" placeholder="Zdrojová cesta (např. D:\\Prace)" />
            <span class="mapping-arrow">→</span>
            <input type="text" class="input map-to" value="${escHtml(r.to || "")}" placeholder="Cílová cesta (např. C:\\laragon\\www)" />
            <button class="btn btn-danger btn-sm" data-del-map="${idx}">✕</button>
          </div>`
      )
      .join("");
  }

  function readMappingsFromDom() {
    return $$(".mapping-row").map((row) => ({
      from: row.querySelector(".map-from").value.trim(),
      to: row.querySelector(".map-to").value.trim(),
      enabled: true,
    })).filter((r) => r.from || r.to);
  }

  // ---------- Pohled: Zálohy ----------
  function renderBackups() {
    const wrap = $("#backups-list");
    if (!state.backups.length) {
      wrap.innerHTML = `<div class="empty-state">Zatím nebyla vytvořena žádná záloha. Vytvoří se automaticky při prvním importu.</div>`;
      return;
    }
    wrap.innerHTML = state.backups
      .map(
        (b) => `
          <div class="backup-row">
            <div>
              <strong>${escHtml(b.id)}</strong>
              <div class="muted">${escHtml(formatDate(b.created_at))} · ${b.entries_count} cest · ${formatBytes(b.size_bytes)}</div>
            </div>
            <button class="btn btn-secondary btn-sm" data-restore-backup="${escHtml(b.id)}">↩️ Obnovit tuto zálohu</button>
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
      setBusy(btn, true, "↻ Skenuji…");
      try {
        await loadBootstrap(true);
        toast("Složky Antigravity byly znovu naskenovány.", "ok");
      } finally {
        setBusy(btn, false);
      }
    });

    // Uložit výběr
    $("#btn-save-selection").addEventListener("click", async () => {
      await saveCurrentTransportSettings();
      toast("Výběr položek a nastavení přenosů uloženy.", "ok");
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
    [
      "#git-repo-dir", "#git-remote-url", "#git-branch", "#git-commit-msg",
      "#cloud-folder-path",
    ].forEach((sel) => {
      $(sel).addEventListener("input", () => {
        updateAutoTargetHint();
        scheduleAutoSave();
      });
    });
    ["#git-redact", "#cloud-redact", "#pkg-encrypt", "#pkg-redact"].forEach((sel) => {
      $(sel).addEventListener("change", () => scheduleAutoSave());
    });

    // Výběr složek (nativní dialog)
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
      setBusy(btn, true, "⏳ Připravuji…");
      try {
        await saveCurrentTransportSettings();
        const res = await apiPost("/api/git/init", {
          repo_dir: $("#git-repo-dir").value.trim(),
          remote_url: $("#git-remote-url").value.trim(),
          branch: $("#git-branch").value.trim() || "main",
        });
        showGitLog(res.logs);
        if (res.status) renderGitStatusCard(res.status);
        toast(res.message || (res.ok ? "Repozitář připraven." : "Chyba Gitu."), res.ok ? "ok" : "err");
      } finally {
        setBusy(btn, false);
      }
    });

    $("#btn-git-export").addEventListener("click", async () => {
      const btn = $("#btn-git-export");
      setBusy(btn, true, "⏳ Exportuji a pushuji…");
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
        toast(res.message || "Hotovo.", res.ok ? "ok" : "err");
      } finally {
        setBusy(btn, false);
      }
    });

    $("#btn-git-pull").addEventListener("click", async () => {
      const btn = $("#btn-git-pull");
      setBusy(btn, true, "⏳ Stahuji z Gitu…");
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
          toast(res.message || "Chyba při stahování z Gitu.", "err");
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
      setBusy(btn, true, "⏳ Exportuji do cloudu…");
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
            ? ` (aktualizováno ${exp.updated_count}, beze změny přeskočeno ${exp.reused_count})`
            : "";
        toast((res.message || "Hotovo.") + detail, res.ok ? "ok" : "err");
      } finally {
        setBusy(btn, false);
      }
    });

    $("#btn-cloud-inspect").addEventListener("click", async () => {
      const btn = $("#btn-cloud-inspect");
      setBusy(btn, true, "⏳ Načítám složku…");
      try {
        await saveCurrentTransportSettings();
        const folderPath = $("#cloud-folder-path").value.trim();
        const res = await apiPost("/api/cloud/inspect", { folder_path: folderPath });
        if (res.status) renderCloudStatusCard(res.status);
        if (!res.ok) {
          toast(res.message || "Ve složce zatím není žádný export.", "warn");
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
        toast("Zadej heslo pro šifrování, nebo vypni volbu Zaheslovat balíček.", "warn");
        $("#pkg-export-password").focus();
        return;
      }
      const btn = $("#btn-pkg-export");
      setBusy(btn, true, "⏳ Vytvářím balíček…");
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
          const err = await res.json().catch(() => ({ message: "Export selhal." }));
          toast(err.message || "Export balíčku selhal.", "err");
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
        toast(`Balíček ${filename} stažen (${res.headers.get("X-Export-Count") || "?"} položek).`, "ok");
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
      lbl.textContent = `Vybrán soubor: ${file.name} (${formatBytes(file.size)})`;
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
        toast("Nejdříve vyber nebo přetáhni soubor .agysync nebo .zip.", "warn");
        return;
      }
      const btn = $("#btn-pkg-stage");
      setBusy(btn, true, "⏳ Otevírám balíček…");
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
          toast(data.message || "Nepodařilo se otevřít balíček.", "err");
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
      setBusy(btn, true, "⏳ Instaluji rozšíření do IDE…");
      try {
        const res = await apiPost("/api/ide/install-extensions", { extension_ids: ids });
        toast(
          res.ok
            ? `Nainstalováno ${ids.length} rozšíření do Antigravity IDE.`
            : res.message || "Některá rozšíření se nepodařilo nainstalovat.",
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
        if (!silent) toast("Nastavení automatické synchronizace uloženo.", "ok");
      } else if (!silent) {
        toast(res.message || "Uložení selhalo.", "err");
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
      setBusy(btn, true, "⏳ Ukládám…");
      try {
        await saveAutosyncConfig(false);
      } finally {
        setBusy(btn, false);
      }
    });

    $("#btn-auto-run-now").addEventListener("click", async () => {
      if (!state.bootstrapped) {
        toast("Chvilku strpení, ještě se načítá seznam položek…", "warn");
        return;
      }
      const btn = $("#btn-auto-run-now");
      setBusy(btn, true, "⏳ Synchronizuji…");
      try {
        await saveAutosyncConfig(true);
        const res = await apiPost("/api/autosync/run-now", {});
        if (res.autosync) state.autosync = res.autosync;
        renderHeader();
        renderAutosyncView(false);
        const msg = res.result?.message || res.message || "Synchronizace dokončena.";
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
      renderAutosyncView();
      toast(res.message || "Nastavení startu Windows aktualizováno.", res.ok ? "ok" : "err");
    });

    $("#btn-auto-refresh").addEventListener("click", async () => {
      const res = await apiGet("/api/autosync/status");
      if (res.ok && res.autosync) {
        state.autosync = res.autosync;
        renderHeader();
        renderAutosyncView();
      }
    });

    $("#btn-shutdown-server").addEventListener("click", async () => {
      if (!confirm("Opravdu chceš ukončit lokální server Antigravity Sync (včetně plánovače na pozadí)?")) {
        return;
      }
      const res = await apiPost("/api/shutdown", {});
      toast(res.message || "Server byl ukončen.", "warn");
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
        toast("Nastavení a mapování cest uloženo.", "ok");
      }
    });

    $("#btn-refresh-backups").addEventListener("click", () => loadBootstrap(true));
    $("#backups-list").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-restore-backup]");
      if (!btn) return;
      const bid = btn.dataset.restoreBackup;
      if (!confirm(`Opravdu chceš obnovit zálohu ${bid}? Přepíše aktuální soubory zpět na stav před importem.`)) {
        return;
      }
      setBusy(btn, true, "⏳ Obnovuji…");
      try {
        const res = await apiPost("/api/backups/restore", { backup_id: bid });
        toast(
          res.ok
            ? `Záloha obnovena (vráceno ${res.restored_count}, odstraněno ${res.removed_new_count} nových).`
            : `Obnovení hlásí chyby: ${(res.errors || []).join("; ")}`,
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
