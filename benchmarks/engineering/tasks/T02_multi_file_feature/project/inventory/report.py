"""Text reports."""


def stock_report(store):
    lines = [f"{item.name}: {item.quantity}" for item in sorted(store.items.values(), key=lambda i: i.name)]
    return "\n".join(lines)
