# UwUChat-Style Persistent Memory Chatbot for Airunner Desktop

## Status: RESEARCHED — NOT IMPLEMENTED

This plan documents the research into `/home/joe/Projects/airunner` (the web
AIRunner framework hosting uwuchat) and assesses how to bring the same
database-backed memory chatbot experience to this desktop app using a local
model. **No code has been written.**

---

## 1. What uwuchat has that we want

Uwuchat is a cloud-hosted, multi-user web app built on the *web* AIRunner
framework (`server/src/airunner_services/` + `projects/uwuchat/server/`). Its
"memory service" is a layered, DB-backed memory system:

### Storage layer (PostgreSQL + SQLAlchemy)

| Model | Purpose |
|-------|---------|
| `knowledge_fact.py` | One row per fact; `subject` classification (`user`/`self`/`world`); encrypted `fact_text`; FHE-encrypted pgvector `embedding_enc`; tags; temporal event columns; soft delete |
| `agent_memory.py` | **One evolving narrative document per chatbot** — 3–6 sentence rolling "who we are to each other" summary, LLM-blended, capped at 1500 chars |
| `chat_session.py` | Time-bounded sessions; `SESSION_GAP_HOURS = 4`; `episodic_summary`; `summary_ready` |
| `conversation_turn.py` | Individual indexed turns so the bot can semantically search past conversations |
| `conversation.py` | Transcript, summary, `user_data` JSON, scoped to chatbot + user |
| `user.py` | Profile (display_name, gender, location) collected via onboarding |

### Background pipelines (Celery + asyncio)

- **`knowledge_extractor.py`** — after every response, an LLM is given
  `check_similar_facts` / `save_fact` / `retract_fact` tools to extract and
  dedupe facts (two-layered dedup: LLM semantic + algorithmic).
- **`episodic_summarizer.py`** — when a session goes cold (4h gap), writes a
  narrative memory + mood snapshot.
- **`memory_updater.py`** — blends the new session summary into `AgentMemory`
  with prompt-injection sanitization and strict factuality rules; also indexes
  turns into `ConversationTurn`.

### Prompt injection (retrieval side)

- **`prompt_segments.py` / `parts.py`** — three-tier cached system prompt
  (Anthropic cache breakpoints) injecting: rolling `AgentMemory` narrative,
  5 most recent episodic session summaries, user identity (name, gender),
  upcoming dated events, mood, knowledge horizon.
- Tools `record.py` / `recall.py` / `recall_conversation.py` — LLM stores and
  recalls facts at conversation time.
- RAG over facts: TF-IDF + pgvector cosine search (FHE-encrypted variant).

### Model side

Cloud-only (OpenRouter — DeepSeek/Claude/Gemini) with per-task routing in
`ai_pipeline.py`.

---

## 2. What the desktop already has

The desktop is a **PyQt6 GUI + local services daemon**
(`services/src/airunner_services/`). Much of the plumbing already exists:

- **SQLAlchemy DB (SQLite by default**, Postgres optional) with `Conversation`
  (transcript + LexRank `summary` + `user_data` JSON), `User`, and `Chatbot`.
- **LangGraph workflow engine** with `DatabaseChatMessageHistory` persisting to
  the Conversation table and replaying it — long-term conversation persistence
  works today.
- **File-based knowledge base** (`knowledge.py`): daily markdown files,
  categorized sections, keyword search + local RAG indexing, with
  `record_knowledge` / `recall_knowledge` / `update_fact` / `delete_fact` LLM
  tools already registered.
- **Memory prompt injection** already wired: `get_memory_context` and
  `get_memory_context_for_prompt` inject up to ~2000 chars of stored facts into
  the system prompt.
- **Local model support** (transformers + bitsandbytes, plus GGUF/llama.cpp
  adapters), plus OpenRouter/Ollama backends.
- **Mood system** and UI-context prompt parts.

---

## 3. Gap analysis

| Capability | uwuchat (web) | airunnerdesktop (current) |
|---|---|---|
| Fact store | DB table, `user/self/world` subjects, semantic search | Markdown files, no subject classification, keyword + RAG |
| Long-term narrative | `AgentMemory` rolling doc, LLM-blended, capped | None (only per-conversation summary) |
| Session concept | 4h-gap sessions + episodic summaries | None (single conversation list) |
| Turn-level recall | `ConversationTurn` + pgvector + `recall_conversation` | None (only full conversation replay) |
| Post-turn fact extraction | Background LLM pass every turn | Only when the model *chooses* to call `record_knowledge` |
| Per-turn user identity | name/gender injected every turn | Not injected (User table exists but minimal use) |
| Prompt caching tiers | 3-segment Anthropic caching | Single flat prompt |

---

## 4. Difficulty assessment

**Overall: Moderate — roughly 3–6 weeks for one developer.** Significantly
easier than it looks because the desktop already has the database, conversation
persistence, LangGraph workflow, prompt-injection points, tool registry, and
local model backend. This is an addition of a memory layer on top of existing
hooks, not a from-scratch port.

### Work items and effort

- [ ] **New DB models (AgentMemory, ChatSession, ConversationTurn, DB-backed
      KnowledgeFact)** — *Low difficulty, ~1 week.* SQLAlchemy models already
      follow the same patterns in the services package; add 4 files +
      migrations. Keep the existing markdown KB and migrate facts to rows, or
      back the current tools with the new table (`KnowledgeBase` is already
      mixin-structured, so this is a clean swap).

- [ ] **Session manager (4h-gap rotation) + lazy episodic summarizer + memory
      updater** — *Low-to-moderate, ~1–1.5 weeks.* uwuchat's
      `session_manager.py` (~380 lines) is self-contained and directly
      portable. The daemon already runs background threads — swap Celery tasks
      for threading/asyncio (uwuchat itself already uses asyncio for these
      paths).

- [ ] **Per-turn background knowledge extraction** — *Moderate, ~1 week.* The
      extractor prompt + tool calls (`check_similar_facts`/`save_fact`/
      `retract_fact`) are portable, but running an extra LLM pass per turn on a
      **local** model adds latency/VRAM while the chat model is loaded.
      Schedule extraction after the response completes (background), use the
      same model with short `max_tokens`, and gate on `use_memory`. Local
      tool-calling quality varies — expect `tool_categories`-style gating and
      quality checks.

- [ ] **Prompt injection of AgentMemory + episodic summaries + user identity** —
      *Low difficulty, ~3–5 days.* Both `system_prompt_context.py` and the
      prompt-builder mixins are already the injection points; add
      `_agent_memory_part` / `_episodic_summary_part` equivalents (uwuchat's
      versions are ~140 lines total and directly adaptable).

- [ ] **Semantic search for facts/turns** — *Moderate, ~1 week.* uwuchat uses
      pgvector + FHE-encrypted embeddings (cloud). Desktop options: (a) keep it
      simpler — SQLite + local embedding model (sentence-transformers, already
      supported for RAG) in a plain embedding column; (b) skip FHE encryption
      entirely (it is a cloud/security concern, not needed locally). Local
      embeddings give `recall_conversation` / `recall_knowledge` parity.

- [ ] **User profile onboarding/editing UI + per-turn identity** — *Low,
      ~2–3 days.* Desktop already has the `User` table; add a settings form and
      inject name/pronouns into the prompt.

### Main risks / effort drivers

- **Local-model quality/cost of the extraction pass** — the biggest unknown.
  uwuchat uses cloud models tuned for tool-calling; a local 7–14B model doing
  structured fact extraction on every turn may be noisier and slower. This is a
  tuning problem, not an architecture problem.
- **SQLite vs Postgres** — SQLite has no native vector index; fine at
  single-user scale with a local embedding model + brute-force cosine over a few
  thousand rows. For the full pgvector path, the desktop already supports
  `AIRUNNER_DATABASE_URL=postgresql://...`.
- **Do NOT port**: FHE/encryption, Celery, multi-tenant tenancy, subscription
  quotas, cloud embeddings — all load-bearing only for the hosted multi-user
  product.

---

## 5. Bottom line

The desktop app is ~60–70% of the way to a uwuchat-style persistent-memory
chatbot already (conversation persistence, knowledge tools, prompt injection,
local models). The genuinely new work is the *layered* memory architecture:
rolling `AgentMemory` narrative, 4h-gap sessions with episodic summarization,
post-turn fact extraction, turn-level recall, and user-identity injection — each
a well-contained module portable from the web framework, adapted to run on a
single local machine with a local model.

**Budget: roughly 3–6 weeks of focused work**, depending on how much quality
tuning the local extraction pass needs.

---

## 6. Reference files (external project — read before implementing)

- `/home/joe/Projects/airunner/server/src/airunner_services/database/models/knowledge_fact.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/database/models/agent_memory.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/database/models/chat_session.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/database/models/conversation_turn.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/session_manager.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/episodic_summarizer.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/memory_updater.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/knowledge_extractor.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/managers/prompt_builder/parts.py` (`_agent_memory_part`, `_episodic_summary_part`)
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/managers/prompt_builder/per_turn_identity.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/managers/prompt_builder/prompt_segments.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/tools/knowledge_tools/recall_conversation.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/llm/tools/knowledge_tools/record.py`
- `/home/joe/Projects/airunner/server/src/airunner_services/knowledge_rag/_base.py`
