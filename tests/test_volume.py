from scripts.benchmark import run


def test_volume():
    result = run()
    assert result["sources"] == 9
    assert result["arrivals"] == [35000, 350, 200]
    assert result["loaded"] == result["indexed"] == result["reviewed"] == 35550
    assert result["review_writes"] == 35551
    assert result["first_result_s"] < 60
    assert result["max_progress_gap_s"] <= 15
