"""Account balances."""
from ledger.amounts import signed


def balance_after(transactions):
    return round(sum(signed(amount, kind) for amount, kind in transactions), 2)
