# Benchmarks

[Integration checks and local product comparison for 1.31.5](integration-benchmarks.md)

## Benchmark scorecards

All **CM1B v1.30.0** scorecards measure **retrieval only** live over the real MCP stdio server (`payload/mcp/server.py`) on frozen read-only Markdown vaults, with no answer-generation LLM. Each benchmark tests CM1B in three explicit setups:

- **With embedding model — Qwen3-Embedding-0.6B** (managed local contextual-v2 embedding index)
- **With embedding model — BGE-small-en-v1.5** (managed local contextual-v2 embedding index)
- **No embedding model — Pure lexical** (zero external dependencies, pure Python stdlib BM25F + passage SDM + atomic micro-blocks)

Comparison systems use verified stored retrieval runs on those exact frozen inputs. Every chart and table explicitly discloses whether each system uses an embedding model, runs without one, or has **no embedding support** (**AVENOX**, **MCPVault**). Profiles are ranked best to worst by **All@5** (tie-broken by **Hit@1**); equal primary scores share a rank.

### LoCoMo

LoCoMo covers long multi-session conversations across **1,533 labeled questions** (10 conversations, including **331 multi-source questions**).

[![LoCoMo retrieval ranking for CM1B v1.30.0 (Qwen3-0.6B embedding model, BGE-small embedding model, and pure lexical with no embedding model) vs comparison profiles, ranked by All@5.](assets/benchmarks/v1.30.0/locomo.png)](assets/benchmarks/v1.30.0/locomo.png)

*Development is ongoing. Results may change as the software and evaluation methods improve.*

| Rank | Profile | Embedding Mode & Model | Hit@1 | All@5 | Hit@10 | All@10 | Multi-source All@5 | Recall@5 | Recall@10 |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | CM1B Evidence (v1.30.0) | With embedding · Qwen3-0.6B | 77.82% | 84.21% | 97.65% | 90.67% | 42.30% | 89.29% | 94.45% |
| 2 | CM1B Default (v1.30.0) | With embedding · Qwen3-0.6B | 77.82% | 83.89% | 97.65% | 90.67% | 41.39% | 88.95% | 94.43% |
| 3 | CM1B Default (v1.30.0) | With embedding · BGE-small | 75.47% | 82.39% | 97.33% | 89.43% | 35.95% | 88.00% | 93.78% |
| 4 | CM1B Evidence (v1.30.0) | With embedding · BGE-small | 75.47% | 82.26% | 97.33% | 89.43% | 36.86% | 87.82% | 93.78% |
| 5 | CM1B Lexical (v1.30.0) | No embedding (Lexical) | 74.95% | 81.21% | 96.61% | 88.13% | 34.14% | 86.69% | 92.72% |
| 6 | AVENOX (3.20.0 · stored) | No embedding support | 66.47% | 77.43% | 96.02% | 85.32% | 25.38% | 83.62% | 91.03% |
| 7 | MemPalace (3.12.0 · stored) | With embedding · MiniLM-L6-v2 | 62.75% | 75.86% | 95.89% | 86.30% | 25.68% | 81.99% | 91.33% |
| 8 | Basic Memory (1.0.0 · stored) | With embedding · BGE-small | 62.69% | 75.73% | 94.26% | 85.84% | 31.12% | 81.40% | 90.40% |
| 9 | MCPVault (0.18.9 · stored) | No embedding support | 56.16% | 71.89% | 92.63% | 81.21% | 21.75% | 77.35% | 87.04% |
| 10 | Mem0 · raw (2.2.1 · stored) | With embedding · BGE-small | 33.27% | 50.36% | 78.28% | 67.19% | 19.03% | 56.08% | 72.93% |
| 11 | QMD · hybrid (2.9.0 · stored) | With embedding · EmbeddingGemma | 39.27% | 50.03% | 74.30% | 60.86% | 14.20% | 56.26% | 67.78% |
| 12 | QMD · lex (2.9.0 · stored) | No embedding (Lexical) | 17.03% | 15.66% | 19.63% | 15.79% | 1.51% | 17.32% | 17.49% |

### MemoryAgentBench

MemoryAgentBench evaluates **275 labeled questions** across two splits: **Conflict Resolution** (192 questions testing whether updated facts outrank older conflicting entries) and **Accurate Retrieval 197K** (83 long-horizon needle questions). Default and Evidence modes scored identically across CM1B v1.30.0 runs.

[![MemoryAgentBench retrieval ranking for CM1B v1.30.0 (pure lexical with no embedding model, Qwen3-0.6B embedding model, and BGE-small embedding model) vs comparison profiles, ranked by All@5.](assets/benchmarks/v1.30.0/memoryagentbench.png)](assets/benchmarks/v1.30.0/memoryagentbench.png)

*Development is ongoing. Results may change as the software and evaluation methods improve.*

| Rank | Profile | Embedding Mode & Model | Hit@1 | All@5 | CR Hit@1 | CR All@5 | AR-197K Hit@1 | AR-197K All@5 | All@10 | p50 Latency |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | CM1B Lexical (v1.30.0 · Def & Ev) | No embedding (Lexical) | 87.27% | 98.55% | 88.02% | 99.48% | 85.54% | 96.39% | 98.91% | 23.2 ms |
| 1 | CM1B Def & Ev (v1.30.0) | With embedding · Qwen3-0.6B | 85.09% | 98.55% | 84.38% | 98.96% | 86.75% | 97.59% | 98.91% | 114.7 ms |
| 1 | CM1B Def & Ev (v1.30.0) | With embedding · BGE-small | 81.82% | 98.55% | 79.17% | 98.96% | 87.95% | 97.59% | 98.91% | 54.2 ms |
| 4 | AVENOX (3.20.0 · stored) | No embedding support | 63.64% | 96.73% | 58.85% | 97.92% | 74.70% | 93.98% | 98.55% | 96.3 ms |
| 5 | MCPVault (0.18.9 · stored) | No embedding support | 54.91% | 88.36% | 54.17% | 92.19% | 56.63% | 79.52% | 92.73% | 14.4 ms |
| 6 | MemPalace (3.12.0 · stored) | With embedding · MiniLM-L6-v2 | 56.36% | 87.27% | 47.92% | 83.85% | 75.90% | 95.18% | 88.73% | 46.1 ms |
| 7 | Mem0 · raw (2.2.1 · stored) | With embedding · BGE-small | 30.55% | 53.45% | 15.62% | 42.71% | 65.06% | 78.31% | 64.00% | 9.2 ms |

### LongMemEval-S

LongMemEval-S evaluates **30 labeled questions** balanced across all six long-term memory categories (`knowledge-update`, `multi-session`, `temporal-reasoning`, `single-session-user`, `single-session-assistant`, and `single-session-preference`, ~48 long sessions per question, including **15 multi-source questions**).

[![LongMemEval-S retrieval ranking for CM1B v1.30.0 (BGE-small embedding model, Qwen3-0.6B embedding model, and pure lexical with no embedding model) vs comparison profiles, ranked by All@5.](assets/benchmarks/v1.30.0/longmemeval-s.png)](assets/benchmarks/v1.30.0/longmemeval-s.png)

*Development is ongoing. Results may change as the software and evaluation methods improve.*

| Rank | Profile | Embedding Mode & Model | Hit@1 | All@5 | All@10 | Multi-source All@5 | Recall@5 | Recall@10 | p50 Latency |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | CM1B Def & Ev (v1.30.0) | With embedding · BGE-small | 93.33% | 100.00% | 100.00% | 100.00% | 100.00% | 100.00% | 228.0 ms |
| 1 | CM1B Def & Ev (v1.30.0) | With embedding · Qwen3-0.6B | 90.00% | 100.00% | 100.00% | 100.00% | 100.00% | 100.00% | 356.8 ms |
| 3 | CM1B Lexical (v1.30.0 · Def & Ev) | No embedding (Lexical) | 90.00% | 96.67% | 100.00% | 93.33% | 98.89% | 100.00% | 21.8 ms |
| 3 | AVENOX (3.20.0 · stored) | No embedding support | 86.67% | 96.67% | 96.67% | 93.33% | 98.89% | 98.89% | 247.5 ms |
| 5 | MemPalace (3.12.0 · stored) | With embedding · MiniLM-L6-v2 | 86.67% | 93.33% | 96.67% | 93.33% | 95.56% | 96.67% | 111.4 ms |
| 6 | MCPVault (0.18.9 · stored) | No embedding support | 73.33% | 86.67% | 86.67% | 80.00% | 92.78% | 92.78% | 33.0 ms |
| 7 | Mem0 · raw (2.2.1 · stored) | With embedding · BGE-small | 80.00% | 80.00% | 96.67% | 73.33% | 87.22% | 98.33% | 11.4 ms |

### Writing, Governance & Scale (v1.31.0)

Live-executed 16-dimension evaluation across six fresh multilingual vaults (**EN** wiki, **DE** PARA, **FR** flat, **JA** Zettelkasten, **ES** Kanban, **RU** Cyrillic) plus transport-separated latency scaling at **100** and **1,000** notes with strict result equivalence (`Component-0017` / `partition 17`, commit `acbd19e`, `0` invalid runs). Capabilities not exposed by a competitor's live MCP/CLI tool surface are marked `N/A · absent` rather than `FAIL`.

[![Writing & Governance live benchmark comparing CM1B v1.31.0 (16/16 PASS) against AvenoxBeyin V3, Basic Memory, and MCPVault across 16 write-safety, curation, and multi-vault dimensions.](assets/benchmarks/v1.31.0/writing-governance-v1.31.0.png)](assets/benchmarks/v1.31.0/writing-governance-v1.31.0.png)

[![Scale & Latency live benchmark comparing CM1B v1.31.0 against MCPVault, Basic Memory, and AvenoxBeyin V3 at 100 and 1,000 notes with strict transport separation.](assets/benchmarks/v1.31.0/writing-latency-scale-v1.31.0.png)](assets/benchmarks/v1.31.0/writing-latency-scale-v1.31.0.png)

| System | PASS | PARTIAL | FAIL | N/A (absent) | 100-Note p50 | 1,000-Note p50 | Cold Setup (1K notes) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **CM1B v1.31.0** | **16** | 0 | 0 | 0 | `17.7 ms` *(MCP search)* / `26.7 ms` *(prewarm triage)* | **`94.5 ms`** *(MCP search)* / **`75.2 ms`** *(prewarm triage)* | **`279 ms`** *(entity index)* |
| **AvenoxBeyin V3 (3.21.0)** | 3 | 8 | 1 | 4 | `315.8 ms` *(CLI context)* / `414.5 ms` *(CLI triage)* | `955.7 ms` *(CLI context)* / `406.5 ms` *(CLI triage)* | `1.47 s` *(SQLite sync)* |
| **Basic Memory (1.0.0)** | 3 | 1 | 1 | 11 | `63.5 ms` *(MCP search)* | `174.4 ms` *(MCP search)* | `123.0 s` *(full reindex)* |
| **MCPVault (0.18.9)** | 2 | 2 | 2 | 10 | `11.8 ms` *(MCP bare search)* | `108.4 ms` *(MCP bare search)* | `0 ms` *(stateless)* |

### Metric definitions

- **Hit@1** counts questions where the first returned note is a labeled source.
- **Hit@10** counts questions with at least one labeled source among the first ten results.
- **All@5** and **All@10** require every labeled source within the first five or ten results.
- **Multi-source All@5** applies the same rule strictly to questions requiring at least two labeled source notes.
- **Recall@5** and **Recall@10** measure the average fraction of required sources found within the first five or ten results.
- **p50 Latency** is the median wall-clock duration of live `obsidian_search` MCP calls.
