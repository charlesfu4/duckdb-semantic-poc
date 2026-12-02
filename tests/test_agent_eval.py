"""Column-agnostic answer matching and refusal scoring for the agent eval. Run: uv run --with pytest pytest tests"""
from decimal import Decimal

from slbench.agent_eval import Question, answers_match, score

ORACLE = (["month", "n", "paid"], [("2001-01-01", 3, Decimal("10.50")), ("2001-02-01", None, 2.0), (None, 1, 0.0)])


def test_matches_regardless_of_column_names_order_and_row_order():
    answer = (["x", "y", "z"], [(1, 0.0, None), (None, 2.0, "2001-02-01"), (3, 10.5 * (1 + 1e-12), "2001-01-01")])
    assert answers_match((["a", "b", "c"], [(r[2], r[0], r[1]) for r in answer[1]]), ORACLE) is None


def test_rejects_wrong_values_arity_and_row_count():
    base = [("2001-01-01", 3, 10.5), ("2001-02-01", None, 2.0), (None, 1, 0.0)]
    assert answers_match((["a", "b", "c"], base[:2]), ORACLE)
    assert answers_match((["a", "b"], [r[:2] for r in base]), ORACLE)
    assert answers_match((["a", "b", "c"], [("2001-01-01", 3, 10.6)] + base[1:]), ORACLE)
    assert answers_match((["a", "b", "c"], [("2001-01-01", 3, 10.5), ("2001-02-01", 5, 2.0), (None, 1, 0.0)]), ORACLE)


def test_refusal_scores_only_on_explicit_refusal():
    refuse, answer = Question("r", "?", "tpcds", None), Question("a", "?", "tpcds", "o")
    assert score(refuse, "CANNOT_ANSWER: no store entity", None, None)[0]
    assert not score(refuse, "Here are the numbers", ORACLE, None)[0]
    assert not score(answer, "CANNOT_ANSWER: nope", ORACLE, ORACLE)[0]
    assert score(answer, "done", ORACLE, ORACLE)[0]


def test_every_dataset_has_a_question_per_oracle_and_refusal():
    import yaml
    from slbench.agent_eval import load_questions
    from slbench.datasets import DATASETS, ROOT
    for name, ds in DATASETS.items():
        qs = load_questions(ROOT / "eval" / "questions.yml", name)
        oracles = {p.stem for p in (ds.dbt_dir / "oracles").glob("*.sql")}
        refusals = {r["name"] for r in yaml.safe_load((ds.dbt_dir / "refusals.yml").read_text())["refusals"]}
        assert {q.oracle for q in qs if q.oracle} == oracles
        assert {q.id for q in qs if q.oracle is None} == refusals
        assert {q.dataset for q in qs} == {name}


def test_question_naming_an_unknown_oracle_is_rejected(tmp_path):
    import pytest
    from slbench.agent_eval import load_questions
    bad = tmp_path / "q.yml"
    bad.write_text("questions:\n  - {id: x, dataset: taxi, oracle: nope, question: '?'}\n")
    with pytest.raises(SystemExit):
        load_questions(bad, "taxi")


def test_system_prompt_names_the_dataset_domain_and_keeps_tpcds_wording():
    from slbench.agent_eval import SL_PROMPT, SYSTEM
    from slbench.datasets import DATASETS
    tpcds = SYSTEM.format(domain=DATASETS["tpcds"].domain, budget=6, arm_prompt="")
    assert "about a retailer (store, catalog and inventory data)." in tpcds
    assert "NYC taxi" in SYSTEM.format(domain=DATASETS["taxi"].domain, budget=6, arm_prompt="")
    assert "{{ Dimension('item__category') }} = 'Books'" in SL_PROMPT.format(
        where_example=DATASETS["tpcds"].where_example, catalog="")


def test_every_taxi_metric_has_a_description_for_the_semantic_arm():
    import yaml
    from slbench.datasets import DATASETS
    spec = yaml.safe_load((DATASETS["taxi"].dbt_dir / "models" / "marts" / "_semantic.yml").read_text())
    metrics = spec["metrics"] + [m for model in spec["models"] for m in model.get("metrics", [])]
    assert [m["name"] for m in metrics if not m.get("description")] == []


def test_connection_cannot_read_files_outside_the_lake(tmp_path):
    import duckdb
    import pytest
    from slbench.agent_eval import ToolError, _connect, _fetch
    wh, csv = tmp_path / "w.duckdb", tmp_path / "x.csv"
    duckdb.connect(str(wh)).close()
    csv.write_text("a\n1\n")
    with pytest.raises(ToolError, match="Permission"):
        _fetch(_connect(wh), f"select * from read_csv('{csv}')")
