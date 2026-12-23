"""A wheel turn changes a number only in the field that has keyboard focus."""

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtWidgets import QAbstractSpinBox, QSlider, QWidget


class _WheelNeedsFocus(QObject):
    def eventFilter(self, field, event):
        if event.type() == QEvent.Type.Wheel and not field.hasFocus():
            # Left unhandled, the turn goes on to the panel that scrolls.
            event.ignore()
            return True
        return False


def leave_wheel_to_scrolling(panel: QWidget) -> None:
    """Number fields and sliders in a scrolling panel follow the wheel only once clicked or tabbed into."""
    guard = _WheelNeedsFocus(panel)
    for field in (*panel.findChildren(QAbstractSpinBox), *panel.findChildren(QSlider)):
        # A spin box otherwise takes focus from the wheel turn itself.
        field.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        field.installEventFilter(guard)
