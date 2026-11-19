"""Unit tests for the eval regression-gate thresholds (`run_eval.gate_failures`).

Pure function over a report dict, so no evaluation runs here.
"""

from evals.run_eval import gate_failures


def _report(recall5=0.95, faithfulness=4.8, abstention=1.0, with_quality=True):
    summary = {"retrieval": {"post": {"recall@5": recall5}}}
    if with_quality:
        summary["answer_quality"] = {"faithfulness_mean": faithfulness}
        summary["robustness"] = {"abstention_rate": abstention}
    return {"summary": summary}


DEFAULTS = {"min_recall": 0.9, "gate_k": 5, "min_faithfulness": 4.5, "min_abstention": 1.0}


def test_passing_report_has_no_failures():
    assert gate_failures(_report(), retrieval_only=False, **DEFAULTS) == []


def test_low_recall_fails():
    failures = gate_failures(_report(recall5=0.80), retrieval_only=False, **DEFAULTS)
    assert len(failures) == 1 and "recall@5" in failures[0]


def test_low_faithfulness_fails():
    failures = gate_failures(_report(faithfulness=4.0), retrieval_only=False, **DEFAULTS)
    assert len(failures) == 1 and "faithfulness" in failures[0]


def test_low_abstention_fails():
    failures = gate_failures(_report(abstention=0.5), retrieval_only=False, **DEFAULTS)
    assert len(failures) == 1 and "abstention" in failures[0]


def test_multiple_failures_all_reported():
    failures = gate_failures(_report(recall5=0.1, faithfulness=1.0, abstention=0.0),
                             retrieval_only=False, **DEFAULTS)
    assert len(failures) == 3


def test_retrieval_only_ignores_quality_metrics():
    # faithfulness/abstention absent in retrieval-only mode -> only recall gated.
    failures = gate_failures(_report(recall5=0.80, with_quality=False),
                             retrieval_only=True, **DEFAULTS)
    assert len(failures) == 1 and "recall@5" in failures[0]


def test_missing_gate_k_is_a_failure():
    report = {"summary": {"retrieval": {"post": {"recall@5": 0.95}}}}
    failures = gate_failures(report, retrieval_only=True, **{**DEFAULTS, "gate_k": 3})
    assert len(failures) == 1 and "k=3" in failures[0]
