"""In-memory job table and the job runner (one worker thread per job).

`job_id = <order_id>-search`. A repeated start with the same job ID returns the existing job.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from ghostshopper.buyer.runtime.flows import FLOWS, FlowError
from ghostshopper.buyer.schemas import BuyerRequest, JobStatus, job_id_for

log = logging.getLogger(__name__)

SessionFactory = Callable[[BuyerRequest], Any]  # returns a BrowserSession-like context manager


class Job:
    def __init__(self, request: BuyerRequest) -> None:
        assert request.action == "search"
        self.request = request
        self.job_id = job_id_for(request.order_id)
        self._lock = threading.Lock()
        self._status = JobStatus(job_id=self.job_id, state="running")

    @property
    def status(self) -> JobStatus:
        with self._lock:
            return self._status

    def set(self, **fields: Any) -> None:
        with self._lock:
            data = self._status.model_dump() | {"job_id": self.job_id} | fields
            self._status = JobStatus.model_validate(data)


class JobRunner:
    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        on_start: Callable[[Job], Any] | None = None,
        on_done: Callable[[Job, Any], None] | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.on_start = on_start
        self.on_done = on_done
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, request: BuyerRequest, *, background: bool = True) -> JobStatus:
        with self._lock:
            job_id = job_id_for(request.order_id)
            existing = self._jobs.get(job_id)
            if existing is not None:
                return existing.status
            job = Job(request)
            self._jobs[job_id] = job
        token = self.on_start(job) if self.on_start else None
        if background:
            threading.Thread(
                target=self._run, args=(job, token), name=f"job-{job_id}", daemon=True
            ).start()
        else:
            self._run(job, token)
        return job.status

    def status(self, job_id: str) -> JobStatus | None:
        with self._lock:
            job = self._jobs.get(job_id)
        return None if job is None else job.status

    def _run(self, job: Job, token: Any) -> None:
        try:
            with self.session_factory(job.request) as session:
                job.set(browser_session_id=session.session_id)
                session.gate()  # no navigation happens before this passes
                result = FLOWS["search"](session.driver, job.request)
            job.set(state="succeeded", result=result)
        except FlowError as exc:
            log.warning("job %s failed: %s", job.job_id, exc.code)
            job.set(state="failed", error_code=exc.code, error_detail=exc.detail or None)
        except Exception as exc:
            log.exception("job %s crashed", job.job_id)
            job.set(state="failed", error_code="buyer_error", error_detail=type(exc).__name__)
        finally:
            if self.on_done:
                self.on_done(job, token)
