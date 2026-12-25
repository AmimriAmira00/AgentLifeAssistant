/* Phase 3 UI: projects, habits, insights, working preferences, adaptive replanning. */
const p3Day = () => dayKey(new Date());
const p3Fmt = v => v ? timeOf(v) : "—";

function phase3OverviewCard(data) {
  const ins = data.insights || {};
  const c = ins.completed_vs_planned || {};
  const ev = ins.estimated_vs_actual || {};
  const h = data.habits || {};
  const projects = data.projects || [];
  const active = projects.filter(p => p.status === "active" || p.status === "on_hold");
  return `<div class="panel" style="margin-top:14px"><div class="panel-head"><div><h2>Productivity insights</h2><p>Confirmed counts and estimates — no productivity score</p></div><button class="text-button" data-view="insights">Full insights ↗</button></div>
    <div class="setting-row"><div class="setting-copy"><b>Completed vs planned</b><span>${c.completed_in_window ?? 0} completed · ${c.completed_with_focus_block ?? 0} had an approved focus block · ${c.planned_tasks_still_open ?? 0} planned still open</span></div></div>
    <div class="setting-row"><div class="setting-copy"><b>Estimated vs actual duration</b><span>${ev.average_estimated_minutes ?? "—"} min est. vs ${ev.average_actual_minutes ?? "—"} min actual (${ev.sample_size ?? 0} completed tasks with both)</span></div></div>
    <div class="setting-row"><div class="setting-copy"><b>Habits today</b><span>${h.completed_today ?? 0} of ${h.due_today ?? 0} due completed</span></div></div>
    <div class="setting-row"><div class="setting-copy"><b>Active projects</b><span>${active.length ? active.slice(0,3).map(p => `${esc(p.name)} ${p.progress_percent}%`).join(" · ") : "None yet"}</span></div></div>
    ${(ins.unrealistic_planning_signals || []).length ? `<p class="subtle" style="font-size:10px;line-height:1.6;margin-top:8px">${esc(ins.unrealistic_planning_signals[0])}</p>` : ""}
  </div>`;
}

function phase3PlanExtras() {
  return `<div class="panel" style="margin-top:14px"><div class="panel-head"><div><h2>Adaptive replanning</h2><p>React to earlier deadlines, lost time, overruns or preference changes while preserving unaffected commitments</p></div><button class="button secondary small" id="p3DetectChanges">Detect changes</button></div>
    <div id="p3Changes" class="subtle" style="line-height:1.7">Click “Detect changes” to see what shifted in your real data.</div>
    <div class="form-grid" style="margin-top:10px"><div class="form-group"><label>Horizon (days)</label><input class="field" id="p3Horizon" type="number" min="1" max="7" value="2"></div></div>
    <div class="form-actions"><button class="button small" id="p3ProposeReplan">Propose partial replan</button></div>
    <div id="p3Proposal"></div>
    <div id="p3ReplanHistory" style="margin-top:10px"></div>
  </div>
  <div class="panel" style="margin-top:14px"><div class="panel-head"><div><h2>Multi-day time blocks</h2><p>Preference-aware schedule for the next days (estimate, not a commitment)</p></div><button class="button secondary small" id="p3BuildBlocks">Build blocks</button></div><div id="p3Blocks" class="subtle">No blocks computed yet.</div></div>`;
}

function bindPhase3Plan() {
  const horizon = () => Math.max(1, Math.min(7, parseInt($("#p3Horizon")?.value || "1", 10) || 1));
  $("#p3DetectChanges")?.addEventListener("click", async () => {
    try {
      const r = await api(`/api/replans/changes?day=${p3Day()}&horizon_days=${horizon()}`);
      $("#p3Changes").innerHTML = r.changes.length
        ? r.changes.map(c => `<div class="task-row"><span class="task-title"><b>${esc(c.kind.replace(/_/g, " "))}</b><br><span class="subtle">${esc(c.detail || "")}</span></span></div>`).join("")
        : "No significant schedule changes detected from your saved records.";
    } catch (e) { toast(e.message, true); }
  });
  $("#p3ProposeReplan")?.addEventListener("click", async () => {
    try {
      const p = await api("/api/replans/propose", { method: "POST", body: JSON.stringify({ day: p3Day(), horizon_days: horizon(), auto_detect: true }) });
      const e = p.explanation || {};
      $("#p3Proposal").innerHTML = `<div class="panel" style="background:var(--mint)"><div class="panel-head"><div><h2>Proposal #${p.proposal_id}</h2><p>${esc(e.summary || "")}</p></div><span class="agenda-tag">NEEDS APPROVAL</span></div>
        <div class="subtle" style="line-height:1.7"><b>What changed</b><br>${(e.what_changed || []).map(x => "• " + esc(x)).join("<br>")}</div>
        <div class="subtle" style="line-height:1.7;margin-top:8px"><b>Affected tasks</b><br>${(e.affected_tasks || []).length ? (e.affected_tasks || []).map(t => `• ${esc(t.title)} (${esc(t.change)})`).join("<br>") : "None"}</div>
        <div class="subtle" style="line-height:1.7;margin-top:8px"><b>Why this order</b><br>${(e.why_new_order || []).map(x => "• " + esc(x)).join("<br>")}</div>
        <div class="subtle" style="line-height:1.7;margin-top:8px"><b>Cannot fit / blocked</b><br>${(e.cannot_fit || []).length ? (e.cannot_fit || []).map(x => "• " + esc(x.title || x.reason) + (x.reason ? ` — ${esc(x.reason)}` : "")).join("<br>") : "Nothing left out"}</div>
        <div class="form-actions"><button class="button small" id="p3ApproveReplan" data-id="${p.proposal_id}">✓ Approve replan</button><button class="button ghost small" id="p3RejectReplan" data-id="${p.proposal_id}">Reject</button></div></div>`;
      $("#p3ApproveReplan").onclick = async () => {
        try { const r = await api(`/api/replans/${p.proposal_id}/approve`, { method: "POST" }); toast(`Replan applied: ${r.saved_count} block(s) saved`); await refresh(); renderPlan(); }
        catch (err) { toast(err.message, true); }
      };
      $("#p3RejectReplan").onclick = async () => {
        try { await api(`/api/replans/${p.proposal_id}/reject`, { method: "POST" }); toast("Replan rejected"); $("#p3Proposal").innerHTML = ""; }
        catch (err) { toast(err.message, true); }
      };
      await p3LoadReplanHistory();
    } catch (e) { toast(e.message, true); }
  });
  $("#p3BuildBlocks")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/time-blocks", { method: "POST", body: JSON.stringify({ start_day: p3Day(), days: horizon(), include_habits: true }) });
      $("#p3Blocks").innerHTML = `<p class="subtle">${esc(r.explanation)}</p>` +
        (r.blocks.length ? r.blocks.map(b => `<div class="task-row"><span class="task-title"><b>${esc(b.title)}</b><br><span class="subtle">${esc(shortDate(b.start, { weekday: "short", month: "short", day: "numeric" }))} · ${p3Fmt(b.start)} – ${p3Fmt(b.end)} · ${b.estimated_minutes} min (estimate) · ${esc(b.reason)}</span></span></div>`).join("") : "No blocks fit.") +
        (r.unscheduled_tasks.length ? `<p class="subtle"><b>Did not fit:</b> ${r.unscheduled_tasks.map(u => `${esc(u.title)} (${esc(u.reason)})`).join("; ")}</p>` : "");
    } catch (e) { toast(e.message, true); }
  });
  p3LoadReplanHistory();
}

async function p3LoadReplanHistory() {
  const target = $("#p3ReplanHistory");
  if (!target) return;
  try {
    const rows = await api("/api/replans?limit=8");
    target.innerHTML = rows.length ? `<div class="subtle" style="margin-top:8px"><b>Recent replan proposals</b><br>${rows.map(r => `#${r.proposal_id} · ${esc(r.day)} · ${esc(r.status)} · ${(r.triggers || []).length} signal(s)`).join("<br>")}</div>` : "";
  } catch {}
}

function renderProjects() {
  const view = $("#view-projects"); if (!view) return;
  view.innerHTML = `<div class="page-heading"><div><div class="eyebrow">DELIVERABLES AND DEPENDENCIES</div><h1>Projects</h1><p>Track milestones, progress, blocked tasks and what is holding a project back.</p></div><button class="button" id="p3NewProject">＋ New project</button></div>
    <div class="dash-grid"><div><div id="p3ProjectsList"><div class="empty-state"><span class="spinner"></span> Loading projects…</div></div></div>
    <div><div class="panel"><div class="panel-head"><div><h2>Add a milestone</h2><p>Milestones belong to a project</p></div></div>
      <form id="p3MilestoneForm"><div class="form-group"><label>Project</label><select class="field" id="p3MsProject"></select></div>
      <div class="form-group"><label>Title</label><input class="field" id="p3MsTitle" required maxlength="240"></div>
      <div class="form-group"><label>Due (optional)</label><input class="field" id="p3MsDue" type="datetime-local"></div>
      <div class="form-actions"><button class="button" type="submit">Add milestone</button></div></form></div>
      <div class="panel" style="margin-top:14px"><div class="panel-head"><h2>How progress is calculated</h2></div><p class="subtle" style="line-height:1.7">Progress is the average of per-task progress values you or the assistant recorded; completion is the share of project tasks marked done. Blocking tasks are those that other active tasks depend on. These are project metrics, not a personal productivity score.</p></div></div></div>`;
  async function load() {
    try {
      const rows = await api("/api/projects");
      state.p3projects = rows;
      $("#p3ProjectsList").innerHTML = rows.length ? rows.map(p => `<div class="panel">
        <div class="panel-head"><div><h2>${esc(p.name)}</h2><p>${esc(p.description || "")} · ${esc(p.status)}${p.due_at ? " · due " + esc(shortDate(p.due_at)) : ""}</p></div><span class="agenda-tag">${p.progress_percent}% PROGRESS</span></div>
        <div class="subtle" style="line-height:1.8">${p.completed_tasks}/${p.task_count} tasks completed · ${p.active_tasks} active · ${p.blocked_tasks.length} blocked · ${p.milestones_completed}/${p.milestones.length} milestones${p.is_overdue ? " · <span class='overdue'>DEADLINE PASSED</span>" : ""}</div>
        ${p.blocked_tasks.length ? `<p class="subtle">Blocked: ${p.blocked_tasks.map(t => esc(t.title)).join(", ")}</p>` : ""}
        ${p.blocking_tasks.length ? `<p class="subtle"><b>Blocking progress:</b> ${p.blocking_tasks.map(b => esc(b.reason)).join(" ")}</p>` : ""}
        ${p.external_prerequisites.length ? `<p class="subtle"><b>Waiting on:</b> ${p.external_prerequisites.map(x => esc(x.reason)).join(" ")}</p>` : ""}
        ${p.milestones.length ? `<div style="margin-top:8px">${p.milestones.map(m => `<div class="task-row"><span class="task-title">${esc(m.title)} ${m.due_at ? "· " + esc(shortDate(m.due_at)) : ""}</span>${m.status === "completed" ? `<span class="agenda-tag">DONE</span>` : `<button class="button secondary small" data-ms-done="${m.id}">Complete</button>`}</div>`).join("")}</div>` : ""}
        <div class="form-actions"><button class="button secondary small" data-p3-status="${p.id}" data-status="${p.status === "active" ? "on_hold" : "active"}">${p.status === "active" ? "Put on hold" : "Resume"}</button><button class="button ghost small" data-p3-delete="${p.id}">Delete project</button></div>
      </div>`).join("") : `<div class="empty-state"><div class="empty-icon">◈</div>No projects yet. Group related tasks into a project to see what blocks progress.</div>`;
      $("#p3MsProject").innerHTML = rows.filter(p => p.status !== "cancelled").map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join("");
      $$("[data-ms-done]").forEach(b => b.onclick = async () => { try { await api(`/api/milestones/${b.dataset.msDone}`, { method: "PATCH", body: JSON.stringify({ completed: true }) }); toast("Milestone completed"); load(); } catch (e) { toast(e.message, true); } });
      $$("[data-p3-status]").forEach(b => b.onclick = async () => { try { await api(`/api/projects/${b.dataset.p3Status}`, { method: "PATCH", body: JSON.stringify({ status: b.dataset.status }) }); load(); } catch (e) { toast(e.message, true); } });
      $$("[data-p3-delete]").forEach(b => b.onclick = async () => { if (!confirm("Delete this project? Tasks are kept but unassigned.")) return; try { await api(`/api/projects/${b.dataset.p3Delete}`, { method: "DELETE" }); toast("Project deleted"); await refresh(); load(); } catch (e) { toast(e.message, true); } });
    } catch (e) { $("#p3ProjectsList").innerHTML = `<div class="empty-state">${esc(e.message)}</div>`; }
  }
  $("#p3NewProject").onclick = () => {
    openModal("New project", "GROUP RELATED WORK", `<form id="p3ProjectForm"><div class="form-group"><label>Name</label><input class="field" id="p3ProjName" required maxlength="200"></div><div class="form-group"><label>Description</label><textarea class="field field-area" id="p3ProjDesc"></textarea></div><div class="form-group"><label>Deadline (optional)</label><input class="field" id="p3ProjDue" type="datetime-local"></div><div class="form-actions"><button class="button ghost" type="button" id="cancelModal">Cancel</button><button class="button" type="submit">Create project</button></div></form>`);
    $("#cancelModal").onclick = closeModal;
    $("#p3ProjectForm").onsubmit = async e => {
      e.preventDefault(); const due = $("#p3ProjDue").value;
      try { await api("/api/projects", { method: "POST", body: JSON.stringify({ name: $("#p3ProjName").value.trim(), description: $("#p3ProjDesc").value.trim() || null, due_at: due ? new Date(due).toISOString() : null }) }); closeModal(); toast("Project created"); await refresh(); load(); }
      catch (err) { toast(err.message, true); }
    };
  };
  $("#p3MilestoneForm").onsubmit = async e => {
    e.preventDefault(); const due = $("#p3MsDue").value;
    try { await api("/api/milestones", { method: "POST", body: JSON.stringify({ project_id: +$("#p3MsProject").value, title: $("#p3MsTitle").value.trim(), due_at: due ? new Date(due).toISOString() : null }) }); $("#p3MsTitle").value = ""; toast("Milestone added"); load(); }
    catch (err) { toast(err.message, true); }
  };
  load();
}

function renderHabits() {
  const view = $("#view-habits"); if (!view) return;
  view.innerHTML = `<div class="page-heading"><div><div class="eyebrow">SMALL RITUALS, KEPT SEPARATE FROM TASKS</div><h1>Habits & routines</h1><p>Daily, weekly, custom and morning/evening routines with completion streaks and optional reminders.</p></div><button class="button" id="p3NewHabit">＋ New habit</button></div>
    <div class="dash-grid"><div><div id="p3HabitList"><div class="empty-state"><span class="spinner"></span> Loading habits…</div></div></div>
    <div><div class="panel"><div class="panel-head"><div><h2>Today’s occurrences</h2><p>Habits are not auto-converted into tasks</p></div></div><div id="p3HabitToday"></div></div>
    <div class="panel" style="margin-top:14px"><div class="panel-head"><h2>Reminders</h2></div><p class="subtle" style="line-height:1.7">Enable “Habit reminders” in Settings → Notifications and set a time on individual habits to receive deterministic email nudges. “Show on calendar” reserves the habit’s time slot during planning when a time is set.</p></div></div></div>`;
  async function load() {
    try {
      const [summary, habits] = await Promise.all([api("/api/habits/summary"), api("/api/habits")]);
      const byId = Object.fromEntries((summary.habits || []).map(s => [s.habit_id, s]));
      $("#p3HabitList").innerHTML = habits.length ? habits.map(h => {
        const s = byId[h.id] || {};
        return `<div class="panel"><div class="panel-head"><div><h2>${esc(h.name)}</h2><p>${esc(h.schedule_type.replace(/_/g, " "))}${h.schedule_days ? " · " + esc(h.schedule_days) : ""}${h.time_of_day ? " · " + esc(h.time_of_day) : ""}${h.duration_minutes ? " · " + h.duration_minutes + " min" : ""}</p></div><span class="agenda-tag">${s.streak || 0} DAY STREAK</span></div>
          <div class="subtle" style="line-height:1.8">Consistency ${s.consistency_percent || 0}% (last 60 days) · ${s.completed_in_window || 0}/${s.scheduled_in_window || 0} scheduled completions${h.show_on_calendar ? " · shown on calendar" : ""}${h.reminder_enabled ? " · reminder on" : ""}</div>
          ${(s.missed_dates || []).length ? `<p class="subtle">Recent missed: ${s.missed_dates.slice(0, 5).map(esc).join(", ")}</p>` : ""}
          <div class="form-actions"><button class="button secondary small" data-h-toggle="${h.id}" data-field="show_on_calendar" data-val="${h.show_on_calendar ? "false" : "true"}">${h.show_on_calendar ? "Hide from calendar" : "Show on calendar"}</button><button class="button secondary small" data-h-toggle="${h.id}" data-field="reminder_enabled" data-val="${h.reminder_enabled ? "false" : "true"}">${h.reminder_enabled ? "Disable reminder" : "Enable reminder"}</button><button class="button ghost small" data-h-del="${h.id}">Delete</button></div></div>`;
      }).join("") : `<div class="empty-state"><div class="empty-icon">⟳</div>No habits yet. Add a routine to start tracking streaks.</div>`;
      const occ = await api(`/api/habits/occurrences?day=${p3Day()}&days=1`);
      $("#p3HabitToday").innerHTML = occ.length ? occ.map(o => `<div class="task-row"><button class="task-check" data-h-complete="${o.habit_id}" ${o.completed ? "disabled" : ""}>${o.completed ? "✓" : ""}</button><span class="task-title"><b>${esc(o.title)}</b><br><span class="subtle">${o.time_of_day ? esc(o.time_of_day) + " · " : ""}${o.duration_minutes} min${o.on_calendar ? " · reserved on calendar" : ""}</span></span>${o.completed ? `<button class="text-button" data-h-undo="${o.habit_id}">Undo</button>` : ""}</div>`).join("") : `<div class="empty-state">Nothing scheduled today.</div>`;
      $$("[data-h-complete]").forEach(b => b.onclick = async () => { try { await api(`/api/habits/${b.dataset.hComplete}/complete`, { method: "POST", body: JSON.stringify({ on_date: p3Day() }) }); toast("Habit marked complete"); load(); } catch (e) { toast(e.message, true); } });
      $$("[data-h-undo]").forEach(b => b.onclick = async () => { try { await api(`/api/habits/${b.dataset.hUndo}/undo?on_date=${p3Day()}`, { method: "POST" }); load(); } catch (e) { toast(e.message, true); } });
      $$("[data-h-toggle]").forEach(b => b.onclick = async () => { try { await api(`/api/habits/${b.dataset.hToggle}`, { method: "PATCH", body: JSON.stringify({ [b.dataset.field]: b.dataset.val === "true" }) }); load(); } catch (e) { toast(e.message, true); } });
      $$("[data-h-del]").forEach(b => b.onclick = async () => { if (!confirm("Delete this habit and its completions?")) return; try { await api(`/api/habits/${b.dataset.hDel}`, { method: "DELETE" }); load(); } catch (e) { toast(e.message, true); } });
    } catch (e) { $("#p3HabitList").innerHTML = `<div class="empty-state">${esc(e.message)}</div>`; }
  }
  $("#p3NewHabit").onclick = () => {
    openModal("New habit", "BUILD A ROUTINE", `<form id="p3HabitForm">
      <div class="form-group"><label>Name</label><input class="field" id="hName" required maxlength="200"></div>
      <div class="form-grid"><div class="form-group"><label>Schedule</label><select class="field" id="hType"><option value="daily">Daily</option><option value="weekly">Weekly (pick days)</option><option value="custom">Custom (days or every:N)</option><option value="morning_routine">Morning routine</option><option value="evening_routine">Evening routine</option></select></div>
      <div class="form-group"><label>Days / interval</label><input class="field" id="hDays" placeholder="e.g. 0,2,4 or every:3"></div>
      <div class="form-group"><label>Time of day (optional)</label><input class="field" id="hTime" type="time"></div>
      <div class="form-group"><label>Duration (min)</label><input class="field" id="hDur" type="number" min="1" max="480" value="15"></div></div>
      <label class="subtle" style="display:flex;gap:8px;align-items:center;margin-top:8px"><input type="checkbox" id="hCal"> Show on calendar when planning</label>
      <label class="subtle" style="display:flex;gap:8px;align-items:center;margin-top:6px"><input type="checkbox" id="hRem"> Enable habit reminder</label>
      <div class="form-actions"><button class="button ghost" type="button" id="cancelModal">Cancel</button><button class="button" type="submit">Add habit</button></div></form>`);
    $("#cancelModal").onclick = closeModal;
    $("#p3HabitForm").onsubmit = async e => {
      e.preventDefault();
      try {
        await api("/api/habits", { method: "POST", body: JSON.stringify({
          name: $("#hName").value.trim(), schedule_type: $("#hType").value,
          schedule_days: $("#hDays").value.trim() || null, time_of_day: $("#hTime").value || null,
          duration_minutes: +$("#hDur").value || null,
          show_on_calendar: $("#hCal").checked, reminder_enabled: $("#hRem").checked,
        })});
        closeModal(); toast("Habit added"); load();
      } catch (err) { toast(err.message, true); }
    };
  };
  load();
}

function renderInsights() {
  const view = $("#view-insights"); if (!view) return;
  view.innerHTML = `<div class="page-heading"><div><div class="eyebrow">LEARN FROM YOUR REAL RECORDS</div><h2 style="font-size:1.5rem;margin:0">Productivity insights</h2><p>Facts, estimates and their basis — deliberately no single productivity score.</p></div><button class="button secondary" id="p3RefreshInsights">↻ Refresh</button></div><div id="p3Insights"><div class="empty-state"><span class="spinner"></span> Computing from saved records…</div></div>`;
  async function load() {
    try {
      const d = await api("/api/insights?weeks=4");
      const c = d.completed_vs_planned, ev = d.estimated_vs_actual, w = d.weekly_workload, t = d.time_allocation_by_category;
      const card = (title, body) => `<div class="panel"><div class="panel-head"><div><h2>${title}</h2></div></div>${body}</div>`;
      $("#p3Insights").innerHTML = `<div class="dash-grid"><div>
        ${card("Completed vs planned", `<div class="setting-row"><div class="setting-copy"><b>${c.completed_in_window} completed</b><span>${c.completed_with_focus_block} had an approved focus block · ${c.completed_without_focus_block} without · ${c.planned_tasks_still_open} planned still open</span></div></div><p class="subtle">${esc(c.basis)} · Completion of planned tasks: ${c.completion_rate_of_planned_tasks_percent ?? "n/a"}% (estimate).</p>`)}
        ${card("Estimated vs actual duration", `<div class="setting-row"><div class="setting-copy"><b>${ev.average_estimated_minutes ?? "—"} min estimated vs ${ev.average_actual_minutes ?? "—"} min actual</b><span>${ev.sample_size} completed tasks with both values</span></div></div>${ev.overruns.length ? `<p class="subtle">Overruns (&gt;25% longer): ${ev.overruns.map(o => `${esc(o.title)} (${o.estimated_minutes} → ${o.actual_minutes} min)`).join("; ")}</p>` : `<p class="subtle">No major overruns recorded.</p>`}<p class="subtle">${esc(ev.basis)}</p>`)}
        ${card("Weekly workload", `<p class="subtle">Preferred capacity: ${w.preferred_daily_work_minutes} min/day · ${w.preferred_weekly_work_minutes} min/week.</p>${Object.entries(w.planned_focus_minutes_by_day).map(([day, min]) => `<div class="task-row"><span class="task-title">${esc(day)}</span><span class="task-meta">${min} min planned · ${w.completed_tasks_by_day[day] || 0} completed</span></div>`).join("") || `<p class="subtle">No approved focus blocks in this window.</p>`}`)}
      </div><div>
        ${card("Unrealistic planning signals", (d.unrealistic_planning_signals || []).map(s => `<div class="task-row"><span class="task-title">${esc(s)}</span></div>`).join(""))}
        ${card("Postponed tasks", `<p class="subtle">${d.postponed_tasks.count} postponed task(s), ${d.postponed_tasks.total_postponements} postponements total.</p>${d.postponed_tasks.tasks.map(t => `<div class="task-row"><span class="task-title">${esc(t.title)}</span><span class="task-meta">×${t.postponed_count}</span></div>`).join("") || `<p class="subtle">None recorded.</p>`}`)}
        ${card("Overdue trends", `<p class="subtle">${d.overdue_trends.currently_overdue} currently overdue.</p>${d.overdue_trends.tasks.map(t => `<div class="task-row"><span class="task-title">${esc(t.title)}</span><span class="task-meta">${esc(shortDate(t.due_at))}</span></div>`).join("") || `<p class="subtle">Nothing overdue.</p>`}`)}
        ${card("Time allocation by category", `<p class="subtle">Planned (focus minutes): ${Object.entries(t.planned_focus_minutes).map(([k, v]) => `${esc(k)} ${v}m`).join(", ") || "none"}</p><p class="subtle">Actual (completed tasks): ${Object.entries(t.actual_completed_minutes).map(([k, v]) => `${esc(k)} ${v}m`).join(", ") || "none"}</p><p class="subtle">${esc(t.basis)}</p>`)}
        ${card("Project progress", d.project_progress.map(p => `<div class="task-row"><span class="task-title">${esc(p.name)}</span><span class="task-meta">${p.progress_percent}% progress · ${p.completion_percent}% done${p.blocked_tasks ? " · " + p.blocked_tasks + " blocked" : ""}</span></div>`).join("") || `<p class="subtle">No projects yet.</p>`)}
        ${card("Habit consistency", (d.habit_consistency.habits || []).map(h => `<div class="task-row"><span class="task-title">${esc(h.name)}</span><span class="task-meta">${h.consistency_percent}% · ${h.streak} day streak</span></div>`).join("") || `<p class="subtle">No habits tracked yet.</p>`)}
      </div></div><div class="panel" style="margin-top:14px"><p class="subtle" style="margin:0;line-height:1.7">${esc(d.note)} Average completion time (creation → completion): ${d.completion_time.average_hours_from_created_to_completed ?? "n/a"} hours over ${d.completion_time.sample_size} task(s). Window: ${esc(d.window_start)} → ${esc(d.window_end)}.</p></div>`;
    } catch (e) { $("#p3Insights").innerHTML = `<div class="empty-state">${esc(e.message)}</div>`; }
  }
  $("#p3RefreshInsights").onclick = load;
  load();
}

function phase3WorkPreferencesCard(prefs) {
  const p = prefs || {};
  return `<div class="panel" style="margin-top:14px"><div class="panel-head"><div><h2>Working preferences (used by the planner)</h2><p>Saved persistently; changes only take effect after you save</p></div><span class="agenda-tag">PHASE 3</span></div>
    <form id="p3WorkPrefsForm"><div class="form-grid">
      <div class="form-group"><label>Work start</label><input class="field" id="wpWorkStart" type="time" value="${esc(p.work_start || "09:00")}"></div>
      <div class="form-group"><label>Work end</label><input class="field" id="wpWorkEnd" type="time" value="${esc(p.work_end || "18:00")}"></div>
      <div class="form-group"><label>Study start (optional)</label><input class="field" id="wpStudyStart" type="time" value="${esc(p.study_start || "")}"></div>
      <div class="form-group"><label>Study end (optional)</label><input class="field" id="wpStudyEnd" type="time" value="${esc(p.study_end || "")}"></div>
      <div class="form-group"><label>Working days (Mon=0)</label><input class="field" id="wpWorkdays" value="${esc(p.workdays || "0,1,2,3,4")}"></div>
      <div class="form-group"><label>Productivity peak</label><select class="field" id="wpPeak"><option value="morning" ${p.productivity_peak === "morning" ? "selected" : ""}>Morning</option><option value="afternoon" ${p.productivity_peak === "afternoon" ? "selected" : ""}>Afternoon</option><option value="evening" ${p.productivity_peak === "evening" ? "selected" : ""}>Evening</option></select></div>
      <div class="form-group"><label>Max continuous work (min)</label><input class="field" id="wpMaxCont" type="number" min="30" max="480" value="${p.max_continuous_minutes || 90}"></div>
      <div class="form-group"><label>Break every (min)</label><input class="field" id="wpBreakFreq" type="number" min="15" max="240" value="${p.break_frequency_minutes || 60}"></div>
      <div class="form-group"><label>Break duration (min)</label><input class="field" id="wpBreakDur" type="number" min="0" max="120" value="${p.break_duration_minutes ?? 15}"></div>
      <div class="form-group"><label>Demanding tasks / day</label><input class="field" id="wpDemanding" type="number" min="0" max="10" value="${p.demanding_tasks_per_day ?? 3}"></div>
    </div>
    <div class="form-group"><label>Preferred days per category (JSON, Mon=0)</label><input class="field" id="wpActivityDays" placeholder='{"study": "0,2,4"}' value="${esc(typeof p.preferred_activity_days === "string" ? p.preferred_activity_days : (p.preferred_activity_days ? JSON.stringify(p.preferred_activity_days) : ""))}"></div>
    <div class="form-actions"><button class="button" type="submit">Save working preferences</button></div></form></div>`;
}

async function bindPhase3Settings() {
  const host = $("#p3WorkPrefs");
  if (!host) return;
  try {
    const prefs = await api("/api/work-preferences");
    host.innerHTML = phase3WorkPreferencesCard(prefs);
    $("#p3WorkPrefsForm").onsubmit = async e => {
      e.preventDefault();
      const body = {
        work_start: $("#wpWorkStart").value, work_end: $("#wpWorkEnd").value,
        study_start: $("#wpStudyStart").value || "", study_end: $("#wpStudyEnd").value || "",
        workdays: $("#wpWorkdays").value.trim(), productivity_peak: $("#wpPeak").value,
        max_continuous_minutes: +$("#wpMaxCont").value, break_frequency_minutes: +$("#wpBreakFreq").value,
        break_duration_minutes: +$("#wpBreakDur").value, demanding_tasks_per_day: +$("#wpDemanding").value,
        preferred_activity_days: $("#wpActivityDays").value.trim() || null,
      };
      try { await api("/api/work-preferences", { method: "PUT", body: JSON.stringify(body) }); toast("Working preferences saved — the planner will use them"); bindPhase3Settings(); }
      catch (err) { toast(err.message, true); }
    };
  } catch (e) { host.innerHTML = `<div class="empty-state">${esc(e.message)}</div>`; }
}
