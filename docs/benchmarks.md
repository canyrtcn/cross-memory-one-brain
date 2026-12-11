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
