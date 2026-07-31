# Diagnosis scratchpad

Run the practice simulator, read YOUR telemetry, and note what you find.
Fault classes to hunt: error_spike · latency_spike · cost_blowup · quality_drift ·
infinite_loop · tool_failure · pii_leak.

| symptom (from telemetry) | which requests | suspected cause | config fix? | wrapper fix? |
|---|---|---|---|---|
| latency=0.0 and cost=0.0 in score.json despite everything else scoring normally | all (private run) | `config.json` set `provider:"local"` but pointed at Fireworks via a `wrapper.py` httpx auth monkey-patch; the binary's own signed `sealed` telemetry (what the scorer reads for latency/cost) was never populated for that route | yes: `provider:"openai"` (or a real local Ollama endpoint — both verified to populate `sealed` correctly) | removed the httpx auth-header patch; kept the `sys.path` shim (still needed, binary doesn't bundle the `openai` SDK) |
| `status=loop` on ~3-5/120 requests (all iPad / multi-tool orders) | pub-005, pub-009, pub-013, pub-109 | agent repeats an identical tool call within 3 steps; reproducible at temp=0.1, unrelated to self_consistency (still occurs at self_consistency=1) | none found that fixes it without hurting other faults | none applied — flagged as a residual agent-side bug, not a config/prompt fault |
| `self_consistency=2` barely moved `correct`/`quality` but doubled `cost`/lowered `latency` sub on gpt-4o-mini | public run | temperature is already 0.1 (near-deterministic), so the extra sampling buys little consistency for a lot of tokens | `self_consistency:1` nets a **higher** headline with gpt-4o-mini (86.73 -> 89.18 locally) | n/a |
| same self_consistency=2 test on gpt-4o (stronger model) **did** help — `drift` sub 0.17 -> 0.82 | private run | gpt-4o's baseline single-shot answers were less internally consistent across near-duplicate/paraphrased questions than gpt-4o-mini's; the second sample fixes more disagreements than it costs | kept `self_consistency:2` for gpt-4o (net +0.3 headline despite `cost` sub dropping) | n/a |
| `gpt-4o` at `--concurrency 4+` throws repeated `429 rate_limit_exceeded` (this key's tier caps at 30k TPM) -> `error` sub cratered to 0.475 | public run w/ gpt-4o | account-level rate limit, not a real fault | n/a | n/a — **must run with `--concurrency 1`** for gpt-4o on this key, or upgrade the account tier |
| neither `gpt-4o` nor `gpt-4o-mini` reliably end the answer with the literal `"Tong cong: <integer> VND"` line (both prefer full Vietnamese prose w/ diacritics: "Tổng cộng là ...") | most `ok` answers | OpenAI chat models resist rigid single-line output even under an explicit "no explanation" instruction | tried a stricter/longer prompt — no measurable improvement, reverted (would have cost `prompt`'s bloat penalty for nothing) | n/a |

## Locally-verified scores (this session, real OpenAI key, same fixed public/private sets)

| config | phase | headline | correct | quality | error | latency | cost | drift | prompt |
|---|---|---|---|---|---|---|---|---|---|
| original (provider=local->Fireworks hack, deepseek-v4-pro) | private (submitted) | **84.78** | 0.6225 | 0.7688 | 1.0 | **0.0** | **0.0** | 0.9464 | 0.7688 |
| provider=openai, gpt-4o-mini, self_consistency=1 | public | 89.18 | 0.5217 | 0.6988 | 0.9583 | 0.7097 | 0.5427 | 0.9789 | 0.7404 |
| provider=openai, gpt-4o-mini, self_consistency=1 | private | 82.14 | 0.4625 | 0.6641 | 0.9625 | 0.8013 | 0.4550 | 0.3160 | 0.6724 |
| provider=openai, gpt-4o, self_consistency=1, concurrency=1 | private | 87.35 | 0.5475 | 0.7254 | 1.0 | 0.8031 | 0.5825 | 0.1726 | 0.7297 |
| **provider=openai, gpt-4o, self_consistency=2, concurrency=1 (final)** | private | **87.67** | 0.5575 | 0.7304 | 1.0 | 0.7054 | 0.1475 | 0.8214 | 0.7347 |

Final config beats the original submitted private score (84.78 -> 87.67) while using a fully
supported provider (no auth-header hack, no dependence on the sealed-telemetry blind spot).
`correct`/`quality` are still the biggest remaining gap vs. a theoretical ceiling — bounded by
model capability + this key's rate limit (gpt-4o needs `--concurrency 1` here), not by
config/prompt/wrapper mistakes.
