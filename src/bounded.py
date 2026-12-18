"""Process-local LRU for immutable bytes or tuples of encoded blocks."""

import sys
import threading
from collections import OrderedDict


class ByteCache:
    def __init__(self, capacity, entries):
        self.capacity = capacity
        self.entries = entries
        self._lock = threading.Lock()
        self._items = OrderedDict()
        self._used = 0

    def get(self, key):
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key][0]
        return None

    def put(self, key, value):
        size = sys.getsizeof(value)
        if isinstance(value, tuple):
            size += sum(map(sys.getsizeof, value))
        if size > self.capacity:
            return
        with self._lock:
            if key in self._items:
                self._used -= self._items.pop(key)[1]
            while self._items and (
                len(self._items) >= self.entries or self._used + size > self.capacity
            ):
                self._used -= self._items.popitem(last=False)[1][1]
            self._items[key] = value, size
            self._used += size
