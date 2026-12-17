"""Signed amounts."""


def signed(amount, kind):
    if kind == "deposit":
        return amount
    if kind == "withdrawal":
        return -amount
    if kind == "refund":
        return -amount
    raise ValueError(f"unknown kind: {kind}")
