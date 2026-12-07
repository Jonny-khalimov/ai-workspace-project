"""A tiny in-memory LRU cache (shared core).

Used for query rewrites and query embeddings: the same question asked again (or by the
evaluation script in several configurations) costs no new API call. In-memory is fine for
one local process; with several workers this would move to Redis.
"""

from collections import OrderedDict


class LRUCache[K, V]:
    def __init__(self, max_size: int) -> None:
        self.max_size = max_size
        self._data: OrderedDict[K, V] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, key: K) -> V | None:
        if key not in self._data:
            self.misses += 1
            return None
        self._data.move_to_end(key)  # recently used = last to be evicted
        self.hits += 1
        return self._data[key]

    def put(self, key: K, value: V) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self.max_size:
            self._data.popitem(last=False)  # drop the least recently used

    def __len__(self) -> int:
        return len(self._data)
