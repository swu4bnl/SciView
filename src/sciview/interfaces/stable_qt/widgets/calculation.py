"""A calculation that runs away from the interface."""
from __future__ import annotations

import logging
from threading import Event

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QApplication

from sciview.processing.waterfall import failure_reason

logger = logging.getLogger(__name__)


class Calculation(QThread):
    """Runs ``job(cancelled, step)`` and hands over what it returns; the application waits for it before closing."""

    step = pyqtSignal(object)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, job):
        super().__init__(QApplication.instance())
        self.job = job
        self._cancel = Event()
        self.setObjectName("figure-calculation")
        self.finished.connect(self.deleteLater)

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            result = self.job(self._cancel.is_set, self.step.emit)
        except Exception as exc:
            logger.exception("The calculation failed")
            self.failed.emit(failure_reason(exc))
        else:
            self.completed.emit(result)
