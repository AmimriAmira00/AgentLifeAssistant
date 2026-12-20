from langchain_core.messages import AIMessage
from app.agent.graph import run_agent
from app.database.models import Task

class MockToolCallingLLM:
    def __init__(self): self.calls=0
    def bind_tools(self, tools): return self
    def invoke(self, messages):
        self.calls+=1
        if self.calls==1:
            return AIMessage(content="",tool_calls=[{"name":"add_task","args":{"title":"Mocked agent task","priority":"high"},"id":"call-1","type":"tool_call"}])
        return AIMessage(content="Created the high-priority task.")

def test_langgraph_executes_tool_then_returns_final(db):
    model=MockToolCallingLLM()
    result=run_agent(db,[],model=model)
    assert result["messages"][-1].content=="Created the high-priority task."
    assert db.query(Task).filter_by(title="Mocked agent task").one().priority=="high"
    assert model.calls==2
