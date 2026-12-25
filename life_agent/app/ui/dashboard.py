import html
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
.hero h1{color:var(--ink);font-size:1.75rem;margin:0}.hero p{color:#53675d;margin:.35rem 0 0}
.card{border:1px solid #e5ebe7;background:#fff;padding:1rem 1.1rem;border-radius:16px;margin:.4rem 0;overflow-wrap:anywhere}
.small{color:var(--muted);font-size:.9rem}.stButton>button{border-radius:10px}.stChatMessage{background:white;border:1px solid #e9eeeb;border-radius:14px}
@media (max-width: 820px){
  .block-container{padding:1rem .75rem 3rem;max-width:100%}
  .hero{padding:1.1rem 1.1rem;border-radius:14px}.hero h1{font-size:1.35rem}
  [data-testid="stSidebar"]{min-width:14rem}
  .card{padding:.75rem .8rem}
  .row-widget.stHorizontalBlock{flex-wrap:wrap}
  iframe{height:600px}
}
</style>""",unsafe_allow_html=True)

def esc(value):
    return html.escape(str(value or ""), quote=True)

def api(method,path,spinner=None,**kwargs):
    headers=dict(kwargs.pop("headers",{}) or {})
    token=st.session_state.get("api_token")
    if token: headers["X-Life-Agent-Token"]=token.strip()
    try:
        ctx=st.spinner(spinner) if spinner else None
        if ctx: ctx.__enter__()
        try:
            r=httpx.request(method,API+path,timeout=60,headers=headers,**kwargs)
        finally:
            if ctx: ctx.__exit__(None,None,None)
        if r.is_error:
            try: detail=r.json().get("detail",r.text)
            except Exception: detail=r.text
            return None,str(detail)
        return r.json(),None
    except Exception as e: return None,f"API unavailable: {e}"

def show_error(err):
    if err: st.error(err)

def header(title,subtitle): st.markdown(f'<div class="hero"><h1>{esc(title)}</h1><p>{esc(subtitle)}</p></div>',unsafe_allow_html=True)

def confirm_button(label,key,warning="This cannot be undone. Confirm to continue."):
    """Two-step inline confirmation for destructive actions (no native confirm dialogs)."""
    pending_key=f"_confirm_{key}"
    if st.button(label,key=key):
        st.session_state[pending_key]=True
    if st.session_state.get(pending_key):
        st.warning(warning)
        c1,c2=st.columns(2)
        if c1.button("Yes, continue",key=f"{key}_yes",type="primary"):
            st.session_state.pop(pending_key,None)
            return True
        if c2.button("Keep it",key=f"{key}_no"):
            st.session_state.pop(pending_key,None)
    return False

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
        result,e=api("POST","/api/integrations/google/sync",spinner="Syncing Google Calendar…")
        if e: show_error(e)
        else: st.success(f"Pushed {result['pushed']}, pulled {result['pulled']}");st.rerun()
    if status["connected"] and c3.button("Disconnect",key="google_disconnect"):
        st.session_state["_confirm_google_disconnect"]=True
    if st.session_state.pop("_confirm_google_disconnect",False):
        st.warning("Disconnecting revokes local Google Calendar credentials. Mirrored events remain on this device.")
        if st.button("Yes, disconnect Google Calendar",key="google_disconnect_yes",type="primary"):
            _,e=api("POST","/api/integrations/google/disconnect",json={})
            if e: show_error(e)
            else: st.rerun()

with st.sidebar:
    st.markdown("## ✦ Life Agent")
    st.caption("Your private, local productivity companion")
    page=st.radio("Navigation",[
        "Overview","Assistant","Tasks","Calendar","Daily plan","Projects","Habits","Insights",
        "Documents","Inbox","Proactive","Memory","Activity","Settings","Security & data",
    ],label_visibility="collapsed",key="nav_page")
    st.divider()
    _health,_herr=api("GET","/api/health")
    if _health:
        st.caption(f"Active model: {_health.get('llm_label','unknown')} · Embeddings: {_health.get('embedding_label','unknown')}")
        if str(_health.get("llm_provider"))=="gemini": st.caption("☁ Gemini cloud processing is active for chat.")
        else: st.caption("● Local Ollama processing is active.")
    else:
        st.caption("API offline — local records are still on disk.")
    _auth,_aerr=api("GET","/api/auth/status")
    if _auth and _auth.get("enabled"):
        st.text_input("Local API token",type="password",key="api_token",help="Sign in via /login or POST /api/auth/login and paste the token here.")
        if st.button("Sign out"):
            api("POST","/api/auth/logout")
            st.session_state.pop("api_token",None)
            st.rerun()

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
                for e in data["events"]: st.markdown(f"<div class='card'><b>{esc(e['title'])}</b><br><span class='small'>{str(e['start_at'])[11:16]} – {str(e['end_at'])[11:16]}</span></div>",unsafe_allow_html=True)
            else: st.info("Nothing scheduled today. Keep the day intentional.")
            st.subheader("Coming up")
            if not data["tasks"]: st.info("No tasks yet. Add one in the Tasks page.")
            for t in data["tasks"][:6]: st.markdown(f"<div class='card'><b>{esc(t['title'])}</b><br><span class='small'>{esc(t['priority'].title())} priority · {('Due '+str(t['due_at'])[:16]) if t['due_at'] else 'No deadline'}</span></div>",unsafe_allow_html=True)
        with right:
            st.subheader("Overdue")
            if data["overdue"]:
                for t in data["overdue"]: st.warning(f"{esc(t['title'])} · due {str(t['due_at'])[:10]}")
            else: st.success("You're clear of overdue tasks.")
            st.subheader("Reminders")
            active=[r for r in data["reminders"] if r["is_active"]]
            if active:
                for r in active: st.markdown(f"<div class='card'>🔔 {esc(r['title'])}<br><span class='small'>{str(r['remind_at'])[:16]}</span></div>",unsafe_allow_html=True)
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
    show_error(err)
    if pending:
        st.subheader("Actions waiting for your confirmation")
        for item in pending:
            payload=item["payload"]
            c1,c2,c3=st.columns([3,1,1]);c1.write(f"{item['action'].replace('_',' ').title()}: **{esc(payload.get('title',''))}**")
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
            label=f"~~{esc(t['title'])}~~" if t['status']=="completed" else f"**{esc(t['title'])}**"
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
            col1,col2,col3=st.columns([5,1,1]);when=(str(e['start_at'])[:10]+" · ") if view=="Week" else "";source=e.get('source','local').upper();col1.markdown(f"<div class='card'><b>{esc(e['title'])}</b><br><span class='small'>{when}{str(e['start_at'])[11:16]} – {str(e['end_at'])[11:16]} · {esc(e.get('location') or 'No location')} · {source}</span></div>",unsafe_allow_html=True)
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
            c1.markdown(f"<div class='card'><b>{esc(doc['filename'])}</b><br><span class='small'>{doc['chunk_count']} chunks · {doc['size_bytes']} bytes · {str(doc['created_at'])[:19]}</span></div>",unsafe_allow_html=True)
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
elif page=="Inbox":
    header("Inbox suggestions", "Review email-derived task suggestions before anything is created. No tasks are created automatically.")
    st.caption("AI email processing must be enabled in Settings. Email content may be sent to the selected LLM only when AI processing is enabled.")
    c1,c2,c3 = st.columns([2,3,1])
    provider = c1.selectbox("Provider", ["gmail","outlook","yahoo"])
    query = c2.text_input("Search/filter (optional)")
    unread = c3.checkbox("Unread only")
    if st.button("Fetch messages and extract suggestions", type="primary"):
        res,e = api("GET", f"/api/integrations/email/{provider}/messages", params={"q":query,"limit":10,"unread_only":str(unread).lower()})
        show_error(e)
        if res: st.success(f"Retrieved {res.get('count',0)} message(s) from {provider}.")
    suggestions,err = api("GET","/api/inbox/suggestions?status=pending")
    show_error(err)
    st.subheader("Pending suggestions")
    if suggestions:
        for sug in suggestions:
            with st.container():
                st.markdown(f"<div class='card'><b>{esc(sug.get('title') or sug.get('subject'))}</b><br><span class='small'>Source: {esc(sug.get('provider'))} | {esc(sug.get('sender'))} | {esc(sug.get('subject'))}</span><br><span class='small'>Reason: {esc(sug.get('reason'))} | Confidence: {esc(sug.get('confidence'))} | Priority: {esc(sug.get('priority'))}<br><span class='small'>Uncertainty: {esc(sug.get('uncertainty') or 'Verify against the original email.')}</span></span></div>", unsafe_allow_html=True)
                b1,b2,b3,b4 = st.columns(4)
                if b1.button("Accept", key=f"acc{sug['id']}"):
                    _,e = api("POST", f"/api/inbox/suggestions/{sug['id']}/accept", json={})
                    if e: show_error(e)
                    else: st.success("Task created from suggestion."); st.rerun()
                if b2.button("Edit & accept", key=f"edit{sug['id']}"):
                    with st.expander("Edit suggestion", expanded=True):
                        with st.form(f"editform{sug['id']}"):
                            title = st.text_input("Title", value=sug.get("title") or sug.get("subject") or "", key=f"t{sug['id']}")
                            due = st.text_input("Due date (ISO, optional)", value=sug.get("due_at") or "", key=f"d{sug['id']}")
                            priority = st.selectbox("Priority", ["low","medium","high","urgent"], index=["low","medium","high","urgent"].index(sug.get("priority") or "medium"), key=f"p{sug['id']}")
                            if st.form_submit_button("Save and create task"):
                                _,e = api("POST", f"/api/inbox/suggestions/{sug['id']}/accept", json={"title":title,"due_at":due or None,"priority":priority})
                                if e: show_error(e)
                                else: st.success("Task created with edits."); st.rerun()
                if b3.button("Open original", key=f"open{sug['id']}"):
                    msg,e = api("GET", f"/api/inbox/messages/{sug['provider']}/{sug['message_external_id']}")
                    if e: show_error(e)
                    else: st.info(f"From: {msg.get('sender')} | {msg.get('subject')}\n\n{(msg.get('body_text') or msg.get('snippet') or '')[:2000]}")
                if b4.button("Reject", key=f"rej{sug['id']}"):
                    _,e = api("POST", f"/api/inbox/suggestions/{sug['id']}/reject", json={})
                    if e: show_error(e)
                    else: st.rerun()
    else: st.info("No pending suggestions.")
elif page=="Activity":
    header("Activity history", "A transparent log of changes made in your local workspace.")
    data,err=api("GET","/api/activity");show_error(err)
    if data:
        for a in data: st.markdown(f"<div class='card'><b>{a['action'].replace('.',' ').title()}</b> · {a.get('detail') or a['entity_type']}<br><span class='small'>{str(a['created_at'])[:19]}</span></div>",unsafe_allow_html=True)
    else: st.info("No activity recorded yet.")
elif page=="Settings":
    header("Settings", "Tune your assistant. Provider changes apply to new messages immediately.")
    st.subheader("Model provider")
    app_settings, serr = api("GET", "/api/app-settings")
    show_error(serr)
    health, herr = api("GET", "/api/health")
    show_error(herr)
    if health:
        st.caption(f"Active: {health.get('llm_label','configured model')} · Embeddings: {health.get('embedding_label','configured embeddings')}")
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
    st.subheader("Google Calendar (legacy)")
    google_panel()
    st.divider()
    st.subheader("Provider-independent integrations")
    integrations,err = api("GET","/api/integrations/providers")
    show_error(err)
    if integrations:
        for kind in ("email","calendar"):
            st.markdown(f"**{kind.title()} providers**")
            for item in integrations.get(kind, []):
                st.markdown(f"<div class='card'><b>{item.get('label')}</b> | {item.get('status')} | {item.get('account_email') or ''}<br><span class='small'>Scopes/permissions: {', '.join(item.get('scopes') or [])} | Capabilities: {', '.join(item.get('capabilities') or [])}</span></div>", unsafe_allow_html=True)
                if item.get("last_error"): st.caption("Last error: " + str(item["last_error"])[:200])
                if item.get("provider") == "local": continue
                c1,c2,c3 = st.columns([1,1,1])
                if item["kind"] == "email" and item["provider"] in {"gmail","outlook"}:
                    include_send = st.checkbox("Include send permission (explicit consent)", key=f"sendconsent{item['provider']}")
                    if c1.button("Connect "+item["label"], key=f"conn{item['provider']}"):
                        auth,e = api("GET", f"/api/integrations/email/{item['provider']}/authorize", params={"include_send": str(include_send).lower()})
                        if e: show_error(e)
                        else: st.info("Open this URL to authorize: " + auth.get("authorization_url",""))
                    if c2.button("Disconnect "+item["label"], key=f"disc{item['provider']}"):
                        st.session_state[f"_confirm_disc{item['provider']}"]=True
                    if st.session_state.pop(f"_confirm_disc{item['provider']}",False):
                        st.warning(f"Disconnect {esc(item['label'])}? Stored credentials and OAuth tokens will be revoked locally and remotely where supported.")
                        if st.button("Yes, disconnect",key=f"disc_yes{item['provider']}",type="primary"):
                            _,e = api("POST", f"/api/integrations/email/{item['provider']}/disconnect")
                            if e: show_error(e)
                            else: st.rerun()
                elif item["kind"] == "calendar" and item["provider"] == "outlook":
                    if c1.button("Connect Outlook Calendar", key="conncalout"):
                        auth,e = api("GET","/api/integrations/calendar/outlook/authorize")
                        if e: show_error(e)
                        else: st.info("Open this URL to authorize: " + auth.get("authorization_url",""))
                    if c2.button("Sync Outlook Calendar", key="synccalout"):
                        _,e = api("POST","/api/integrations/calendar/outlook/sync")
                        if e: show_error(e)
                        else: st.rerun()
                    if c3.button("Disconnect Outlook Calendar", key="disccalout"):
                        st.session_state["_confirm_disccalout"]=True
                    if st.session_state.pop("_confirm_disccalout",False):
                        st.warning("Disconnect Outlook Calendar? Stored tokens will be revoked. Mirrored events remain on this device.")
                        if st.button("Yes, disconnect Outlook Calendar",key="disccalout_yes",type="primary"):
                            _,e = api("POST","/api/integrations/calendar/outlook/disconnect")
                            if e: show_error(e)
                            else: st.rerun()
                elif item["kind"] == "calendar" and item["provider"] == "caldav":
                    if c2.button("Sync CalDAV", key="synccaldav"):
                        _,e = api("POST","/api/integrations/calendar/caldav/sync",spinner="Syncing CalDAV…")
                        if e: show_error(e)
                        else: st.rerun()
                    if c3.button("Disconnect CalDAV", key="disccaldav"):
                        st.session_state["_confirm_disccaldav"]=True
                    if st.session_state.pop("_confirm_disccaldav",False):
                        st.warning("Disconnect CalDAV? Stored URL and app password will be removed. Mirrored events remain on this device.")
                        if st.button("Yes, disconnect CalDAV",key="disccaldav_yes",type="primary"):
                            _,e = api("POST","/api/integrations/calendar/caldav/disconnect")
                            if e: show_error(e)
                            else: st.rerun()
        with st.expander("Connect Yahoo Mail (IMAP/SMTP app password)"):
            with st.form("yahoo_form"):
                y_email = st.text_input("Yahoo email")
                y_pass = st.text_input("App password", type="password")
                if st.form_submit_button("Connect Yahoo"):
                    _,e = api("POST","/api/integrations/email/yahoo/connect", json={"email":y_email,"app_password":y_pass})
                    if e: show_error(e)
                    else: st.success("Yahoo connected"); st.rerun()
        with st.expander("Connect CalDAV calendar"):
            with st.form("caldav_form"):
                c_url = st.text_input("CalDAV URL")
                c_user = st.text_input("Username")
                c_pass = st.text_input("App password", type="password")
                if st.form_submit_button("Connect CalDAV"):
                    _,e = api("POST","/api/integrations/calendar/caldav/connect", json={"url":c_url,"username":c_user,"password":c_pass})
                    if e: show_error(e)
                    else: st.success("CalDAV connected"); st.rerun()
    st.divider()
    st.subheader("Email notifications (deterministic, no LLM)")
    nprefs,err = api("GET","/api/notifications/preferences")
    show_error(err)
    if nprefs:
        labels = [
            ("notifications_enabled","Enable email notifications"),
            ("ai_email_processing_enabled","Allow AI processing of email content (sends to configured LLM)"),
            ("email_send_enabled","Allow sending emails (still requires explicit confirmation)"),
            ("upcoming_deadline_enabled","Upcoming deadline reminders"),
            ("overdue_enabled","Overdue task reminders"),
            ("daily_agenda_enabled","Daily agenda"),
            ("weekly_summary_enabled","Weekly summary"),
            ("schedule_change_enabled","Schedule change notifications"),
            ("habit_reminders_enabled","Habit reminders"),
        ]
        with st.form("notif_prefs_form"):
            chosen=[]
            for k,label in labels:
                chosen.append((k,st.checkbox(label, value=str(nprefs.get(k)).lower()=="true", key=f"np{k}")))
            recipient = st.text_input("Notification recipient email", value=nprefs.get("notification_email_to") or "")
            if st.form_submit_button("Save notification preferences",type="primary"):
                errors=[]
                for k,checked in chosen:
                    _,e=api("PUT",f"/api/notifications/preferences/{k}",json={"value":"true" if checked else "false"})
                    if e: errors.append(f"{k}: {e}")
                _,e=api("PUT","/api/notifications/preferences/notification_email_to",json={"value":recipient})
                if e: errors.append(f"recipient: {e}")
                if errors: [show_error(x) for x in errors]
                else: st.success("Notification preferences saved."); st.rerun()
        c1,c2 = st.columns(2)
        if c1.button("Send test notification"):
            r,e = api("POST","/api/notifications/test",spinner="Sending test email…")
            if e: show_error(e)
            else: st.info(f"Delivery status: {r.get('delivery')}")
        if c2.button("Run notification checks now"):
            r,e = api("POST","/api/notifications/run",spinner="Checking notifications…")
            if e: show_error(e)
            else: st.info(str(r))
        hist,herr = api("GET","/api/notifications/history?limit=10")
        show_error(herr)
        if hist:
            st.caption("Recent deliveries")
            for h in hist: st.caption(f"{esc(h.get('kind'))} | {esc(h.get('status'))} | {esc(h.get('subject'))} | {esc(h.get('last_error') or '')}")
    st.caption("Warning: if AI email processing is enabled, selected email content may be sent to the configured LLM provider. Disable it to avoid AI processing of email content.")
    st.divider()
    prefs,err=api("GET","/api/preferences");show_error(err)
    options=[("preferred_language","Preferred language"),("working_hours","Working hours"),("daily_routine","Typical daily schedule"),("reminder_preferences","Reminder preferences")]
    for key,label in options:
        with st.form(f"pref{key}"):
            value=st.text_input(label,value=(prefs or {}).get(key,""),placeholder="Not set")
            if st.form_submit_button("Save"):
                _,e=api("PUT",f"/api/preferences/{key}",json={"value":value});show_error(e)
                if not e: st.success("Preference saved.")
    st.divider();st.subheader("Working preferences (used by the planner)")
    wp,err = api("GET","/api/work-preferences");show_error(err)
    if wp:
        with st.form("work_prefs_form"):
            c1,c2,c3 = st.columns(3)
            ws = c1.text_input("Work start (HH:MM)", value=wp.get("work_start","09:00"))
            we = c2.text_input("Work end (HH:MM)", value=wp.get("work_end","18:00"))
            peak = c3.selectbox("Productivity peak", ["morning","afternoon","evening"], index=["morning","afternoon","evening"].index(wp.get("productivity_peak","morning")))
            c1,c2,c3 = st.columns(3)
            ss = c1.text_input("Study start (optional)", value=wp.get("study_start") or "")
            se = c2.text_input("Study end (optional)", value=wp.get("study_end") or "")
            wd = c3.text_input("Workdays (Mon=0)", value=wp.get("workdays","0,1,2,3,4"))
            c1,c2,c3 = st.columns(3)
            mc = c1.number_input("Max continuous work (min)", min_value=30, max_value=480, value=int(wp.get("max_continuous_minutes",90)))
            bf = c2.number_input("Break every (min)", min_value=15, max_value=240, value=int(wp.get("break_frequency_minutes",60)))
            bd = c3.number_input("Break duration (min)", min_value=0, max_value=120, value=int(wp.get("break_duration_minutes",15)))
            dt = st.number_input("Demanding tasks per day", min_value=0, max_value=10, value=int(wp.get("demanding_tasks_per_day",3)))
            ad = st.text_input("Preferred days per category (JSON, e.g. {\"study\": \"0,2\"})", value=wp.get("preferred_activity_days") or "")
            if st.form_submit_button("Save working preferences", type="primary"):
                body = {"work_start":ws,"work_end":we,"study_start":ss,"study_end":se,"workdays":wd,"productivity_peak":peak,"max_continuous_minutes":mc,"break_frequency_minutes":bf,"break_duration_minutes":bd,"demanding_tasks_per_day":dt,"preferred_activity_days":ad or None}
                _,e = api("PUT","/api/work-preferences",json=body)
                if e: show_error(e)
                else: st.success("Working preferences saved."); st.rerun()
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
elif page=="Projects":
    header("Projects", "Milestones, progress, blocked tasks and the dependencies holding work back.")
    projects,err = api("GET","/api/projects");show_error(err)
    with st.expander("Create a project"):
        with st.form("new_project_form"):
            name = st.text_input("Project name")
            desc = st.text_area("Description")
            due = st.text_input("Deadline (ISO-8601 with timezone, optional)")
            if st.form_submit_button("Create project"):
                _,e = api("POST","/api/projects",json={"name":name,"description":desc or None,"due_at":due or None})
                if e: show_error(e)
                else: st.success("Project created"); st.rerun()
    tasks,terr = api("GET","/api/tasks?include_completed=true")
    show_error(terr)
    for p in projects or []:
        with st.container():
            st.markdown(f"<div class='card'><b>{esc(p['name'])}</b> · {esc(p['status'])} · {p['progress_percent']}% progress · {p['completed_tasks']}/{p['task_count']} tasks completed<br><span class='small'>{esc(p.get('description'))} {('Due '+str(p['due_at'])) if p['due_at'] else ''}</span></div>", unsafe_allow_html=True)
            if p["blocked_tasks"]: st.caption("Blocked: " + ", ".join(esc(t["title"]) for t in p["blocked_tasks"]))
            if p["blocking_tasks"]: st.caption("Blocking progress: " + "; ".join(b["reason"] for b in p["blocking_tasks"]))
            if p["external_prerequisites"]: st.caption("Waiting on: " + "; ".join(x["reason"] for x in p["external_prerequisites"]))
            if p["milestones"]:
                for m in p["milestones"]:
                    c1,c2 = st.columns([4,1])
                    c1.caption(f"{'✓ ' if m['status']=='completed' else '○ '}{m['title']}{' · '+str(m['due_at'])[:16] if m['due_at'] else ''}")
                    if m["status"] != "completed" and c2.button("Done", key=f"ms{m['id']}"):
                        _,e = api("PATCH", f"/api/milestones/{m['id']}", json={"completed":True}); show_error(e); st.rerun()
            with st.expander("Add milestone / assign task"):
                c1,c2 = st.columns(2)
                ms = c1.text_input("Milestone title", key=f"mstitle{p['id']}")
                if c1.button("Add milestone", key=f"msbtn{p['id']}") and ms.strip():
                    _,e = api("POST","/api/milestones",json={"project_id":p["id"],"title":ms.strip()}); show_error(e); st.rerun()
                open_tasks = [t for t in (tasks or []) if t["status"] not in {"completed","cancelled"}]
                if open_tasks:
                    pick = c2.selectbox("Assign task", [f"{t['id']}: {t['title']}" for t in open_tasks], key=f"asg{p['id']}")
                    if c2.button("Assign", key=f"asgbtn{p['id']}"):
                        _,e = api("PATCH", f"/api/tasks/{int(pick.split(':')[0])}", json={"project_id":p["id"]}); show_error(e); st.rerun()
            c1,c2 = st.columns(2)
            if c1.button("On hold" if p["status"]=="active" else "Resume", key=f"pstatus{p['id']}"):
                _,e = api("PATCH", f"/api/projects/{p['id']}", json={"status":"on_hold" if p["status"]=="active" else "active"}); show_error(e); st.rerun()
            if c2.button("Delete project", key=f"pdel{p['id']}"):
                st.session_state[f"_confirm_pdel{p['id']}"]=True
            if st.session_state.pop(f"_confirm_pdel{p['id']}",False):
                st.warning(f"Delete project '{esc(p['name'])}'? Its tasks will be kept but unassigned. This cannot be undone.")
                if st.button("Yes, delete project",key=f"pdel_yes{p['id']}",type="primary"):
                    _,e = api("DELETE", f"/api/projects/{p['id']}"); show_error(e); st.rerun()
    st.caption("Progress is the average of task progress values; completion is completed/total tasks. Not a personal productivity score.")
elif page=="Habits":
    header("Habits & routines", "Daily, weekly, custom and morning/evening routines — separate from ordinary tasks.")
    summary,err = api("GET","/api/habits/summary");show_error(err)
    with st.expander("Create a habit"):
        with st.form("new_habit_form"):
            hn = st.text_input("Habit name")
            ht = st.selectbox("Schedule", ["daily","weekly","custom","morning_routine","evening_routine"])
            hd = st.text_input("Days (0-6) or every:N", placeholder="0,2,4 or every:3")
            htime = st.text_input("Time of day (HH:MM, optional)")
            hdur = st.number_input("Duration (minutes)", min_value=1, max_value=480, value=15)
            hcal = st.checkbox("Show on calendar when time is set")
            hrem = st.checkbox("Enable email reminder")
            if st.form_submit_button("Add habit"):
                _,e = api("POST","/api/habits",json={"name":hn,"schedule_type":ht,"schedule_days":hd or None,"time_of_day":htime or None,"duration_minutes":hdur,"show_on_calendar":hcal,"reminder_enabled":hrem})
                if e: show_error(e)
                else: st.success("Habit added"); st.rerun()
    if summary:
        st.info(f"Today: {summary['completed_today']} of {summary['due_today']} due habits completed.")
        for h in summary["habits"]:
            with st.container():
                st.markdown(f"<div class='card'><b>{esc(h['name'])}</b> · {h['streak']} day streak · {h['consistency_percent']}% consistency (60 d)<br><span class='small'>{esc(h['schedule_type'])} {esc(h.get('schedule_days'))} {esc(h.get('time_of_day'))} · {'shown on calendar' if h['show_on_calendar'] else 'not on calendar'}{' · reminder on' if h['reminder_enabled'] else ''}</span></div>", unsafe_allow_html=True)
                if h["missed_dates"]: st.caption("Recent missed: " + ", ".join(h["missed_dates"][:5]))
                c1,c2,c3 = st.columns(3)
                if c1.button("Mark complete today", key=f"hc{h['habit_id']}"):
                    _,e = api("POST", f"/api/habits/{h['habit_id']}/complete", json={"on_date": date.today().isoformat()}); show_error(e); st.rerun()
                if h["completed_today"] and c2.button("Undo today", key=f"hu{h['habit_id']}"):
                    _,e = api("POST", f"/api/habits/{h['habit_id']}/undo?on_date={date.today().isoformat()}"); show_error(e); st.rerun()
                if c3.button("Delete", key=f"hd{h['habit_id']}"):
                    st.session_state[f"_confirm_hd{h['habit_id']}"]=True
                if st.session_state.pop(f"_confirm_hd{h['habit_id']}",False):
                    st.warning(f"Delete habit '{esc(h['name'])}' and its completion history? This cannot be undone.")
                    if st.button("Yes, delete habit",key=f"hd_yes{h['habit_id']}",type="primary"):
                        _,e = api("DELETE", f"/api/habits/{h['habit_id']}"); show_error(e); st.rerun()
    st.caption("Habit reminders are deterministic and require both Settings → habit_reminders_enabled and a time on the habit.")
elif page=="Insights":
    header("Productivity insights", "Grounded in real records; reported as counts, durations and their basis — no productivity score.")
    ins,err = api("GET","/api/insights?weeks=4");show_error(err)
    if ins:
        c = ins["completed_vs_planned"]; ev = ins["estimated_vs_actual"]; w = ins["weekly_workload"]
        st.subheader("Completed vs planned")
        st.write(f"{c['completed_in_window']} completed ({c['completed_with_focus_block']} with an approved focus block, {c['completed_without_focus_block']} without); {c['planned_tasks_still_open']} planned tasks still open. {c['basis']}")
        st.subheader("Estimated vs actual duration")
        st.write(f"Average estimated {ev['average_estimated_minutes']} min vs actual {ev['average_actual_minutes']} min (sample {ev['sample_size']}). {ev['basis']}")
        if ev["overruns"]: st.caption("Overruns: " + "; ".join(f"{o['title']} ({o['estimated_minutes']}→{o['actual_minutes']} min)" for o in ev["overruns"][:10]))
        st.subheader("Weekly workload and capacity")
        st.write(f"Preferred capacity: {w['preferred_daily_work_minutes']} min/day · {w['preferred_weekly_work_minutes']} min/week")
        st.json({"planned_focus_minutes_by_day":w["planned_focus_minutes_by_day"],"completed_tasks_by_day":w["completed_tasks_by_day"],"by_week":w["by_week"]})
        col1,col2 = st.columns(2)
        with col1:
            st.subheader("Postponed tasks")
            st.write(f"{ins['postponed_tasks']['count']} task(s), {ins['postponed_tasks']['total_postponements']} total postponements")
            for t in ins["postponed_tasks"]["tasks"][:10]: st.caption(f"{t['title']} ×{t['postponed_count']}")
            st.subheader("Overdue trends")
            st.write(f"{ins['overdue_trends']['currently_overdue']} currently overdue")
            for t in ins["overdue_trends"]["tasks"][:10]: st.caption(f"{t['title']} · {str(t['due_at'])[:16]}")
        with col2:
            st.subheader("Time allocation by category")
            st.json(ins["time_allocation_by_category"])
            st.subheader("Project progress")
            st.json(ins["project_progress"])
            st.subheader("Habit consistency")
            st.json(ins["habit_consistency"])
        st.subheader("Unrealistic planning signals")
        for s in ins["unrealistic_planning_signals"]: st.write("• " + s)
        st.caption(ins["note"])
        st.caption(f"Average time from task creation to completion: {ins['completion_time']['average_hours_from_created_to_completed']} hours (sample {ins['completion_time']['sample_size']}). Window {ins['window_start']} → {ins['window_end']}.")
    st.subheader("Adaptive replanning (approval required)")
    changes,err = api("GET",f"/api/replans/changes?day={date.today().isoformat()}&horizon_days=2");show_error(err)
    for ch in changes or []: st.caption(f"{ch['kind']}: {ch.get('detail','')}")
    if st.button("Propose partial replan", type="primary"):
        prop,e = api("POST","/api/replans/propose",json={"day":date.today().isoformat(),"horizon_days":2,"auto_detect":True})
        if e: show_error(e)
        elif prop:
            st.session_state["p3_proposal_id"] = prop["proposal_id"]
            st.json(prop["explanation"])
    pid = st.session_state.get("p3_proposal_id")
    if pid:
        c1,c2 = st.columns(2)
        if c1.button("Approve replan", key="approve_replan"):
            r,e = api("POST", f"/api/replans/{pid}/approve")
            if e: show_error(e)
            else: st.success(f"Applied: {r['saved_count']} focus block(s)"); st.rerun()
        if c2.button("Reject replan", key="reject_replan"):
            _,e = api("POST", f"/api/replans/{pid}/reject")
            if e: show_error(e)
            else: st.rerun()
elif page=="Proactive":
    header("Proactive assistance", "Optional, deterministic early warnings. Suggestions never change your schedule without approval.")
    cfg,err = api("GET","/api/proactive/config"); show_error(err)
    if cfg:
        with st.form("proactive_cfg"):
            enabled = st.checkbox("Enable proactive notifications", value=cfg.get("enabled",False))
            mode = st.selectbox("How proactive should the assistant be?", ["minimal","balanced","proactive"],
                                index=["minimal","balanced","proactive"].index(cfg.get("mode","minimal")),
                                format_func=lambda m: {"minimal":"Minimal — important deadlines only","balanced":"Balanced — suggest improvements when necessary","proactive":"Proactive — regularly identify potential problems"}[m])
            if st.form_submit_button("Save proactive settings",type="primary"):
                _,e = api("PUT","/api/proactive/config",json={"enabled":enabled,"mode":mode})
                if e: show_error(e)
                else: st.success("Proactive settings saved."); st.rerun()
    c1,c2 = st.columns(2)
    if c1.button("Scan now",type="primary"):
        r,e = api("POST","/api/proactive/scan?days=7",spinner="Scanning deadlines, workload and integrations…")
        if e: show_error(e)
        else: st.success(f"Scan complete: {r.get('new_insights',0)} new insight(s)."); st.rerun()
    if c2.button("Send digest email"):
        r,e = api("POST","/api/proactive/notify",spinner="Preparing digest…")
        if e: show_error(e)
        else: st.info(str(r))
    insights,err = api("GET","/api/proactive/insights?status=all&limit=50"); show_error(err)
    st.subheader("Detected situations")
    if not insights:
        st.info("No proactive insights yet. Run a scan to check deadlines, workload, postponements and conflicts.")
    for ins in insights or []:
        if ins["status"]!="open": continue
        badge = {"high":"🔴","warning":"🟠","info":"🔵"}.get(ins["severity"],"•")
        with st.container():
            st.markdown(f"<div class='card'><b>{badge} {esc(ins['title'])}</b> · {esc(ins['kind'])} · {esc(ins['day'])}<br><span class='small'>{esc(ins['detail'])}</span></div>",unsafe_allow_html=True)
            for s in ins.get("suggestions") or []: st.caption("Suggestion: " + esc(s))
            c1,c2 = st.columns(2)
            if c1.button("Dismiss",key=f"pdis{ins['id']}"):
                _,e=api("PATCH",f"/api/proactive/insights/{ins['id']}",json={"status":"dismissed"}); show_error(e); st.rerun()
            if c2.button("Mark addressed",key=f"pact{ins['id']}"):
                _,e=api("PATCH",f"/api/proactive/insights/{ins['id']}",json={"status":"acted"}); show_error(e); st.rerun()
    st.caption("Insights are informational only. Schedule changes still require explicit approval in Daily plan or Insights.")
elif page=="Memory":
    header("Agent memory", "Inspect, correct and delete what the assistant remembers. Live tool results always take precedence over saved notes.")
    overview,err = api("GET","/api/memory/overview",spinner="Loading memory…"); show_error(err)
    if overview:
        conv=overview["conversation_memory"]; stores=overview["task_and_project_history"]
        m1,m2,m3,m4 = st.columns(4)
        m1.metric("Chat conversations",conv["conversations"])
        m2.metric("Stored messages",conv["messages"])
        m3.metric("Tasks (active / done)",f"{stores['active_tasks']} / {stores['completed_tasks']}")
        m4.metric("Saved memory notes",len(overview["saved_memories"]))
        st.subheader("Where information lives")
        st.json({k:overview[k] for k in ["conversation_memory","long_term_preferences","task_and_project_history","approved_planning_decisions","document_knowledge","integration_context"]})
        st.caption(overview["privacy_note"])
    st.subheader("Saved long-term notes")
    with st.expander("Add a memory note"):
        with st.form("new_memory"):
            content = st.text_area("What should the assistant remember?",height=80)
            category = st.selectbox("Category",["preference","fact","decision","document_note","integration_context"])
            key = st.text_input("Key (optional; repeating a key replaces the old note)")
            valid_days = st.number_input("Expires in days (0 = no expiry)",min_value=0,max_value=3650,value=0)
            if st.form_submit_button("Save note",type="primary"):
                payload={"content":content,"category":category,"key":key or None}
                if valid_days: payload["valid_until"]=(datetime.now().astimezone()+timedelta(days=valid_days)).isoformat()
                _,e=api("POST","/api/memory",json=payload)
                if e: show_error(e)
                else: st.success("Memory saved."); st.rerun()
    memories,err = api("GET","/api/memory?include_stale=true"); show_error(err)
    if not memories:
        st.info("No saved memory notes. Ordinary tasks, preferences, projects and conversations are stored in their own databases.")
    for m in memories or []:
        with st.container():
            flag = " · ⚠ OUTDATED" if m["is_stale"] else ""
            st.markdown(f"<div class='card'><b>[{esc(m['category'])}] {esc(m['key'])}</b>{flag}<br>{esc(m['content'])}<br><span class='small'>{esc(m['confidence'])} · {esc(m['source'])} · updated {str(m['updated_at'])[:19]}</span></div>",unsafe_allow_html=True)
            c1,c2 = st.columns(2)
            if c1.button("Correct",key=f"mcor{m['id']}"): st.session_state[f"_edit_mem{m['id']}"]=m["content"]
            if st.session_state.get(f"_edit_mem{m['id']}") is not None:
                with st.form(f"memform{m['id']}"):
                    newc=st.text_area("Corrected text",value=st.session_state[f"_edit_mem{m['id']}"],height=70)
                    if st.form_submit_button("Save correction"):
                        _,e=api("PATCH",f"/api/memory/{m['id']}",json={"content":newc})
                        st.session_state.pop(f"_edit_mem{m['id']}",None); show_error(e); st.rerun()
            if c2.button("Delete",key=f"mdel{m['id']}"): st.session_state[f"_confirm_mdel{m['id']}"]=True
            if st.session_state.pop(f"_confirm_mdel{m['id']}",False):
                st.warning("Delete this memory note permanently?")
                if st.button("Yes, delete note",key=f"mdelyes{m['id']}",type="primary"):
                    _,e=api("DELETE",f"/api/memory/{m['id']}"); show_error(e); st.rerun()
elif page=="Security & data":
    header("Security, privacy & backups", "Local-first controls: authentication, transparent processing, audit trail, backups and data deletion.")
    privacy,err = api("GET","/api/privacy"); show_error(err)
    with st.expander("What stays local vs what goes to external services",expanded=True):
        if privacy:
            st.write(f"**Chat LLM:** {privacy['llm_provider']} · **Embeddings:** {privacy['embedding_provider']}")
            st.write(privacy["sent_to_llm"])
            st.write(privacy["sent_to_embedding_service"])
            st.write(privacy["external_integrations"])
            st.caption(privacy["untrusted_data_policy"])
            st.markdown("**Always local:** " + "; ".join(privacy["local_only_processing"]))
            st.markdown("**Never sent automatically:** " + "; ".join(privacy["never_sent_automatically"]))
    st.subheader("Local authentication")
    auth,err = api("GET","/api/auth/status"); show_error(err)
    if auth:
        st.write(f"Status: **{'enabled' if auth['enabled'] else 'disabled'}** · Credential: **{'configured' if auth['configured'] else 'not set'}** · Active sessions: {auth['active_sessions']}")
        with st.expander("Set up or change local credentials"):
            with st.form("auth_setup"):
                u=st.text_input("Username"); p=st.text_input("New password (10+ characters)",type="password")
                if st.form_submit_button("Create credentials",type="primary"):
                    _,e=api("POST","/api/auth/setup",json={"username":u,"password":p,"enable_auth":True})
                    if e: show_error(e)
                    else: st.success("Credentials saved and local authentication enabled."); st.rerun()
        if auth["configured"]:
            if st.button("Disable local authentication" if auth["enabled"] else "Enable local authentication"):
                _,e=api("POST","/api/auth/enable",json={"enabled":not auth["enabled"]})
                if e: show_error(e)
                else: st.rerun()
    st.subheader("Database backups")
    if st.button("Create backup now",type="primary"):
        r,e=api("POST","/api/backups",json={},spinner="Creating verified backup…")
        if e: show_error(e)
        else: st.success(f"Backup {r['filename']} created (SHA-256 verified).")
    backups,err = api("GET","/api/backups"); show_error(err)
    if not backups: st.info("No backups yet. Create one before major changes or updates.")
    for b in backups or []:
        with st.container():
            st.markdown(f"<div class='card'><b>{esc(b['filename'])}</b><br><span class='small'>{b['kind']} · {b['size_bytes']} bytes · {str(b['created_at'])[:19]} · {'file present' if b['exists'] else 'file missing'}</span></div>",unsafe_allow_html=True)
            c1,c2 = st.columns(2)
            if c1.button("Verify",key=f"bver{b['id']}"):
                r,e=api("GET",f"/api/backups/{b['filename']}/verify")
                if e: show_error(e)
                else: st.success("Checksum and SQLite integrity OK.")
            if b["exists"] and c2.button("Restore",key=f"brest{b['id']}"):
                st.session_state[f"_confirm_brest{b['id']}"]=True
            if st.session_state.pop(f"_confirm_brest{b['id']}",False):
                st.warning(f"Restore '{esc(b['filename'])}'? Current data is replaced (a safety backup is created first) and the app should be restarted.")
                if st.button("Yes, restore",key=f"brestyes{b['id']}",type="primary"):
                    r,e=api("POST","/api/backups/restore",json={"filename":b["filename"]},spinner="Restoring backup…")
                    if e: show_error(e)
                    else: st.success(f"Restored. Safety backup: {r.get('safety_backup')}. Please restart the app.")
    st.subheader("Export & delete your data")
    c1,c2 = st.columns(2)
    if c1.button("Download JSON export"):
        data,e=api("GET","/api/data/export",spinner="Preparing export…")
        if e: show_error(e)
        else: st.download_button("Save export file",json.dumps(data,ensure_ascii=False,indent=2,default=str),file_name="life_agent_export.json",mime="application/json")
    with st.expander("Permanently delete all user data"):
        st.warning("Deletes tasks, events, projects, habits, conversations, documents, memories and integration accounts. Tokens and keys are excluded from export and wiped. A safety backup is created first.")
        confirmation=st.text_input('Type "DELETE ALL MY DATA" to unlock')
        if st.button("Delete everything",type="primary",disabled=confirmation!="DELETE ALL MY DATA"):
            r,e=api("POST","/api/data/delete-all",json={"confirmation":confirmation},spinner="Deleting data…")
            if e: show_error(e)
            else: st.success(f"Deleted. Safety backup: {r.get('safety_backup')}. Restart the app.")
    st.subheader("Security audit log")
    events,err = api("GET","/api/audit?limit=50"); show_error(err)
    if events:
        for e in events[:25]: st.caption(f"{str(e['created_at'])[:19]} · {esc(e['actor'])} · {esc(e['action'])} · {esc(e.get('detail') or '')}")
    else: st.info("No security audit events yet.")

