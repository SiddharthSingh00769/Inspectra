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
    def _enqueue(queue):
        # Multiple completions can share one refresh for a slow client.
        if not queue.full():
            queue.put_nowait(None)

    def publish(self):
        with self._lock:
            subscribers = list(self._subscribers)
        for loop, queue in subscribers:
            try:
                loop.call_soon_threadsafe(self._enqueue, queue)
            except RuntimeError:
                # A client event loop may have closed during shutdown.
                self.unsubscribe((loop, queue))


notifications = InspectionNotifications()
