"""Order totals."""


def retail_total(subtotal):
    tax = round(subtotal * 0.2, 2)
    return round(subtotal + tax, 2)


def wholesale_total(subtotal):
    tax = round(subtotal * 0.2, 2)
    return round(subtotal * 0.9 + tax, 2)
