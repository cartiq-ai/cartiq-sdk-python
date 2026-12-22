# mypy: disable-error-code="import-not-found"
"""Wire CartIQ tools into a LangChain tool-calling agent.

Requires Python 3.10+ and the ``langchain`` extra (``pip install 'cartiq[langchain]'``).
Running this script against OpenAI also requires the example-only provider package
``langchain-openai`` (not included in ``cartiq[langchain]``).

Run with:
    CARTIQ_API_KEY=... OPENAI_API_KEY=... uv run --extra langchain --with langchain-openai \
        python examples/langchain_agent.py
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Sequence
from typing import Any, Protocol

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import StructuredTool

from cartiq import CartIQ
from cartiq.integrations.langchain import cartiq_langchain_tools

SYSTEM_INSTRUCTION = (
    "You are a commerce research assistant backed by CartIQ. "
    "Call cartiq_describe first when you need to check hard facets or filterable "
    "columns, then use the CartIQ search, product, offers, and comparison tools to "
    "answer with grounded catalog facts."
)


class _RunnableModel(Protocol):
    def invoke(self, input: list[BaseMessage], **kwargs: Any) -> Any: ...


class _ToolCallingModel(Protocol):
    def bind_tools(
        self,
        tools: Sequence[StructuredTool],
        **kwargs: Any,
    ) -> _RunnableModel: ...


def run_agent(
    model: _ToolCallingModel,
    prompt: str,
    *,
    client: CartIQ | None = None,
    only: Iterable[str] | None = None,
    max_turns: int = 8,
) -> str:
    """Run a bounded LangChain tool-calling loop equipped with CartIQ's catalog tools."""
    tools = cartiq_langchain_tools(client=client, only=only)
    by_name = {tool.name: tool for tool in tools}
    bound_model = model.bind_tools(tools)

    messages: list[BaseMessage] = [
        SystemMessage(content=SYSTEM_INSTRUCTION),
        HumanMessage(content=prompt),
    ]
    for _ in range(max_turns):
        response = bound_model.invoke(messages)
        messages.append(response)
        if not isinstance(response, AIMessage) or not response.tool_calls:
            return str(response.content)
        for call in response.tool_calls:
            tool = by_name.get(call["name"])
            if tool is None:
                messages.append(
                    ToolMessage(
                        content=f"Unknown tool: {call['name']}",
                        tool_call_id=call["id"] or "",
                    )
                )
                continue
            result = tool.invoke(call)
            if isinstance(result, ToolMessage):
                messages.append(result)
            else:
                messages.append(ToolMessage(content=str(result), tool_call_id=call["id"] or ""))

    raise RuntimeError(f"Agent did not finish within {max_turns} tool turns.")


def main(prompt: str) -> None:
    # Example-only chat model provider; keep the module importable with only cartiq[langchain].
    from langchain_openai import ChatOpenAI  # noqa: PLC0415

    with CartIQ() as client:
        model = ChatOpenAI(model="gpt-4o-mini")
        print(run_agent(model, prompt, client=client))


if __name__ == "__main__":
    query = " ".join(sys.argv[1:]) or "Find an in-stock 65W USB-C charger under SGD 50."
    main(query)
