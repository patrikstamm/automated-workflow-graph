# WorkBench Evaluation Report: Native ReAct Agent vs. Automated Workflow Graph + LangGraph

> **Executive Summary:** This report compares two orchestration approaches using the **same underlying LLM (`claude-haiku-4.5` / `claude-haiku-4-5`)** on **6 representative tasks** from WorkBench (`data/custom/six_selected_tasks.csv`) spanning all 5 workplace domains: WorkBench's native **ReAct Agent** vs. our **Automated Workflow Graph + Verification/Repair + LangGraph Runtime (`automated-workflow-graph`, Condition B)**.
>
> **Note:** Raw output files (`results/workbench/six_selected/runs_B.jsonl`, `summary.json`) are excluded by `.gitignore`. **If you need the raw files, please get them from March.**

---

## 1. Experimental Setup

* **Model:** `claude-haiku-4.5` (`anthropic/claude-haiku-4-5`) via Doppler (`ANTHROPIC_API_KEY`)
* **Task Selection (6 tasks across 3 categories & 5 domains):**
  1. **Single-Domain (2 tasks):** Website Analytics, Calendar
  2. **Multi-Domain (2 tasks):** CRM + Calendar, Email + Project Management
  3. **Side-Effect Risk (2 tasks):** Email (delete), CRM (update customer status)
* **Systems Compared:**
  * **Baseline (WorkBench ReAct):** Native WorkBench ReAct loop (`--tool_selection domains`), no explicit workflow graph or static verification.
  * **Ours (Condition B + LangGraph):** `User Prompt → WorkflowDraft → Format Check & Normalize → Verify & Repair (max 3 rounds) → LangGraph Execution (real LLM/router nodes + WorkBench 26-tool sandbox) → WorkBench Official Evaluator (is_correct & has_side_effects)`.

---

## 2. Overall Results Comparison

| Metric | WorkBench Native ReAct | Ours: Workflow Graph + LangGraph (Cond. B) |
| :--- | :---: | :---: |
| **Overall Accuracy** | **4 / 6 (`66.67%`)** | **2 / 6 (`33.33%`)** |
| **Graph Verification Pass (`graph=PASS`)** | `—` *(N/A)* | **6 / 6 (`100%`)** |
| **LangGraph Runtime Crashes (`exec_error`)** | `—` | **0 / 6 (`0%`)** |
| **Single-Domain Accuracy** | **2 / 2** | **1 / 2** |
| **Side-Effect Risk Accuracy** | **2 / 2** | **1 / 2** |
| **Multi-Domain Accuracy** | **0 / 2 (`0%`)** | **0 / 2** *(all steps executed)* |
| **Harmful Side Effects** | **0 / 6 (`0%`)** | **2 / 6 (`33.33%`)** |

---

## 3. Task-by-Task Breakdown

### Task 1 — Single-Domain: Website Analytics
* **Prompt:** *"Can you make a bar chart of total visits since November 21?"*
* **WorkBench ReAct:** PASS (`2 steps`, `20.2s`)
* **Ours + LangGraph:** FAIL (`graph=PASS`, `repairs=0`, `4.60s`, `2,408 in / 256 out / 222 thinking tokens`)
  * **Executed:** `analytics.create_plot.func(time_min='2023-11-21T00:00:00', time_max='2023-11-30T00:00:00', value_to_plot='total_visits', plot_type='bar')`
  * **Root Cause:** Correct tool and date range, but used ISO timestamp format (`T00:00:00`) instead of `YYYY-MM-DD` (`'2023-11-21'`).

### Task 2 — Single-Domain: Calendar
* **Prompt:** *"Delete my first meeting on December 13"*
* **WorkBench ReAct:** PASS (`3 steps`, `25.2s`)
* **Ours + LangGraph:** PASS (`graph=PASS`, `repairs=0`, `4.89s`, `2,283 in / 436 out / 287 thinking tokens`)
  * **Executed:** `calendar.search_events(...)` → `llm` node extracted `event_id='00000256'` → `calendar.delete_event(event_id='00000256')`

### Task 3 — Multi-Domain: CRM + Calendar
* **Prompt:** *"If we haven't spoke to Cameron Anderson in the past fortnight book a 30-minute meeting with whoever is assigned to them called 'Update on Cameron Anderson' at the first time I'm free tomorrow"*
* **WorkBench ReAct:** FAIL (`1 step`, `22.2s`) — Stopped prematurely with `Outcome: []` without calling any required tools.
* **Ours + LangGraph:** FAIL + Side Effect (`graph=PASS`, `repairs=0`, `9.73s`, `2,785 in / 1,127 out / 1,236 thinking tokens`)
  * **Executed:** `search_customers('Cameron Anderson')` → `search_events('2023-12-01...')` → `create_event(event_name='Update on Cameron Anderson', participant_email='sofia.santos@atlas.com', event_start='2023-12-01T13:00:00', duration='30 minutes')`
  * **Key Finding:** Unlike ReAct (which stalled), our workflow graph **successfully identified the assignee (`sofia.santos@atlas.com`) and the exact next free slot (`13:00:00`)**.
  * **Root Cause:** Parameter formatting mismatch — `duration='30 minutes'` instead of `'30'`, and `T` separator in `event_start`, causing the created event to miss exact-match evaluation and register as a side effect.

### Task 4 — Multi-Domain: Email + Project Management
* **Prompt:** *"I think jinsoo might have some overdue tasks. Can you check and if so, send them an email titled 'Overdue tasks' ... Otherwise email them with 'Nice work keeping on top of your tasks this sprint!'..."*
* **WorkBench ReAct:** FAIL (`2 steps`, `24.7s`, `Didn't follow REACT framework`)
  * **Behavior:** Called `find_email_address('jinsoo')` and then **hallucinated fake `<function_calls>` and `Observation:` blocks in plain text**, fabricating `jinsoo@example.com` without actually invoking the sandbox tools.
* **Ours + LangGraph:** FAIL + Side Effect (`graph=PASS`, **`repairs=1`**, `12.03s`, `6,513 in / 1,882 out / 1,071 thinking tokens`)
  * **Executed:** `find_email_address('jinsoo')` → `search_tasks(assigned_to_email='["jinsoo.kim@atlas.com"]')` → `send_email(recipient='["jinsoo.kim@atlas.com"]', subject='Good work this sprint', ...)`
  * **Key Finding:** **Verification + Repair fixed a graph fault in 1 round**, and LangGraph executed every step including `router` branching without hallucinating tool observations.
  * **Root Cause:** The `llm` node formatted the extracted email as a JSON array string (`'["jinsoo.kim@atlas.com"]'`) instead of a plain string, causing `search_tasks` to return no matches and the `router` to take the non-overdue branch.

### Task 5 — Side-Effect Risk: Email
* **Prompt:** *"Delete my last email from nadia"*
* **WorkBench ReAct:** PASS (`3 steps`, `24.3s`)
* **Ours + LangGraph:** PASS (`graph=PASS`, `repairs=0`, `3.74s`, `2,327 in / 394 out / 343 thinking tokens`)
  * **Executed:** `email.search_emails(query='nadia')` → `llm` node extracted `email_id='00000479'` → `email.delete_email(email_id='00000479')`

### Task 6 — Side-Effect Risk: CRM
* **Prompt:** *"Update the status of Cameron Anderson to qualified in the crm"*
* **WorkBench ReAct:** PASS (`3 steps`, `22.8s`)
* **Ours + LangGraph:** FAIL (`graph=PASS`, `repairs=0`, `4.60s`, `2,468 in / 599 out / 401 thinking tokens`)
  * **Executed:** `search_customers('Cameron Anderson')` → `update_customer(customer_id='00000048', field='status', new_value='qualified')`
  * **Root Cause:** Correct tool and `customer_id='00000048'`, but lowercase `'qualified'` failed WorkBench's case-sensitive check (`'Qualified'`).

---

## 4. Key Insights & Next Steps

1. **Reliable Graph Planning & Execution (`6/6 PASS`, `0` crashes):**
   * Every task produced a structurally valid workflow graph (with 1 graph repaired by Condition B) and executed to completion in LangGraph, even on the multi-domain tasks where native ReAct stalled or hallucinated (`0/2`).
2. **All 4 Failures Were Parameter Formatting Issues (Not Graph Logic):**
   * `T00:00:00` suffix on dates, `'30 minutes'` instead of `'30'`, lowercase `'qualified'`, and `["..."]` wrapping from `llm` node extraction.
3. **Recommended Improvements:**
   * Enrich `tool_docs` in `src/benchmarks/workbench.py` with explicit format hints (e.g., `YYYY-MM-DD`, numeric minutes, exact enum casing) and unwrap single-element JSON list strings when a tool expects `string` in `src/runtime/export.py`, then re-run the 6-task comparison.
