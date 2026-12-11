# Benchmarks

## v1.24.0 benchmark scorecards

The charts compare CM1B with six pinned profiles on shared inputs. The LoCoMo chart ranks retrieval results. The LongMemEval-S chart ranks responses from the same local reader and judge.

### LoCoMo

The evaluation covers 1,533 labeled questions from ten conversations. BGE-only Default reaches 68.69% Hit@1 and 78.93% All@5. Evidence reaches 68.82% and 80.82%. Both reach 88.13% All@10. Optional EmbeddingGemma raises All@10 to 88.91% and 89.56%, respectively. The chart ranks profiles by All@5. [LoCoMo project](https://snap-research.github.io/locomo/)

[![Ranked LoCoMo retrieval results for CM1B v1.24.0 and six other systems.](assets/benchmarks/v1.24.0/locomo.png)](assets/benchmarks/v1.24.0/locomo.png)

*Development is ongoing. We expect benchmark results to improve over time.*

### LongMemEval-S

The shared sample includes 18 answerable questions and six questions that require abstention, drawn from the 500-question dataset. The serial reread uses each profile's standard context, a fixed Qwen2.5-Coder 1.5B reader and a fixed Gemma 4 E4B judge. Both CM1B modes scored 12/24 in this reread and 10/24 in the earlier protocol. This sample is small and answer generation can vary across runs. [LongMemEval project](https://github.com/xiaowu0162/LongMemEval)

[![Ranked LongMemEval-S answer results for CM1B v1.24.0 and six other systems on 24 questions.](assets/benchmarks/v1.24.0/longmemeval-s.png)](assets/benchmarks/v1.24.0/longmemeval-s.png)

*Development is ongoing. We expect benchmark results to improve over time.*

## v1.20.0 benchmark scorecards

These four panels report measurements of a fixed release and pinned competitor profiles. All compared profiles share the question and source sets for each panel. The competitor versions appear on the figures. Each chart identifies the CM1B model configuration and the applicable question count.

### LoCoMo

Evidence retrieval on 1,533 labeled questions drawn from ten conversations. All@10 requires all labeled sources in the first ten results. The chart uses BGE with the optional local EmbeddingGemma model. Without that model, both CM1B modes reached 88.13%. All 3,066 BGE-only rankings matched the stored reference. This adaptation measures retrieval. [LoCoMo project](https://snap-research.github.io/locomo/)

[![CM1B v1.20.0 LoCoMo comparison.](assets/benchmarks/v1.20.0/locomo.png)](assets/benchmarks/v1.20.0/locomo.png)

*Development is ongoing; benchmark results are likely to improve over time.*

### LongMemEval-S

Answer outcomes on a shared subset of 24 of 500 questions. A fixed Qwen2.5-Coder 1.5B reader generated responses for all profiles. The same constrained Gemma 4 judge scored every profile. The figure reports 18 answerable cases and six cases requiring abstention separately. Repeat answers can vary with the local model even when the source rankings and prompt bytes match. [LongMemEval repository](https://github.com/xiaowu0162/LongMemEval)

[![CM1B v1.20.0 LongMemEval-S comparison.](assets/benchmarks/v1.20.0/longmemeval-s.png)](assets/benchmarks/v1.20.0/longmemeval-s.png)

*Development is ongoing; benchmark results are likely to improve over time.*

### Memora Weekly

150 shared questions with 112 current-source-labeled cases for recall. The CM1B rows use optional EmbeddingGemma, which can change the tenth result. BGE alone reached 48.40% in Default and 49.01% in Evidence. Only older sources appeared in 38/92 cases in both CM1B modes. At least one older source appeared in 79/92 Default and 77/92 Evidence cases, up from 76/92 and 73/92 with BGE alone. [Memora dataset](https://github.com/geniesinc/Memora)

[![CM1B v1.20.0 Memora Weekly comparison.](assets/benchmarks/v1.20.0/memora-weekly.png)](assets/benchmarks/v1.20.0/memora-weekly.png)

*Development is ongoing; benchmark results are likely to improve over time.*

### Memora Monthly

60 shared questions across four personas. Recall uses the 42 questions with current-source labels. The separate 45-question supplemental run reached 25.17% in Default and 25.27% in Evidence. The figure labels that separate score. [Memora dataset](https://github.com/geniesinc/Memora)

[![CM1B v1.20.0 Memora Monthly comparison.](assets/benchmarks/v1.20.0/memora-monthly.png)](assets/benchmarks/v1.20.0/memora-monthly.png)

*Development is ongoing; benchmark results are likely to improve over time.*

## Metric scorecard

The v1.7.0 release check compared both CM1B versions on the same LoCoMo panel, using 1,533 evidence-labeled questions, 272 session notes and a shared local BGE index. Queries alternated between the two releases over MCP stdio. The default and evidence modes each returned the same first five sources across versions. Default All@10 rose from 81.93% to 88.13%. Evidence All@10 stayed at 88.13%.

With vector search explicitly disabled, the default v1.7.0 search returned the same rankings as the v1.6.0 lexical baseline on all 1,533 questions (84.80% All@10). Compare versions within the same index configuration. The shared BGE check and the lexical-only check measure two distinct search paths.

[![CM1B v1.7.0 and v1.6.0 paired LoCoMo retrieval and Memora current-source recall.](assets/benchmarks/v1.7.0/scorecard.png)](assets/benchmarks/v1.7.0/scorecard.png)

*Development is ongoing; benchmark results are likely to improve over time.*

### Method and scope

- **LoCoMo.** Hit@1 checks whether the first result is a labeled source. All@5 and All@10 require every labeled source in the first five or ten results. Multi-source All@5 covers the 331 questions with at least two labeled sources. p50 and p95 summarize the query latency in this paired run, with other workloads active on the host. The median response for default search grew from 8,855 to 10,725 UTF-8 bytes. Answer quality was unmeasured. [LoCoMo](https://github.com/snap-research/locomo)
- **Memora.** Current-source Recall@10 rose from 43.33% to 48.40% over 112 labeled Weekly questions out of 150. The change was +5.07 percentage points with a 95% persona-block bootstrap interval of +3.21 to +6.94. QMD hybrid scored 53.25% on the same labeled questions. The separate Monthly recheck rose from 18.19% to 21.50% over 32 labeled questions across three personas. In Weekly, the top ten included an older source on 76 of 92 relevant questions, up from 73, while cases with older sources and no current source fell from 39 to 38. All 150 prompts to the fixed answer model were byte-identical. The release check generated zero new answers. [Memora](https://aclanthology.org/2026.findings-acl.1337/)
- **LongMemEval-S.** Both modes retained complete evidence in the top ten on 18 of 18 labeled questions in a 24-question recheck and six of six in a separate eight-question recheck. This is a retrieval task on two fixed subsets. [LongMemEval](https://github.com/xiaowu0162/LongMemEval)

## v1.6.0 comparison with other systems

The v1.6.0 scorecard compares nine retrieval profiles on 1,533 evidence-labeled questions and 272 session notes from ten LoCoMo conversations. The CM1B v1.6.0 rows use build `129bf79`, with v1.5.0 as the reference. Answer quality was unmeasured. [LoCoMo dataset](https://github.com/snap-research/locomo)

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
