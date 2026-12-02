# Development plan
1. Frontend foundation (done)
2. Backend + auth (Google sign-in, roles) (done)
3. Marketplace (done)
4. Regional data: US prices real (USDA AMS, NASS); India parked; dynamic translation and news still to do
5. Forecasting (done): simple methods behind a strict gate, offline LightGBM/XGBoost direction signal, evidence per product
6. Assistant, phase A: chat API, sessions, tool registry, Price and Forecast agents (tool-calling loop), grounding check, streaming UI
7. Assistant, phase B: LangGraph (gatekeeper, supervisor, parallel agents, composer, verifier, output guard, human approval), evaluation harness, tracing
8. Assistant, phase C: Knowledge agent: PDF ingest, embeddings, hybrid retrieval, citations, user uploads; then OKF cards
9. GraphRAG / Neo4j; Research agent (web search, weather); MCP server (and Pipeworx for India prices)
10. Marketplace actions with human approval; evaluation on measured results only; production preparation
