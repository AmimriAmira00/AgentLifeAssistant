import time
from datetime import datetime
from langchain_core.messages import SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from sqlalchemy.orm import Session
from app.agent.prompts import SYSTEM_PROMPT
from app.agent.state import AgentState
from app.agent.tools.core import build_tools
from app.services.llm_service import build_chat_model, is_transient_error

def build_agent(db: Session, model=None):
    tools = build_tools(db)
    llm = model or build_chat_model(temperature=0.2)
    if hasattr(llm, "bind_tools"):
        llm = llm.bind_tools(tools)
    def agent_node(state: AgentState):
        from app.services import memory_service
        try:
            context = memory_service.build_context(db)["prompt_context"]
        except Exception:
            context = ""
        system = SystemMessage(content=(
            SYSTEM_PROMPT + f"\nToday's local date: {datetime.now().astimezone().date().isoformat()}."
            + ("\n\n" + context if context else "")
        ))
        messages = state["messages"]
        if not messages or not isinstance(messages[0], SystemMessage): messages = [system, *messages]
        else: messages = [system, *[m for m in messages if not isinstance(m, SystemMessage)]]
        last_exc = None
        for attempt in range(3):
            try:
                return {"messages": [llm.invoke(messages)]}
            except Exception as exc:
                last_exc = exc
                if attempt < 2 and is_transient_error(exc):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        raise last_exc
    def route(state: AgentState):
        last = state["messages"][-1]
        return "tools" if getattr(last, "tool_calls", None) else END
    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", ToolNode(tools, handle_tool_errors=True))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")
    return graph.compile()

def run_agent(db: Session, messages: list, model=None):
    return build_agent(db, model).invoke({"messages": messages, "user_id": "local"}, config={"recursion_limit": 12})
