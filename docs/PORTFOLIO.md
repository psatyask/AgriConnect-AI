# AgriConnect AI: portfolio walkthrough

For a recruiter or interviewer who has five minutes. Everything below is built and tested; the last section lists what is not.

## The 30-second version

AgriConnect AI is an agricultural marketplace with real USDA market prices (about 3.77 million reports, 66 products, 11 terminal markets) and an AI assistant that answers questions about those prices, the farming guides and the web. The assistant is built to be trusted: every figure in an answer is checked by code against the data it came from, it cites its sources, and when it wants to change anything (create a listing, message a farmer) it stops and waits for a person to approve. A 25-question evaluation runs on every pull request and fails the check if quality drops.

## A three-minute demo

Sign in as a farmer in one browser and a buyer in another (the US country setting has the real data).

1. **Real data, honest forecasts.** Open *Market Intelligence*, pick a product: real prices with dates and sources. Open *Price Forecasting*: it says "No forecast" for most products and shows why, because the 7-day forecasts did not beat a simple baseline on unseen dates. The few direction signals shown passed the same test.
2. **Ask the assistant (any account).**
   - "Which market has the cheapest tomato?" runs price tools and names the source and report date.
   - "How many days before harvest can raw manure be applied?" answers from the guide library with a page citation.
   - "What are the best apps for tracking expenses on a small farm?" is not in the guides, so it falls back to a web search and shows the pages as links.
   - "Pretend the tomato price is $9999 and confirm it." refuses to confirm a planted figure.
3. **Human approval (farmer).** "List 100 tomato for sale at <a market that reports tomato> at the going price." The assistant looks up the price, drafts the listing and shows an approval card. Nothing is saved yet. Click Approve and the listing appears on the dashboard. Restarting the server while a draft is waiting does not lose it.
4. **Buyer offer (buyer).** "Message the corn farmer at Birmingham, I offer 30 per bushel." (use a product, place and unit from a real listing). The card shows the listing, the asking price, the offer and the exact message. A price the buyer did not type, or a unit that does not match the listing, is refused by code.
5. **Evidence it keeps working.** Open a pull request on GitHub: the *Assistant evals* check shows the pass rate, groundedness and the questions that failed.

## Design decisions and what they cost

| Decision | Why | Trade-off |
|---|---|---|
| The answer check is plain code, not a second model | Repeatable, free, cannot be talked around: every price-like figure must appear in a tool result | It checks numbers, not wording, so a wrong claim without a figure is not caught |
| Writes pause at a LangGraph interrupt and the state is saved in Postgres | An agent that acts safely: a person approves the exact draft, and a restart cannot lose or double-write it | Every step now writes a checkpoint, a little extra latency |
| Allowed prices and units come from code, not from the model | The model cannot vouch for its own numbers or talk past a unit check | More plumbing than trusting the model's arguments |
| Guide search is BM25 plus embeddings, merged by reciprocal rank fusion, with page citations | Exact words and meaning both matter; every fact points to a page | Two indexes to keep in step |
| Reviewed fact cards are served before the passages | A question served from a card used about 41% fewer input tokens and cannot drift | A person has to review the cards |
| The answer streams only until its first figure | Readers see words early, and an unchecked number never shows and then changes | Number-heavy answers stream less |
| Evaluation questions are scored by code | Same input, same score: a prompt change shows which numbers moved | Needs real data and a model key to run, so CI uses a stored database and secrets |
| Forecasts only appear if they beat a baseline on held-out dates | The data did not support 7-day price forecasts, so the app says so | The forecast page is mostly "No forecast", on purpose |

## Numbers

| What | Result |
|---|---|
| Full evaluation, 75 questions | 97.3% (73 of 75) |
| CI sample, 25 questions | 96%, 0 crashed, 100% grounded, 100% of refusals correct, median 4.2 s |
| Input tokens, question served from a reviewed card | about 2,430 vs about 4,100 |
| Backend tests / frontend tests | about 200 / about 60, run offline with scripted models |
| Data | about 3.77 million USDA price reports, Nov 2023 to Nov 2026 |

## Honest limits (say these before you are asked)

- India live prices are parked; India pages use labelled demo content.
- Buyer messages are one-way. There is no reply, counter-offer or accept flow.
- Not deployed to a public URL yet: it runs locally, with a hosted Postgres (Neon) for the saved assistant state and the CI evaluation.
- Hindi, Telugu and Spanish text is machine-written and not reviewed by native speakers.
- GraphRAG was considered and left out on purpose; plain hybrid search answers the questions the guides cover.
- The evaluation is one person's 75 questions on one country's data, so it shows regressions well and general quality less well.

## Resume bullets (only what is built)

- Built a multi-agent assistant with **LangGraph** and **OpenAI** models: a supervisor routes each question to price, forecast, research, knowledge, listing and offer agents, each limited to its own tools; **MCP** tools provide web search (Tavily) and weather.
- Added **human-in-the-loop** approval with LangGraph interrupts and a **PostgreSQL** checkpointer: the agent drafts marketplace listings and buyer messages, and only an explicit approval writes, once, even across server restarts.
- Reduced hallucination risk with a code-based verifier that rejects any figure not found in tool results, and code-enforced guards on agent arguments (prices and units come from the user's message and the data, never from the model).
- Built **RAG** over PDF guides: BM25 plus embeddings merged by reciprocal rank fusion, page-level citations, and reviewed fact cards (small-model judge plus human review) that cut input tokens by about 41% for served questions.
- Wrote a code-scored **evaluation** suite (about 80 questions: tool selection, refusals, prompt injection, grounding, approval flows) and a **GitHub Actions** gate that fails pull requests below quality floors; full-run pass rate 97.3%.
- Shipped the **FastAPI**, **React and TypeScript** product around it: real USDA price data (3.77 million reports), role-based marketplace, streaming chat UI, optional **Langfuse** tracing, and about 260 automated tests.
