"""A small in-memory store of items."""
from inventory.items import Item


class Store:
    def __init__(self):
        self.items = {}

    def add(self, name, quantity):
        if name in self.items:
            self.items[name].quantity += quantity
        else:
            self.items[name] = Item(name, quantity)

    def remove(self, name, quantity):
        item = self.items[name]
        if quantity > item.quantity:
            raise ValueError("not enough stock")
        item.quantity -= quantity
