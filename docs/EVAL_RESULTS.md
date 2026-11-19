# Evaluation results (appendix)

This appendix records measured results. It holds numbers, not instructions. To reproduce a
run, follow [EVAL_LOCAL.md](EVAL_LOCAL.md). Each section names its inputs. Unless a section
says otherwise, each figure comes from a single run, so differences of about one question are
within run-to-run noise.

## Answer-quality runs

Clean runs use `DEPLOYMENT_MODE=local`, an empty `rag-cache`, and no judge, over 22 questions.
See [EVAL_LOCAL.md](EVAL_LOCAL.md#clean-run-from-scratch) for the procedure.

| Run (MLflow experiment) | Model | Pass rate | Failures | Caveat rate | Grounding | Avg latency |
|---|---|---|---|---|---|---|
| `baseline-llama3.2-1b` (`rag-local-eval`) | `llama3.2:1b` | 0.955 | 1 | 0.136 | 0.257 | 18.8 s |
| `clean-llama3.2-1b` (`clean-eval`) | `llama3.2:1b` | 0.909 | 2 | 0.136 | 0.237 | 13.4 s |
| `clean-llama3.2-3b` (`clean-eval`) | `llama3.2:3b` | 0.955 | 1 | 0.091 | 0.262 | 23.6 s |

The failures include `competitor-003`, which expects an answer and gets a refusal. The first
`llama3.2:1b` run passed one more question than the clean rerun, so one question separates the
two models. Both `1b` runs were single runs.

The default model is `llama3.2:1b` (see the roadmap, item 15). `llama3.2:3b` has the higher
pass rate at about 1.8 times the latency.

## Latency measurements

- **Hardware.** The development Mac has an Intel i9-9980HK. Ollama 0.40.3 runs the models on the
  CPU only (`ollama ps` shows `100% CPU`), so no GPU setting is available on this machine.
- **Run-to-run spread.** Runs of the same configuration varied by about 4 seconds. Over three runs
  with the grounding retry on, the mean was 16.2 s with a standard deviation of 3.8 s.
- **Keep-alive.** Keeping models loaded (`OLLAMA_KEEP_ALIVE=30m`) showed no measurable effect.
- **Grounding retry.** Disabling the retry (`GROUNDING_RETRY_ENABLED=false`) gave a mean of 14.9 s
  over three runs (standard deviation 4.5 s), within the spread above. In one of those runs,
  grounding fell to 0.167 and caveats rose to 0.318. The retry was kept.

## Scope classifier comparison

Scores come from `scripts/eval_scope.py`, which scores the scope decision alone. Commands are in
[EVAL_LOCAL.md](EVAL_LOCAL.md#scope-classifier-comparison). The first accuracy column is the
tuning set (`eval/scope_labels.jsonl`). The second is the held-out set
(`eval/scope_heldout.jsonl`).

| method | accuracy (tuning / held-out) | follow-ups (tuning) | time per question | notes |
|---|---|---|---|---|
| keyword (offline baseline) | 0.851 / not run | 0.643 | under 1 ms | misses "index funds", "stock index", and keyword-free follow-ups |
| local `nomic-embed-text`, t=0.50 | 0.894 / 1.000 | 0.857 | about 30 ms | **local production threshold** |
| local `nomic-embed-text`, t=0.55 | 0.915 / 0.966 | 0.929 | about 30 ms | |
| serverless Titan PCA, t=0.35 | 0.915 / 1.000 | 0.929 | about 200 ms | **serverless production threshold** |
| serverless Titan PCA, t=0.40 | 0.936 / 0.966 | 1.000 | about 200 ms | held-out in-scope recall drops |
| LLM `llama3.1:8b` | 1.000 / not run | 1.000 | about 1.4 s | accurate, but too slow for the low-CPU target |
| LLM `llama3.2:1b` | 0.468 / not run | 0.286 | not measured | answers OUT for almost every query |
| LLM `qwen2.5:0.5b` | 0.511 / not run | 0.357 | not measured | rejects most in-scope queries |

The first pass used `all-minilm` and reached 0.957 on the tuning set. That model is not used in
the runtime, so its numbers are superseded.

**Production check.** `ScopeGate` with the thresholds above, run through the same history path as
`route_rag_query`, reproduced the calibration on both sets:

- Local: tuning 0.894 (follow-ups 0.857); held-out 1.000 (follow-ups 1.000).
- Serverless: tuning 0.915 (follow-ups 0.929); held-out 1.000 (follow-ups 1.000).

Before follow-ups were embedded with their prior turn, serverless follow-up accuracy on the tuning
set was 0.643. That is why the gate uses the prior turn.

**Caveats.**

- All labels were written by hand for this comparison. The thresholds were chosen on the tuning
  set and checked on a 29-question held-out set, which is still small. One miss moves held-out
  accuracy by about 3 points.
- Latency was measured on the development Mac, not on the low-CPU desktop.
- Serverless numbers come from Titan v1 through the Bedrock client in `us-east-1`. A change to the
  PCA matrix (`BEDROCK_PCA_MATRIX_URI`) changes the vectors, so re-run the Titan rows after such a
  change.

## Follow-up retrieval baseline

Measured with `scripts/eval_followup.py` when the set had 18 cases (12 follow-ups and 6 topic
switches). Local OpenSearch `rag-kb`, Ollama `nomic-embed-text`, top 5. A case is a hit when a
returned chunk contains one of the case's expected terms.

| category | cases | raw hit rate | joined hit rate |
|---|---|---|---|
| follow_up | 12 | 41.67% | 100.00% |
| topic_switch | 6 | 83.33% | 83.33% |

**Decision:** keep the join. It improves follow-ups and does not lower topic-switch hits. One
switch case (`sw-01`, "What is HNSW?" after "What is Milvus?") misses in both modes, so the join
did not cause it.

**Caveats.** The cases were written by hand, and the expected terms are keyword checks, not judged
relevance. The set is small, so one case moves a rate by 5 to 17 points. The check measures
retrieval only, not generated answers.

## Multi-hop condenser evaluation

This section records why the model-based condenser was removed. Its code is no longer in the repo.
To test it again, restore it from git history before its removal.

The script scores four query strategies per case:

- `raw`: the question alone.
- `join_last_turn`: the last user question joined to the question (one hop).
- `join_recent_turns`: the last N user questions joined, where N is `--join-turns` or
  `FOLLOWUP_USER_TURNS` (code default 3; the local `.env` sets 10).
- `condensed`: the standalone question rewritten by a model (removed).

This run used the 26 cases that existed then: 12 one-hop follow-ups, 5 multi-hop follow-ups (two or
more prior user turns), and 9 topic switches. Local Ollama and OpenSearch, top 5. In local mode the
condenser used `llama3.2:3b`.

| strategy | one-hop follow-up | multi-hop follow-up | topic switch |
|---|---|---|---|
| raw | 41.67% | 60.00% | 88.89% |
| join_last_turn | 100.00% | 80.00% | 88.89% |
| join_recent_turns | 100.00% | 100.00% | 77.78% |
| condensed, prompt v1 | 100.00% | 80.00% | 77.78% |
| condensed, prompt v2 | 75.00% | 100.00% | 55.56% |

Prompt v2 added two worked examples and a "new topic, drop the old one" rule. It fixed the
topic-switch miss `sw-07` on the first run. On the second run, three one-hop cases and two
topic-switch cases failed. Run-to-run variance was not measured, so the gap between v1 and v2 may be
partly noise. The `condensed` column also moved between two runs with the same prompt and
temperature 0 (`sw-01` and `fu-02` changed).

A stronger condenser model, `llama3.1:8b`, was also run on the 26-case set. It scored below the join
on one-hop follow-ups (83.3%) and on multi-hop follow-ups (80%).

**Decision:** the condenser was not adopted. Neither prompt version beat the last-turn join on
multi-hop follow-ups without a regression. The router uses `join_recent_turns`, which makes no model
call, and the depth is set by `FOLLOWUP_USER_TURNS`.

### Join depth

Run at depth 10, the 26-case set gives the same `join_recent_turns` numbers as depth 3 (100%
one-hop, 100% multi-hop, 77.78% topic switch). No case in that set has more than three prior user
turns, so the run cannot show whether a deeper join helps. The long-history cases below do.

### Long-history cases (depth 3 vs depth 10)

`eval/followup_pairs.jsonl` now includes six follow-ups with 6 to 8 prior user turns (`lh-01` to
`lh-06`) and two topic switches after long histories (`sw-10`, `sw-11`). In each follow-up, the
subject appears early, unrelated turns follow, and the pronoun refers back to the early subject. The
set has 34 cases.

| depth | long-history follow-ups | all multi-hop follow-ups | one-hop follow-ups | topic switch |
|---|---|---|---|---|
| 3 | 2 of 6 | 64% | 100% | 73% |
| 10 | 6 of 6 | 100% | 100% | 73% |

Depth 10 costs no extra model call. The longer query text had no measured effect on topic switches.
`sw-10` misses at both depths, so the join still pulls old topics into some switches.

## Roadmap measurements

These measurements back open items in [ROADMAP.md](ROADMAP.md).

### Item 21: fitted PCA projection

Candidate, not adopted. The earlier measurement compared a random orthogonal projection with a
matrix fitted by SVD on 636 Titan chunk vectors from `document_loaders/milvus_docs/en`.

- Neighbour recall@10 against full 1536-dim cosine, on held-out chunks: random 0.918 and 0.921;
  fitted 0.994 and 0.996. The two splits were a random chunk split (159 queries) and a split by
  source document (152 chunks, 56 files).
- Retrieval recall@5 over 8 in-scope questions, in a local test index: random 0.875, fitted 1.000.
  The sample is small.
- Scope gate accuracy at threshold 0.35 over 76 labeled questions: random 0.868, fitted 0.855, a
  difference of one question. The best accuracy for either projection was 0.934, at thresholds 0.24
  (random) and 0.25 (fitted).
- The fitted matrix has rank 635 on 636 chunks. An earlier held-out fit reached rank 476 and left
  292 of 768 output columns as random completion.

### Item 37: follow-up scope leaks

Held-out set: 60 questions, of which 28 are in scope and 32 are out of scope.

- Local (floor 0.40, nomic): held-out leaks 9 of 32 before the floor, 3 of 32 after. In-scope
  blocked: 0 of 28. Remaining: `h-leak-out-006`, `h2-fu-out-002`, `h2-fu-out-005`.
- Serverless (floor 0.18, Titan PCA): held-out leaks 7 of 32 before the floor, 1 of 32 after. In-scope
  blocked: 2 of 28 (`h-fu-in-001`, `h2-in-005`). Remaining: `h2-fu-out-005`. A floor of 0.25 removes
  that leak but blocks one more in-scope question.

### Item 39: continuations blocked by the standalone floor

Measured on `eval/scope_continuation.jsonl` (10 cases). 3 of 6 in-scope continuations are blocked,
and all 4 off-topic continuations are blocked, which is correct. The known misses are listed in
`tests/eval/test_scope_floor.py` as strict xfails.

Tried and rejected: a cosine between the new question and the prior turn. The cosine does not
separate the cases. In-scope continuations score 0.36 to 0.49, and off-topic follow-ups with the same
wording score 0.35 to 0.42.
