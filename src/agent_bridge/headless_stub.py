"""Qt-free stand-in for src.preview.Preview when running ok-sp headless."""
from __future__ import annotations


class _NoopSignal:
    def __init__(self, sink: list):
        self._sink = sink

    def emit(self, *args, **kwargs) -> None:
        self._sink.append((args, kwargs))


class HeadlessPreview:
    """Satisfies og.my_app.ready.emit / blocked.emit without instantiating PySide6 QObject."""

    def __init__(self, exit_event=None):
        self.exit_event = exit_event
        self.events: list = []
        self.blocked_events: list = []
        self.ready = _NoopSignal(self.events)
        self.blocked = _NoopSignal(self.blocked_events)
