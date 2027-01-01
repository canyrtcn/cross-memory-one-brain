# Benchmarks

[Integration checks, model usage and local product comparison](integration-benchmarks.md)

## Benchmark scorecards

We measured **CM1B v1.33.0** on 1 January 2027. The three retrieval suites query the MCP stdio server (`payload/mcp/server.py`) on frozen, read-only Markdown vaults. They score the sources retrieved before an assistant generates an answer.

- **Qwen3-Embedding-0.6B** and **BGE-small-en-v1.5** each use a local contextual-v2 embedding index.
- **Lexical** uses keyword and phrase matching without an embedding model.
- **Comparison profiles** use stored results on the same inputs. Charts identify the model, lexical mode or lack of embedding support for each tested profile.

All 11,028 result lists across three suites, three search configurations and two modes matched the earlier reference ordering. Timings come from the new runs. Where Default and Evidence scores match, the tables show one row with Default latency. Profiles tied on All@5 share a rank and appear in Hit@1 order.

### LoCoMo

LoCoMo covers long multi-session conversations across **1,533 labeled questions** (10 conversations, including **331 multi-source questions**).

[![LoCoMo · CM1B v1.33.0 finds all required sources in the first five results for 84.21% of questions with Qwen3](assets/benchmarks/v1.33.0/locomo.png)](assets/benchmarks/v1.33.0/locomo.png)

| Rank | Profile | Embedding Mode & Model | Hit@1 | All@5 | Hit@10 | All@10 | Multi-source All@5 | Recall@5 | Recall@10 |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | CM1B Evidence (v1.33.0) | With embedding · Qwen3-0.6B | 77.82% | 84.21% | 97.65% | 90.67% | 42.30% | 89.29% | 94.45% |
| 2 | CM1B Default (v1.33.0) | With embedding · Qwen3-0.6B | 77.82% | 83.89% | 97.65% | 90.67% | 41.39% | 88.95% | 94.43% |
| 3 | CM1B Default (v1.33.0) | With embedding · BGE-small | 75.47% | 82.39% | 97.33% | 89.43% | 35.95% | 88.00% | 93.78% |
| 4 | CM1B Evidence (v1.33.0) | With embedding · BGE-small | 75.47% | 82.26% | 97.33% | 89.43% | 36.86% | 87.82% | 93.78% |
| 5 | CM1B Lexical (v1.33.0) | No embedding (Lexical) | 74.95% | 81.21% | 96.61% | 88.13% | 34.14% | 86.69% | 92.72% |
| 6 | AVENOX (3.20.0 · stored) | No embedding support | 66.47% | 77.43% | 96.02% | 85.32% | 25.38% | 83.62% | 91.03% |
| 7 | MemPalace (3.12.0 · stored) | With embedding · MiniLM-L6-v2 | 62.75% | 75.86% | 95.89% | 86.30% | 25.68% | 81.99% | 91.33% |
| 8 | Basic Memory (1.0.0 · stored) | With embedding · BGE-small | 62.69% | 75.73% | 94.26% | 85.84% | 31.12% | 81.40% | 90.40% |
| 9 | MCPVault (0.18.9 · stored) | No embedding support | 56.16% | 71.89% | 92.63% | 81.21% | 21.75% | 77.35% | 87.04% |
| 10 | Mem0 · raw (2.2.1 · stored) | With embedding · BGE-small | 33.27% | 50.36% | 78.28% | 67.19% | 19.03% | 56.08% | 72.93% |
| 11 | QMD · hybrid (2.9.0 · stored) | With embedding · EmbeddingGemma | 39.27% | 50.03% | 74.30% | 60.86% | 14.20% | 56.26% | 67.78% |
| 12 | QMD · lex (2.9.0 · stored) | No embedding (Lexical) | 17.03% | 15.66% | 19.63% | 15.79% | 1.51% | 17.32% | 17.49% |

### MemoryAgentBench

MemoryAgentBench evaluates **275 labeled questions** across two splits: **Conflict Resolution** (192 questions testing whether updated facts outrank older conflicting entries) and **Accurate Retrieval 197K** (83 long-horizon needle questions). Default and Evidence modes scored identically across CM1B v1.33.0 runs.

[![MemoryAgentBench · CM1B v1.33.0 scores 98.55% All@5 with each of the three search configurations](assets/benchmarks/v1.33.0/memoryagentbench.png)](assets/benchmarks/v1.33.0/memoryagentbench.png)

| Rank | Profile | Embedding Mode & Model | Hit@1 | All@5 | CR Hit@1 | CR All@5 | AR-197K Hit@1 | AR-197K All@5 | All@10 | p50 Latency |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | CM1B Lexical (v1.33.0 · Def & Ev) | No embedding (Lexical) | 87.27% | 98.55% | 88.02% | 99.48% | 85.54% | 96.39% | 98.91% | 24.6 ms |
| 1 | CM1B Def & Ev (v1.33.0) | With embedding · Qwen3-0.6B | 85.09% | 98.55% | 84.38% | 98.96% | 86.75% | 97.59% | 98.91% | 109.2 ms |
| 1 | CM1B Def & Ev (v1.33.0) | With embedding · BGE-small | 81.82% | 98.55% | 79.17% | 98.96% | 87.95% | 97.59% | 98.91% | 51.4 ms |
| 4 | AVENOX (3.20.0 · stored) | No embedding support | 63.64% | 96.73% | 58.85% | 97.92% | 74.70% | 93.98% | 98.55% | 96.3 ms |
| 5 | MCPVault (0.18.9 · stored) | No embedding support | 54.91% | 88.36% | 54.17% | 92.19% | 56.63% | 79.52% | 92.73% | 14.4 ms |
| 6 | MemPalace (3.12.0 · stored) | With embedding · MiniLM-L6-v2 | 56.36% | 87.27% | 47.92% | 83.85% | 75.90% | 95.18% | 88.73% | 46.1 ms |
| 7 | Mem0 · raw (2.2.1 · stored) | With embedding · BGE-small | 30.55% | 53.45% | 15.62% | 42.71% | 65.06% | 78.31% | 64.00% | 9.2 ms |

### LongMemEval-S

LongMemEval-S evaluates **30 labeled questions** balanced across all six long-term memory categories (`knowledge-update`, `multi-session`, `temporal-reasoning`, `single-session-user`, `single-session-assistant`, and `single-session-preference`, ~48 long sessions per question, including **15 multi-source questions**).

[![LongMemEval-S · CM1B v1.33.0 retrieves all sources for 30 of 30 questions with either embedding model](assets/benchmarks/v1.33.0/longmemeval-s.png)](assets/benchmarks/v1.33.0/longmemeval-s.png)

| Rank | Profile | Embedding Mode & Model | Hit@1 | All@5 | All@10 | Multi-source All@5 | Recall@5 | Recall@10 | p50 Latency |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | CM1B Def & Ev (v1.33.0) | With embedding · BGE-small | 93.33% | 100.00% | 100.00% | 100.00% | 100.00% | 100.00% | 233.1 ms |
| 1 | CM1B Def & Ev (v1.33.0) | With embedding · Qwen3-0.6B | 90.00% | 100.00% | 100.00% | 100.00% | 100.00% | 100.00% | 434.7 ms |
| 3 | CM1B Lexical (v1.33.0 · Def & Ev) | No embedding (Lexical) | 90.00% | 96.67% | 100.00% | 93.33% | 98.89% | 100.00% | 23.7 ms |
| 3 | AVENOX (3.20.0 · stored) | No embedding support | 86.67% | 96.67% | 96.67% | 93.33% | 98.89% | 98.89% | 247.5 ms |
| 5 | MemPalace (3.12.0 · stored) | With embedding · MiniLM-L6-v2 | 86.67% | 93.33% | 96.67% | 93.33% | 95.56% | 96.67% | 111.4 ms |
| 6 | MCPVault (0.18.9 · stored) | No embedding support | 73.33% | 86.67% | 86.67% | 80.00% | 92.78% | 92.78% | 33.0 ms |
| 7 | Mem0 · raw (2.2.1 · stored) | With embedding · BGE-small | 80.00% | 80.00% | 96.67% | 73.33% | 87.22% | 98.33% | 11.4 ms |

### Writing, Governance & Scale

We ran the v4 writing checks against CM1B v1.33.0 in six test vaults with different languages and layouts. All 16 checks ran successfully. Peer scores and latency figures come from the same runner on 27 December 2026 UTC. Partial means some requirements passed. N/A marks capabilities outside the tested tool set and counts toward neither passes nor failures.

[![CM1B v1.33.0 passes 16 of 16 writing and governance checks in six test vaults](assets/benchmarks/v1.33.0/writing-governance-v1.33.0.png)](assets/benchmarks/v1.33.0/writing-governance-v1.33.0.png)

| Product | Passed | Partial | Failed | N/A |
| --- | ---: | ---: | ---: | ---: |
| **CM1B v1.33.0** | **16** | 0 | 0 | 0 |
| AvenoxBeyin 3.21.0 | 3 | 8 | 1 | 4 |
| Basic Memory 1.0.0 | 3 | 1 | 1 | 11 |
| MCPVault 0.18.9 | 2 | 2 | 2 | 10 |

[![CM1B v1.33.0 search, write preparation and triage latency for 100 and 1,000 notes](assets/benchmarks/v1.33.0/writing-latency-scale-v1.33.0.png)](assets/benchmarks/v1.33.0/writing-latency-scale-v1.33.0.png)

| Operation and transport | 100 notes, p50 | 1,000 notes, p50 |
| --- | ---: | ---: |
| CM1B search · MCP stdio | 14.76 ms | 74.89 ms |
| MCPVault search · MCP stdio | 11.57 ms | 89.15 ms |
| Basic Memory search · MCP stdio | 65.64 ms | 168.63 ms |
| CM1B triage · in process, inventory loaded | 14.85 ms | 55.94 ms |
| AvenoxBeyin context · CLI per call | 320.58 ms | 860.86 ms |
| AvenoxBeyin triage · CLI per call | 391.68 ms | 331.79 ms |

Compare timings within the same operation and transport. At 1,000 notes, CM1B's first in-process triage took 1,902.12 ms. Reusing the inventory reduced that to 55.94 ms at the median. CLI calls include process startup.

### Maintenance and memory

[![Maintenance and memory · CM1B passes 24 of 24 targeted checks, up from 12 of 24](assets/benchmarks/v1.33.0/maintenance-memory-v1.33.0.png)](assets/benchmarks/v1.33.0/maintenance-memory-v1.33.0.png)

Both versions processed identical sample conversations and notes in fresh vaults. Each check counted once. The queue test used scripted model replies and Wiki Gardener ran in quick mode. These checks measure specific behaviors under controlled conditions. They do not estimate success rates on users' conversations.

| Checks | v1.32.4 | v1.33.0 |
| --- | ---: | ---: |
| Live capture and project links | 5/5 | 5/5 |
| Conversation filtering | 0/5 | 5/5 |
| Fact checking | 3/6 | 6/6 |
| Timestamps and review queue | 0/2 | 2/2 |
| Wiki Gardener | 4/6 | 6/6 |
| **Total** | **12/24** | **24/24** |

### Metric definitions

- **Hit@1** counts questions where the first returned note is a labeled source.
- **Hit@10** counts questions with at least one labeled source among the first ten results.
- **All@5** and **All@10** require every labeled source within the first five or ten results.
- **Multi-source All@5** applies the same rule strictly to questions requiring at least two labeled source notes.
- **Recall@5** and **Recall@10** measure the average fraction of required sources found within the first five or ten results.
- **p50 latency** is the median elapsed time for the named operation. The retrieval charts time live `obsidian_search` MCP calls for CM1B.
