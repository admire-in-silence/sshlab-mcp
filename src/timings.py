"""Opt-in service timings. Never include arguments, paths or result contents."""

import json
import os
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

_current = ContextVar("tool_timings", default=None)


class Timings:
    def __init__(self, queued):
        self.queued = queued
        self.values = dict.fromkeys(
            (
                "config_ms",
                "database_ms",
                "ssh_connect_ms",
                "remote_ms",
                "serialize_ms",
                "calllog_ms",
            ),
            0.0,
        )
        self.values["queue_ms"] = (perf_counter() - queued) * 1000
        self.stage = None
        self.changed = perf_counter()
        self.token = _current.set(self)

    def switch(self, stage):
        now = perf_counter()
        if self.stage is not None:
            self.values[self.stage] += (now - self.changed) * 1000
        self.stage = stage
        self.changed = now

    def finish(self, tool, ok, size):
        _current.reset(self.token)
        self.values["total_ms"] = (perf_counter() - self.queued) * 1000
        row = {k: round(v, 3) for k, v in self.values.items()}
        row.update(tool=tool, ok=ok, response_bytes=size)
        try:
            print(json.dumps({"sshlab_timings": row}), file=sys.stderr, flush=True)
        except (ValueError, OSError, AttributeError):
            return


def begin(queued):
    if os.getenv("SSHLAB_MCP_TIMINGS") == "1":
        return Timings(queued)
    return None


@contextmanager
def stage(name):
    timing = _current.get()
    if timing is None:
        yield
        return
    previous = timing.stage
    timing.switch(name)
    try:
        yield
    finally:
        timing.switch(previous)
