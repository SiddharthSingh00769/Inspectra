"""Best-effort in-process notifications for open dashboards."""

import asyncio
import threading


class InspectionNotifications:
    def __init__(self):
        self._subscribers = set()
        self._lock = threading.Lock()

    def subscribe(self):
        subscription = (asyncio.get_running_loop(), asyncio.Queue(maxsize=1))
        with self._lock:
            self._subscribers.add(subscription)
        return subscription

    def unsubscribe(self, subscription):
        with self._lock:
            self._subscribers.discard(subscription)

    @staticmethod
    def _enqueue(queue, event):
        # Coalesce notifications while preserving each kind of update.
        pending = queue.get_nowait() if not queue.empty() else set()
        pending.add(event)
        queue.put_nowait(pending)

    def publish(self, event="inspection-completed"):
        with self._lock:
            subscribers = list(self._subscribers)
        for loop, queue in subscribers:
            try:
                loop.call_soon_threadsafe(self._enqueue, queue, event)
            except RuntimeError:
                # A client event loop may have closed during shutdown.
                self.unsubscribe((loop, queue))


notifications = InspectionNotifications()
