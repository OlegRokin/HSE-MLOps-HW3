from app.config import load_config


def test_baseline_and_candidate_differ_only_in_top_k():
    baseline = load_config("baseline")
    candidate = load_config("candidate")
    assert baseline["retrieval"]["top_k"] == 3
    assert candidate["retrieval"]["top_k"] == 5
    baseline["retrieval"]["top_k"] = candidate["retrieval"]["top_k"]
    baseline.pop("version")
    candidate.pop("version")
    assert baseline == candidate
