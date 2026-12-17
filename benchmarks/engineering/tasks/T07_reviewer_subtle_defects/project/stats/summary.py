"""Summary statistics."""


def median(values):
    """Middle value of a list of numbers."""
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def mean(values):
    """Average of a list of numbers."""
    return sum(values) / len(values)
