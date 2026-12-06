# Smoke test for the scalability benchmark (scripts/bench_verify.py, DECISIONS.md section 5.3).
import csv
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "bench_verify.py"
spec = importlib.util.spec_from_file_location("bench_verify", SCRIPT)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


@pytest.mark.parametrize("family", bench.FAMILIES)
@pytest.mark.parametrize("size", [10, 11, 20, 50])
def test_families_are_well_formed_and_have_the_asked_size(family, size):
    draft = bench.GENERATORS[family](size)
    assert len(draft["nodes"]) == size
    bench.build(family, size)        # raises if check_format finds an error


def test_soundness_searches_only_the_rigid_ladder():
    searched = {}
    for family in bench.FAMILIES:
        rows = bench.bench(family, 20, bench.VerifyConfig(order_rules=(bench.RULE,)), repeats=1)
        soundness = next(r for r in rows if r["check_id"] == "soundness")
        assert soundness["status"] == "PASS"
        searched[family] = soundness["searched"]
    assert searched == {"sequence": False, "nested": False, "wide_parallel": False, "rigid_ladder": True}


def test_wide_parallel_hits_the_search_bound():
    rows = bench.bench("wide_parallel", 20, bench.VerifyConfig(order_rules=(bench.RULE,), max_states=100), repeats=1)
    rule = next(r for r in rows if r["origin"] == "ours" and r["check_id"] == "order_rule:never_send")
    assert (rule["status"], rule["limit"]) == ("INCONCLUSIVE", "max_states")


def test_run_writes_csv_and_meta(tmp_path):
    out = tmp_path / "bench.csv"
    bench.main(["--families", "sequence", "--sizes", "10", "--repeats", "1", "--out", str(out)])
    rows = list(csv.DictReader(out.open()))
    assert tuple(rows[0]) == bench.COLUMNS
    assert rows[0]["check_id"] == "verify_graph" and {r["origin"] for r in rows} == {"all", "agentproof", "ours"}
    assert all(r["median_ms"] for r in rows if r["check_id"] in ("structural", "soundness"))
    meta = json.loads((tmp_path / "bench.meta.json").read_text())
    assert meta["repeats"] == 1 and meta["max_states"] == 10_000 and meta["python"]
