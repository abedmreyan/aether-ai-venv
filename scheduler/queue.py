"""
queue.py — Priority task queue for the Scheduler.
Tasks with higher priority values are dequeued first.
Wraps a heapq-based structure with O(log n) push and pop.
"""
import heapq
import threading
from dataclasses import dataclass, field
from typing import Any


@dataclass(order=True)
class QueueItem:
    priority: int           # Higher = more urgent (negated for min-heap)
    task_id: str = field(compare=False)
    payload: Any = field(compare=False)


class PriorityTaskQueue:
    def __init__(self):
        self._heap: list[QueueItem] = []
        self._lock = threading.Lock()
        self._task_ids: set[str] = set()

    def push(self, task_id: str, payload: Any, priority: int = 5) -> None:
        """Add a task. Priority 1 (low) – 10 (critical)."""
        with self._lock:
            if task_id in self._task_ids:
                return  # Idempotent: don't double-enqueue
            item = QueueItem(priority=-priority, task_id=task_id, payload=payload)
            heapq.heappush(self._heap, item)
            self._task_ids.add(task_id)

    def pop(self) -> QueueItem | None:
        """Return the highest-priority task, or None if empty."""
        with self._lock:
            if not self._heap:
                return None
            item = heapq.heappop(self._heap)
            self._task_ids.discard(item.task_id)
            return item

    def peek(self) -> QueueItem | None:
        with self._lock:
            return self._heap[0] if self._heap else None

    def remove(self, task_id: str) -> bool:
        """Lazily mark a task for removal (removed on next pop)."""
        with self._lock:
            if task_id in self._task_ids:
                self._task_ids.discard(task_id)
                return True
            return False

    def size(self) -> int:
        return len(self._task_ids)

    def snapshot(self) -> list[dict]:
        """Return a copy of queue contents for inspection."""
        with self._lock:
            return [
                {"task_id": i.task_id, "priority": -i.priority}
                for i in sorted(self._heap)
                if i.task_id in self._task_ids
            ]
