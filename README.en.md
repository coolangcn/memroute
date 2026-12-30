# memroute · Cross-IDE Routed Memory Injection for Coding Agents

> Local Markdown as source of truth · deterministic project routing & bucket selection via hooks · optional vector recall via MCP.
> 100% Python standard library. Zero daemons. Zero extra LLM tokens spent on memory compression.

[中文完整文档（含详细对比与边界论述）](README.md)

## What it is

Most memory tools for coding agents fall into two camps:

1. **Agent-initiated retrieval (MCP tools)** — the model must *remember* to call `search_memory`. Under load, it often doesn't.
2. **Background LLM compression (e.g. `claude-mem`)** — a local worker captures tool events, calls an observer LLM to summarize, stores in SQLite/Chroma, and re-injects an index. Powerful, but requires daemons, databases and extra LLM calls.

`memroute` takes a different path: **deterministic delivery of curated, high-signal facts, scoped to the right project.**

- **Authoritative layer**: plain Markdown (`GLOBAL.md` + `projects/<name>/MEMORY.md` + `HANDOVER.md`). Human-readable, Git-friendly, editable by you and the agent.
- **Routing (`ROUTING.md`)**: designed for a parent workspace containing many sibling repos. Distinguishes strong project names/triggers from generic words ("deploy", "port", "报错"), applies cwd affinity (+50), isolates unrelated working directories, and caps multi-project mentions to 2.
- **Bucket selection**: `HANDOVER` manual notes → full `## Current Stance` (当前口径) section → `MEMORY.md` items chosen under hard character budgets with category quotas (constraint 20% / pitfall 22% / convention & security 20% / config 22% / command & other 8%). Items are never cut mid-sentence, and follow-up prompts in the same session pull *only new relevant items* (deduplicated by item hash).
- **Optional semantic assist**: an included MCP stdio bridge forwards to a Hindsight-compatible HTTP API with server-side type filtering (`world`/`experience`), project-local score floors, auto project detection from `ROUTING.md`, capped cross-project backfill, date tags, and optional secret redaction on retain.

## Supported hosts (auto hook injection)

- **Claude Code** (`.claude/settings.json`)
- **CodeBuddy** (`.codebuddy/settings.json`)
- **Trae** (`.trae/hooks.json`)

Cursor and other MCP-only clients can use the optional MCP bridge or read the Markdown directly (Cursor's `beforeSubmitPrompt` cannot inject context).

## Quickstart

Requires Python ≥ 3.9.

```bash
git clone https://github.com/coolangcn/memroute.git
cd memroute
python memroute.py init --root /path/to/workspace --hosts claude-code,codebuddy,trae
```

`init` scaffolds `docs/memory/`, seeds `ROUTING.md` from project-like subdirectories, non-destructively merges hook configs (with `.memroute.bak` backups and idempotent re-runs), and writes a managed memory-maintenance block into `AGENTS.md`. Restart your IDE/session afterwards.

Run the isolated self-check (uses temp dirs only, never touches your real memory):

```bash
python -B -S memroute.py self-check
python -B -m unittest discover -s tests -v
```

## Honest boundaries

- **It does not auto-summarize facts with an LLM.** `Stop` hooks log session traces, touched files and handoff sections. Long-term `MEMORY.md` items are written by the main model following `AGENTS.md` conventions or by you directly. If you want fully autonomous LLM-summarized memory, use `claude-mem` alongside or instead.
- **Exact ports/IDs beat vector search on local notes.** Vector recall is weak on pure numbers and misses anything never retained into it — keep volatile exact values in `## 当前口径` where injection is guaranteed.
- **Team/device sync is via Git**, not real-time cloud sync.

## License

MIT
