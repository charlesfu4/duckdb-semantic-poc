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
