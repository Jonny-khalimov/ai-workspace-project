Model choices shared by all configs (pinned, so results are not mixed by silent fallbacks):
- fast (query rewriting): qwen/qwen3.8-27b (the app chain's first "fast" model), then gemini-3.5-flash-lite
- rerank: gemini-3.5-flash-lite ONLY (pinned for fairness: when its daily quota is used up the run
  stops and is resumed the next day, instead of silently switching to another reranker)
- judge: gemini-3.1-flash-lite, then qwen/qwen3.8-27b: never one of the answer models compared
  in exp7 (gemini-3.5-flash-lite, gpt-oss-120b, gemini-3.8-flash), so no model judges itself.

Rerank budget: only exp1 `hybrid_rerank` and the final best configuration use the reranker.
Experiments 2-5 compare hybrid search WITHOUT reranking; exp6 reuses exp1's cached rerank scores.
