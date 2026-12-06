# Team Workflow & Agent Rules (`automated-workflow-graph`)

Follow these rules whenever working on code, experiments, or documentation in this repository.

## 1. Branch & Push Policy
- **Never push directly to `main`.** Keep `main` buildable and passing GitHub Actions CI (`python -m pytest tests/ -q`) at all times.
- **PR Approval & Human Review:** Do not auto-push or auto-merge Pull Requests without explicit human confirmation.
- **Post-Merge Cleanup:** After a PR is merged into `main`, delete the merged feature branch (local and remote) and pull the latest `main`.

## 2. Branch Naming
Use lowercase kebab-case with one of the following prefixes:
- Features / modules: `feat/<short-topic>` (e.g., `feat/improver-rpst`, `feat/pareto-selector`)
- Benchmarks / experiments: `exp/<short-topic>` (e.g., `exp/workbench-full`, `exp/pilot-12-claude`)
- Bug fixes: `fix/<short-topic>` (e.g., `fix/export-json-unwrap`, `fix/chain-order-prompt`)
- Documentation / reports: `docs/<short-topic>` (e.g., `docs/workbench-report`)

## 3. Commit Messages (Conventional Commits)
Use `<type>(<scope>): <short-description>`:
- `feat(...)`: new feature or module (e.g., `feat(runtime): support router nodes in LangGraph export`)
- `perf(...)`: speed, latency, or token improvements (e.g., `perf(improver): parallelize independent steps via Bernstein`)
- `fix(...)`: bug fix (e.g., `fix(workbench): enforce YYYY-MM-DD date format in tool docs`)
- `test(...)`: adding or updating tests (e.g., `test(eval): add unit tests for independent oracle`)
- `docs(...)`: documentation or reports in `docs/` (e.g., `docs(results): update WorkBench comparison table`)
- `ci(...)` / `chore(...)`: CI workflows, config, or cleanup

## 4. Honesty & Traceability
- Every benchmark number, accuracy score, token count, or latency reported in `docs/*.md` or project reports must match the actual raw output files (`results/*.json` / `results/*.jsonl`) verbatim.
- Always record provenance alongside reported results: `git_commit`, LLM model name, condition (`A`, `B`, or `C`), and task count. Never fabricate, extrapolate, or round numbers without stating the exact raw run.
