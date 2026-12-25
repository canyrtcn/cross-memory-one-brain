# Benchmarks

## Benchmark scorecards

The two tests answer different questions. LoCoMo checks whether search finds the supporting notes. LongMemEval-S checks whether a reader can use the retrieved material to answer a question or recognize that the evidence is insufficient.

For LoCoMo on **CM1B v1.29.0**, we measured both retrieval modes in two local configurations on the same 1,533 frozen inputs: CM1B's managed **Qwen3-Embedding-0.6B** embedder pipeline and the local **BGE small English v1.5** baseline. Six comparison profiles use previously recorded retrieval results for the same inputs. The tables show the tested versions and configurations, ranked best to worst by All@5. Equal scores share a rank.

### LoCoMo

[LoCoMo](https://snap-research.github.io/locomo/) covers long conversations. We evaluated **CM1B v1.29.0** on all 1,533 labeled questions across ten conversations and ranked the ten profiles from best to worst by All@5. With CM1B's managed **Qwen3-Embedding-0.6B** embedder, Evidence retrieved every required source in the first five results for **1,252** questions and Default for **1,242** questions (with **70.58%** Hit@1 and **38.07%** multi-source All@5). With the local **BGE-small** baseline, Evidence retrieved all required sources for **1,248** questions and Default for **1,234** questions.

[![LoCoMo retrieval ranking for CM1B v1.29.0 (Qwen3-0.6B embedder and BGE-small) with Hit@1, Hit@10, All@5, All@10, multi-source All@5, Recall@5 and Recall@10.](assets/benchmarks/v1.29.0/locomo.png)](assets/benchmarks/v1.29.0/locomo.png)

*Development is ongoing. Results may change as the software and evaluation methods improve.*

| Rank | Profile | Hit@1 | All@5 | All@10 | Multi-source All@5 |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | CM1B Evidence (v1.29.0 · Qwen3-0.6B embedder) | 70.58% | 81.67% | 88.06% | 35.95% |
| 2 | CM1B Evidence (v1.29.0 · BGE-small) | 68.82% | 81.41% | 88.13% | 37.46% |
| 3 | CM1B Default (v1.29.0 · Qwen3-0.6B embedder) | 70.45% | 81.02% | 88.78% | 38.07% |
| 4 | CM1B Default (v1.29.0 · BGE-small) | 68.69% | 80.50% | 88.13% | 35.65% |
| 5 | AVENOX (3.20.0) | 66.47% | 77.43% | 85.32% | 25.38% |
| 6 | MemPalace (3.12.0) | 62.75% | 75.86% | 86.30% | 25.68% |
| 7 | Basic Memory (1.0.0) | 62.69% | 75.73% | 85.84% | 31.12% |
| 8 | MCPVault (0.18.9) | 56.16% | 71.89% | 81.21% | 21.75% |
| 9 | Mem0 (Raw · 2.2.1) | 33.27% | 50.36% | 67.19% | 19.03% |
| 10 | QMD (Hybrid · 2.9.0) | 39.27% | 50.03% | 60.86% | 14.20% |

- **Hit@1** counts questions where the first result is a labeled source.
- **Hit@10** counts questions with at least one labeled source among the first ten results.
- **All@5** and **All@10** require every labeled source within the first five or ten results.
- **Multi-source All@5** applies the same rule to the 331 questions with at least two labeled sources.
- **Recall@5** and **Recall@10** measure the average fraction of required sources found within the first five or ten results.

These scores measure retrieval only. We did not score generated answers on LoCoMo.

### LongMemEval-S

The retained v1.25.1 evaluation uses a fixed **24-question sample** from the [500-question LongMemEval-S dataset](https://github.com/xiaowu0162/LongMemEval). Eighteen questions have answers in the source material. Six require the reader to abstain. Each correct answer or correct abstention earns one point.

[![LongMemEval-S answer ranking on a shared 24-question sample. Both CM1B modes scored 12 out of 24.](assets/benchmarks/v1.25.1/longmemeval-s.png)](assets/benchmarks/v1.25.1/longmemeval-s.png)

*Development is ongoing. Results may change as the software and evaluation methods improve.*

| Rank | Profile | Correct answers (18) | Correct abstentions (6) | Total (24) | Accuracy |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | CM1B Evidence (v1.25.1 · BGE) | 7 | 5 | 12 | 50.0% |
| 1 | CM1B Default (v1.25.1 · BGE) | 7 | 5 | 12 | 50.0% |
| 3 | Mem0 (Raw · 2.2.1) | 7 | 3 | 10 | 41.7% |
| 3 | QMD (Hybrid · 2.9.0) | 6 | 4 | 10 | 41.7% |
| 3 | MCPVault (0.18.9) | 7 | 3 | 10 | 41.7% |
| 6 | Basic Memory (1.0.0) | 5 | 4 | 9 | 37.5% |
| 6 | MemPalace (3.12.0) | 6 | 3 | 9 | 37.5% |
| 8 | AVENOX (3.20.0) | 5 | 2 | 7 | 29.2% |

We regenerated and graded all 192 outcomes in one serial run. The local reader was Qwen2.5-Coder 1.5B Instruct (Q8_0) and the local judge was a Gemma 4 E4B derivative (Q5_K_M). Each question allowed up to five sources, 6,000 bytes of UTF-8 evidence and 48 answer tokens. Identical prompts shared one reader completion. This produced 160 distinct reader calls.

On the 18 answerable questions, both CM1B modes retrieved all labeled sources in the first five results for 17 questions and in the first ten for all 18. The reader answered seven correctly in each mode. Finding a source does not guarantee a correct answer.

A single outcome moves the sample score by 4.17 percentage points. A separate CM1B-only run scored 13/24 in Default and 12/24 in Evidence. The ranking uses only the shared run. These sample scores do not estimate performance on all 500 questions.
