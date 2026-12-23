"""PyQtGraph-backed detector image viewer for the stable Qt interface."""

from __future__ import annotations

from sciview.interfaces.text import tr

import html
import math
import random
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGraphicsItem, QGraphicsPixmapItem, QGridLayout, QHBoxLayout, QLabel,
    QLayout, QMenu, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

import pyqtgraph as pg

from sciview.interfaces.stable_qt.utils.image_utils import validate_and_prepare_image_array
from sciview.interfaces.stable_qt.widgets.viewer_tools import (
    export_plot_view, load_toggle_icon, load_toolbar_icon, make_labeled_tool_cell, make_tool_button,
)
from sciview.interfaces.theme.app_style import AppStyle
from sciview.settings.viewer_config import (
    ARTIST_IMAGE_COLORMAPS,
    ARTIST_IMAGE_PALETTES,
    SUPPORTED_IMAGE_COLORMAPS,
    SUPPORTED_IMAGE_SCALES,
    VIEWER_BEHAVIOR,
    VIEWER_COLORS,
    VIEWER_OVERLAY_ICON_FILES,
    VIEWER_SNAPSHOT_ACTIONS,
    VIEWER_TOOL_ICON_FILES,
    VIEWER_TOOLBAR_ACTIONS,
    VIEWER_TOOLBAR_GROUPS,
    colormap_lut,
)


pg.setConfigOptions(imageAxisOrder="row-major")


class _ToolbarScrollArea(QScrollArea):
    """Keep native toolbar sizing without imposing its width on the viewer."""

    resized = pyqtSignal()

    def sizeHint(self) -> QSize:
        content = self.widget().sizeHint()
        margins = self.contentsMargins()
        height = content.height() + margins.top() + margins.bottom()
        if self.widget().minimumSizeHint().width() > self.viewport().width():
            # Room for the scroll bar that a viewer narrower than the tools shows.
            height += self.horizontalScrollBar().sizeHint().height()
        return QSize(content.width(), height)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self.sizeHint().height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class _SplitDivider(pg.InfiniteLine):
    """Draggable divider that stays visible on any image and shows a resize cursor."""

    def paint(self, painter, *args):
        # A dark casing under the light line and grip keeps both visible on bright pixels.
        pen = self.currentPen
        self.currentPen = pg.mkPen(VIEWER_COLORS.label_backing[:3], width=pen.widthF() + 2)
        painter.save()
        super().paint(painter, *args)
        painter.restore()
        self.currentPen = pen
        super().paint(painter, *args)

    def setMouseHover(self, hover):
        # The cursor is set on the viewport only while hovering: an item cursor
        # would stay there afterwards and hide the viewer's own (Annotate) cursor.
        if hover != self.mouseHovering and self.scene() is not None:
            for view in self.scene().views():
                if hover:
                    view.viewport().setCursor(Qt.CursorShape.SplitHCursor)
                else:
                    view.viewport().unsetCursor()
        super().setMouseHover(hover)

    def itemChange(self, change, value):
        if change == self.GraphicsItemChange.ItemSceneChange and value is None:
            self.setMouseHover(False)
        return super().itemChange(change, value)


class _ReferenceLayer(pg.ImageItem):
    """The reference image drawn over the image shown: all of it for a fade, its left columns for a split.

    ``columns`` is None, or how many of its columns are drawn, counted from the left.
    """

    columns: int | None = None

    def paint(self, painter, *args):
        if self.columns is None or self.image is None:
            super().paint(painter, *args)
            return
        # The cut is given in image pixels, as the image is drawn: zoom, pan, the size of the
        # view and the scale of the screen place both alike, so it stays on its column.
        painter.save()
        painter.setClipRect(QRectF(0, 0, self.columns, self.image.shape[0]), Qt.ClipOperation.IntersectClip)
        # This side shows the reference alone: where it has no value to draw, the image under it
        # is not seen either.
        painter.fillRect(self.boundingRect(), self.getViewWidget().backgroundBrush())
        super().paint(painter, *args)
        painter.restore()


class _ColorBar(pg.HistogramLUTItem):
    """The color bar beside the image: its colors, the two limits to drag and the spread of values.

    pyqtgraph outlines the bar and joins the limits to its ends with heavy lines; here each limit
    is joined to its end of the bar by one thin line.
    """

    def paint(self, painter, *args):
        low, high = self.getLevels()
        middle = self.vb.viewRect().center().x()
        bar = self.gradient.mapRectToParent(self.gradient.gradRect.rect())
        pen = pg.mkPen(self.region.lines[0].pen)
        color = pen.color()
        color.setAlpha(120)
        pen.setColor(color)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(pen)
        painter.drawLine(self.vb.mapFromViewToItem(self, QPointF(middle, low)), bar.bottomLeft())
        painter.drawLine(self.vb.mapFromViewToItem(self, QPointF(middle, high)), bar.topLeft())


@dataclass(frozen=True)
class ImagePointerEvent:
    """Image-coordinate mouse event passed from the viewer to tab tools."""

    x: float
    y: float
    button: object
    modifiers: object
    inside_image: bool
    inside_canvas: bool


class ImageViewer(QWidget):
    """Display detector images using PyQtGraph while preserving SciView coordinates.

    Detector coordinates are ``x = array column`` and ``y = array row`` with the
    origin at the upper-left. For logarithmic display, non-positive and non-finite
    values are rendered at the lowest valid positive display level; the source
    image array is never modified.
    """

    cursor_moved = pyqtSignal(float, float, object)
    view_changed = pyqtSignal(object)
    levels_changed = pyqtSignal(float, float)
    colormap_changed = pyqtSignal(str)
    mouse_pressed = pyqtSignal(object)
    mouse_moved = pyqtSignal(object)
    mouse_released = pyqtSignal(object)
    mouse_double_clicked = pyqtSignal(object)
    interaction_mode_changed = pyqtSignal(str)
    overlay_visibility_changed = pyqtSignal()
    theme_changed = pyqtSignal()
    comparison_opacity_adjusted = pyqtSignal(int)

    _SUPPORTED_COLORMAPS = set(SUPPORTED_IMAGE_COLORMAPS) | set(ARTIST_IMAGE_COLORMAPS)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source_array: np.ndarray | None = None
        self._display_array: np.ndarray | None = None
        self._display_levels: tuple[float, float] | None = None
        self._levels: tuple[float | None, float | None] = (None, None)
        self._scale = "linear"
        self._colormap_name = SUPPORTED_IMAGE_COLORMAPS[0]
        self._colormap_applied = False
        self._overlays: dict[str, tuple[Any, str | None]] = {}
        self._interaction_locked = False
        self._pointer_captured = False
        self._updating_histogram = False
        self._title_text: str | None = None
        # Where the pointer is over the view, in the scene; None once it has left.
        self._cursor_scene_pos: QPointF | None = None
        self._comparison_reference_item: _ReferenceLayer | None = None
        self._comparison_reference_source: np.ndarray | None = None
        # The reference's log values with the floor they were made for, kept while it is drawn.
        self._reference_log: tuple[np.ndarray, float, np.ndarray] | None = None
        # The two images of a split joined at its cut, once a reader has asked for their values.
        self._split_composite: np.ndarray | None = None
        self._lut: np.ndarray | None = None
        self._auto_levels_handler: Callable[[], None] | None = None
        self._save_data: Callable[[], None] | None = None
        self._shown_title: tuple[str, str] | None = None

        self._graphics = pg.GraphicsLayoutWidget()
        self._graphics.setBackground(VIEWER_COLORS.background)
        self._plot_item = self._graphics.addPlot(row=0, col=0)
        self._plot_item.setAspectLocked(True, ratio=VIEWER_BEHAVIOR.aspect_ratio)
        self._plot_item.invertY(True)
        self._plot_item.setMenuEnabled(False)
        self._plot_item.showAxis("left")
        self._plot_item.showAxis("bottom")
        self._plot_item.setLabel("bottom", "x", units="px")
        self._plot_item.setLabel("left", "y", units="px")
        # Pixels are counted, not scaled to "kpx": a prefix that comes and goes with the range
        # changes the axis width, and a small aspect-locked view can then resize without end.
        for side in ("bottom", "left"):
            self._plot_item.getAxis(side).enableAutoSIPrefix(False)
        self._view_box = self._plot_item.getViewBox()
        self._view_box.setBackgroundColor(VIEWER_COLORS.background)
        self._view_box.setMouseMode(pg.ViewBox.PanMode)
        self._view_box.sigRangeChanged.connect(self._emit_view_changed)
        self._view_box.sigResized.connect(self._show_title)
        # The title is shortened to the image's column and asks for no width of its own: a long
        # name would otherwise widen the plot and push the color bar out of a narrow viewer.
        title_label = self._plot_item.titleLabel
        measure_title = title_label.updateMin

        def without_width() -> None:
            measure_title()
            title_label.setMinimumWidth(0)

        title_label.updateMin = without_width
        title_label.setPreferredWidth(0)

        self._image_item = pg.ImageItem(axisOrder="row-major")
        self._plot_item.addItem(self._image_item)
        self._image_item.setVisible(False)

        self._histogram = _ColorBar(image=self._image_item)
        self._histogram.setMinimumWidth(100)
        # The colors are chosen with Color, not by moving stops along the bar: the bar has no
        # stop markers and keeps no room for them.
        self._histogram.gradient.setMaxDim(self._histogram.gradient.rectSize + 2)
        self._histogram.sigLevelsChanged.connect(self._on_histogram_levels_changed)
        self._graphics.addItem(self._histogram, row=0, col=1)

        self._message_item = pg.TextItem(text="", color=VIEWER_COLORS.message, anchor=(0.5, 0.5))
        self._plot_item.addItem(self._message_item)
        self._message_item.setVisible(False)

        self._graphics.scene().sigMouseMoved.connect(self._on_scene_mouse_moved)
        self._graphics.viewport().installEventFilter(self)

        toolbar_actions = {action.key: action for action in VIEWER_TOOLBAR_ACTIONS}
        self._toolbar_buttons = {
            key: make_tool_button(toolbar_actions[key], load_toolbar_icon(key))
            for group in VIEWER_TOOLBAR_GROUPS
            for key in group.actions
        }
        self._pan_button = self._toolbar_buttons["pan"]
        self._zoom_button = self._toolbar_buttons["zoom"]
        self.beam_center_overlay_button = self._toolbar_buttons["beam_center"]
        self.mask_overlay_button = self._toolbar_buttons["mask"]
        self._fit_button = self._toolbar_buttons["fit"]
        self._auto_levels_button = self._toolbar_buttons["auto"]
        # What is taken from the view: Save data writes the numbers of a calculated image, and
        # Snapshot copies or saves a picture of the view.
        self.save_data_button = self._toolbar_buttons["save_data"]
        self._snapshot_button = self._toolbar_buttons["snapshot"]
        # Parented to the viewer: under the toolbar its transparent style would apply.
        self._snapshot_menu = QMenu(self)
        self._snapshot_menu.setToolTipsVisible(True)
        snapshot_handlers = {
            "copy": self.copy_rendered_view_to_clipboard,
            "save": self._choose_export_path,
        }
        self._snapshot_actions = {}
        for key in VIEWER_SNAPSHOT_ACTIONS:
            action = self._snapshot_menu.addAction(tr(toolbar_actions[key].label_id))
            action.setToolTip(tr(toolbar_actions[key].tooltip_id))
            action.triggered.connect(snapshot_handlers[key])
            self._snapshot_actions[key] = action
        self._palette_info_label = QLabel("")
        self._palette_info_label.setVisible(False)
        self._palette_info_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._palette_info_label.setStyleSheet("")
        self._pan_button.setCheckable(True)
        self._zoom_button.setCheckable(True)
        self.beam_center_overlay_button.setCheckable(True)
        self.mask_overlay_button.setCheckable(True)
        self._pan_button.setChecked(True)
        self._pan_button.clicked.connect(self._activate_pan_mode)
        self._zoom_button.clicked.connect(self._activate_zoom_mode)
        self._fit_button.clicked.connect(self.reset_view)
        self._auto_levels_button.clicked.connect(self._on_auto_levels_clicked)
        self.save_data_button.clicked.connect(lambda: self._save_data())
        self._snapshot_button.clicked.connect(self._show_snapshot_menu)
        self.beam_center_overlay_button.toggled.connect(self._emit_overlay_visibility_changed)
        self.mask_overlay_button.toggled.connect(self._emit_overlay_visibility_changed)

        self._toolbar = QWidget()
        self._toolbar.setObjectName("imageViewerToolbar")
        self._toolbar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._toolbar_layout = QGridLayout(self._toolbar)
        self._toolbar_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        self._toolbar_layout.setContentsMargins(*([AppStyle.LAYOUT['panel_margin']] * 4))
        self._toolbar_layout.setHorizontalSpacing(0)
        self._toolbar_layout.setVerticalSpacing(AppStyle.LAYOUT['toolbar_group_spacing'])
        # Each group of tools is one widget; _arrange_toolbar places them in one row or in two.
        self._toolbar_groups: dict[str, QWidget] = {}
        self._tool_cells: dict[str, QWidget] = {}
        for specification in VIEWER_TOOLBAR_GROUPS:
            group = QWidget(self._toolbar)
            group_layout = QHBoxLayout(group)
            group_layout.setContentsMargins(0, 0, 0, 0)
            group_layout.setSpacing(AppStyle.LAYOUT['toolbar_spacing'])
            for key in specification.actions:
                cell = make_labeled_tool_cell(tr(toolbar_actions[key].label_id), self._toolbar_buttons[key])
                group_layout.addWidget(cell, 0, Qt.AlignmentFlag.AlignTop)
                self._tool_cells[key] = cell
            self._toolbar_groups[specification.key] = group
        self._toolbar_groups["overlays"].setVisible(False)
        self._tool_cells["save_data"].setVisible(False)
        self._palette_info_label.setParent(self._toolbar)
        self._toolbar_rows: list[list[QWidget]] | None = None
        self._toolbar_scrolls = False

        self._toolbar_scroll = _ToolbarScrollArea()
        self._toolbar_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._toolbar_scroll.setWidgetResizable(True)
        self._toolbar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._toolbar_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._toolbar_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._toolbar_scroll.setWidget(self._toolbar)
        self._toolbar_scroll.resized.connect(self._arrange_toolbar)
        self._toolbar.installEventFilter(self)
        self._arrange_toolbar()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self._graphics)
        layout.addWidget(self._toolbar_scroll)

        self.refresh_theme()
        self.set_colormap(self._colormap_name)

    @property
    def source_array(self) -> np.ndarray | None:
        """The values of the image on view. A split is drawn as two images; here they are one
        array, the reference's columns left of the cut and the shown image's from it on, joined
        when a reader asks and kept until the cut moves."""
        columns = self.split_columns
        if columns is None:
            return self._source_array
        if self._split_composite is None:
            joined = np.array(self._comparison_reference_source, copy=True)
            joined[:, columns:] = self._source_array[:, columns:]
            self._split_composite = joined
        return self._split_composite

    @property
    def image_shape(self) -> tuple[int, ...] | None:
        """The shape of ``source_array``, for a caller that reads no values: it joins no split."""
        return None if self._source_array is None else self._source_array.shape

    @property
    def split_columns(self) -> int | None:
        """How many columns of the reference a split draws, left of the image shown; None with no split."""
        layer = self._comparison_reference_item
        return None if layer is None else layer.columns

    @property
    def display_array(self) -> np.ndarray | None:
        return self._display_array

    @property
    def display_levels(self) -> tuple[float, float] | None:
        return self._display_levels

    def set_image(self, image: Any, *, preserve_view: bool = True) -> None:
        # A reference drawn over the last image is most often drawn over this one too, as
        # frames play against it: its log values stay for that, and go with the next image if not.
        reference_log = self._reference_log if self._comparison_reference_item is not None else None
        self.clear_comparison_overlay()
        self._reference_log = reference_log
        array, is_valid, error_msg = validate_and_prepare_image_array(image, use_converter=True)
        if not is_valid:
            self.clear_image(error_msg)
            return

        old_shape = self._source_array.shape if self._source_array is not None else None
        old_range = self.get_view_range() if preserve_view and old_shape == array.shape else None
        self._source_array = array
        self._message_item.setVisible(False)
        self._image_item.setVisible(True)
        self._refresh_display_image()

        if old_range is not None:
            self.set_view_range(old_range)
        else:
            self.reset_view()

    def set_color_image(self, image: Any, *, preserve_view: bool = True) -> None:
        self.clear_comparison_overlay()
        array = np.asarray(image)
        if array.ndim != 3 or array.shape[2] not in (3, 4):
            self.clear_image(tr('viewer.color_image_must_be_rgb_or'))
            return

        old_shape = self._source_array.shape if self._source_array is not None else None
        old_range = self.get_view_range() if preserve_view and old_shape == array.shape[:2] else None
        if array.dtype != np.ubyte:
            if np.issubdtype(array.dtype, np.floating) and np.nanmax(array) <= 1.0:
                array = np.clip(array, 0.0, 1.0) * 255.0
            array = np.clip(array, 0, 255).astype(np.ubyte)

        self._source_array = array
        self._display_array = array
        self._display_levels = None
        self._message_item.setVisible(False)
        self._image_item.setLookupTable(None)
        self._colormap_applied = False
        self._image_item.setVisible(True)
        self._image_item.setImage(array, autoLevels=False)

        if old_range is not None:
            self.set_view_range(old_range)
        else:
            self.reset_view()

    def clear_image(self, message: str | None = None) -> None:
        self.clear_comparison_overlay()
        self._source_array = None
        self._display_array = None
        self._display_levels = None
        self._image_item.clear()
        self._image_item.setVisible(False)
        self._message_item.setText(message or "")
        self._message_item.setPos(0.5, 0.5)
        self._message_item.setVisible(bool(message))
        self.set_title("")

    def set_levels(self, vmin: float | None, vmax: float | None) -> None:
        levels = (self._finite_or_none(vmin), self._finite_or_none(vmax))
        if levels == self._levels:
            return
        self._levels = levels
        self._refresh_display_image(preserve_view=True)

    def auto_levels(self) -> tuple[float, float] | None:
        """Set robust color limits from the current 2D source image."""
        if self._source_array is None or self._source_array.ndim != 2:
            return None

        # Of a split, the values on view: both images, each on its side of the cut.
        levels = self.auto_levels_for_array(self.source_array, self._scale)
        if levels is None:
            return None
        vmin, vmax = levels

        self._levels = (vmin, vmax)
        self._refresh_display_image(preserve_view=True)
        self.levels_changed.emit(vmin, vmax)
        return vmin, vmax

    def apply_next_artist_palette(self) -> str | None:
        """Apply a random hidden artist palette and return its colormap key."""
        if not ARTIST_IMAGE_PALETTES:
            return None

        candidates = [palette for palette in ARTIST_IMAGE_PALETTES if palette.key != self._colormap_name]
        palette = random.choice(candidates or list(ARTIST_IMAGE_PALETTES))
        self.set_colormap(palette.key)
        self.colormap_changed.emit(palette.key)
        return palette.key

    def set_colormap(self, name: str) -> None:
        if name not in self._SUPPORTED_COLORMAPS:
            raise ValueError(f"Unsupported colormap: {name}")
        if name == self._colormap_name and self._colormap_applied:
            return
        self._colormap_name = name
        lut = self.colormap_lut(name)
        self._lut = lut
        self._image_item.setLookupTable(lut)
        self._colormap_applied = True
        self._update_palette_info_label(name)
        try:
            self._histogram.gradient.setColorMap(pg.ColorMap(np.linspace(0.0, 1.0, lut.shape[0]), lut))
        except Exception:
            pass
        if self._comparison_reference_item is not None:
            # The colors of the image under it, which the color bar has now given that image.
            self._comparison_reference_item.setLookupTable(self._image_item.lut)
        self._histogram.gradient.showTicks(False)

    def set_scale(self, scale: str) -> None:
        if scale not in SUPPORTED_IMAGE_SCALES:
            raise ValueError(f"Unsupported image scale: {scale}")
        if scale == self._scale:
            return
        self._scale = scale
        self._refresh_display_image(preserve_view=True)

    def set_title(self, title: str) -> None:
        self._title_text = title
        self._show_title()

    def _show_title(self) -> None:
        """Write the title, shortened to the width of the image's column."""
        if self._title_text is None:
            return
        title_label = self._plot_item.titleLabel
        text = title_label.item
        title_width = max(60, int(self._view_box.width() - 2 * text.document().documentMargin()))
        metrics = QFontMetrics(text.font())
        display_title = "<br>".join(
            html.escape(metrics.elidedText(line, Qt.TextElideMode.ElideMiddle, title_width))
            for line in self._title_text.splitlines()
        )
        color = AppStyle.theme_colors()["text"].name()
        if (display_title, color) == self._shown_title:
            return
        self._shown_title = (display_title, color)
        self._plot_item.setTitle(display_title, color=color)
        # pyqtgraph fixes the title row at 30 px; grow it for multi-row titles.
        title_height = max(30, int(np.ceil(text.boundingRect().height())))
        title_label.setMaximumHeight(title_height)
        self._plot_item.layout.setRowFixedHeight(0, title_height)

    @staticmethod
    def auto_levels_for_array(
        image: Any,
        scale: str = "linear",
    ) -> tuple[float, float] | None:
        """Return robust display limits for a finite numeric image."""
        array = np.asarray(image, dtype=float)
        valid = np.isfinite(array)
        if scale == "log":
            valid &= array > 0
        elif scale != "linear":
            raise ValueError(f"Unsupported image scale: {scale}")
        values = array[valid]
        if values.size == 0:
            return None
        low_pct, high_pct = VIEWER_BEHAVIOR.auto_level_percentiles
        vmin, vmax = (float(value) for value in np.percentile(values, [low_pct, high_pct]))
        if vmax <= vmin:
            vmin = float(np.min(values))
            vmax = float(np.max(values))
        if vmax <= vmin:
            delta = max(abs(vmin) * 0.01, 1.0)
            vmin -= delta
            vmax += delta
        return vmin, vmax

    def set_comparison_overlay(self, reference: Any, opacity: float = 1.0, *, columns: int | None = None) -> None:
        """Draw the pinned image over the active image with the same color mapping.

        ``columns`` makes it a split: only that many of the reference's columns are drawn, from
        the left, and ``source_array`` is the two images joined there.
        """
        reference_array = np.asarray(reference)
        if reference_array.ndim != 2:
            raise ValueError("Comparison overlay images must be two-dimensional.")
        if not 0.0 <= opacity <= 1.0:
            raise ValueError("Comparison opacity must be between 0 and 1.")
        if self._source_array is None or reference_array.shape != self._source_array.shape:
            raise ValueError("Overlay images must have matching shapes.")
        if columns is not None and not 0 <= columns <= reference_array.shape[1]:
            raise ValueError("A split is cut at a column of the image.")

        item = self._comparison_reference_item
        if item is None:
            item = _ReferenceLayer(axisOrder="row-major")
            item.setZValue(2)
            self._plot_item.addItem(item)
            self._comparison_reference_item = item
        self._comparison_reference_source = reference_array
        item.columns = columns
        self._split_composite = None
        # The same lookup as the image under it, so a value has one color in both.
        item.setLookupTable(self._image_item.lut)
        item.setOpacity(float(opacity))
        item.setVisible(True)
        self._refresh_comparison_reference()

    def set_split_columns(self, columns: int) -> None:
        """Move the cut of the split on view. Both images are drawn already: the view is painted
        again, and nothing is calculated until a reader asks for the joined values."""
        layer = self._comparison_reference_item
        if layer is None or layer.columns is None:
            raise ValueError("No split is on view.")
        if not 0 <= columns <= self._source_array.shape[1]:
            raise ValueError("A split is cut at a column of the image.")
        if columns == layer.columns:
            return
        layer.columns = int(columns)
        self._split_composite = None
        layer.update()
        # The pointer that drags the divider is on a pixel that may have changed sides.
        self.report_cursor()

    def clear_comparison_overlay(self) -> None:
        """Remove the pinned-image layer, if present, and what was kept for it."""
        if self._comparison_reference_item is not None:
            self._plot_item.removeItem(self._comparison_reference_item)
            self._comparison_reference_item = None
        self._comparison_reference_source = None
        self._reference_log = None
        self._split_composite = None

    def set_comparison_reference_opacity(self, opacity: float) -> None:
        if not 0.0 <= opacity <= 1.0:
            raise ValueError("Comparison opacity must be between 0 and 1.")
        if self._comparison_reference_item is not None:
            self._comparison_reference_item.setOpacity(float(opacity))

    def _refresh_comparison_reference(self) -> None:
        item = self._comparison_reference_item
        reference = self._comparison_reference_source
        if item is None or reference is None:
            return
        levels = self._display_levels
        if self._scale == "log" and levels is not None:
            # Drawn with the limits of the image under it: what a log scale cannot show lies at
            # their floor in both. The values stay while the reference and the floor do.
            kept = self._reference_log
            if kept is None or kept[0] is not reference or kept[1] != levels[0]:
                display = np.full(reference.shape, levels[0], dtype=float)
                np.log10(reference, out=display, where=np.isfinite(reference) & (reference > 0))
                kept = self._reference_log = (reference, levels[0], display)
            display = kept[2]
        else:
            self._reference_log = None
            # In a log scale: the image under it has no value to show, and so no limits to share.
            display = self._log_display_image(reference, *self._levels)[0] if self._scale == "log" else reference
        image_kwargs: dict[str, Any] = {"autoLevels": levels is None}
        if levels is not None:
            image_kwargs["levels"] = levels
        item.setImage(display, **image_kwargs)
        self._show_split_histogram()

    def _show_split_histogram(self) -> None:
        """Show beside a split the spread of the values on view, those of both images.

        pyqtgraph draws the spread of the image shown alone. The same sample of rows and columns
        is taken here from the two images, each on its side of the cut, and counted by pyqtgraph.
        """
        layer = self._comparison_reference_item
        if layer is None or layer.columns is None or layer.image is None or self._display_array is None:
            return
        height, width = self._display_array.shape
        # pyqtgraph counts about 200 rows and 200 columns of an image.
        rows, columns = (max(1, int(np.ceil(size / 200))) for size in (height, width))
        shown_image = self._display_array[::rows, ::columns]
        sample = np.array(layer.image[::rows, ::columns], dtype=np.result_type(layer.image, shown_image))
        shown = np.arange(0, width, columns) >= layer.columns
        sample[:, shown] = shown_image[:, shown]
        spread = pg.ImageItem(sample, axisOrder="row-major").getHistogram(step=1)
        if spread[0] is not None:
            self._histogram.plot.setData(*spread)

    def set_auto_levels_handler(self, handler: Callable[[], None] | None) -> None:
        """Let the owning view replace Auto while it shows derived data."""
        self._auto_levels_handler = handler

    def set_interaction_locked(self, locked: bool, *, navigation_enabled: bool = False) -> None:
        """Lock pan/zoom handling while preserving pointer signals for tools."""
        self._interaction_locked = bool(locked)
        if not locked:
            self._release_pointer_capture()
        self._view_box.setMouseEnabled(x=not locked, y=not locked)
        self._pan_button.setEnabled(not locked or navigation_enabled)
        self._zoom_button.setEnabled(not locked or navigation_enabled)
        if locked:
            self._pan_button.setChecked(False)
            self._zoom_button.setChecked(False)
        elif self._view_box.state.get("mouseMode") == pg.ViewBox.RectMode:
            self._zoom_button.setChecked(True)
        else:
            self._pan_button.setChecked(True)

    def toolbar_icon(self, action: str) -> QIcon:
        """Return the current themed icon for a viewer toolbar action."""
        if action not in VIEWER_TOOL_ICON_FILES:
            raise ValueError(f"Unsupported viewer toolbar action: {action}")
        return load_toolbar_icon(action)

    def set_annotation_tool(self, button: QToolButton, tools: QWidget) -> None:
        """Place Annotate beside navigation and its contextual strip above the toolbar."""
        cell = make_labeled_tool_cell(tr("viewer.annotate.label"), button)
        self._toolbar_groups["navigation"].layout().addWidget(cell, 0, Qt.AlignmentFlag.AlignTop)
        self.layout().insertWidget(self.layout().indexOf(self._toolbar_scroll), tools)
        self._arrange_toolbar()

    def image_to_widget(self, point: QPointF) -> QPointF:
        """Map an image position to this widget for contextual editors."""
        scene_point = self._view_box.mapViewToScene(point)
        viewport_point = self._graphics.mapFromScene(scene_point)
        return QPointF(self._graphics.viewport().mapTo(self, viewport_point))

    def enable_overlay_tools(self) -> None:
        """Show the beam-center and mask toolbar controls."""
        self._toolbar_groups["overlays"].setVisible(True)
        self._arrange_toolbar()

    def offer_data_save(self, save: Callable[[], None] | None) -> None:
        """Show Save data in the toolbar while the image is calculated data that ``save`` writes.

        A view that offers it keeps its place in the toolbar, so no tool moves as it comes and goes.
        """
        self._save_data = save
        cell = self._tool_cells["save_data"]
        policy = cell.sizePolicy()
        if policy.retainSizeWhenHidden() and cell.isHidden() == (save is None):
            # Offered, or not, as before: every image shown asks again, and the toolbar stays as it is.
            return
        policy.setRetainSizeWhenHidden(True)
        cell.setSizePolicy(policy)
        cell.setVisible(save is not None)
        self._arrange_toolbar()

    def set_display_controls(self, controls: QWidget) -> None:
        """Place the tab's color controls at the head of the display group, before Auto."""
        self._toolbar_groups["display"].layout().insertWidget(0, controls, 0, Qt.AlignmentFlag.AlignVCenter)
        self._arrange_toolbar()

    def _fit_tool_buttons(self) -> None:
        """Give each captioned tool the size AppStyle sets for a caption as tall as these are laid out."""
        caption = self._tool_cells["auto"].findChild(QLabel)
        size = AppStyle.viewer_toolbar_button_size(caption.sizeHint().height())
        icon_size = AppStyle.viewer_toolbar_icon_size(size.width())
        for button in self._toolbar.findChildren(QToolButton):
            if not button.property("sciview_viewer_tool_button"):
                continue
            if button.maximumSize() != size:
                button.setFixedSize(size)
            if button.iconSize() != icon_size:
                button.setIconSize(icon_size)

    def _arrange_toolbar(self) -> None:
        """Place the groups of tools in one row; in a viewer too narrow for that, in two.

        The display controls take the second row, so every tool keeps its caption and stays in
        view. Only a viewer narrower than the wider of the two rows scrolls the toolbar.
        """
        self._fit_tool_buttons()
        layout = self._toolbar_layout
        groups = [group for group in self._toolbar_groups.values() if not group.isHidden()]
        gap = AppStyle.LAYOUT['toolbar_group_spacing']
        margins = layout.contentsMargins()
        available = self._toolbar_scroll.viewport().width()
        one_row = (
            margins.left() + margins.right() + gap * (len(groups) - 1)
            + sum(group.minimumSizeHint().width() for group in groups)
        )
        display = self._toolbar_groups["display"]
        rows = [groups] if one_row <= available else [[group for group in groups if group is not display], [display]]
        if rows != self._toolbar_rows:
            self._toolbar_rows = rows
            while layout.count():
                layout.takeAt(0)
            for column in range(layout.columnCount()):
                layout.setColumnMinimumWidth(column, 0)
                layout.setColumnStretch(column, 0)
            for index, group in enumerate(rows[0]):
                if index:
                    # The space between two groups takes what the row has to spare.
                    layout.setColumnMinimumWidth(2 * index - 1, gap)
                    layout.setColumnStretch(2 * index - 1, 1)
                layout.addWidget(group, 0, 2 * index)
            last = 2 * len(rows[0]) - 1
            layout.addWidget(self._palette_info_label, 0, last)
            if len(rows) > 1:
                layout.addWidget(display, 1, 0, 1, last + 1, Qt.AlignmentFlag.AlignLeft)
            self._toolbar_scroll.updateGeometry()
        scrolls = self._toolbar.minimumSizeHint().width() > available
        if scrolls != self._toolbar_scrolls:
            self._toolbar_scrolls = scrolls
            self._toolbar_scroll.updateGeometry()

    def activate_navigation_mode(self, mode: str) -> None:
        """Unlock drawing input and select a supported viewer navigation mode."""
        activators = {
            "pan": self._activate_pan_mode,
            "zoom": self._activate_zoom_mode,
        }
        if mode not in activators:
            raise ValueError(f"Unsupported navigation mode: {mode}")
        self.set_interaction_locked(False)
        activators[mode]()

    def _on_auto_levels_clicked(self) -> None:
        if self._auto_levels_handler is not None:
            self._auto_levels_handler()
            return
        if QApplication.keyboardModifiers() & Qt.KeyboardModifier.AltModifier:
            self.apply_next_artist_palette()
        self.auto_levels()

    def _emit_overlay_visibility_changed(self, _checked: bool) -> None:
        self.overlay_visibility_changed.emit()

    def _show_snapshot_menu(self) -> None:
        """Open the menu above its button, clear of the toolbar."""
        origin = QPoint(0, -self._snapshot_menu.sizeHint().height())
        self._snapshot_menu.popup(self._snapshot_button.mapToGlobal(origin))

    def _capture_pointer(self) -> None:
        if self._pointer_captured:
            return
        self._graphics.viewport().grabMouse()
        self._pointer_captured = True

    def _release_pointer_capture(self) -> None:
        if not self._pointer_captured:
            return
        self._graphics.viewport().releaseMouse()
        self._pointer_captured = False

    def _update_palette_info_label(self, name: str) -> None:
        palette = ARTIST_IMAGE_COLORMAPS.get(name)
        if palette is None:
            self._palette_info_label.clear()
            self._palette_info_label.setVisible(False)
            return

        text = f"{palette.artist} - {palette.artwork}"
        self._palette_info_label.setText(text)
        self._palette_info_label.setToolTip(tr('viewer.palette_source_text', palette_source=palette.source, text=text))
        self._palette_info_label.setVisible(True)

    def reset_view(self) -> None:
        if self._source_array is None:
            self._view_box.autoRange(padding=0.0)
            return
        height, width = self._source_array.shape[:2]
        self._view_box.setRange(xRange=(0, width), yRange=(0, height), padding=0.0)

    def get_view_range(self) -> tuple[tuple[float, float], tuple[float, float]]:
        x_range, y_range = self._view_box.viewRange()
        return (tuple(float(value) for value in x_range), tuple(float(value) for value in y_range))

    def set_view_range(self, view_range: object) -> None:
        x_range, y_range = view_range  # type: ignore[misc]
        self._view_box.setRange(xRange=x_range, yRange=y_range, padding=0.0)

    def _pixel_at(self, x: float, y: float) -> tuple[int, int] | None:
        """The row and column of the image pixel that holds a point of the view; None outside the image."""
        if self._source_array is None or not (np.isfinite(x) and np.isfinite(y)):
            return None
        # Pixel n spans n to n + 1. Rounded down, so a point just outside the image is in no pixel.
        row, column = math.floor(y), math.floor(x)
        height, width = self._source_array.shape[:2]
        return (row, column) if 0 <= column < width and 0 <= row < height else None

    def get_raw_value_at(self, x: float, y: float) -> object | None:
        """The value, as the image holds it, of the pixel drawn at a point of the view.

        In a split it is read from the image on that side of the cut. A fade draws two images at
        every point: this is the one shown under the reference, and ``get_comparison_values_at``
        gives both.
        """
        pixel = self._pixel_at(x, y)
        if pixel is None:
            return None
        columns = self.split_columns
        if columns is not None and pixel[1] < columns:
            return self._comparison_reference_source[pixel]
        return self._source_array[pixel]

    def get_comparison_values_at(self, x: float, y: float) -> tuple[object | None, object | None] | None:
        """The values at a point of the two images of a comparison: the reference's, then the shown image's.

        A fade has both on view. A split has one of them there, and the other is None. None when
        no reference is drawn, or outside the image.
        """
        pixel = self._pixel_at(x, y)
        reference = self._comparison_reference_source
        if pixel is None or reference is None:
            return None
        columns = self.split_columns
        if columns is None:
            return reference[pixel], self._source_array[pixel]
        return (reference[pixel], None) if pixel[1] < columns else (None, self._source_array[pixel])

    def set_overlay_item(self, overlay_id: str, item: Any, *, group: str | None = None, visible: bool = True, ignore_bounds: bool = False) -> None:
        self.remove_overlay(overlay_id)
        self._plot_item.addItem(item, ignoreBounds=ignore_bounds)
        item.setVisible(visible)
        self._overlays[overlay_id] = (item, group)

    def add_points(
        self,
        overlay_id: str,
        x: list[float] | tuple[float, ...] | np.ndarray,
        y: list[float] | tuple[float, ...] | np.ndarray,
        *,
        group: str | None = None,
        color: str = VIEWER_COLORS.default_point,
        size: float = VIEWER_BEHAVIOR.default_point_size,
        symbol: str = "o",
        pen: str | None = None,
    ) -> Any:
        item = pg.ScatterPlotItem(
            x=np.asarray(x, dtype=float),
            y=np.asarray(y, dtype=float),
            pen=pg.mkPen(pen or color, width=1.5),
            brush=pg.mkBrush(color),
            size=size,
            symbol=symbol,
        )
        item.setZValue(20)
        self.set_overlay_item(overlay_id, item, group=group)
        return item

    def add_circle(
        self,
        overlay_id: str,
        center_x: float,
        center_y: float,
        radius: float,
        *,
        group: str | None = None,
        color: str = VIEWER_COLORS.default_circle,
        width: float = VIEWER_BEHAVIOR.default_line_width,
        points: int = VIEWER_BEHAVIOR.circle_sample_points,
    ) -> Any:
        theta = np.linspace(0.0, 2.0 * np.pi, points)
        x = float(center_x) + float(radius) * np.cos(theta)
        y = float(center_y) + float(radius) * np.sin(theta)
        item = pg.PlotDataItem(x, y, pen=pg.mkPen(color, width=width))
        item.setZValue(15)
        self.set_overlay_item(overlay_id, item, group=group)
        return item

    def add_polyline(
        self,
        overlay_id: str,
        x: list[float] | tuple[float, ...] | np.ndarray,
        y: list[float] | tuple[float, ...] | np.ndarray,
        *,
        group: str | None = None,
        color: str = VIEWER_COLORS.default_line,
        width: float = VIEWER_BEHAVIOR.default_line_width,
    ) -> Any:
        item = pg.PlotDataItem(np.asarray(x, dtype=float), np.asarray(y, dtype=float), pen=pg.mkPen(color, width=width))
        item.setZValue(15)
        self.set_overlay_item(overlay_id, item, group=group)
        return item

    def add_text(
        self,
        overlay_id: str,
        x: float,
        y: float,
        text: str,
        *,
        group: str | None = None,
        color: str = VIEWER_COLORS.default_line,
        anchor: tuple[float, float] = (0.5, 0.5),
        fill: Any = None,
    ) -> Any:
        item = pg.TextItem(text=text, color=color, anchor=anchor, fill=fill)
        item.setPos(float(x), float(y))
        item.setZValue(25)
        self.set_overlay_item(overlay_id, item, group=group)
        return item

    def set_icon_overlay(
        self,
        overlay_id: str,
        x: float,
        y: float,
        icon: QIcon,
        size: QSize,
        tooltip: str,
        *,
        group: str | None = None,
        anchor: tuple[float, float] = (0.5, 0.5),
    ) -> Any:
        """Create or update an icon overlay without replacing its scene item.

        The icon keeps ``size`` on screen at any zoom. It is drawn light on a dark backing, as
        overlay text is, so it shows on any image in either theme.
        """
        ratio = self._graphics.devicePixelRatioF()
        glyph = icon.pixmap(size, ratio)
        painter = QPainter(glyph)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(glyph.rect(), QColor(VIEWER_COLORS.default_line))
        painter.end()
        margin = 2
        backing = size + QSize(2 * margin, 2 * margin)
        pixmap = QPixmap(backing * ratio)
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(QColor(*VIEWER_COLORS.label_backing))
        painter = QPainter(pixmap)
        painter.drawPixmap(margin, margin, glyph)
        painter.end()

        existing = self._overlays.get(overlay_id)
        if existing is not None and isinstance(existing[0], QGraphicsPixmapItem):
            item = existing[0]
        else:
            item = QGraphicsPixmapItem()
            item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            item.setZValue(25)
            self.set_overlay_item(overlay_id, item, group=group, ignore_bounds=True)
        item.setPixmap(pixmap)
        item.setOffset(-anchor[0] * backing.width(), -anchor[1] * backing.height())
        item.setToolTip(tooltip)
        item.setPos(float(x), float(y))
        return item

    def set_vertical_divider(
        self,
        overlay_id: str,
        x: float,
        on_position_changed: Any,
        *,
        group: str | None = None,
        color: str = VIEWER_COLORS.default_line,
    ) -> Any:
        """Create or reposition a draggable image-coordinate divider."""
        existing = self._overlays.get(overlay_id)
        if existing is not None and isinstance(existing[0], pg.InfiniteLine):
            line = existing[0]
            line.blockSignals(True)
            line.setValue(float(x))
            line.blockSignals(False)
            return line

        line = _SplitDivider(
            pos=float(x),
            angle=90,
            movable=True,
            bounds=(0.0, float(self._source_array.shape[1]) if self._source_array is not None else 0.0),
            pen=pg.mkPen(color, width=2),
            hoverPen=pg.mkPen(color, width=3),
        )
        line.setZValue(30)
        # The grip shows that the divider itself is dragged.
        line.addMarker('<|>', position=0.5, size=VIEWER_BEHAVIOR.divider_grip_size)
        line.sigPositionChanged.connect(
            lambda changed_line: on_position_changed(float(changed_line.value()))
        )
        # A drag only repaints the two images of a split; the spread of their values follows when it ends.
        line.sigPositionChangeFinished.connect(lambda _line: self._show_split_histogram())
        self.set_overlay_item(
            overlay_id,
            line,
            group=group,
            ignore_bounds=True,
        )
        return line

    def add_crosshair(
        self,
        overlay_id: str,
        center_x: float,
        center_y: float,
        *,
        group: str | None = None,
        color: str = VIEWER_COLORS.default_crosshair,
        width: float = 1.0,
    ) -> tuple[Any, Any, Any]:
        if self._source_array is None:
            return ()
        height, width_px = self._source_array.shape[:2]
        horizontal = pg.PlotDataItem([0, width_px], [center_y, center_y], pen=pg.mkPen(color, width=width))
        vertical = pg.PlotDataItem([center_x, center_x], [0, height], pen=pg.mkPen(color, width=width))
        center = pg.PlotDataItem(
            [center_x - 3, center_x + 3, np.nan, center_x, center_x],
            [center_y, center_y, np.nan, center_y - 3, center_y + 3],
            pen=pg.mkPen(color, width=2.0),
        )
        for suffix, item in (("h", horizontal), ("v", vertical), ("center", center)):
            item.setZValue(15)
            self.set_overlay_item(f"{overlay_id}:{suffix}", item, group=group)
        return horizontal, vertical, center

    def add_mask_overlay(
        self,
        overlay_id: str,
        mask: np.ndarray,
        *,
        group: str | None = None,
        color: str = VIEWER_COLORS.default_mask,
        alpha: float = 0.5,
    ) -> Any:
        rgba = self._rgba_mask(mask, color, alpha)
        existing = self._overlays.get(overlay_id)
        if existing is not None and isinstance(existing[0], pg.ImageItem):
            existing[0].setImage(rgba, autoLevels=False)
            existing[0].setVisible(True)
            return existing[0]

        item = pg.ImageItem(rgba, axisOrder="row-major")
        item.setZValue(5)
        self.set_overlay_item(overlay_id, item, group=group)
        return item

    def set_overlay_visible(self, overlay_id: str, visible: bool) -> None:
        item = self._overlays[overlay_id][0]
        item.setVisible(visible)

    def remove_overlay(self, overlay_id: str) -> None:
        overlay = self._overlays.pop(overlay_id, None)
        if overlay is not None:
            self._plot_item.removeItem(overlay[0])

    def clear_overlays(self, group: str | None = None) -> None:
        overlay_ids = [
            overlay_id
            for overlay_id, (_, overlay_group) in self._overlays.items()
            if group is None or overlay_group == group
        ]
        for overlay_id in overlay_ids:
            self.remove_overlay(overlay_id)

    def export_rendered_view(self, path: str | Path) -> None:
        export_plot_view(self._plot_item, path)

    def copy_rendered_view_to_clipboard(self) -> bool:
        pixmap = self._graphics.grab()
        if pixmap.isNull():
            return False
        QApplication.clipboard().setPixmap(pixmap)
        return True

    def eventFilter(self, watched: object, event: QEvent) -> bool:
        if event.type() == QEvent.Type.LayoutRequest and watched is self._toolbar:
            # A tool shown or hidden, or text at another size, changes what the tools and one row need.
            self._arrange_toolbar()
        if event.type() == QEvent.Type.Leave and watched is self._graphics.viewport():
            self._cursor_scene_pos = None
        if (
            watched is self._graphics.viewport()
            and event.type() == QEvent.Type.Wheel
            and event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            pointer = self._pointer_event_from_viewport_pos(
                event.position().toPoint(), Qt.MouseButton.NoButton, event.modifiers()
            )
            if pointer.inside_image:
                self.comparison_opacity_adjusted.emit(event.angleDelta().y())
                event.accept()
                return True
        if watched is self._graphics.viewport() and event.type() in {
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseMove,
            QEvent.Type.MouseButtonRelease,
        }:
            pointer_event = self._pointer_event_from_viewport_pos(event.position().toPoint(), event.button(), event.modifiers())
            if event.type() == QEvent.Type.MouseButtonDblClick:
                self.mouse_double_clicked.emit(pointer_event)
            elif event.type() == QEvent.Type.MouseButtonPress:
                if self._interaction_locked:
                    self._capture_pointer()
                self.mouse_pressed.emit(pointer_event)
            elif event.type() == QEvent.Type.MouseMove:
                self.mouse_moved.emit(pointer_event)
            elif event.type() == QEvent.Type.MouseButtonRelease:
                self.mouse_released.emit(pointer_event)
                self._release_pointer_capture()
            if self._interaction_locked:
                return True
        if watched is self._graphics.viewport() and event.type() == QEvent.Type.Wheel and self._interaction_locked:
            return True
        return super().eventFilter(watched, event)

    def _refresh_display_image(self, *, preserve_view: bool = False) -> None:
        if self._source_array is None:
            return
        old_range = self.get_view_range() if preserve_view else None
        if self._scale == "log":
            self._display_array, self._display_levels = self._log_display_image(self._source_array, *self._levels)
        else:
            self._display_array = self._source_array
            self._display_levels = self._linear_levels(*self._levels)

        image_kwargs: dict[str, Any] = {"autoLevels": self._display_levels is None}
        if self._display_levels is not None:
            image_kwargs["levels"] = self._display_levels
        self._image_item.setImage(self._display_array, **image_kwargs)
        if self._display_levels is not None:
            self._updating_histogram = True
            try:
                self._histogram.setLevels(*self._display_levels)
            finally:
                self._updating_histogram = False
        self._refresh_comparison_reference()
        if old_range is not None:
            self.set_view_range(old_range)

    def _on_histogram_levels_changed(self) -> None:
        if self._updating_histogram:
            return
        try:
            display_min, display_max = self._histogram.getLevels()
        except Exception:
            return
        if not (np.isfinite(display_min) and np.isfinite(display_max) and display_max > display_min):
            return

        if self._scale == "log":
            raw_min = float(10.0**display_min)
            raw_max = float(10.0**display_max)
        else:
            raw_min = float(display_min)
            raw_max = float(display_max)
        self._levels = (raw_min, raw_max)
        self._display_levels = (float(display_min), float(display_max))
        if self._comparison_reference_item is not None:
            self._comparison_reference_item.setLevels(self._display_levels)
        self.levels_changed.emit(raw_min, raw_max)

    def _pointer_event_from_viewport_pos(self, pos: QPointF, button: object, modifiers: object) -> ImagePointerEvent:
        scene_pos = self._graphics.mapToScene(pos)
        view_pos = self._view_box.mapSceneToView(scene_pos)
        x = float(view_pos.x())
        y = float(view_pos.y())
        return ImagePointerEvent(
            x=x,
            y=y,
            button=button,
            modifiers=modifiers,
            inside_image=self._is_inside_image(x, y),
            inside_canvas=self._view_box.sceneBoundingRect().contains(scene_pos),
        )

    def _on_scene_mouse_moved(self, scene_pos: QPointF) -> None:
        self._cursor_scene_pos = scene_pos
        self.report_cursor()

    def report_cursor(self) -> None:
        """Say what is under the pointer, as it moves and when what is drawn under it changes."""
        if self._source_array is None or self._cursor_scene_pos is None:
            return
        view_pos = self._view_box.mapSceneToView(self._cursor_scene_pos)
        x = float(view_pos.x())
        y = float(view_pos.y())
        value = self.get_raw_value_at(x, y)
        self.cursor_moved.emit(x, y, value)

    def _emit_view_changed(self, *_args: object) -> None:
        self.view_changed.emit(self.get_view_range())

    def _is_inside_image(self, x: float, y: float) -> bool:
        if self._source_array is None or not (np.isfinite(x) and np.isfinite(y)):
            return False
        height, width = self._source_array.shape[:2]
        return 0 <= x < width and 0 <= y < height

    def _activate_pan_mode(self) -> None:
        self._view_box.setMouseMode(pg.ViewBox.PanMode)
        self._pan_button.setChecked(True)
        self._zoom_button.setChecked(False)
        self.interaction_mode_changed.emit("pan")

    def _activate_zoom_mode(self) -> None:
        self._view_box.setMouseMode(pg.ViewBox.RectMode)
        self._pan_button.setChecked(False)
        self._zoom_button.setChecked(True)
        self.interaction_mode_changed.emit("zoom")

    def _choose_export_path(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr('viewer.save_displayed_image'),
            "",
            tr('viewer.png_images_png_all_files'),
        )
        if path:
            self.export_rendered_view(path)

    def refresh_theme(self) -> None:
        """Refresh toolbar icons and pyqtgraph canvas colors for the active theme."""
        colors = AppStyle.theme_colors()
        background = colors['base'].name()
        text_color = colors['text']
        muted_color = colors['muted']

        self._graphics.setBackground(background)
        self._view_box.setBackgroundColor(background)
        self._message_item.setColor(muted_color)
        AppStyle.apply_pyqtgraph_plot_theme(self._plot_item)
        self._histogram.axis.setTickFont(AppStyle.make_font('body'))
        self._histogram.axis.setTextPen(text_color)
        self._histogram.axis.setPen(text_color)
        # The limits are the accent; their range and the spread of values stay behind them.
        accent = colors['accent']
        tint = (accent.red(), accent.green(), accent.blue())
        quiet = (muted_color.red(), muted_color.green(), muted_color.blue())
        self._histogram.plot.setPen(pg.mkPen(*quiet, 170))
        self._histogram.fillHistogram(True, color=(*quiet, 70))
        self._histogram.region.setBrush(pg.mkBrush(*tint, 24))
        self._histogram.region.setHoverBrush(pg.mkBrush(*tint, 48))
        for line in self._histogram.region.lines:
            line.setPen(pg.mkPen(accent, width=1))
            line.setHoverPen(pg.mkPen(accent, width=2))
        self._histogram.update()

        # Room for the axes and the color bar at the text size in use: pyqtgraph resizes a plot
        # squeezed to nothing without end.
        text = AppStyle.font_px('body')
        self._graphics.setMinimumSize(16 * text, 8 * text)

        AppStyle.apply_widget_style(self._toolbar, 'viewer_toolbar')
        for key, button in self._toolbar_buttons.items():
            AppStyle.apply_widget_style(button, 'compact_button')
            button.setIcon(load_toolbar_icon(key))
        # The eye in each overlay icon is open while that overlay is shown.
        for key, (visible_file, hidden_file) in VIEWER_OVERLAY_ICON_FILES.items():
            icon = load_toggle_icon(hidden_file, visible_file)
            if not icon.isNull():
                self._toolbar_buttons[key].setIcon(icon)
        for key, action in self._snapshot_actions.items():
            action.setIcon(load_toolbar_icon(key))
        self._show_title()

        self._palette_info_label.setStyleSheet(f"color: {muted_color.name()};")
        self._graphics.update()
        self.update()
        self.theme_changed.emit()

    @staticmethod
    def _finite_or_none(value: float | None) -> float | None:
        if value is None:
            return None
        value = float(value)
        return value if np.isfinite(value) else None

    @staticmethod
    def _linear_levels(vmin: float | None, vmax: float | None) -> tuple[float, float] | None:
        if vmin is None or vmax is None or vmax <= vmin:
            return None
        return (float(vmin), float(vmax))

    @staticmethod
    def _log_display_image(
        image: np.ndarray,
        vmin: float | None,
        vmax: float | None,
    ) -> tuple[np.ndarray, tuple[float, float] | None]:
        valid = np.isfinite(image) & (image > 0)
        first = int(np.argmax(valid))
        if not valid.flat[first]:
            return np.zeros(image.shape, dtype=float), None

        # The least and the greatest of the valid values, read in place from one of them.
        start = image.flat[first]
        min_positive = float(np.min(image, where=valid, initial=start))
        max_positive = float(np.max(image, where=valid, initial=start))
        safe_vmin = float(vmin) if vmin is not None and vmin > 0 else min_positive
        safe_vmax = float(vmax) if vmax is not None and vmax > safe_vmin else max_positive
        if safe_vmax <= safe_vmin:
            safe_vmax = max_positive
        if safe_vmax <= safe_vmin:
            safe_vmax = safe_vmin * 10.0

        floor_value = np.log10(safe_vmin)
        display = np.full(image.shape, floor_value, dtype=float)
        np.log10(image, out=display, where=valid)
        return display, (floor_value, np.log10(safe_vmax))

    @staticmethod
    def colormap_lut(name: str) -> np.ndarray:
        """Return the 256-entry RGB lookup table used to draw a colormap."""
        return colormap_lut(name)

    @staticmethod
    def _rgba_mask(mask: np.ndarray, color: str, alpha: float) -> np.ndarray:
        import matplotlib.colors as mcolors

        r, g, b = mcolors.to_rgb(color)
        rgba = np.zeros((*mask.shape, 4), dtype=np.ubyte)
        mask_bool = np.asarray(mask, dtype=bool)
        rgba[mask_bool, 0] = int(r * 255)
        rgba[mask_bool, 1] = int(g * 255)
        rgba[mask_bool, 2] = int(b * 255)
        rgba[mask_bool, 3] = int(np.clip(float(alpha), 0.0, 1.0) * 255)
        return rgba