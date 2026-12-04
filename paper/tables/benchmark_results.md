| Metric | Value |
| --- | ---: |
| Rows scanned | 1,000,000 |
| Scan wall time, median of 3 (s) | 5.655 |
| Scan wall time, min-max (s) | 5.54-6.315 |
| Peak RSS (MiB) | 496.0 |
| Detectors executed | 39 |
| Issues found | 9 |
| Quality score | 93.9 |
| Injected-anomaly category recall | 0.667 |

| Metric | Value |
| --- | ---: |
| Causal tasks | 200 |
| Baseline error attribution rate | 0.500 |
| Guardrail interception rate | 1.000 |
| Guardrail residual error rate | 0.000 |
| Evidence traceability rate | 1.000 |

| Method / condition | Automation | Observed error | Exact upper bound | Status |
| --- | ---: | ---: | ---: | --- |
| Softmax > 0.9, in-distribution | 1.000 | 0.0000 | 0.0149 | no gate |
| Softmax > 0.9, shifted | 1.000 | 1.0000 | 1.0000 | no gate |
| Softmax > 0.9, mild | 0.000 | 0.0000 | 1.0000 | no gate |
| Conformal, in-distribution | 1.000 | 0.0000 | 0.0149 | CERTIFIED |
| Conformal, shifted | 1.000 | 1.0000 | 1.0000 | NOT_CERTIFIABLE |
| Conformal, mild | 0.955 | 0.0000 | 0.0156 | CERTIFIED |
