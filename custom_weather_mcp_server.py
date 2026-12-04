"""A tiny weather MCP server for AgriConnect (stdio). No API key needed: it uses Open-Meteo.

mcp_client.py starts this file as a subprocess; you normally never run it by hand.
Try it alone with:  python custom_weather_mcp_server.py   (it waits for an MCP client on stdin)
"""
import requests
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("weather")

GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"


def _locate(place: str) -> dict:
    """Turn a place name ("Guntur", "Fresno") into coordinates. Raises ValueError if Open-Meteo does not know it."""
    r = requests.get(GEOCODE, params={"name": place, "count": 1}, timeout=15)
    r.raise_for_status()
    found = (r.json().get("results") or [])
    if not found:
        raise ValueError(f"Place not found: {place}")
    return found[0]


def _weather(place: str, days: int) -> dict:
    """One call to Open-Meteo for the current conditions and a daily forecast. Celsius, millimetres, km/h."""
    spot = _locate(place)
    r = requests.get(FORECAST, timeout=15, params={
        "latitude": spot["latitude"], "longitude": spot["longitude"], "timezone": "auto", "forecast_days": days,
        "current": "temperature_2m,relative_humidity_2m,precipitation,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
    })
    r.raise_for_status()
    data = r.json()
    return {"place": f"{spot['name']}, {spot.get('admin1', '')}, {spot.get('country', '')}".replace(" ,", ""),
            "current": data["current"], "daily": data["daily"], "source": "Open-Meteo"}


@mcp.tool()
def get_current_weather(place: str) -> dict:
    """Current temperature (C), humidity (%), rain (mm) and wind (km/h) for a town or city."""
    w = _weather(place, days=1)
    return {"place": w["place"], "current": w["current"], "source": w["source"]}


@mcp.tool()
def get_forecast(place: str, days: int = 7) -> dict:
    """Daily min/max temperature (C) and rain (mm) for the next 1-16 days for a town or city."""
    w = _weather(place, days=max(1, min(days, 16)))
    return {"place": w["place"], "daily": w["daily"], "source": w["source"]}


if __name__ == "__main__":
    mcp.run()  # stdio transport: the MCP client talks to us over stdin/stdout
