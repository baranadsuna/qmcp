# -*- coding: utf-8 -*-
"""Progress and cancelling for tool calls, and Processing tools left running
in the background while the AI app goes on (background jobs)."""

import time

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QEventLoop, QTimer

MAX_RUNNING = 4
MAX_KEPT = 20


# --------------------------------------------------------- the current call

class Call:
    """One tool call of an AI app: passes progress on and can be cancelled."""

    def __init__(self, send=None):
        self.cancelled = False
        self._send = send
        self._feedbacks = []
        self._last = -1.0
        self._sent_at = 0.0

    def attach(self, feedback):
        self._feedbacks.append(feedback)
        feedback.progressChanged.connect(self.progress)

    def progress(self, percent):
        """Tell the AI app, at most three times a second and only when it grew."""
        now = time.monotonic()
        if self._send is None or percent <= self._last or now - self._sent_at < 0.33:
            return
        self._last, self._sent_at = percent, now
        self._send(round(float(percent), 1))

    def cancel(self):
        self.cancelled = True
        for feedback in self._feedbacks:
            feedback.cancel()


_calls = []


def begin(call):
    _calls.append(call)


def end(call):
    if call in _calls:
        _calls.remove(call)


def current():
    return _calls[-1] if _calls else None


# --------------------------------------------------------- background jobs

class Job:
    def __init__(self, title, feedback):
        self.id = None
        self.title = title
        self.feedback = feedback
        self.state = "running"
        self.result = None
        self.error = None
        self.started = time.monotonic()
        self.ended = None
        self.refs = ()  # keeps the algorithm, context and task alive

    def finish(self, state, result=None, error=None):
        if self.state == "running":
            self.state, self.result, self.error = state, result, error
            self.ended = time.monotonic()

    def info(self):
        out = {"job_id": self.id, "tool": self.title, "state": self.state,
               "seconds": round((self.ended or time.monotonic()) - self.started, 1)}
        if self.state == "running":
            out["percent"] = round(self.feedback.progress(), 1)
        if self.result is not None:
            out["result"] = self.result
        if self.error:
            out["error"] = self.error
        return out


_jobs = {}
_state = {"next": 1, "watching": False}


def running():
    return [j for j in _jobs.values() if j.state == "running"]


def add(job):
    if not _state["watching"]:
        QgsProject.instance().cleared.connect(drop_all)
        _state["watching"] = True
    job.id = "job%d" % _state["next"]
    _state["next"] += 1
    _jobs[job.id] = job
    for old in [j for j in _jobs.values() if j.state != "running"][:max(0, len(_jobs) - MAX_KEPT)]:
        del _jobs[old.id]
    return job


def get(job_id):
    return _jobs.get(str(job_id or "").strip())


def all_jobs():
    return list(_jobs.values())


def drop_all():
    """The project closed or QMCP is unloaded: stop everything, add nothing to the next project."""
    for job in running():
        job.finish("cancelled", error="The project was closed.")
        job.feedback.cancel()


def unload():
    drop_all()
    if _state["watching"]:
        try:
            QgsProject.instance().cleared.disconnect(drop_all)
        except (TypeError, RuntimeError):
            pass
        _state["watching"] = False


def wait(job, seconds):
    """Wait for a job without freezing QGIS."""
    call = current()
    until = time.monotonic() + seconds
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(100)

    def look():
        if job.state != "running" or time.monotonic() >= until or (call is not None and call.cancelled):
            loop.quit()
    timer.timeout.connect(look)
    timer.start()
    if job.state == "running":
        loop.exec()
    timer.stop()
