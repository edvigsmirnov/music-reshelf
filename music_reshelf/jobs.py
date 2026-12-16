"""Background jobs: one worker thread runs edits strictly one after another, so two
operations can never interleave on the same playlist. Jobs report progress and
can be cancelled between steps."""

from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("music_reshelf.jobs")


class Cancelled(Exception):
    pass


@dataclass
class Job:
    id: int
    kind: str
    title: str
    fn: Callable[["Job"], Any]
    status: str = "queued"           # queued | running | done | failed | cancelled
    done: int = 0
    total: int = 0
    message: str = ""
    result: Any = None
    error: str = ""
    log: list[str] = field(default_factory=list)
    touched: set[str] = field(default_factory=set)  # playlist ids changed - UI refreshes these
    # snapshots that undo this job: [{"playlist": id, "snapshot": snapshot id}], the first one of each playlist
    snapshots: list[dict[str, Any]] = field(default_factory=list)
    op_id: int | None = None  # oplog entry of the finished operation; undone through it
    created: float = field(default_factory=time.time)
    finished: float | None = None
    _cancel: threading.Event = field(default_factory=threading.Event)

    # -- called from inside the job function

    def progress(self, done: int | None = None, total: int | None = None, message: str | None = None) -> None:
        if done is not None:
            self.done = done
        if total is not None:
            self.total = total
        if message is not None:
            self.message = message
        self.check()

    def step(self, message: str | None = None) -> None:
        self.progress(done=self.done + 1, message=message)

    def note(self, line: str) -> None:
        log.info("[job %d] %s", self.id, line)
        self.log.append(line)
        if len(self.log) > 400:
            del self.log[:100]

    def check(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "title": self.title, "status": self.status,
            "done": self.done, "total": self.total, "message": self.message, "error": self.error,
            "log": self.log[-30:], "touched": sorted(self.touched), "created": self.created,
            "finished": self.finished, "hasResult": self.result is not None,
            "snapshots": list(self.snapshots), "opId": self.op_id,
        }


class JobManager:
    def __init__(self) -> None:
        self._jobs: dict[int, Job] = {}
        self._q: "queue.Queue[Job]" = queue.Queue()
        self._ids = itertools.count(1)
        self._worker = threading.Thread(target=self._run, name="reshelf-worker", daemon=True)
        self._worker.start()

    def submit(self, kind: str, title: str, fn: Callable[[Job], Any]) -> Job:
        job = Job(id=next(self._ids), kind=kind, title=title, fn=fn)
        self._jobs[job.id] = job
        self._q.put(job)
        self._prune()
        return job

    def get(self, jid: int) -> Job | None:
        return self._jobs.get(jid)

    def all(self) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda j: j.id, reverse=True)

    def cancel(self, jid: int) -> bool:
        job = self._jobs.get(jid)
        if not job or job.status not in ("queued", "running"):
            return False
        job._cancel.set()
        if job.status == "queued":
            job.status = "cancelled"
            job.finished = time.time()
        return True

    def cancel_active(self, wait_seconds: float) -> int:
        """Cancel every queued and running job, then wait up to `wait_seconds` in all for them to settle.

        A running job stops at its next cancel check, after the request in flight. Returns how many jobs were
        cancelled.
        """
        cancelled = [j.id for j in list(self._jobs.values()) if self.cancel(j.id)]
        end = time.time() + wait_seconds
        for jid in cancelled:
            try:
                self.wait(jid, timeout=max(0.0, end - time.time()))
            except TimeoutError:
                break
        return len(cancelled)

    def wait(self, jid: int, timeout: float = 60.0) -> Job:
        """Block until a job finishes (tests / CLI)."""
        end = time.time() + timeout
        while time.time() < end:
            j = self._jobs[jid]
            if j.status in ("done", "failed", "cancelled"):
                return j
            time.sleep(0.01)
        raise TimeoutError(jid)

    def _prune(self) -> None:
        finished = [j for j in self._jobs.values() if j.finished]
        for j in sorted(finished, key=lambda j: j.id)[:-50]:
            self._jobs.pop(j.id, None)

    def _run(self) -> None:
        while True:
            job = self._q.get()
            if job.status == "cancelled":
                continue
            job.status = "running"
            try:
                job.result = job.fn(job)
                job.status = "done"
                if not job.message:
                    job.message = "Done"
            except Cancelled:
                job.status = "cancelled"
                job.message = f"Cancelled after {job.done}/{job.total} steps"
            except Exception as e:  # noqa: BLE001 - surfaced to the UI
                job.status = "failed"
                job.error = str(e) or type(e).__name__
                job.note("ERROR: " + job.error)
                log.error("job %d failed:\n%s", job.id, traceback.format_exc())
            finally:
                job.finished = time.time()
