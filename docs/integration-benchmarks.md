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

[![CM1B v1.33.0 passes 17 integration checks and finds 60 of 60 literal markers](assets/benchmarks/v1.33.0/integration-latency-v1.33.0.png)](assets/benchmarks/v1.33.0/integration-latency-v1.33.0.png)

We measured CM1B v1.32.4 and v1.33.0 on 1 January 2027 on the same Windows host using Python 3.13.15 and [the integration runner](../tests/benchmark_integrations.py). Peer results use the second set of runs from 28 December 2026.

| Product | Startup (ms) | Lookup p50 (ms) | Lookup p95 (ms) | Hits |
| --- | ---: | ---: | ---: | ---: |
| CM1B 1.32.4 · MCP stdio | 1,504.70 | 12.07 | 12.67 | 60/60 |
| **CM1B 1.33.0 · MCP stdio** | **1,491.37** | **12.08** | **13.05** | **60/60** |
| MCPVault 0.18.9 · MCP stdio | 377.83 | 10.49 | 13.26 | 60/60 |
| Basic Memory 1.0.0 · MCP stdio | 5,218.41 | 65.84 | 71.57 | 60/60 |
| AvenoxBeyin 3.21.0 · CLI adapter | Per call | 259.88 | 284.36 | 60/60 |

Each run starts with 100 synthetic notes and two project notes. Startup includes initialization and tool discovery, excluding initial indexing. After a warm-up, the runner looks up 20 literal markers. Each timing is the median of three per-run values, with nearest-rank p95. The CLI adapter starts a process for each query. This timing test measures literal lookups. [Retrieval quality](benchmarks.md) uses separate data.

## Model-driven tasks on Windows

[![CM1B v1.33.0 completes 12 of 13 tasks on the first attempt and 13 of 13 across attempts](assets/benchmarks/v1.33.0/integration-tasks-v1.33.0.png)](assets/benchmarks/v1.33.0/integration-tasks-v1.33.0.png)

We tested 13 shared Turkish tasks per product with Muse Ember 1.1 through OpenCode Go at temperature 0. The CM1B run is from 1 January 2027. Peer runs are from 28 December 2026. Each attempt used a fresh synthetic vault. The runner allowed **four model requests per task and 800 output tokens per response** on the first pass. These are test limits.

| Product | First pass | Passed on retry / retried | Distinct tasks passed | Requests, first → total | Output tokens, first → total |
| --- | ---: | ---: | ---: | ---: | ---: |
| CM1B 1.33.0 | **12/13** | 1/1 | **13/13** | 16 → 17 | 4,880 → 5,445 |
| Basic Memory 1.0.0 (MCP 4.1.3) | 9/13 | 3/3 | 12/13 | 21 → 36 | 9,388 → 14,528 |
| MCPVault 0.18.9 | 8/13 | 3/3 | 11/13 | 28 → 40 | 9,085 → 13,562 |
| AvenoxBeyin 3.21.0 (CLI adapter) | 8/13 | 3/3 | 11/13 | 20 → 30 | 9,284 → 15,348 |

Only tasks that hit a request or output limit qualified for one fresh attempt with up to **eight requests and 2,000 output tokens per response**. For CM1B, the task about another project hit the 800-token limit. The retry passed in one request using 565 output tokens. The model may choose a different sequence on retry. Each task counts once in the total.

The three stdio servers exposed their own tools and instructions. CM1B had automatic capture guidance enabled. AvenoxBeyin used a five-tool CLI adapter without native hooks. Checks covered read results, write acknowledgements and file contents, project routing, privacy, retractions and misleading instructions in notes. Some tasks stopped at tool selection or a verified result. Two workspace-specific tasks were excluded. Token totals cover the scored workflow, including retries. Each task had a single first attempt per product.

## CM1B regression checks

| Scope | v1.32.4 | v1.33.0 |
| --- | ---: | ---: |
| Tool discovery, write, read, restart, independent note | 5/5 | 5/5 |
| Confirmed capture, duplicate retry, project separation, unknown project, privacy veto, question, uncertain statement | 7/7 | 7/7 |
| Server name and read-only hints | 2/2 | 2/2 |
| Project fact recall, separation from decisions and read-only catalog | 3/3 | 3/3 |
| **Total** | **17/17** | **17/17** |
| Separate negative examples in five languages | 10/10 | 10/10 |

All three runs agreed for both versions. The extra examples deliberately call the capture tool and check that it skips the request without creating a Markdown file.

## Client evidence and limits

In earlier Windows client checks, temporary profiles for Codex, Claude Code, Claude Desktop, Hermes, Antigravity, OpenCode, DeepSeek Harness and OpenClaw were configured and probed through stdio. The [native client harness](../tests/native_clients.py) additionally exercised the Windows Codex app server, Claude Code, Hermes and Antigravity CLI. Each exposed 15 tools. Codex returned the exact server identifier **CM1B**. The host renders its own notifications.

The regular platform test suite includes isolated registrations and a cross-profile read, write, capture, deduplication and undo test. Results here cover Windows. Other operating systems, interactive approvals, GUI notifications and model behavior inside each client require separate verification. Only the separate model-driven experiment used an authenticated model service.

## Reproduce the local timing and regression checks

Run from the checkout with a separate baseline export and a new output file for each run. Run the same command against the current checkout. Optional competitor arguments point to independently installed executables or scripts. Omitting them runs CM1B alone.

```text
uv run --locked python -B -m tests.benchmark_integrations BASELINE_DIRECTORY before.json --mcpvault MCPVAULT_SERVER_JS --basic=BASIC_MEMORY_EXE --avenox BEYIN_V3_PY
uv run --locked python -B -m tests.benchmark_integrations . after.json --mcpvault MCPVAULT_SERVER_JS --basic=BASIC_MEMORY_EXE --avenox BEYIN_V3_PY
```

Rotate the run order and take the median of three runs per version. Results include the runner and source manifest digests. Use separate disposable profiles for native client tests. A failed setup is reported as an invalid run.
