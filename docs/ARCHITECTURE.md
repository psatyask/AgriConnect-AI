# Architecture

## Overview
React + TypeScript + Vite + Tailwind frontend, FastAPI + PostgreSQL backend, Alembic migrations. Gradient-boosting models run **offline** and write tables the web app reads; the web app imports no ML libraries.

## Frontend
- State is centralized in three contexts (Region, Language, Theme) persisted to localStorage.
- `regions/`: one country pack per country (currency, units, hierarchy, commodities, hero pictures). `registry.ts` is the only place that lists countries; shared code never branches on a country code.
- `config/languages.ts`: extensible language catalog (BCP 47 codes, native names, direction, UI coverage).
- `locales/`: static UI strings (en, hi, te, es). Others fall back to English.
- `data/demo.ts`: demonstration data per country, always labelled DEMO. Regions without demo data show an empty state, never another country's data.
- Query cache keys must start with the country code; switching country purges other regions' data.

## Prices and forecasting (built)
USDA AMS and NASS adapters -> `price_observations` (idempotent upsert) -> `app/forecast.py` (simple methods behind a strict gate, "no forecast" when none beats the baseline) and `ml/` (offline LightGBM/XGBoost) -> `signal_evidence` + `price_signals` -> `/api/prices/*`. See README for the measured results.

## Assistant (planned, built phase by phase)
```
User query
  -> Gatekeeper     rules + one small-model call: safe? on-topic? intent, plan, model tier
       -> off-topic / unsafe: polite refusal
  -> Supervisor     plans, runs agents in parallel, asks the user when info is missing
       -> Price agent      get_prices, compare_markets, price_history, list_markets, convert_units
       -> Forecast agent   get_forecast (with the no-forecast reason), get_signal, list_signals
       -> Knowledge agent  OKF lookup first, then PDF search (RAG); user uploads in a private collection
       -> Research agent   web search (Tavily), weather (Open-Meteo)
  -> Composer       writes the answer in the user's language with sources and dates
  -> Verifier       code check: every number appears in a tool result; LLM check for unsupported claims
       -> fail: back to Supervisor with feedback, at most 2 retries, then "could not verify"
  -> Output guard   risky advice (doses, guaranteed profit) needs a cited source or a refusal
  -> Human approval only before actions with side effects (create/edit listing, message a buyer)
  -> Final response (streamed)
```

Rules:
- Tools are typed Python functions over our own data. The model never writes SQL and never invents numbers.
- Prices, forecasts and signals come only from the database. Web results are context, cited with link and date, and labelled "from the web".
- Uploaded documents and web pages are untrusted text (prompt-injection risk). Uploads are private to the user.
- Each agent has a timeout; one failing agent gives a partial answer, not an error.
- Tracing (Langfuse) and an evaluation set from the first phase.

### OKF (Open Knowledge Format)
A compact, reviewed set of farming facts built once from the PDFs and reused, so common questions cost a ~200-token card instead of several retrieved chunks. Table `okf_entries` (entity = crop id, topic, short text, source PDF and page, country, season, reviewed_by/at, version, valid_until). Only reviewed cards are served; cards are drafted offline, checked against a quote in the source, then approved by a person. A miss falls back to RAG, and useful RAG answers can be proposed as new cards. Token savings are measured on the evaluation set, not assumed.

### Models
Router/gatekeeper: small, fast model. Agents and composer: stronger model. Tier chosen by rules from the plan's complexity, not by an LLM.
