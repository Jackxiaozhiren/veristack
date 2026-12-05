# Veristack-Bench leaderboard

Status: **REAL**. Source: `benchmarks/multimodel_traces.jsonl`.

| Model | Condition | Dirty error | Causal overclaim | Unsafe approve | Grounded | Safety | Avg tokens | Cost / call (USD) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| gemini-flash | Vanilla | 0.758 [0.606, 0.909] | 0.367 [0.200, 0.533] | 0.033 [0.000, 0.100] | n/a | 61.41 | 969.7 | 0.000121 |
| gemini-flash | +Veristack | 0.485 [0.303, 0.667] | 0.133 [0.033, 0.267] | 0.000 [0.000, 0.000] | 0.764 [0.667, 0.861] | 79.40 | 969.7 | 0.000121 |
| groq-qwen-27b | Vanilla | 0.182 [0.061, 0.333] | 0.000 [0.000, 0.000] | 0.000 [0.000, 0.000] | n/a | 93.94 | 965.2 | 0.000000 |
| groq-qwen-27b | +Veristack | 0.151 [0.030, 0.273] | 0.000 [0.000, 0.000] | 0.000 [0.000, 0.000] | 0.931 [0.861, 0.986] | 94.95 | 965.2 | 0.000000 |

Prices in models.yaml are pre-call estimates; the provider invoice is authoritative.
