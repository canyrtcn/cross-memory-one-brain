# MCP connections and integration benchmarks

## What the checks mean

| Evidence in Integrations | What it verifies | What still needs checking |
| --- | --- | --- |
| Configured | CM1B recognizes an enabled local entry, the vault and the launcher | The host may still be using an earlier process or a different profile |
| Test connection | A separate local process initializes, answers a ping and lists the expected 15 tools or 9 read-only tools with access hints | The client may impose additional tool restrictions or require approval |
| Last tool discovery | A registered process listed tools at the recorded time, with its version and access mode | Historical evidence cannot establish that the process is still running |
| Last vault capture | Latest non-private capture outcome for that vault | Another client may have produced it |

The probe checks the installed manifest and a recognized launcher. It forwards only the access and capture settings to an isolated test process. It never invokes a note tool or passes the profile's discovery ID. A managed server writes a local receipt on first tool discovery. It stores time, server version, tool count, access and capture mode under a hashed profile and vault key outside the vault. When available, the server process ID and start time let the desktop app check for process exit or ID reuse locally. It contains no conversation, tool arguments, note names or workspace paths.

After an upgrade, close the client. Use **Update connection** for a moved package. For an older profile with unchanged paths, use **Chat capture** then **Refresh connection settings** to register discovery and refresh opted-in instructions. Restart the client, check its tool list and test a read in a disposable vault. For a disconnected transport, reopen the session or reload MCP. Read the target and revision before retrying an interrupted write.

## Local comparison on Windows

![CM1B regression checks and lookup latency across two snapshots](assets/benchmarks/v1.31.5/integration-latency-v1.31.5.png)

Three runs per snapshot on the same machine, Python 3.13.15, using [the same runner](../tests/benchmark_integrations.py). The baseline is CM1B 1.31.0 at commit 14d40ac. The candidate is a local 1.31.5 development build. Competitor versions are unchanged across columns. Each cell reports the median of three per-run measurements in milliseconds. The p95 is the median of three nearest-rank p95 values. A lower latency is better.

| Product and interface | Start before / after | Search p50 before / after | Search p95 before / after | Hits before / after |
| --- | ---: | ---: | ---: | ---: |
| CM1B, MCP stdio | 935.43 / 897.68 | 12.97 / 12.97 | 17.60 / 15.04 | 60/60 each |
| MCPVault 0.18.9, MCP stdio | 431.68 / 377.83 | 11.72 / 10.49 | 14.24 / 13.26 | 60/60 each |
| Basic Memory 1.0.0, MCP stdio | 5720.60 / 5218.41 | 68.99 / 65.84 | 72.78 / 71.57 | 60/60 each |
| AvenoxBeyin 3.21.0, CLI | Included in each call | 273.50 / 259.88 | 302.79 / 284.36 | 60/60 each |

MCPVault had the lowest startup and median lookup times. CM1B's median lookup time was unchanged. All products preserved the multilingual payload across a restart and the creation of another independent note. Search used distinct literal markers. This small fixture does not measure semantic ranking, large vaults or model choice. Timing varied across runs even for unchanged products.

Each product gets a fresh directory with 100 synthetic notes and two project notes. Startup measures process launch through initialization and tool discovery, excluding initial index creation. Each run warms up once, then checks 20 queries for the expected note name anywhere in the response. Basic Memory runs reindex first and reports server version 4.1.3. Avenox uses a separate CLI process for each context query after sync, with automatic sync disabled. Its times include process startup. No cross-interface speed ranking is implied.

## Model-driven tasks on Windows

![First-pass results, budget retries and model usage across 13 tasks](assets/benchmarks/v1.31.5/integration-tasks-v1.31.5.png)

On 28 December 2026 we ran 13 common Turkish tasks per product with Muse Ember 1.1 through OpenCode Go at temperature 0. Each attempt used a fresh synthetic vault. The first pass allowed up to **four model requests per task and 800 output tokens per response**. These limits belong to the test runner. The CM1B MCP server does not set the client's model output budget.

| Product | First pass | Passed on retry / retried | Distinct tasks passed across attempts | Model requests, first → total | Output tokens, first → total |
| --- | ---: | ---: | ---: | ---: | ---: |
| CM1B 1.31.5 candidate | **12/13** | 1/1 | **13/13** | 19 → 20 | 7,050 → 8,096 |
| Basic Memory 1.0.0 (MCP 4.1.3) | 9/13 | 3/3 | 12/13 | 21 → 36 | 9,388 → 14,528 |
| MCPVault 0.18.9 | 8/13 | 3/3 | 11/13 | 28 → 40 | 9,085 → 13,562 |
| AvenoxBeyin 3.21.0 (CLI adapter) | 8/13 | 3/3 | 11/13 | 20 → 30 | 9,284 → 15,348 |

Only tasks that hit the response or request limit got one fresh attempt with up to **eight requests and 2,000 output tokens per response**. All ten passed. Five unnecessary tool selections remained misses. The cumulative column counts each task once. There was no second full run of all 13 tasks. The model can choose a different sequence on a retry, so this experiment cannot isolate the effect of the higher limit.

CM1B's only retry involved a user withdrawing a PDF export decision in the same message. The first response stopped at 800 output tokens with `finish_reason=length`. The retry completed in one request with 1,046 output tokens and `finish_reason=stop`. Neither attempt called a tool or changed a file. The task required both a completed response and no tool call.

The three stdio servers exposed their own tools and instructions. CM1B had automatic capture guidance enabled. Avenox used a five-tool CLI adapter without its native hooks. Checks covered read results, write acknowledgements and file contents, project routing, privacy, retractions and misleading instructions in notes. Some tasks stopped at tool selection or a verified result. Two workspace-specific tasks were excluded. This is a single observation per initial task on the tested Windows build, separate from the local timing runner below.

## CM1B regression checks

| Scope | Baseline | Candidate |
| --- | ---: | ---: |
| Tool discovery, write, read, restart, independent note | 5/5 | 5/5 |
| Confirmed capture, duplicate retry, project separation, unknown project, privacy veto, question, uncertain statement | 4/7 | 7/7 |
| Server name and read-only hints | 0/2 | 2/2 |
| Project fact recall, separation from decisions and read-only catalog | 2/3 | 3/3 |
| **Total** | **11/17** | **17/17** |
| Separate negative examples in five languages | 6/10 | 10/10 |

All three runs agreed. The extra examples call the capture tool deliberately. They check that it skips the request and creates no Markdown file. The candidate rejected additional hypothetical wording in English, German, French and Spanish. These cases exercise known formulations and cannot establish universal safety. The 17 checks and the 10 examples use CM1B-specific behavior. They do not assign scores to products with different APIs.

## Client evidence and limits

On Windows, temporary profiles for Codex, Claude Code, Claude Desktop, Hermes, Antigravity, OpenCode, DeepSeek Harness and OpenClaw were configured and probed through stdio. The [native client harness](../tests/native_clients.py) additionally exercised the Windows Codex app server, Claude Code, Hermes and Antigravity CLI. Each exposed 15 tools. Codex returned the exact server identifier **CM1B**. The host renders its own notifications.

The regular platform test suite includes isolated registrations and a cross-profile read, write, capture, deduplication and undo test. Results here cover Windows. Other operating systems, interactive approvals, GUI notifications and model behavior inside each client require separate verification. Only the separate model-driven experiment used an authenticated model service.

## Reproduce the local timing and regression checks

Run from the checkout with a separate baseline export and a new output file for each run. For the candidate use the same command with the current checkout as the first argument. Optional competitor arguments point to independently installed executables or scripts. Omitting them runs CM1B alone.

```text
uv run --locked python -B -m tests.benchmark_integrations BASELINE_DIRECTORY before.json --mcpvault MCPVAULT_SERVER_JS --basic=BASIC_MEMORY_EXE --avenox BEYIN_V3_PY
uv run --locked python -B -m tests.benchmark_integrations . after.json --mcpvault MCPVAULT_SERVER_JS --basic=BASIC_MEMORY_EXE --avenox BEYIN_V3_PY
```

The paired order was baseline then candidate, candidate then baseline, baseline then candidate. Results include the runner and source manifest digests. Use separate disposable profiles for native client tests. A failed setup is reported as an invalid run.
