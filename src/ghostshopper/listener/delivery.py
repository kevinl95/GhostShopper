"""Deliver Press_Events to the Agent_Service without blocking the sniff loop."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

import httpx

from ghostshopper.common import USER_AGENT
from ghostshopper.listener.classify import Candidate

log = logging.getLogger(__name__)

RETRIES = 3
RETRY_INTERVAL = 5.0


class PressSender:
    """Queue plus one worker thread. Each event: 1 attempt and up to 3 retries 5 s apart."""

    def __init__(
        self,
        url: str,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.url = url
        self._client = client or httpx.Client(timeout=10.0, headers={"User-Agent": USER_AGENT})
        self._stop = threading.Event()
        self._sleep: Callable[[float], object] = sleep or self._stop.wait
        self._queue: queue.Queue[Candidate | None] = queue.Queue()
        self._worker = threading.Thread(target=self._run, name="press-sender", daemon=True)
        self.delivered = 0
        self.dropped = 0

    def start(self) -> PressSender:
        self._worker.start()
        return self

    def submit(self, candidate: Candidate) -> None:
        self._queue.put(candidate)

    def drain(self) -> None:
        """Deliver everything queued, then stop the worker (pcap mode)."""
        self._queue.put(None)
        self._worker.join()

    def _post(self, c: Candidate) -> bool:
        body = {"mac": c.mac, "pressed_at": c.at.isoformat()}
        try:
            resp = self._client.post(self.url, json=body, headers={"User-Agent": USER_AGENT})
        except httpx.HTTPError as exc:
            log.warning("press POST for %s failed: %s", c.mac, type(exc).__name__)
            return False
        if 200 <= resp.status_code < 300:
            return True
        log.warning("press POST for %s returned HTTP %s", c.mac, resp.status_code)
        return False

    def deliver(self, c: Candidate) -> bool:
        for attempt in range(RETRIES + 1):
            if self._post(c):
                self.delivered += 1
                return True
            if attempt < RETRIES:
                self._sleep(RETRY_INTERVAL)
        self.dropped += 1
        log.error("dropped press from %s at %s after %d retries", c.mac, c.at.isoformat(), RETRIES)
        return False

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            try:
                self.deliver(item)
            except Exception:
                log.exception("press delivery crashed for %s", item.mac)
