# Retrieval benchmark

The v1.6.0 scorecard compares nine retrieval profiles on 1,533 evidence-labeled questions and 272 session notes from ten LoCoMo conversations. The CM1B v1.6.0 rows use build `129bf79`, with v1.5.0 as the reference. Answer quality was unmeasured. [LoCoMo dataset](https://github.com/snap-research/locomo)

## Metric scorecard

Hit@1 counts questions with a correct evidence source first. All@5 and All@10 count questions for which the top results include every labeled source. Multi-source All@5 uses the same rule on the 331 questions that require at least two sources.

p50 and p95 are the median and 95th-percentile query times for 197 searches on one conversation with 29 session notes. Profiles ran serially with one excluded warm-up query. The timings exclude startup and indexing. AVENOX and Mem0 used in-process calls. The other displayed profiles used MCP.

CM1B v1.6.0 default and v1.5.0 had the same scores in the four retrieval columns. The Mem0 raw profile indexed the supplied notes directly, with LLM-based memory extraction disabled.

[![CM1B v1.6.0 and rival retrieval scores for Hit@1, All@5, All@10, and multi-source All@5, with serial p50 and p95 query latency in milliseconds.](assets/benchmarks/v1.6.0/scorecard.png)](assets/benchmarks/v1.6.0/scorecard.png)

*Development is ongoing; benchmark results are likely to improve over time.*

## Earlier v1.4.0 figures

This snapshot compares seven search profiles. The CM1B figures use the v1.4.0 release candidate's multi-source evidence profile.

### Retrieval leaderboard

Hit@1 checks whether the first result contains relevant evidence. All@5 checks whether the first five results cover every required source. MRR@5 gives more weight to an earlier first relevant result.

[![Rankings for Hit@1, All@5, and MRR@5 across seven retrieval profiles.](assets/benchmarks/v1.4.0/leaderboard.png)](assets/benchmarks/v1.4.0/leaderboard.png)

*Development is ongoing; benchmark results are likely to improve over time.*

### Coverage and latency

Each point shows complete evidence coverage in the top five and median search latency on a logarithmic scale. Timings reflect the measured MCP, CLI-equivalent, or in-process interface for each profile.

[![Scatter plot of complete top-five evidence coverage and p50 search latency.](assets/benchmarks/v1.4.0/quality-speed.png)](assets/benchmarks/v1.4.0/quality-speed.png)

*Development is ongoing; benchmark results are likely to improve over time.*

### v1.4.0 scorecard

Micro F1@5 balances evidence precision and recall across questions. nDCG@5 rewards relevant evidence near the top of the ranking. At p50, half of the measured searches finished within the reported time. At p95, 95% finished within that time.

[![Per-profile Hit@1, All@5, micro F1@5, nDCG@5, p50, and p95.](assets/benchmarks/v1.4.0/scorecard.png)](assets/benchmarks/v1.4.0/scorecard.png)

*Development is ongoing; benchmark results are likely to improve over time.*

### CM1B snapshot

The card shows CM1B’s evidence coverage, first-result hit rate, and median search latency. The interval describes uncertainty in the All@5 difference from AVENOX in this run. It comes from a paired bootstrap grouped by conversation.

[![CM1B v1.4.0 evidence profile with top-five coverage, first-result hits, and median search latency.](assets/benchmarks/v1.4.0/release-card.png)](assets/benchmarks/v1.4.0/release-card.png)

*Development is ongoing; benchmark results are likely to improve over time.*
