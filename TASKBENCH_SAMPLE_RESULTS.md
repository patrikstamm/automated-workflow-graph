# TaskBench Sample Run Summary (`data_dailylifeapis`)

> **Note:** Raw output files (`results/taskbench/dailylifeapis/` — `predictions_A.jsonl`, `predictions_B.jsonl`, `runs_A.jsonl`, `runs_B.jsonl`, `metrics.json`) are excluded by `.gitignore`. **If you need the raw files, please get them from March.**

## 1. Run Configuration
- **Branch:** `feat/taskbench`
- **Dataset:** TaskBench `data_dailylifeapis` (40 tools)
- **Provider / Model:** `gemini` (`gemini-3.5-flash-lite`)
- **Scope:** 2 examples per task type (`single`, `chain`, `dag`), run via Docker (`scripts/run_taskbench.py`)

---

## 2. Results by Task Type

### `single` (2 examples: `77532649`, `25922856`)
| Condition | Status | `n` | `node F1` | `link F1` | `arg F1` | `value F1` | Avg Repair Rounds | Tokens (in / out) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **A** | `PASS: 2` | 2 | `1.000` | `n/a` | `1.000` | `1.000` | `0.0` | `4,465 / 436` |
| **B** | `PASS: 2` | 2 | `1.000` | `n/a` | `1.000` | `1.000` | `0.0` | `4,465 / 436` |

### `chain` (2 examples: `17286260`, `13364607`)
| Condition | Status | `n` | `node F1` | `link F1` | `arg F1` | `value F1` | Avg Repair Rounds | Tokens (in / out) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **A** | `PASS: 1`, `ERROR: 1` | 1 | `1.000` | `0.000` | `1.000` | `1.000` | `0.0` | `2,252 / 381` |
| **B** | `PASS: 2` | 2 | `1.000` | `0.000` | `0.600` | `0.600` | `0.0` | `4,499 / 715` |

### `dag` (2 examples: `23292772`, `33400931`)
| Condition | Status | `n` | `node F1` | `link F1` | `arg F1` | `value F1` | Avg Repair Rounds | Tokens (in / out) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **A** | `PASS: 2` | 2 | `1.000` | `0.400` | `1.000` | `0.800` | `0.0` | `4,549 / 1,126` |
| **B** | `PASS: 2` | 2 | `1.000` | `0.333` | `1.000` | `0.700` | `0.0` | `4,549 / 986` |

---

## 3. Key Observations
1. **Tool Selection (`node F1 = 1.000`):** Across all 6 evaluated examples (`single`, `chain`, `dag`), `gemini-3.5-flash-lite` selected the exact ground-truth tools in every completed run.
2. **Sequential Ordering Gap (`link F1 = 0.000` on `chain`):**
   - For both `chain` tasks (`17286260` and `13364607`), the prompt used `"and then"` to require sequential execution (e.g., `daily_bill_payment` $\rightarrow$ `make_video_call`).
   - Gemini placed the two tools in parallel instead of chaining them (`task_links: []`).
   - Because parallel execution of unrelated tools does not violate structural soundness or data-flow, the verifier returned `PASS` on round 0 (`avg_repair_rounds = 0.0`) without triggering repair. This highlights the need for prompt examples of `chain` workflows or extracting temporal `order_rules` from user instructions.
3. **Argument Naming Mismatch (`13364607`):**
   - In `13364607`, Gemini used argument names `bill` and `phone_number` instead of TaskBench's expected `bill_type` and `contact_number`, lowering Condition B's `chain` `arg F1` and `value F1` to `0.600`.
4. **Model Availability Note:**
   - Default `gemini-3.5-flash` returned `503 UNAVAILABLE` (temporary high demand), and `gemini-2.5-flash` returned `404 NOT_FOUND` (deprecated for new users); tests were completed with `gemini-3.5-flash-lite`.
