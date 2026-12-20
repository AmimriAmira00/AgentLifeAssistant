from datetime import datetime
from langchain_core.messages import SystemMessage
from langchain_ollama import ChatOllama
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from sqlalchemy.orm import Session
from app.agent.prompts import SYSTEM_PROMPT
from app.agent.state import AgentState
from app.agent.tools.core import build_tools
from app.config import settings

def build_agent(db: Session, model=None):
    tools = build_tools(db)
    llm = model or ChatOllama(model=settings.ollama_model, base_url=settings.ollama_base_url, temperature=0.2).bind_tools(tools)
    if model is not None and hasattr(model, "bind_tools"):
        llm = model.bind_tools(tools)
    def agent_node(state: AgentState):
        system = SystemMessage(content=SYSTEM_PROMPT + f"\nToday's local date: {datetime.now().astimezone().date().isoformat()}.")
        messages = state["messages"]
        if not messages or not isinstance(messages[0], SystemMessage): messages = [system, *messages]
        else: messages = [system, *[m for m in messages if not isinstance(m, SystemMessage)]]
        return {"messages": [llm.invoke(messages)]}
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
