"""Toolbar building blocks shared by image and curve viewers."""

from pathlib import Path

import pyqtgraph as pg
import pyqtgraph.exporters
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtWidgets import QLabel, QToolButton, QVBoxLayout, QWidget

from sciview.interfaces.text import tr
from sciview.interfaces.theme.app_style import AppStyle
from sciview.settings.viewer_config import VIEWER_TOOL_ICON_FILES, ViewerToolbarAction


def export_plot_view(plot: pg.PlotItem, path: str | Path) -> None:
    pg.exporters.ImageExporter(plot).export(str(path))


def load_asset_icon(filename: str) -> QIcon:
    """Load a themed icon from the shared assets folder."""
    return AppStyle.load_icon(Path(__file__).resolve().parents[5], filename)


def load_toggle_icon(off_filename: str, on_filename: str) -> QIcon:
    """Return one themed icon whose glyph follows a button's checked state."""
    icon = QIcon()
    for filename, state in ((off_filename, QIcon.State.Off), (on_filename, QIcon.State.On)):
        source = load_asset_icon(filename)
        for size in source.availableSizes():
            icon.addPixmap(source.pixmap(size, 1.0, QIcon.Mode.Normal, state), QIcon.Mode.Normal, state)
            icon.addPixmap(
                source.pixmap(size, 1.0, QIcon.Mode.Disabled, QIcon.State.Off), QIcon.Mode.Disabled, state,
            )
    return icon


def load_toolbar_icon(key: str) -> QIcon:
    filename = VIEWER_TOOL_ICON_FILES.get(key)
    if not filename:
        return QIcon()
    return load_asset_icon(filename)


def make_tool_button(action: ViewerToolbarAction, icon: QIcon) -> QToolButton:
    button = QToolButton()
    button.setProperty("sciview_viewer_tool_button", True)
    button.setAccessibleName(tr(action.label_id))
    button.setAutoRaise(False)
    button.setFixedSize(AppStyle.viewer_toolbar_button_size())
    AppStyle.apply_widget_style(button, "compact_button")
    if icon.isNull():
        button.setText(tr(action.label_id))
        button.setFont(AppStyle.make_font("h3", weight=QFont.Weight.Bold))
    else:
        button.setIcon(icon)
        button.setIconSize(AppStyle.viewer_toolbar_icon_size())
    button.setToolTip(tr(action.tooltip_id))
    return button


def make_labeled_tool_cell(label_text: str, button: QToolButton) -> QWidget:
    cell = QWidget()
    layout = QVBoxLayout(cell)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(AppStyle.LAYOUT["tool_label_spacing"])
    layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
    label = QLabel(label_text)
    label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    AppStyle.set_font_role(label, "toolbar_text")
    layout.addWidget(label, 0, Qt.AlignmentFlag.AlignHCenter)
    return cell
