import os
from datetime import datetime, date, time, timedelta
import httpx
import streamlit as st

API=os.getenv("API_URL","http://127.0.0.1:8000")
st.set_page_config(page_title="Life Agent",page_icon="✦",layout="wide",initial_sidebar_state="expanded")
st.markdown("""<style>
:root{--ink:#15221d;--muted:#75847d;--green:#1d6a50;--mint:#e5f3ec;--paper:#f6f8f5}
.stApp{background:var(--paper)} [data-testid="stSidebar"]{background:#fff;border-right:1px solid #e7ece8}
.block-container{padding-top:2.2rem;max-width:1240px}.hero{padding:1.6rem 1.8rem;border-radius:22px;background:linear-gradient(120deg,#e3f2e9,#f5f8ef);margin-bottom:1.2rem}
.hero h1{color:var(--ink);font-size:2rem;margin:0}.hero p{color:#53675d;margin:.35rem 0 0}
.card{border:1px solid #e5ebe7;background:#fff;padding:1rem 1.1rem;border-radius:16px;margin:.4rem 0}
.small{color:var(--muted);font-size:.9rem}.stButton>button{border-radius:10px}.stChatMessage{background:white;border:1px solid #e9eeeb;border-radius:14px}
</style>""",unsafe_allow_html=True)

def api(method,path,**kwargs):
    try:
        r=httpx.request(method,API+path,timeout=60,**kwargs)
        if r.is_error: return None,r.json().get("detail",r.text)
        return r.json(),None
    except Exception as e: return None,f"API unavailable: {e}"

def show_error(err):
    if err: st.error(err)

def header(title,subtitle): st.markdown(f'<div class="hero"><h1>{title}</h1><p>{subtitle}</p></div>',unsafe_allow_html=True)

def google_panel():
    status,err=api("GET","/api/integrations/google/status")
    show_error(err)
    if not status: return
    if status["connected"]:
        state=f"Connected to {status['calendar_id']} · auto-sync {'on' if status['enabled'] else 'off'}"
        st.success(state)
    elif status["configured"]:
        st.info("Google Calendar is configured but not connected yet.")
    else:
        st.caption("Google Calendar: set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env to enable sync.")
    c1,c2,c3=st.columns(3)
    if status["configured"] and c1.button("Connect Google",key="google_connect"):
        result,e=api("GET","/api/integrations/google/authorize")
        if e: show_error(e)
        elif result: st.markdown(f"[Open Google consent]({result['authorization_url']})")
    if status["connected"] and c2.button("Sync now",key="google_sync"):
        result,e=api("POST","/api/integrations/google/sync",json={})
        if e: show_error(e)
        else: st.success(f"Pushed {result['pushed']}, pulled {result['pulled']}");st.rerun()
    if status["connected"] and c3.button("Disconnect",key="google_disconnect"):
        _,e=api("POST","/api/integrations/google/disconnect",json={})
        if e: show_error(e)
        else: st.rerun()

with st.sidebar:
    st.markdown("## ✦ Life Agent")
    st.caption("Your private, local productivity companion")
    page=st.radio("Navigation",["Overview","Assistant","Tasks","Calendar","Daily plan","Documents","Activity","Settings"],label_visibility="collapsed",key="nav_page")
    st.divider(); st.caption("LOCAL MODE · OLLAMA")

if page=="Overview":
    data,err=api("GET","/api/overview")
    header("Good day. Make room for what matters.",datetime.now().strftime("%A, %B %d, %Y"))
    show_error(err)
    if data:
        cols=st.columns(4)
        for col,label,value in zip(cols,["Open tasks","Completed","Due / overdue","Today's events"],[data['pending_count'],data['completed_count'],len(data['overdue']),len(data['events'])]):
            with col: st.metric(label,value)
        left,right=st.columns([1.15,.85])
        with left:
            st.subheader("Today's schedule")
            if data["events"]:
                for e in data["events"]: st.markdown(f"<div class='card'><b>{e['title']}</b><br><span class='small'>{str(e['start_at'])[11:16]} – {str(e['end_at'])[11:16]}</span></div>",unsafe_allow_html=True)
            else: st.info("Nothing scheduled today. Keep the day intentional.")
            st.subheader("Coming up")
            for t in data["tasks"][:6]: st.markdown(f"<div class='card'><b>{t['title']}</b><br><span class='small'>{t['priority'].title()} priority · {('Due '+str(t['due_at'])[:16]) if t['due_at'] else 'No deadline'}</span></div>",unsafe_allow_html=True)
        with right:
            st.subheader("Overdue")
            if data["overdue"]:
                for t in data["overdue"]: st.warning(f"{t['title']} · due {str(t['due_at'])[:10]}")
            else: st.success("You're clear of overdue tasks.")
            st.subheader("Reminders")
            active=[r for r in data["reminders"] if r["is_active"]]
            if active:
                for r in active: st.markdown(f"<div class='card'>🔔 {r['title']}<br><span class='small'>{str(r['remind_at'])[:16]}</span></div>",unsafe_allow_html=True)
            else: st.caption("No active reminders.")
            st.button("Chat with your assistant",type="primary",use_container_width=True,on_click=lambda: st.session_state.update(nav_page="Assistant"))
elif page=="Assistant":
    header("Your assistant", "Ask naturally. Tasks and calendar actions are handled through controlled tools.")
    st.caption("Only your messages and replies are stored in the transcript; internal tool steps are not shown.")
    if "chat_messages" not in st.session_state: st.session_state.chat_messages=[]
    if st.button("＋ New chat", help="Clear this conversation and start fresh"):
        old_id = st.session_state.get("conversation_id")
        if old_id:
            api("DELETE", f"/api/conversations/{old_id}")
        st.session_state.chat_messages=[]
        st.session_state.pop("conversation_id", None)
        st.rerun()
    for msg in st.session_state.chat_messages: st.chat_message(msg["role"]).markdown(msg["content"])
    prompt=st.chat_input("Try: Add a high priority task to renew my passport…")
    if prompt:
        st.session_state.chat_messages.append({"role":"user","content":prompt})
        with st.chat_message("user"): st.markdown(prompt)
        with st.chat_message("assistant"):
            with st.spinner("Thinking and checking your personal workspace…"):
                result,err=api("POST","/api/chat",json={"message":prompt,"conversation_id":st.session_state.get("conversation_id")})
            if err: answer=err;st.error(err)
            else:
                answer=result["response"];st.session_state.conversation_id=result["conversation_id"];st.markdown(answer)
        st.session_state.chat_messages.append({"role":"assistant","content":answer})
    st.divider()
    pending,err=api("GET","/api/pending-actions")
    if pending:
        st.subheader("Actions waiting for your confirmation")
        for item in pending:
            payload=item["payload"]
            c1,c2,c3=st.columns([3,1,1]);c1.write(f"{item['action'].replace('_',' ').title()}: **{payload.get('title','')}**")
            if c2.button("Confirm",key=f"yes{item['id']}"):
                _,e=api("POST",f"/api/pending-actions/{item['id']}/confirm",json={"approved":True});show_error(e);st.rerun()
            if c3.button("Cancel",key=f"no{item['id']}"):
                _,e=api("POST",f"/api/pending-actions/{item['id']}/confirm",json={"approved":False});show_error(e);st.rerun()
elif page=="Tasks":
    header("Tasks", "Capture, prioritize, and finish your next steps.")
    with st.expander("＋ Add a task",expanded=True):
        with st.form("newtask"):
            title=st.text_input("Task")
            description=st.text_area("Notes",height=70)
            a,b=st.columns(2);priority=a.selectbox("Priority",["low","medium","high","urgent"]);has_due=b.checkbox("Set a deadline")
            due=st.date_input("Due date",value=date.today()) if has_due else None
            if st.form_submit_button("Create task",type="primary"):
                payload={"title":title,"description":description or None,"priority":priority}
                if due: payload["due_at"]=datetime.combine(due,time(17)).astimezone().isoformat()
                result,e=api("POST","/api/tasks",json=payload)
                if e: show_error(e)
                else: st.success("Task created.");st.rerun()
    tasks,err=api("GET","/api/tasks",params={"include_completed":"true"});show_error(err)
    if tasks:
        for t in tasks:
            c1,c2,c3,c4=st.columns([4,1,1,1])
            label=f"~~{t['title']}~~" if t['status']=="completed" else f"**{t['title']}**"
            c1.markdown(label+f"<br><span class='small'>{t['priority'].title()} · {('Due '+str(t['due_at'])[:10]) if t['due_at'] else 'No deadline'}</span>",unsafe_allow_html=True)
            if t['status']!="completed" and c2.button("Done",key=f"done{t['id']}"):
                _,e=api("POST",f"/api/tasks/{t['id']}/complete");show_error(e);st.rerun()
            if c3.button("Edit",key=f"edit{t['id']}"): st.session_state.edit_task=t['id']
            if c4.button("Delete…",key=f"del{t['id']}"):
                result,e=api("DELETE",f"/api/tasks/{t['id']}");show_error(e)
                if result: st.warning("Deletion requested. Confirm it in the Assistant tab.")
            if st.session_state.get("edit_task")==t['id']:
                with st.form(f"edit{t['id']}"):
                    newtitle=st.text_input("Title",value=t['title']);newpriority=st.selectbox("Priority",["low","medium","high","urgent"],index=["low","medium","high","urgent"].index(t['priority']))
                    if st.form_submit_button("Save changes"):
                        _,e=api("PATCH",f"/api/tasks/{t['id']}",json={"title":newtitle,"priority":newpriority});show_error(e);st.session_state.pop("edit_task",None);st.rerun()
    else: st.info("No tasks yet. Add your first one above.")
elif page=="Calendar":
    header("Calendar", "Your local schedule, privately stored on this device. Google Calendar sync is opt-in below.")
    google_panel()
    with st.expander("＋ Schedule an event"):
        with st.form("event"):
            title=st.text_input("Event")
            d=st.date_input("Date",value=date.today());cols=st.columns(2);stt=cols[0].time_input("Starts",time(9));ett=cols[1].time_input("Ends",time(10));loc=st.text_input("Location (optional)")
            if st.form_submit_button("Check and schedule",type="primary"):
                start=datetime.combine(d,stt).astimezone().isoformat();end=datetime.combine(d,ett).astimezone().isoformat()
                result,e=api("POST","/api/events",json={"title":title,"start_at":start,"end_at":end,"location":loc or None})
                if e: show_error(e)
                else: st.success("Event scheduled.");st.rerun()
    view=st.radio("Calendar view",["Day","Week"],horizontal=True)
    selected=st.date_input("Starting date",value=date.today(),key="cal_date")
    end_day=selected+timedelta(days=1 if view=="Day" else 7)
    start=datetime.combine(selected,time.min).astimezone().isoformat();end=datetime.combine(end_day,time.min).astimezone().isoformat()
    events,err=api("GET","/api/events",params={"start":start,"end":end});show_error(err)
    if events:
        for e in events:
            col1,col2,col3=st.columns([5,1,1]);when=(str(e['start_at'])[:10]+" · ") if view=="Week" else "";source=e.get('source','local').upper();col1.markdown(f"<div class='card'><b>{e['title']}</b><br><span class='small'>{when}{str(e['start_at'])[11:16]} – {str(e['end_at'])[11:16]} · {e.get('location') or 'No location'} · {source}</span></div>",unsafe_allow_html=True)
            if e.get('source')=='local' and col2.button("Movable" if e.get('is_flexible',True) else "Fixed",key=f"eventflex{e['id']}"):
                _,err=api("PATCH",f"/api/events/{e['id']}",json={"is_flexible":not e.get('is_flexible',True)})
                if err: show_error(err)
                else: st.rerun()
            if e.get('source')=='local' and col3.button("Delete…",key=f"eventdel{e['id']}"):
                result,err=api("DELETE",f"/api/events/{e['id']}");st.warning("Confirm deletion in Assistant.") if result else show_error(err)
    else: st.info("No events on this date.")
elif page=="Daily plan":
    header("Daily plan", "A practical proposal. Flexible local events may be moved, but only after you approve the changes.")
    day=st.date_input("Plan for",value=date.today());data,err=api("GET","/api/plan",params={"day":day.isoformat()});show_error(err)
    if data:
        st.info(data["explanation"])
        st.subheader("Existing events")
        for e in data["events"]: st.write(f"{str(e.start_at)[11:16] if hasattr(e,'start_at') else str(e['start_at'])[11:16]} — {e['title']}")
        st.subheader("Suggested focus blocks")
        if data["suggested_tasks"]:
            for s in data["suggested_tasks"]: st.markdown(f"**{s['start'][11:16]}–{s['end'][11:16]}** · {s['title']} · {s['priority']}")
        else: st.caption("No open tasks to schedule.")
        if data["unscheduled_tasks"]: st.warning("Not placed in the workday: "+", ".join(x["title"] for x in data["unscheduled_tasks"]))
        if data["approaching_deadlines"]: st.subheader("Deadlines approaching");[st.write(f"• {x['title']} — {str(x['due_at'])[:10]}") for x in data["approaching_deadlines"]]
        edits=data.get("proposed_edits") or []
        accepted=[]
        if edits:
            st.subheader("Proposed event moves")
            st.caption("Check only the moves you want to apply. Unchecked events stay exactly where they are.")
            for edit in edits:
                checked=st.checkbox(f"{edit['title']}: {str(edit['original_start'])[11:16]} → {str(edit['new_start'])[11:16]} — {edit['reason']}",key=f"edit{edit['event_id']}")
                if checked: accepted.append(edit["event_id"])
            if st.button("Apply checked moves + focus blocks",type="primary"):
                result,e=api("POST","/api/plan/apply",json={"day":day.isoformat(),"accepted_edit_ids":accepted,"include_focus_blocks":True})
                if e: show_error(e)
                else: st.success(f"Applied {len(result['edits_applied'])} moves and {result['saved_count']} focus blocks.");st.rerun()
        if data["suggested_tasks"] and st.button("Approve focus blocks only"):
            saved,e=api("POST","/api/plan/approve",json={"day":day.isoformat()})
            if e: show_error(e)
            else: st.success(f"Approved and saved {saved['saved_count']} focus blocks.");st.rerun()
        st.caption("Nothing is written to your calendar until you explicitly apply a plan above.")
elif page=="Documents":
    header("Documents", "Upload PDF, DOCX or TXT files and ask questions about them with local embeddings.")
    with st.expander("＋ Add a document",expanded=True):
        uploaded=st.file_uploader("Choose a file",type=["pdf","docx","txt"])
        if uploaded and st.button("Upload and index",type="primary"):
            result,e=api("POST","/api/documents",files={"file":(uploaded.name,uploaded.getvalue(),uploaded.type or "application/octet-stream")})
            if e: show_error(e)
            else: st.success(f"Indexed {result['filename']} into {result['chunk_count']} chunks.");st.rerun()
    docs,err=api("GET","/api/documents");show_error(err)
    st.subheader("Indexed documents")
    if st.button("Re-index documents",help="Re-embed with the current embedding provider after switching providers"):
        result,e=api("POST","/api/documents/reindex",json={})
        if e: show_error(e)
        else: st.success(f"Re-indexed {result['reindexed']} document(s) with {result['embedding_label']}.");st.rerun()
    if docs:
        for doc in docs:
            c1,c2=st.columns([5,1])
            c1.markdown(f"<div class='card'><b>{doc['filename']}</b><br><span class='small'>{doc['chunk_count']} chunks · {doc['size_bytes']} bytes · {str(doc['created_at'])[:19]}</span></div>",unsafe_allow_html=True)
            if c2.button("Delete…",key=f"docdel{doc['id']}"):
                result,e=api("DELETE",f"/api/documents/{doc['id']}")
                if e: show_error(e)
                else: st.warning("Deletion requested. Confirm it in the Assistant tab.")
    else: st.info("No documents indexed yet.")
    st.divider();st.subheader("Ask your documents")
    with st.form("docask"):
        question=st.text_area("Question",height=90)
        if st.form_submit_button("Ask",type="primary"):
            result,e=api("POST","/api/documents/ask",json={"question":question})
            if e: show_error(e)
            else: st.markdown(f"<div class='card'>{result['answer']}</div>",unsafe_allow_html=True)
    st.caption("Answers cite [filename · chunk N]. Embeddings use the configured provider; vectors stay in local ChromaDB. Use Re-index after switching providers.")
elif page=="Activity":
    header("Activity history", "A transparent log of changes made in your local workspace.")
    data,err=api("GET","/api/activity");show_error(err)
    if data:
        for a in data: st.markdown(f"<div class='card'><b>{a['action'].replace('.',' ').title()}</b> · {a.get('detail') or a['entity_type']}<br><span class='small'>{str(a['created_at'])[:19]}</span></div>",unsafe_allow_html=True)
    else: st.info("No activity recorded yet.")
elif page=="Settings":
    header("Settings", "Tune your assistant. Provider changes apply to new messages immediately.")
    st.subheader("Model provider")
    app_settings, _ = api("GET", "/api/app-settings")
    health, _ = api("GET", "/api/health")
    if health:
        st.caption(f"Active: {health.get('llm_label','configured model')} ? Embeddings: {health.get('embedding_label','configured embeddings')}")
    with st.form("provider_form"):
        provider = st.selectbox("Provider", ["ollama", "gemini"], index=0 if (app_settings or {}).get("llm_provider") != "gemini" else 1, format_func=lambda v: "Ollama (local/offline)" if v=="ollama" else "Gemini (Google AI Studio, faster)")
        gemini_key = st.text_input("Gemini API key", value="", type="password", placeholder=(app_settings or {}).get("gemini_api_key_masked") or "AIza...")
        gemini_model = st.text_input("Gemini model", value=(app_settings or {}).get("gemini_model") or "gemini-3.5-flash-lite")
        ollama_model = st.text_input("Ollama model", value=(app_settings or {}).get("ollama_model") or "qwen3:4b")
        ollama_url = st.text_input("Ollama URL", value=(app_settings or {}).get("ollama_base_url") or "http://localhost:11434")
        st.caption("Leave Gemini API key blank to keep the saved key. Get a free key at https://aistudio.google.com/apikey")
        if st.form_submit_button("Save provider settings", type="primary"):
            body = {"llm_provider": provider, "gemini_model": gemini_model, "ollama_model": ollama_model, "ollama_base_url": ollama_url}
            if gemini_key.strip():
                body["gemini_api_key"] = gemini_key.strip()
            res, e = api("PUT", "/api/app-settings", json=body)
            show_error(e)
            if not e:
                st.success(f"Saved. Active provider: {((res or {}).get('active') or {}).get('llm_label', provider)}")
                st.rerun()
    st.subheader("Google Calendar")
    google_panel()
    st.divider()
    prefs,err=api("GET","/api/preferences");show_error(err)
    options=[("preferred_language","Preferred language"),("working_hours","Working hours"),("daily_routine","Typical daily schedule"),("reminder_preferences","Reminder preferences")]
    for key,label in options:
        with st.form(f"pref{key}"):
            value=st.text_input(label,value=(prefs or {}).get(key,""),placeholder="Not set")
            if st.form_submit_button("Save"):
                _,e=api("PUT",f"/api/preferences/{key}",json={"value":value});show_error(e)
                if not e: st.success("Preference saved.")
    st.divider();st.subheader("Create a reminder")
    with st.form("reminder"):
        title=st.text_input("Reminder")
        d=st.date_input("Date",value=date.today(),key="remdate");tm=st.time_input("Time",time(9),key="remtime")
        recurrence=st.selectbox("Repeat",["Does not repeat","Every 60 minutes","Every 1440 minutes (daily)"])
        st.caption("Only interval repeats are supported: every:<minutes> (daily = every:1440). Weekly or calendar-style rules are not supported.")
        if st.form_submit_button("Add reminder"):
            repeat=None if recurrence=="Does not repeat" else "every:"+recurrence.split()[1]
            result,e=api("POST","/api/reminders",json={"title":title,"remind_at":datetime.combine(d,tm).astimezone().isoformat(),"recurrence":repeat});show_error(e)
            if result: st.success("Reminder saved.");st.rerun()
    st.caption("Reminder notifications appear in the activity log and dashboard when the backend is running.")
