# mypy: disable-error-code="import-not-found"
"""Wire CartIQ tools into a Google ADK ``LlmAgent``.

Requires Python 3.11+ and the ``adk`` extra (``pip install 'cartiq[adk]'``).

Run with:
    CARTIQ_API_KEY=... GOOGLE_API_KEY=... uv run --extra adk python examples/adk_agent.py
"""

from __future__ import annotations

import asyncio
import sys

from google.adk.agents import LlmAgent
from google.adk.runners import InMemoryRunner

from cartiq import AsyncCartIQ
from cartiq.integrations.adk import cartiq_adk_tools


def build_agent(
    client: AsyncCartIQ | None = None,
    *,
    model: str = "gemini-2.5-flash",
) -> LlmAgent:
    """Create an ADK ``LlmAgent`` equipped with CartIQ's catalog tools."""
    return LlmAgent(
        name="cartiq_shopper",
        model=model,
        instruction=(
            "You are a commerce research assistant backed by CartIQ. "
            "Call cartiq_describe first when you need to check hard facets or filterable "
            "columns, then use the CartIQ search, product, offers, and comparison tools to "
            "answer with grounded catalog facts."
        ),
        tools=[*cartiq_adk_tools(client=client)],
    )


async def main(prompt: str) -> None:
    async with AsyncCartIQ() as client:
        agent = build_agent(client=client)
        runner = InMemoryRunner(agent=agent, app_name="cartiq_adk_example")
        await runner.run_debug(prompt)


if __name__ == "__main__":
    query = " ".join(sys.argv[1:]) or "Find an in-stock 65W USB-C charger under SGD 50."
    asyncio.run(main(query))
