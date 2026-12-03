# Retrieval benchmark

This snapshot compares seven search profiles on 1,533 questions and 272 session notes from LoCoMo. The CM1B figures are from the v1.4.0 release candidate and its multi-source evidence profile. [LoCoMo dataset](https://github.com/snap-research/locomo)

## Retrieval leaderboard

Hit@1 checks whether the first result contains relevant evidence. All@5 checks whether the first five results cover every required source. MRR@5 gives more weight to an earlier first relevant result.

[![Rankings for Hit@1, All@5, and MRR@5 across seven retrieval profiles.](assets/benchmarks/v1.4.0/leaderboard.png)](assets/benchmarks/v1.4.0/leaderboard.png)

*Development is ongoing; benchmark results are likely to improve over time.*

## Coverage and latency

Each point shows complete evidence coverage in the top five and median search latency on a logarithmic scale. Timings reflect the measured MCP, CLI-equivalent, or in-process interface for each profile.

[![Scatter plot of complete top-five evidence coverage and p50 search latency.](assets/benchmarks/v1.4.0/quality-speed.png)](assets/benchmarks/v1.4.0/quality-speed.png)

*Development is ongoing; benchmark results are likely to improve over time.*

## Metric scorecard

Micro F1@5 balances evidence precision and recall across questions. nDCG@5 rewards relevant evidence near the top of the ranking. At p50, half of the measured searches finished within the reported time. At p95, 95% finished within that time.

[![Per-profile Hit@1, All@5, micro F1@5, nDCG@5, p50, and p95.](assets/benchmarks/v1.4.0/scorecard.png)](assets/benchmarks/v1.4.0/scorecard.png)

*Development is ongoing; benchmark results are likely to improve over time.*

## CM1B snapshot

The card shows CM1B’s evidence coverage, first-result hit rate, and median search latency. The interval describes uncertainty in the All@5 difference from AVENOX in this run. It comes from a paired bootstrap grouped by conversation.

[![CM1B v1.4.0 evidence profile with top-five coverage, first-result hits, and median search latency.](assets/benchmarks/v1.4.0/release-card.png)](assets/benchmarks/v1.4.0/release-card.png)

*Development is ongoing; benchmark results are likely to improve over time.*
