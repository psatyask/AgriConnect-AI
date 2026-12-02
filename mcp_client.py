"""MCP client for AgriConnect: how the assistant reaches outside tools (web search and weather).

Two MCP servers, each loaded only when needed so one broken server cannot break the other:
  tavily   web search (hosted by Tavily, needs TAVILY_API_KEY in .env)
  weather  our own small server, custom_weather_mcp_server.py (Open-Meteo, no key)

Everything these return is OUTSIDE data: web pages and weather. It is never mixed into price figures,
and the assistant must label it as web/weather, not as a reported market price.
"""
import sys
from pathlib import Path
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient

BASE_DIR = Path(__file__).resolve().parent
# Lets `python mcp_client.py` find the backend's `app` package (the root app.py would otherwise hide it).
sys.path.insert(0, str(BASE_DIR / "backend"))

from app.config import settings  # noqa: E402
WEATHER_SERVER_PATH = BASE_DIR / "custom_weather_mcp_server.py"
TAVILY_KEY = settings.tavily_api_key.strip()


def _require(name: str, value: str | None) -> str:
    """Return the value or raise an error that says what to add to .env."""
    if not value or value.startswith("your-"):
        raise RuntimeError(f"{name} is missing. Add {name}=your_key to the project .env file.")
    return value


# One client that knows both servers.
client = MultiServerMCPClient({
    # Hosted over HTTP by Tavily; the key travels in the URL.
    "tavily": {"transport": "streamable_http", "url": f"https://mcp.tavily.com/mcp/?tavilyApiKey={TAVILY_KEY}"},
    # Started as a subprocess with the same Python that runs the app.
    "weather": {"transport": "stdio", "command": sys.executable, "args": [str(WEATHER_SERVER_PATH)]},
})


async def _get_server_tool(server_name: str, tool_name: str):
    """Load ONE tool from ONE server, after checking its setup is in place."""
    if server_name == "tavily":
        _require("TAVILY_API_KEY", TAVILY_KEY)
    elif server_name == "weather" and not WEATHER_SERVER_PATH.is_file():
        raise FileNotFoundError(f"Weather MCP server not found: {WEATHER_SERVER_PATH}")

    tools = await client.get_tools(server_name=server_name)
    tool = next((t for t in tools if t.name == tool_name), None)
    if tool is None:
        available = ", ".join(sorted(t.name for t in tools)) or "none"
        raise RuntimeError(f"MCP tool '{tool_name}' was not found on server '{server_name}'. Available: {available}")
    return tool


async def get_all_tools() -> None:
    """Connection test: try each server on its own and print OK or the error. Run: python mcp_client.py"""
    for server_name in ("tavily", "weather"):
        try:
            if server_name == "tavily":
                _require("TAVILY_API_KEY", TAVILY_KEY)  # a clear message instead of a raw connection error
            tools = await client.get_tools(server_name=server_name)
            print(f"{server_name}: OK -> {', '.join(t.name for t in tools) or 'no tools'}")
        except Exception as exc:
            print(f"{server_name}: FAILED -> {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- Tavily (web search)
async def tavily_mcp_search(query: str) -> Any:
    """Search the web. Used for news and farming context, never for prices."""
    tool = await _get_server_tool("tavily", "tavily_search")
    return await tool.ainvoke({"query": query})


# ---------------------------------------------------------------- Weather
async def weather_mcp_current(place: str) -> Any:
    """Current weather for a town or city."""
    tool = await _get_server_tool("weather", "get_current_weather")
    return await tool.ainvoke({"place": place})


async def weather_mcp_forecast(place: str, days: int = 7) -> Any:
    """Daily forecast (up to 16 days) for a town or city."""
    tool = await _get_server_tool("weather", "get_forecast")
    return await tool.ainvoke({"place": place, "days": days})


if __name__ == "__main__":
    import asyncio
    asyncio.run(get_all_tools())
