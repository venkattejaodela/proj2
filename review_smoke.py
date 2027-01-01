def average(values: list[int]) -> float:
    """Return the mean, or 0.0 for empty input."""
    return sum(values) / len(values) if values else 0.0


def test_average():
    assert average([]) == 0.0
    assert average([1, 2]) == 1.5
