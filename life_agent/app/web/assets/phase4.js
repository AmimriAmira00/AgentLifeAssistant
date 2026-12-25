/* Phase 4 UI: proactive assistance, inspectable memory, security/privacy/backups. */
function phase4OverviewCard(data) {
  const count = (data.proactive_open || 0);
  return `<div class="panel" style="margin-top:14px"><div class="panel-head"><div><h2>Proactive watch</h2><p>Optional early warnings — never applied without approval</p></div><button class="button ghost" data-view="proactive">Open</button></div>
    <p class="subtle">${count ? `<b>${count}</b> open suggestion(s) from the last scan.` : "No open suggestions yet. Enable proactive mode in Settings or run a scan on the Proactive page."}</p></div>`;
}

function renderProactive() {
  const view = $("#view-proactive"); if (!view) return;
  view.innerHTML = `<div class="page-heading"><div><div class="eyebrow">EARLY WARNINGS · APPROVAL REQUIRED</div><h1>Proactive assistance</h1><p>Detects deadline clusters, overloaded days, repeated postponements, at-risk projects, urgent email tasks, conflicts and tasks with no free slot.</p></div><button class="button" id="p4Scan">Run scan now</button></div>
    <div class="dash-grid"><div><div id="p4Insights"><div class="empty-state"><span class="spinner"></span> Loading insights…</div></div></div>
    <div><div class="panel"><div class="panel-head"><h2>How proactive should I be?</h2></div>
      <form id="p4ConfigForm">
        <div class="form-group"><label><input type="checkbox" id="p4Enabled"> Enable proactive notifications</label></div>
        <div class="form-group"><label>Level</label><select class="field" id="p4Mode">
          <option value="minimal">Minimal — important deadlines only</option>
          <option value="balanced">Balanced — suggest improvements when necessary</option>
          <option value="proactive">Proactive — regularly identify potential problems</option></select></div>
        <div class="form-actions"><button class="button" type="submit">Save settings</button><button class="button ghost" type="button" id="p4Digest">Send digest email</button></div>
      </form>
      <p class="subtle" style="margin-top:12px">Suggestions are informational only. No task, event, or email is changed without your explicit approval.</p>
    </div></div></div>`;
  async function load() {
    try {
      const [cfg, insights] = await Promise.all([api("/api/proactive/config"), api("/api/proactive/insights?status=all&limit=50")]);
      $("#p4Enabled").checked = !!cfg.enabled;
      $("#p4Mode").value = cfg.mode || "minimal";
      const open = insights.filter(i => i.status === "open");
      $("#p4Insights").innerHTML = open.length ? open.map(i => `<div class="panel" style="margin-bottom:10px">
        <div class="panel-head"><div><h2>${esc(i.title)}</h2><p>${esc(i.kind)} · ${esc(i.day)} · ${esc(i.severity)}</p></div><span class="pill">${esc(i.severity)}</span></div>
        <p>${esc(i.detail)}</p>
        ${(i.suggestions || []).map(s => `<p class="subtle">• ${esc(s)}</p>`).join("")}
        <div class="form-actions"><button class="button" data-insight="${i.id}" data-status="acted">Mark addressed</button><button class="button ghost" data-insight="${i.id}" data-status="dismissed">Dismiss</button></div></div>`).join("")
        : `<div class="empty-state">No open suggestions. Click <b>Run scan now</b> to inspect your current workload and deadlines.</div>`;
      $$('#p4Insights [data-insight]').forEach(b => b.onclick = async () => {
        try { await api(`/api/proactive/insights/${b.dataset.insight}`, {method:"PATCH", body:JSON.stringify({status:b.dataset.status})}); toast("Insight updated."); load(); }
        catch (e) { toast(e.message, true); }
      });
    } catch (e) { $("#p4Insights").innerHTML = `<div class="empty-state">${esc(e.message)}</div>`; }
  }
  $("#p4ConfigForm").onsubmit = async e => {
    e.preventDefault();
    try { await api("/api/proactive/config", {method:"PUT", body:JSON.stringify({enabled:$("#p4Enabled").checked, mode:$("#p4Mode").value})}); toast("Proactive settings saved."); load(); }
    catch (err) { toast(err.message, true); }
  };
  $("#p4Scan").onclick = async () => {
    try { const r = await api("/api/proactive/scan?days=7", {method:"POST"}); toast(`Scan complete: ${r.new_insights} new insight(s).`); load(); }
    catch (e) { toast(e.message, true); }
  };
  $("#p4Digest").onclick = async () => {
    try { const r = await api("/api/proactive/notify", {method:"POST"}); toast(r.skipped ? "Nothing to send." : "Digest queued."); }
    catch (e) { toast(e.message, true); }
  };
  load();
}

function renderMemory() {
  const view = $("#view-memory"); if (!view) return;
  view.innerHTML = `<div class="page-heading"><div><div class="eyebrow">SEPARATED, INSPECTABLE STORES</div><h1>Agent memory</h1><p>Conversations, preferences, task/project history, approved decisions, documents and integration status are stored separately. Outdated notes are flagged and never treated as current.</p></div><button class="button" id="p4MemAdd">＋ Add a note</button></div>
    <div class="dash-grid"><div><div id="p4MemList"><div class="empty-state"><span class="spinner"></span> Loading memories…</div></div></div>
    <div><div class="panel"><div class="panel-head"><h2>Memory stores</h2></div><div id="p4MemOverview"><div class="empty-state"><span class="spinner"></span> Loading…</div></div></div></div></div>`;
  async function load() {
    try {
      const [overview, rows] = await Promise.all([api("/api/memory/overview"), api("/api/memory?include_stale=true")]);
      const c = overview.conversation_memory, h = overview.task_and_project_history;
      $("#p4MemOverview").innerHTML = `<p class="subtle"><b>Conversations:</b> ${c.conversations} chats, ${c.messages} messages (last 20 turns used)</p>
        <p class="subtle"><b>Tasks & projects:</b> ${h.active_tasks} active, ${h.completed_tasks} completed, ${h.projects} projects</p>
        <p class="subtle"><b>Documents:</b> ${overview.document_knowledge.documents} indexed</p>
        <p class="subtle"><b>Integrations:</b> ${overview.integration_context.length} account(s); tokens are never shown</p>
        <p class="subtle">${esc(overview.privacy_note)}</p>`;
      $("#p4MemList").innerHTML = rows.length ? rows.map(m => `<div class="panel" style="margin-bottom:10px">
        <div class="panel-head"><div><h2>[${esc(m.category)}] ${esc(m.key)}</h2><p>${esc(m.confidence)} · ${esc(m.source)} · updated ${esc(String(m.updated_at).slice(0,19))}${m.is_stale ? " · <b>OUTDATED</b>" : ""}</p></div></div>
        <p>${esc(m.content)}</p>
        <div class="form-actions"><button class="button ghost" data-correct="${m.id}">Correct</button><button class="button ghost" data-delete="${m.id}">Delete</button></div></div>`).join("")
        : `<div class="empty-state">No saved memory notes. Tasks, preferences, projects, conversations and documents live in their own stores.</div>`;
      $$('#p4MemList [data-delete]').forEach(b => b.onclick = async () => {
        if (!confirm("Delete this memory note permanently?")) return;
        try { await api(`/api/memory/${b.dataset.delete}`, {method:"DELETE"}); toast("Memory deleted."); load(); }
        catch (e) { toast(e.message, true); }
      });
      $$('#p4MemList [data-correct]').forEach(b => b.onclick = () => {
        const row = rows.find(r => String(r.id) === b.dataset.correct);
        openModal("CORRECT MEMORY", "Update what is remembered", `<form id="p4CorrectForm"><div class="form-group"><label>Corrected note</label><textarea class="field" id="p4CorrectText" rows="4" required>${esc(row.content)}</textarea></div>
          <div class="form-actions"><button class="button" type="submit">Save correction</button></div></form>`);
        $("#p4CorrectForm").onsubmit = async e => {
          e.preventDefault();
          try { await api(`/api/memory/${row.id}`, {method:"PATCH", body:JSON.stringify({content:$("#p4CorrectText").value})}); closeModal(); toast("Correction saved."); load(); }
          catch (err) { toast(err.message, true); }
        };
      });
    } catch (e) { $("#p4MemList").innerHTML = `<div class="empty-state">${esc(e.message)}</div>`; }
  }
  $("#p4MemAdd").onclick = () => openModal("NEW MEMORY", "Save a long-term note", `<form id="p4NewMem"><div class="form-group"><label>Category</label><select class="field" id="p4MemCat"><option>preference</option><option>fact</option><option>decision</option><option>document_note</option><option>integration_context</option></select></div>
    <div class="form-group"><label>Key (optional; same key replaces old note)</label><input class="field" id="p4MemKey" maxlength="120"></div>
    <div class="form-group"><label>Note (never include passwords or tokens)</label><textarea class="field" id="p4MemContent" rows="4" required maxlength="2000"></textarea></div>
    <div class="form-actions"><button class="button" type="submit">Save note</button></div></form>`);
  const addFormHandler = () => {
    const f = $("#p4NewMem"); if (!f) return;
    f.onsubmit = async e => {
      e.preventDefault();
      try { await api("/api/memory", {method:"POST", body:JSON.stringify({category:$("#p4MemCat").value, key:$("#p4MemKey").value || null, content:$("#p4MemContent").value})}); closeModal(); toast("Memory saved."); load(); }
      catch (err) { toast(err.message, true); }
    };
  };
  $("#p4MemAdd").addEventListener("click", () => setTimeout(addFormHandler, 0));
  load();
}

function renderSecurity() {
  const view = $("#view-security"); if (!view) return;
  view.innerHTML = `<div class="page-heading"><div><div class="eyebrow">LOCAL FIRST · TRANSPARENT</div><h1>Security, privacy &amp; backups</h1><p>Authentication, local vs cloud processing, audit trail, verified backups, export and deletion.</p></div><button class="button" id="p4BackupNow">＋ Create backup</button></div>
    <div class="dash-grid"><div>
      <div class="panel"><div class="panel-head"><h2>What is local vs external</h2></div><div id="p4Privacy"><div class="empty-state"><span class="spinner"></span> Loading…</div></div></div>
      <div class="panel" style="margin-top:14px"><div class="panel-head"><h2>Backups</h2></div><div id="p4Backups"><div class="empty-state"><span class="spinner"></span> Loading…</div></div></div>
      <div class="panel" style="margin-top:14px"><div class="panel-head"><h2>Export &amp; delete</h2></div>
        <div class="form-actions"><button class="button" id="p4Export">Download JSON export</button></div>
        <p class="subtle" style="margin-top:14px">Permanent deletion requires the exact phrase <b>DELETE ALL MY DATA</b>; a safety backup is created first.</p>
        <div class="form-group"><input class="field" id="p4DeletePhrase" placeholder="DELETE ALL MY DATA"></div>
        <div class="form-actions"><button class="button ghost" id="p4DeleteAll">Delete all my data</button></div>
      </div></div>
    <div>
      <div class="panel"><div class="panel-head"><h2>Local authentication</h2></div><div id="p4Auth"></div></div>
      <div class="panel" style="margin-top:14px"><div class="panel-head"><h2>Security audit log</h2></div><div id="p4Audit"></div></div>
    </div></div>`;
  async function load() {
    try {
      const [privacy, auth, backups, audit] = await Promise.all([api("/api/privacy"), api("/api/auth/status"), api("/api/backups"), api("/api/audit?limit=30")]);
      $("#p4Privacy").innerHTML = `<p><b>Chat LLM:</b> ${esc(privacy.llm_provider)} · <b>Embeddings:</b> ${esc(privacy.embedding_provider)}</p>
        <p class="subtle">${esc(privacy.sent_to_llm)}</p><p class="subtle">${esc(privacy.sent_to_embedding_service)}</p>
        <p class="subtle">${esc(privacy.untrusted_data_policy)}</p>
        <p class="subtle"><b>Always local:</b> ${privacy.local_only_processing.map(esc).join("; ")}</p>`;
      $("#p4Auth").innerHTML = `<p class="subtle">Status: <b>${auth.enabled ? "enabled" : "disabled"}</b> · Credentials: <b>${auth.configured ? "configured" : "not set"}</b> · Active sessions: ${auth.active_sessions}</p>
        <p class="subtle">Create credentials with <code>python run.py auth-setup</code> or POST <code>/api/auth/setup</code>, then enable authentication.</p>`;
      $("#p4Backups").innerHTML = backups.length ? backups.map(b => `<div style="border-top:1px solid var(--line);padding:10px 0">
        <b>${esc(b.filename)}</b><div class="subtle">${esc(b.kind)} · ${b.size_bytes} bytes · ${esc(String(b.created_at).slice(0,19))} · ${b.exists ? "present" : "missing"}</div>
        <div class="form-actions"><button class="button ghost" data-verify="${esc(b.filename)}">Verify</button>${b.exists ? `<button class="button ghost" data-restore="${esc(b.filename)}">Restore</button>` : ""}</div></div>`).join("")
        : `<div class="empty-state">No backups yet.</div>`;
      $$('#p4Backups [data-verify]').forEach(b => b.onclick = async () => {
        try { await api(`/api/backups/${encodeURIComponent(b.dataset.verify)}/verify`); toast("Checksum and SQLite integrity OK."); }
        catch (e) { toast(e.message, true); }
      });
      $$('#p4Backups [data-restore]').forEach(b => b.onclick = async () => {
        if (!confirm(`Restore ${b.dataset.restore}? A safety backup is created first; restart the app afterwards.`)) return;
        try { const r = await api("/api/backups/restore", {method:"POST", body:JSON.stringify({filename:b.dataset.restore})}); toast(`Restored. Safety backup: ${r.safety_backup}`); }
        catch (e) { toast(e.message, true); }
      });
      $("#p4Audit").innerHTML = audit.length ? audit.slice(0,20).map(a => `<div class="subtle" style="padding:5px 0;border-bottom:1px solid var(--line)">${esc(String(a.created_at).slice(0,19))} · ${esc(a.actor)} · ${esc(a.action)} ${a.detail ? "· " + esc(a.detail) : ""}</div>`).join("")
        : `<div class="empty-state">No audit events yet.</div>`;
    } catch (e) { toast(e.message, true); }
  }
  $("#p4BackupNow").onclick = async () => {
    try { const r = await api("/api/backups", {method:"POST", body:"{}"}); toast(`Backup ${r.filename} created.`); load(); }
    catch (e) { toast(e.message, true); }
  };
  $("#p4Export").onclick = async () => {
    try {
      const data = await api("/api/data/export");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type:"application/json"}));
      a.download = "life_agent_export.json"; a.click(); URL.revokeObjectURL(a.href);
    } catch (e) { toast(e.message, true); }
  };
  $("#p4DeleteAll").onclick = async () => {
    if ($("#p4DeletePhrase").value !== "DELETE ALL MY DATA") { toast('Type "DELETE ALL MY DATA" first.', true); return; }
    if (!confirm("Permanently delete all user data? A safety backup is created first.")) return;
    try { const r = await api("/api/data/delete-all", {method:"POST", body:JSON.stringify({confirmation:"DELETE ALL MY DATA"})}); toast(`Deleted. Safety backup: ${r.safety_backup}. Restart the app.`); load(); }
    catch (e) { toast(e.message, true); }
  };
  load();
}

function phase4SettingsCard() {
  const el = $("#p4SettingsCard"); if (!el) return;
  api("/api/privacy").then(p => {
    el.innerHTML = `<div class="panel-head"><div><h2>Privacy &amp; processing</h2><p>Chat: <b>${esc(p.llm_provider)}</b> · Embeddings: <b>${esc(p.embedding_provider)}</b></p></div><button class="button ghost" data-view="security">Security &amp; data</button></div>
      <p class="subtle">${esc(p.sent_to_llm)}</p>
      <p class="subtle">OAuth tokens, app passwords, API keys and encryption keys are never sent automatically.</p>`;
    $$('#p4SettingsCard [data-view]').forEach(b => b.onclick = () => go(b.dataset.view));
  }).catch(() => { el.innerHTML = `<p class="subtle">Privacy information unavailable.</p>`; });
}
