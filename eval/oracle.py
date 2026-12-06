# The oracle: the automatic grader that scores whether a workflow does what its task asked
# (DECISIONS.md section 8). It checks the LLM's draft against the task's hidden answer key.
#
# Independence: it shares no code with the verifier (src/verify/). It walks through the runs of the
# draft itself, with its own simple rules, so a bug in our checks cannot hide in the score.
# Static only: nothing is executed; run-based checks on mock tools may be added later.
from __future__ import annotations

from dataclasses import dataclass, field

from src.schema import WorkflowDraft, check_format

LOOP_BOUND = 2           # a step may run at most this many times in one run (loops are unrolled twice)
MAX_STATES = 200_000     # safety bound for the run walk; hitting it gives an undecided grade
SHAPES = ("human", "choice", "loop")


@dataclass(frozen=True)
class AnswerKey:
    must_use: tuple[str, ...] = ()          # used on at least one run
    every_run: tuple[str, ...] = ()         # used on every finished run
    must_not_use: tuple[str, ...] = ()      # not in the workflow at all
    order: tuple[tuple[str, str], ...] = () # (a, b): on every run, each b comes after some a
    not_together: tuple[tuple[str, str], ...] = ()  # (a, b): no run uses both
    needs: tuple[str, ...] = ()             # shapes the workflow must have: human, choice, loop

    @classmethod
    def from_dict(cls, d: dict) -> AnswerKey:
        unknown = set(d) - {"must_use", "every_run", "must_not_use", "order", "not_together", "needs"}
        if unknown:
            raise ValueError(f"unknown answer-key fields: {', '.join(sorted(unknown))}")
        bad = set(d.get("needs", ())) - set(SHAPES)
        if bad:
            raise ValueError(f"unknown shapes in needs: {', '.join(sorted(bad))}")
        return cls(tuple(d.get("must_use", ())), tuple(d.get("every_run", ())), tuple(d.get("must_not_use", ())),
                   tuple(tuple(p) for p in d.get("order", ())), tuple(tuple(p) for p in d.get("not_together", ())),
                   tuple(d.get("needs", ())))


@dataclass
class Grade:
    correct: bool | None                    # None: the run walk hit MAX_STATES, so the grade is undecided
    reasons: list[str] = field(default_factory=list)   # why it is wrong (empty when correct)
    runs_finished: int = 0                  # finished runs seen (distinct end states)
    states: int = 0


def atom(node) -> str | None:
    """What a step counts as in an answer key: the tool's name, or "human". Other steps do not count."""
    if node.kind == "tool":
        return node.tool
    if node.kind == "human":
        return "human"
    return None


def grade(draft: WorkflowDraft | None, key: AnswerKey, catalog) -> Grade:
    if draft is None:
        return Grade(False, ["no workflow was produced"])
    errors = check_format(draft, catalog)
    if errors:
        return Grade(False, [f"not a valid workflow: {errors[0].message}"])

    reasons = []
    atoms = {a for n in draft.nodes if (a := atom(n))}
    for a in key.must_not_use:
        if a in atoms:
            reasons.append(f"uses {a}, which the task does not ask for")
    shapes = _shapes(draft)
    for s in key.needs:
        if s not in shapes:
            reasons.append(f"has no {s} step" if s == "human" else f"has no {s}")

    walk = _Walk(draft, key)
    walk.run()
    if walk.limit:
        return Grade(None, reasons + ["the grader's run walk hit its bound"], len(walk.finished), walk.states)

    used = set().union(*walk.finished) if walk.finished else set()
    for a in key.must_use:
        if a not in used:
            reasons.append(f"{a} is never used on any finished run")
    for a in key.every_run:
        if any(a not in seen for seen in walk.finished):
            reasons.append(f"{a} is skipped on some run")
    for a, b in key.not_together:
        if any(a in seen and b in seen for seen in walk.finished):
            reasons.append(f"a run uses both {a} and {b}")
    reasons += walk.faults
    if not walk.finished and not walk.faults:
        reasons.append("no run ever finishes")
    return Grade(not reasons, _unique(reasons), len(walk.finished), walk.states)


# ---------- the run walk ----------

class _Walk:
    """All runs of the draft, up to LOOP_BOUND firings per step.
    A step with "join": "all" waits for every incoming edge; any other step needs one incoming edge.
    A router, or a human step with several outgoing edges, takes one of them; other steps take all.
    A run is finished when no edge holds a token (end steps and steps with no outgoing edge take it)."""

    def __init__(self, draft: WorkflowDraft, key: AnswerKey):
        self.nodes = {n.id: n for n in draft.nodes}
        self.edges = [(e.source, e.target) for e in draft.edges]
        self.ins = {n: [i for i, (_, t) in enumerate(self.edges) if t == n] for n in self.nodes}
        self.outs = {n: [i for i, (s, _) in enumerate(self.edges) if s == n] for n in self.nodes}
        self.start = next(n.id for n in draft.nodes if n.kind == "start")
        self.order = key.order
        self.finished: set[frozenset[str]] = set()
        self.faults: list[str] = []
        self.states = 0
        self.limit = False

    def run(self):
        counts = tuple(0 for _ in self.nodes)
        first = self._fire(self.start, (0,) * len(self.edges), (), counts, frozenset())
        stack, seen = list(first), set(first)
        while stack:
            state = stack.pop()
            self.states += 1
            if self.states > MAX_STATES:
                self.limit = True
                return
            for nxt in self._steps(state):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)

    def _steps(self, state):
        tokens, counts, used = state
        if not any(tokens):
            self.finished.add(used)
            return []
        result, enabled = [], False
        for k, node_id in enumerate(self.nodes):
            ins = self.ins[node_id]
            if not ins:
                continue
            if self.nodes[node_id].join == "all":
                options = [tuple(ins)] if all(tokens[i] for i in ins) else []
            else:
                options = [(i,) for i in ins if tokens[i]]
            for consumed in options:
                enabled = True
                if counts[k] >= LOOP_BOUND:
                    continue                  # loop unrolled far enough: this run is not followed further
                rest = list(tokens)
                for i in consumed:
                    rest[i] -= 1
                result += self._fire(node_id, tuple(rest), consumed, counts, used)
        if not enabled:
            self._fault("a run gets stuck: some steps wait for branches that never come")
        return result

    def _fire(self, node_id, tokens, consumed, counts, used):
        node = self.nodes[node_id]
        a = atom(node)
        if a is not None:
            for x, y in self.order:
                if a == y and x not in used:
                    self._fault(f"{y} can run before {x}")
            used = used | {a}
        k = list(self.nodes).index(node_id)
        counts = counts[:k] + (counts[k] + 1,) + counts[k + 1:]
        outs = self.outs[node_id]
        branches = node.kind == "router" or (node.kind == "human" and len(outs) > 1)
        choices = [(i,) for i in outs] if branches else [tuple(outs)]
        result = []
        for produced in choices:
            new = list(tokens)
            for i in produced:
                new[i] += 1
                if new[i] > 1:
                    self._fault(f"{self.edges[i][1]} can be started twice at the same time")
            result.append((tuple(min(t, 1) for t in new), counts, used))
        return result

    def _fault(self, text):
        if text not in self.faults:
            self.faults.append(text)


def _shapes(draft: WorkflowDraft) -> set[str]:
    shapes = set()
    outs: dict[str, list[str]] = {n.id: [] for n in draft.nodes}
    for e in draft.edges:
        outs[e.source].append(e.target)
    for n in draft.nodes:
        if n.kind == "human":
            shapes.add("human")
        if n.kind == "router" or (n.kind == "human" and len(outs[n.id]) > 1):
            shapes.add("choice")
    # a loop: some step can reach itself
    for n in draft.nodes:
        stack, seen = list(outs[n.id]), set()
        while stack:
            m = stack.pop()
            if m == n.id:
                shapes.add("loop")
                break
            if m not in seen:
                seen.add(m)
                stack.extend(outs[m])
        if "loop" in shapes:
            break
    return shapes


def _unique(items):
    return list(dict.fromkeys(items))
