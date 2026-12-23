"""Interactive 2D reduction tab for SciView."""

from __future__ import annotations

import json
from dataclasses import replace
from importlib import import_module
import os
from pathlib import Path

import numpy as np
import yaml

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QColorDialog,
    QRadioButton,
    QSpinBox,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import matplotlib.pyplot as plt
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.backends.backend_qtagg import NavigationToolbar2QT as NavigationToolbar

from sciview.session.session_cache import choose_path
from sciview.interfaces.text import tr
from sciview.interfaces.stable_qt.utils.image_utils import validate_and_prepare_image_array
from sciview.interfaces.stable_qt.utils.reduction_overlay import (
    OVERLAY_STYLE,
    chi_convention_text,
    chi_to_screen_vector,
    line_q_roi_mask,
    sector_roi_mask,
)
from sciview.interfaces.theme.app_style import (
    AppStyle,
    apply_emphasis_button_style,
    apply_info_style,
    apply_protocol_selector_button_style,
    apply_subtitle_style,
    apply_toolbar_text_button_style,
    setup_splitter_layout,
)
from sciview.masking.io import load_mask_file as backend_load_mask_file
from sciview.processing.plot_rendering import (
    REDUCTION_FIGURE_SIZE,
    render_reduction_plot,
)
from sciview.core.notebook import CurveStyle, PlotState
from sciview.processing.calibration_geometry import chi_q_to_pixel, q_to_pixel_radius
from sciview.processing.notebook_results import reduction_figure
from sciview.processing.provenance import calibration_from_geometry, geometry_values
from sciview.processing.reduction import (
    Q_AXIS_OPERATIONS, ReductionBackend, ReductionRequest, recipe_request, save_reduction_result,
)
from sciview.profiles.cms_profile import DEFAULT_CALIBRATION, get_calibration_class as _get_calibration_class
from sciview.settings.app_settings import SPINBOX_CONFIG
from sciview.settings.plot_style import resolve_plot_style
from tabs.base_image_tab import BaseImageTab


def _spin(key):
    mn, mx, default, step, decimals = SPINBOX_CONFIG[key]
    if decimals is None:
        w = QSpinBox(); w.setRange(int(mn), int(mx)); w.setSingleStep(int(step)); w.setValue(int(default))
    else:
        w = QDoubleSpinBox(); w.setRange(mn, mx); w.setDecimals(decimals); w.setSingleStep(step); w.setValue(default)
    # A typed number counts once it is entered or the field is left, not digit by digit.
    w.setKeyboardTracking(False)
    return w


class AverageControls(QGroupBox):
    """The same integration fields in Reduction and in a named Batch recipe."""

    def __init__(self, operation):
        super().__init__(tr("reduction.parameters.title"))
        grid = QGridLayout(self)
        self.fields = {}
        def number(key, row, column, config=None):
            widget = _spin(config or key)
            self.fields[key] = widget
            grid.addWidget(QLabel(tr("reduction." + key)), row, column * 2)
            grid.addWidget(widget, row, column * 2 + 1)

        number("bins_relative", 0, 0)
        auto = self.fields["auto_crop"] = QCheckBox(tr("reduction.crop.auto"))
        auto.setChecked(True)
        grid.addWidget(auto, 0, 2, 1, 2)
        sector = operation == "sector_average"
        if sector:
            number("angle_start", 1, 0, "sector_start")
            number("angle_end", 1, 1, "sector_end")
        number("q_min", 2 if sector else 1, 0)
        number("q_max", 2 if sector else 1, 1)


class ReductionTab(BaseImageTab):
    """Interactive reduction tab with live preview and export."""

    def __init__(self, parent_app):
        super().__init__(parent_app)
        self.backend = ReductionBackend()
        self._current_result = None
        self._current_request = None
        self._overlay_artists = []
        self._q_bounds = {}
        self._last_control_shape = None
        self._custom_calibration = None
        self._custom_calibration_label = "None"
        self._custom_mask = None
        self._custom_mask_label = "None"
        self._building_controls = True
        self._updating_plot_style_controls = False
        # Held steps of a number field are gathered into one recalculation.
        self._update_delay_ms = 150
        self._update_timer = QTimer(self)
        self._update_timer.setSingleShot(True)
        self._update_timer.timeout.connect(self.update_plot)
        self._build_ui()
        self._building_controls = False
        self.add_display_hook(self._draw_reduction_overlay, "post")
        self._refresh_payload_view()

    def _build_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        preview_panel = self._create_preview_panel()
        main_splitter.addWidget(preview_panel)

        right_splitter = QSplitter(Qt.Orientation.Vertical)
        right_splitter.addWidget(self._create_image_panel())
        right_splitter.addWidget(self.make_scrollable_panel(self._create_controls_panel()))
        # Recipe/parameters now stretch to fill the sidebar, so the raw image
        # panel can take an even 1:1 share instead of the shared 1:2 default.
        setup_splitter_layout(right_splitter, [1, 1])
        main_splitter.addWidget(right_splitter)

        setup_splitter_layout(main_splitter, [1, 1])
        main_layout.addWidget(main_splitter)

        self.canvas_plot.mpl_connect("motion_notify_event", self.on_mouse_move)

    def _create_preview_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addLayout(self._create_protocol_selector())

        title_row = QHBoxLayout()
        title = QLabel(tr("reduction.preview.title"))
        apply_subtitle_style(title)
        title_row.addWidget(title)
        title_row.addStretch()
        layout.addLayout(title_row)

        self.result_summary = QLabel(tr("reduction.preview.empty"))
        apply_info_style(self.result_summary)
        layout.addWidget(self.result_summary)

        self.fig_plot, self.ax_plot = plt.subplots(
            figsize=REDUCTION_FIGURE_SIZE,
            layout="constrained",
        )
        self.canvas_plot = FigureCanvas(self.fig_plot)
        layout.addWidget(self.canvas_plot, 1)

        toolbar = NavigationToolbar(self.canvas_plot, self)
        layout.addWidget(toolbar)
        layout.addWidget(self._create_plot_style_group())

        return panel

    def _create_plot_style_group(self):
        style_group = QGroupBox(tr("reduction.plot_style.title"))
        style_layout = QGridLayout(style_group)
        plot_style = resolve_plot_style(self.parent_app)

        self.plot_title_size_spin = QDoubleSpinBox()
        self.plot_label_size_spin = QDoubleSpinBox()
        self.plot_tick_size_spin = QDoubleSpinBox()
        for index, (label, spin, value) in enumerate((
            (tr("reduction.plot_style.title_size"), self.plot_title_size_spin, plot_style.title_size),
            (tr("reduction.plot_style.axis_label_size"), self.plot_label_size_spin, plot_style.label_size),
            (tr("reduction.plot_style.tick_label_size"), self.plot_tick_size_spin, plot_style.tick_size),
        )):
            spin.setRange(6.0, 72.0)
            spin.setValue(value)
            style_layout.addWidget(QLabel(label), 0, index)
            style_layout.addWidget(spin, 1, index)

        self._line_color = plot_style.line_color
        self.plot_line_color_button = QPushButton()
        self._update_line_color_button()
        self.plot_line_color_button.clicked.connect(self._choose_line_color)
        self.plot_line_width_spin = QDoubleSpinBox()
        self.plot_line_width_spin.setRange(0.25, 10.0)
        self.plot_line_width_spin.setSingleStep(0.25)
        self.plot_line_width_spin.setValue(plot_style.line_width)
        self.plot_dpi_spin = QSpinBox()
        self.plot_dpi_spin.setRange(72, 1200)
        self.plot_dpi_spin.setValue(plot_style.dpi)
        style_layout.addWidget(QLabel(tr("reduction.plot_style.export_resolution")), 0, 3)
        style_layout.addWidget(self.plot_dpi_spin, 1, 3)
        for index, (label, widget) in enumerate((
            (tr("reduction.plot_style.line_color"), self.plot_line_color_button),
            (tr("reduction.plot_style.line_width"), self.plot_line_width_spin),
        )):
            style_layout.addWidget(QLabel(label), 2, index)
            style_layout.addWidget(widget, 3, index)

        style_layout.addWidget(QLabel(tr("reduction.plot_style.axis_scale")), 4, 0)
        style_layout.addWidget(self._create_scale_toggle(), 4, 1, 1, 3)
        return style_group

    def _create_scale_toggle(self):
        container = QWidget()
        container.setStyleSheet("background: transparent;")
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        self.scale_button_group = QButtonGroup(self)
        self.scale_button_group.setExclusive(True)
        self._scale_buttons = {}
        for value, label in (
            ("linear", tr("reduction.scale.linear")),
            ("logx", tr("reduction.scale.log_x")),
            ("logy", tr("reduction.scale.log_y")),
            ("loglog", tr("reduction.scale.log_log")),
        ):
            button = QRadioButton(label)
            self.scale_button_group.addButton(button)
            self._scale_buttons[value] = button
            row.addWidget(button)
        self._scale_buttons["linear"].setChecked(True)
        for value, button in self._scale_buttons.items():
            button.toggled.connect(lambda checked, v=value: self._on_scale_changed(v, checked))
        return container

    def _current_scale(self) -> str:
        for value, button in self._scale_buttons.items():
            if button.isChecked():
                return value
        return "linear"

    def _set_scale(self, value: str) -> None:
        button = self._scale_buttons.get(value)
        if button is not None:
            button.setChecked(True)

    def _on_scale_changed(self, _value: str, checked: bool) -> None:
        if not checked:
            return
        self._on_parameters_changed()

    def _create_protocol_selector(self):
        protocol_layout = QGridLayout()
        protocol_label = QLabel(tr("reduction.protocol.label"))
        apply_subtitle_style(protocol_label)
        protocol_layout.addWidget(protocol_label, 0, 0, 1, 2)
        self.protocol_button_group = QButtonGroup(self)
        self.protocol_button_group.setExclusive(True)
        self._operation_buttons = {}
        for index, (operation, label) in enumerate((
            ("circular_average", tr("reduction.operation.circular_average")),
            ("sector_average", tr("reduction.operation.sector_average")),
            ("linecut_q", tr("reduction.operation.linecut_q")),
            ("linecut_angle", tr("reduction.operation.linecut_angle")),
        )):
            button = QPushButton(label)
            apply_protocol_selector_button_style(button)
            self.protocol_button_group.addButton(button)
            self._operation_buttons[operation] = button
            row, column = divmod(index, 2)
            protocol_layout.addWidget(button, row + 1, column)
        self._operation_buttons["circular_average"].setChecked(True)
        protocol_layout.setColumnStretch(0, 1)
        protocol_layout.setColumnStretch(1, 1)
        return protocol_layout

    def _create_payload_group(self):
        group = QGroupBox(tr("reduction.recipe.title"))
        layout = QVBoxLayout(group)
        self.payload_view = QTextEdit()
        self.payload_view.setFontFamily("monospace")
        self.payload_view.setMinimumHeight(AppStyle.LAYOUT['payload_view_min_height'])
        layout.addWidget(self.payload_view, 1)
        return group

    def _create_controls_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(*([AppStyle.LAYOUT['panel_inner_margin']] * 4))
        layout.setSpacing(AppStyle.LAYOUT['section_spacing'])

        source_layout = QHBoxLayout()
        source_layout.setSpacing(AppStyle.LAYOUT['section_spacing'])

        self.calibration_source_combo = QComboBox()
        self.calibration_source_combo.addItem(tr("reduction.source.shared"), "From calibration tab")
        self.calibration_source_combo.addItem(tr("reduction.source.custom"), "Custom profile")
        source_layout.addWidget(QLabel(tr("reduction.calibration.label")))
        source_layout.addWidget(self.calibration_source_combo, 1)
        self.load_calibration_button = QPushButton(tr("reduction.browse"))
        self.load_calibration_button.clicked.connect(self._load_custom_calibration)
        apply_toolbar_text_button_style(self.load_calibration_button)
        source_layout.addWidget(self.load_calibration_button)

        self.mask_source_combo = QComboBox()
        self.mask_source_combo.addItem(tr("reduction.source.shared"), "From mask tab")
        self.mask_source_combo.addItem(tr("reduction.source.custom"), "Custom mask")
        self.mask_source_combo.addItem(tr("reduction.source.none"), "No mask")
        source_layout.addWidget(QLabel(tr("reduction.mask.label")))
        source_layout.addWidget(self.mask_source_combo, 1)
        self.load_mask_button = QPushButton(tr("reduction.browse"))
        self.load_mask_button.clicked.connect(self._load_custom_mask)
        apply_toolbar_text_button_style(self.load_mask_button)
        source_layout.addWidget(self.load_mask_button)
        layout.addLayout(source_layout)

        self.auto_update_check = QCheckBox(tr("reduction.preview.live"))
        self.auto_update_check.setChecked(True)
        layout.addWidget(self.auto_update_check)

        self.circular_group = AverageControls("circular_average")
        self.sector_group = AverageControls("sector_average")
        for prefix, group in (("circular", self.circular_group), ("sector", self.sector_group)):
            layout.addWidget(group)
            for field, widget in group.fields.items():
                suffix = "check" if field == "auto_crop" else "spin"
                setattr(self, f"{prefix}_{field.removeprefix('angle_')}_{suffix}", widget)

        self.linecut_q_group = QGroupBox(tr("reduction.parameters.title"))
        linecut_q_layout = QGridLayout(self.linecut_q_group)
        self.linecut_q_chi0_spin = _spin("line_chi0")
        self._add_grid_field(linecut_q_layout, 0, 0, tr("reduction.chi_center"), self.linecut_q_chi0_spin)
        self.linecut_q_dq_spin = _spin("line_dq")
        self._add_grid_field(linecut_q_layout, 0, 1, tr("reduction.q_half_width"), self.linecut_q_dq_spin)
        linecut_q_hint = QLabel(tr("reduction.chi_orientation"))
        apply_info_style(linecut_q_hint)
        linecut_q_layout.addWidget(linecut_q_hint, 1, 0, 1, 4)
        self.linecut_q_auto_crop_check = QCheckBox(tr("reduction.crop.auto"))
        self.linecut_q_auto_crop_check.setChecked(True)
        linecut_q_layout.addWidget(self.linecut_q_auto_crop_check, 2, 0, 1, 4)
        self.linecut_q_q_min_spin = _spin("q_min")
        self._add_grid_field(linecut_q_layout, 3, 0, tr("reduction.q_min"), self.linecut_q_q_min_spin)
        self.linecut_q_q_max_spin = _spin("q_max")
        self._add_grid_field(linecut_q_layout, 3, 1, tr("reduction.q_max"), self.linecut_q_q_max_spin)
        layout.addWidget(self.linecut_q_group)

        self.linecut_angle_group = QGroupBox(tr("reduction.parameters.title"))
        linecut_angle_layout = QGridLayout(self.linecut_angle_group)
        self.linecut_angle_q0_spin = _spin("line_q0")
        self._add_grid_field(linecut_angle_layout, 0, 0, tr("reduction.q_center"), self.linecut_angle_q0_spin)
        self.linecut_angle_dq_spin = _spin("line_dq")
        self._add_grid_field(linecut_angle_layout, 0, 1, tr("reduction.q_half_width"), self.linecut_angle_dq_spin)
        layout.addWidget(self.linecut_angle_group)

        self._operation_groups = {
            "circular_average": self.circular_group,
            "sector_average": self.sector_group,
            "linecut_q": self.linecut_q_group,
            "linecut_angle": self.linecut_angle_group,
        }
        self._operation_labels = {
            "circular_average": tr("reduction.recipe.operation.circular_average"),
            "sector_average": tr("reduction.recipe.operation.sector_average"),
            "linecut_q": tr("reduction.recipe.operation.linecut_q"),
            "linecut_angle": tr("reduction.recipe.operation.linecut_angle"),
        }
        self._operation_param_widgets = {
            "circular_average": self.circular_group.fields,
            "sector_average": self.sector_group.fields,
            "linecut_q": {
                "chi0": self.linecut_q_chi0_spin,
                "dq": self.linecut_q_dq_spin,
                "auto_crop": self.linecut_q_auto_crop_check,
                "q_min": self.linecut_q_q_min_spin,
                "q_max": self.linecut_q_q_max_spin,
            },
            "linecut_angle": {
                "q0": self.linecut_angle_q0_spin,
                "dq": self.linecut_angle_dq_spin,
            },
        }
        self._sync_operation_group_visibility()

        layout.addWidget(self._create_payload_group(), 1)

        button_row = QHBoxLayout()
        self.payload_apply_button = QPushButton(tr("reduction.recipe.apply"))
        self.payload_apply_button.setToolTip(tr("reduction.recipe.apply.tooltip"))
        self.payload_apply_button.clicked.connect(self._apply_payload_edits)
        self.preview_button = QPushButton(tr("reduction.preview.refresh"))
        self.preview_button.clicked.connect(self.refresh_preview)
        self.export_button = QPushButton(tr("reduction.export_data"))
        self.export_button.clicked.connect(self.export_result)
        self.export_button.setEnabled(self._current_result is not None)
        self.add_notebook_button = QPushButton(tr("reduction.add_to_notebook"))
        self.add_notebook_button.setToolTip(tr("reduction.add_to_notebook.tooltip"))
        self.add_notebook_button.clicked.connect(self._add_to_notebook)
        self.add_notebook_button.setEnabled(False)
        self.send_to_batch_button = QPushButton(tr("reduction.send_to_batch"))
        self.send_to_batch_button.setToolTip(tr("reduction.send_to_batch.tooltip"))
        self.send_to_batch_button.clicked.connect(self._send_to_batch)
        apply_emphasis_button_style(self.send_to_batch_button)
        button_row.addWidget(self.payload_apply_button)
        button_row.addWidget(self.preview_button)
        button_row.addWidget(self.export_button)
        button_row.addWidget(self.add_notebook_button)
        button_row.addWidget(self.send_to_batch_button)
        layout.addLayout(button_row)

        for operation, button in self._operation_buttons.items():
            button.toggled.connect(lambda checked, op=operation: self._on_protocol_changed(op, checked))

        for widgets in self._operation_param_widgets.values():
            for widget in widgets.values():
                if hasattr(widget, "stateChanged"):
                    widget.stateChanged.connect(self._on_parameters_changed)
                elif hasattr(widget, "valueChanged"):
                    widget.valueChanged.connect(self._on_number_changed)
                    widget.editingFinished.connect(self._apply_pending_update)

        self.auto_update_check.stateChanged.connect(self._on_parameters_changed)
        for spin in (
            self.plot_title_size_spin,
            self.plot_label_size_spin,
            self.plot_tick_size_spin,
            self.plot_line_width_spin,
            self.plot_dpi_spin,
        ):
            spin.valueChanged.connect(self._on_plot_style_controls_changed)

        self.calibration_source_combo.currentTextChanged.connect(self._on_source_changed)
        self.mask_source_combo.currentTextChanged.connect(self._on_source_changed)

        self._on_parameters_changed()
        self._refresh_source_status()
        return panel

    def _set_line_color(self, color: str) -> None:
        self._line_color = color
        self._update_line_color_button()
        self._on_plot_style_controls_changed()

    def _choose_line_color(self) -> None:
        color = QColorDialog.getColor(
            QColor(self._line_color), self, tr("reduction.dialog.select_line_color")
        )
        if color.isValid():
            self._set_line_color(color.name())

    def _update_line_color_button(self) -> None:
        self.plot_line_color_button.setIcon(AppStyle.color_swatch_icon(self._line_color))
        self.plot_line_color_button.setText(self._line_color)

    def _on_plot_style_controls_changed(self, *args) -> None:
        if self._building_controls or self._updating_plot_style_controls:
            return
        style = replace(
            resolve_plot_style(self.parent_app),
            title_size=self.plot_title_size_spin.value(),
            label_size=self.plot_label_size_spin.value(),
            tick_size=self.plot_tick_size_spin.value(),
            line_color=self._line_color,
            line_width=self.plot_line_width_spin.value(),
            dpi=self.plot_dpi_spin.value(),
        )
        self.parent_app.publish_shared_plot_style(style, source_tab=self)
        self._update_preview_plot(self._current_result)

    def _sync_plot_style_controls(self) -> None:
        style = resolve_plot_style(self.parent_app)
        self._updating_plot_style_controls = True
        try:
            self.plot_title_size_spin.setValue(style.title_size)
            self.plot_label_size_spin.setValue(style.label_size)
            self.plot_tick_size_spin.setValue(style.tick_size)
            self._line_color = style.line_color
            self._update_line_color_button()
            self.plot_line_width_spin.setValue(style.line_width)
            self.plot_dpi_spin.setValue(style.dpi)
        finally:
            self._updating_plot_style_controls = False

    @staticmethod
    def _add_grid_field(grid: QGridLayout, row: int, col: int, label_text: str, widget: QWidget) -> None:
        """Place a label+field pair in a 2-column QGridLayout (each column uses 2 grid columns)."""
        grid.addWidget(QLabel(label_text), row, col * 2)
        grid.addWidget(widget, row, col * 2 + 1)

    def _on_protocol_changed(self, operation: str, checked: bool):
        if self._building_controls or not checked:
            return
        self._sync_operation_group_visibility()
        self._on_parameters_changed()

    def _sync_operation_group_visibility(self):
        selected_operation = self._selected_operation()
        for operation, group in self._operation_groups.items():
            group.setVisible(operation == selected_operation)

    def _selected_operation(self):
        for operation, button in self._operation_buttons.items():
            if button.isChecked():
                return operation
        return "circular_average"

    def _op_widget(self, key):
        return self._operation_param_widgets.get(self._selected_operation(), {}).get(key)

    def _op_bool(self, key, default=False):
        widget = self._op_widget(key)
        return widget.isChecked() if widget is not None else default

    def _op_int(self, key, default=0):
        widget = self._op_widget(key)
        return int(widget.value()) if widget is not None else default

    def _op_float(self, key, default=None):
        widget = self._op_widget(key)
        return float(widget.value()) if widget is not None else default


    def _selected_line_mode(self):
        return {"linecut_q": "q", "linecut_angle": "angle"}.get(self._selected_operation(), "q")

    def _use_mask_enabled(self):
        return self.mask_source_combo.currentData() != "No mask"

    def _q_per_pixel(self):
        calibration = self._selected_calibration()
        if calibration is None:
            return None
        getter = getattr(calibration, "get_q_per_pixel", None)
        if getter is None:
            return None
        try:
            dq = float(getter())
            if np.isfinite(dq) and dq > 0:
                return dq
        except Exception:
            return None
        return None

    def _compute_q_bounds(self, image_shape: tuple[int, int]):
        from sciview.processing.batch import compute_q_bounds
        mask = self._get_mask_array(image_shape) if self._use_mask_enabled() else None
        self._q_bounds = compute_q_bounds(self._selected_calibration(), mask)

    def _refresh_auto_q_range(self, image_shape: tuple[int, int]):
        if not self._q_bounds:
            return
        q_min = self._q_bounds["q_min"]
        q_max = self._q_bounds["q_max"]
        for operation in ("circular_average", "sector_average", "linecut_q"):
            widgets = self._operation_param_widgets[operation]
            if not widgets["auto_crop"].isChecked():
                continue
            for key, value in (("q_min", q_min), ("q_max", q_max)):
                widget = widgets[key]
                widget.blockSignals(True)
                widget.setValue(value)
                widget.blockSignals(False)

    def _q_to_pixels(self, q_value: float):
        radius = q_to_pixel_radius(self._selected_calibration(), q_value)
        if radius is not None:
            return radius
        dq = self._q_per_pixel()
        if dq is None or dq <= 0:
            return q_value
        return q_value / dq

    def _active_center(self, image_shape: tuple[int, int]):
        center = self._calibration_center(self._selected_calibration())
        if center is not None:
            return center
        height, width = image_shape
        return max((width - 1) / 2.0, 0.0), max((height - 1) / 2.0, 0.0)

    def _on_source_changed(self, _text: str):
        self._refresh_source_status()
        self._on_parameters_changed()

    def _load_custom_calibration(self):
        file_path, _ = choose_path(
            self,
            tr("reduction.dialog.load_calibration"),
            file_filter=tr("reduction.filter.yaml_all"),
            key="reduction_calibration_open",
        )
        if not file_path:
            return

        try:
            payload = yaml.safe_load(open(file_path, "r", encoding="utf-8")) or {}
            calibration_cls = _get_calibration_class()
            if calibration_cls is None:
                raise RuntimeError("SciAnalysis calibration class not available")

            calibration = calibration_cls(wavelength_A=float(payload.get("wavelength_A", DEFAULT_CALIBRATION["wavelength_A"])))
            image_size = payload.get("image_size")
            if image_size and len(image_size) >= 2:
                calibration.set_image_size(int(image_size[0]), height=int(image_size[1]))
            calibration.set_pixel_size(pixel_size_um=float(payload.get("pixel_size_um", DEFAULT_CALIBRATION["pixel_size_um"])))
            beam = payload.get("beam_position", [DEFAULT_CALIBRATION["beam_center_x"], DEFAULT_CALIBRATION["beam_center_y"]])
            calibration.set_beam_position(float(beam[0]), float(beam[1]))
            calibration.set_distance(float(payload.get("distance", DEFAULT_CALIBRATION["distance_m"])))

            self._custom_calibration = calibration
            self._custom_calibration_label = os.path.basename(file_path)
            self.calibration_source_combo.setCurrentIndex(self.calibration_source_combo.findData("Custom profile"))
            self._refresh_source_status()
            self.parent_app.show_status(
                tr("reduction.status.calibration_loaded", name=self._custom_calibration_label)
            )
            self._on_parameters_changed()
        except Exception as exc:
            self.parent_app.show_status(
                tr("reduction.status.calibration_load_failed", error=exc)
            )

    def _load_custom_mask(self):
        file_path, _ = choose_path(
            self,
            tr("reduction.dialog.load_mask"),
            file_filter=tr("reduction.filter.mask_all"),
            key="reduction_mask_open",
        )
        if not file_path:
            return

        try:
            self._custom_mask = backend_load_mask_file(file_path)
            self._custom_mask_label = os.path.basename(file_path)
            self.mask_source_combo.setCurrentIndex(self.mask_source_combo.findData("Custom mask"))
            self._refresh_source_status()
            self.parent_app.show_status(
                tr("reduction.status.mask_loaded", name=self._custom_mask_label)
            )
            self._on_parameters_changed()
        except Exception as exc:
            self.parent_app.show_status(tr("reduction.status.mask_load_failed", error=exc))

    def _selected_calibration(self):
        if self.calibration_source_combo.currentData() == "Custom profile":
            return self._custom_calibration
        if hasattr(self.parent_app, "get_shared_calibration"):
            return self.parent_app.get_shared_calibration(self.image_data)
        return getattr(self.parent_app, "calibration", None)

    def _selected_mask(self):
        mode = self.mask_source_combo.currentData()
        if mode == "No mask":
            return None
        if mode == "Custom mask":
            return self._custom_mask
        if hasattr(self.parent_app, "get_shared_mask"):
            shared_mask = self.parent_app.get_shared_mask()
            if shared_mask is not None:
                return shared_mask
        # Backward compatibility for older placeholder field.
        return getattr(self.parent_app, "mask", getattr(self.parent_app, "current_mask", None))

    def _calibration_center(self, calibration):
        if calibration is None:
            return None
        x0 = getattr(calibration, "x0", None)
        y0 = getattr(calibration, "y0", None)
        if x0 is None or y0 is None:
            return None
        return float(x0), float(y0)

    def _refresh_source_status(self):
        if hasattr(self.parent_app, "get_shared_calibration"):
            shared_cal = self.parent_app.get_shared_calibration(self.image_data)
        else:
            shared_cal = getattr(self.parent_app, "calibration", None)
        cal = self._selected_calibration()
        mask = self._selected_mask()

        if self.calibration_source_combo.currentData() == "Custom profile":
            cal_text = tr("reduction.tooltip.calibration.custom", name=self._custom_calibration_label)
        elif shared_cal is None:
            cal_text = tr("reduction.tooltip.calibration.unloaded")
        else:
            cal_text = tr("reduction.tooltip.calibration.shared")

        if self.mask_source_combo.currentData() == "No mask":
            mask_text = tr("reduction.tooltip.mask.disabled")
        elif self.mask_source_combo.currentData() == "Custom mask":
            mask_text = tr("reduction.tooltip.mask.custom", name=self._custom_mask_label)
        else:
            mask_text = tr(
                "reduction.tooltip.mask.shared" if mask is not None else "reduction.tooltip.mask.unloaded"
            )

        self.calibration_source_combo.setToolTip(cal_text)
        self.mask_source_combo.setToolTip(mask_text)
        self.load_calibration_button.setVisible(self.calibration_source_combo.currentData() == "Custom profile")
        self.load_mask_button.setVisible(self.mask_source_combo.currentData() == "Custom mask")

    def _on_parameters_changed(self, *args):
        if self._building_controls:
            return
        self._settings_changed()
        self.update_plot()

    def _on_number_changed(self, *args):
        """The recipe follows a number at once; the image and the preview wait until held steps end."""
        if self._building_controls:
            return
        self._settings_changed()
        self._update_timer.start(self._update_delay_ms)

    def _apply_pending_update(self):
        """Enter or leaving a field applies a waiting change at once."""
        if self._update_timer.isActive():
            self.update_plot()

    def _settings_changed(self):
        if hasattr(self.parent_app, "notify_processing_settings_changed"):
            self.parent_app.notify_processing_settings_changed("reduction")
        for operation in ("circular_average", "sector_average", "linecut_q"):
            widgets = self._operation_param_widgets[operation]
            manual_crop = not widgets["auto_crop"].isChecked()
            widgets["q_min"].setEnabled(manual_crop)
            widgets["q_max"].setEnabled(manual_crop)
        self._refresh_payload_view()

    def _get_image_array(self):
        display_data = self.image_data if self.image_data is not None else getattr(self.parent_app, "image_data", None)
        if display_data is None:
            return None

        img_array, is_valid, error_msg = validate_and_prepare_image_array(display_data, use_converter=True)
        if not is_valid:
            self.parent_app.show_status(
                error_msg or tr("reduction.status.image_prepare_failed")
            )
            return None

        array = np.asarray(img_array)
        if array.ndim != 2:
            self.parent_app.show_status(
                tr("reduction.status.image_requires_2d", dimensions=array.ndim)
            )
            return None
        return array

    def _get_mask_array(self, shape: tuple[int, int]):
        from sciview.masking.io import coerce_mask_to_bool
        raw = self._selected_mask()
        result = coerce_mask_to_bool(raw, shape)
        if result is None and raw is not None:
            self.parent_app.show_status(tr("reduction.status.mask_shape_mismatch"))
        return result

    def _overlay_calibration(self):
        return self._selected_calibration()

    def _overlay_mask(self):
        return self._selected_mask() if self._use_mask_enabled() else None

    def _sync_geometry_controls(self, image_shape: tuple[int, int]):
        self._last_control_shape = image_shape

    def analysis_request(self, image, source: str):
        """What this tab's recipe calculates for a named file: the request Batch makes from the same recipe.

        The request gets its own calibration object of that file's size and its own mask, so a
        calculation elsewhere never shares what this tab and Mask Editing are working with.
        """
        image = np.asarray(image)
        calibration = self._selected_calibration()
        if calibration is not None:
            calibration = calibration_from_geometry(geometry_values(calibration), image.shape)
        mask = self._get_mask_array(image.shape) if self._use_mask_enabled() else None
        if mask is not None:
            mask = mask.copy()
        request = recipe_request(image, self._build_batch_payload(), calibration, mask, source)
        request.metadata.update(
            calibration_source=self.calibration_source_combo.currentData(),
            mask_source=self.mask_source_combo.currentData(),
            calibration_label=self._custom_calibration_label,
            mask_label=self._custom_mask_label,
        )
        return request

    def analysis(self) -> dict:
        """The calibration, mask and recipe a calculation would use now, as values that compare equal when they are."""
        calibration = self._selected_calibration()
        try:
            geometry = geometry_values(calibration) if calibration is not None else None
        except ValueError:
            # A calibration that is being typed can be unusable for a moment.
            geometry = None
        mask = self._selected_mask() if self._use_mask_enabled() else None
        recipe = self._build_batch_payload()
        return {
            "calibration": geometry,
            "mask": None if mask is None else np.array(getattr(mask, "data", mask), dtype=bool),
            "recipe": {key: value for key, value in recipe.items() if key not in ("name", "scale", "save_results")},
        }

    def _build_request(self):
        image = self._get_image_array()
        if image is None:
            return None
        calibration = self._selected_calibration()
        shape = image.shape
        mask = self._get_mask_array(shape)

        operation = self._selected_operation()
        # The preview is calculated over the recipe's q range, like every other use of the recipe.
        q_min, q_max = self._q_plot_bounds() if operation in Q_AXIS_OPERATIONS else (None, None)

        kwargs = dict(
            image=image,
            operation=operation,
            center_x=float(self._active_center(shape)[0]),
            center_y=float(self._active_center(shape)[1]),
            bins_relative=self._op_float("bins_relative"),
            q_min=q_min,
            q_max=q_max,
            radius_max=None,
            angle_start_deg=self._op_float("angle_start", 0.0),
            angle_end_deg=self._op_float("angle_end", 360.0),
            line_chi0_deg=self._op_float("chi0"),
            line_dq=self._op_float("dq", 0.01),
            line_mode=self._selected_line_mode(),
            line_value=self._op_float("q0"),
            use_mask=self._use_mask_enabled(),
            calibration=calibration,
            mask=mask,
            show_region=True,
            metadata={
                "image_shape": tuple(int(v) for v in shape),
                "source_path": self.parent_app.get_image_path() if hasattr(self.parent_app, "get_image_path") else None,
                "calibration_source": self.calibration_source_combo.currentData(),
                "mask_source": self.mask_source_combo.currentData(),
                "calibration_label": self._custom_calibration_label,
                "mask_label": self._custom_mask_label,
                "line_mode": self._selected_line_mode(),
                "q_bounds": dict(self._q_bounds),
            },
        )

        # Without SciAnalysis the profile is in pixels and ends at the radius of the q field's upper value.
        shown_q_max = self._op_float("q_max")
        if operation in {"circular_average", "sector_average"} and shown_q_max is not None:
            kwargs["radius_max"] = float(self._q_to_pixels(shown_q_max))

        return ReductionRequest(**kwargs)

    def refresh_preview(self):
        request = self._build_request()
        if request is None:
            self._set_current_result(None)
            self.result_summary.setText(tr("reduction.preview.no_image"))
            self._update_preview_plot(None, message=tr("reduction.preview.no_image"))
            return

        try:
            result = self.backend.run(request)
        except Exception as exc:
            self._set_current_result(None)
            failure_message = tr("reduction.status.preview_failed", error=exc)
            self._update_preview_plot(None, message=failure_message)
            self.result_summary.setText(failure_message)
            self.parent_app.show_status(tr("reduction.status.failed", error=exc))
            return

        self._set_current_result(result, request)
        self._update_preview_plot(result)
        point_count = int(np.count_nonzero(np.isfinite(result.y)))
        operation_name = tr(f"reduction.operation.status.{result.operation}")
        self.result_summary.setText(
            tr("reduction.preview.result", operation=operation_name, count=point_count)
        )
        self.parent_app.show_status(
            tr("reduction.status.complete", operation=operation_name, count=point_count)
        )

    def _update_preview_plot(self, result, message: str | None = None):
        self.ax_plot.clear()
        plot_style = resolve_plot_style(self.parent_app)
        preview_sizes = plot_style.preview_sizes()
        body_font = preview_sizes["title"]
        caption_font = preview_sizes["label"]
        small_font = preview_sizes["tick"]

        if result is None:
            self.ax_plot.text(
                0.5,
                0.5,
                message or tr("reduction.plot.no_preview"),
                transform=self.ax_plot.transAxes,
                ha="center",
                va="center",
                fontsize=body_font,
            )
            self.ax_plot.set_axis_off()
            AppStyle.apply_matplotlib_figure_theme(self.fig_plot)
            self.canvas_plot.draw()
            return

        scale = self._current_scale()
        x_limits = None
        if self._selected_operation() in ("circular_average", "sector_average", "linecut_q"):
            q_min = self._op_float("q_min")
            q_max = self._op_float("q_max")
            if q_min is not None and q_max is not None and q_max > q_min:
                x_limits = (q_min, q_max)
        theme = {key: value.name() for key, value in AppStyle.theme_colors().items()}
        render_reduction_plot(
            self.fig_plot,
            self.ax_plot,
            result,
            plot_style,
            scale=scale,
            x_limits=x_limits,
            theme=theme,
        )
        self.canvas_plot.draw()

    def on_plot_style_changed(self):
        """Redraw the current reduction result with the shared plot style."""
        self._sync_plot_style_controls()
        self._update_preview_plot(self._current_result)

    def _apply_display_crop(self, scale: str):
        """Crop the preview's x axis to the selected operation's q window,
        the same q_min/q_max sent as plot_range to batch processing."""
        if self._selected_operation() not in ("circular_average", "sector_average", "linecut_q"):
            return
        q_min = self._op_float("q_min")
        q_max = self._op_float("q_max")
        if q_min is None or q_max is None or q_max <= q_min:
            return
        if scale in ("logx", "loglog") and q_min <= 0:
            return
        self.ax_plot.set_xlim(q_min, q_max)

    def export_result(self):
        if self._current_result is None:
            self.parent_app.show_status(tr("reduction.status.preview_before_export"))
            return

        default_name = "reduction.csv"
        if hasattr(self.parent_app, "get_image_path") and self.parent_app.get_image_path():
            base = os.path.splitext(os.path.basename(self.parent_app.get_image_path()))[0]
            default_name = f"{base}_{self._current_result.operation}.csv"

        file_path, _ = choose_path(
            self,
            tr("reduction.dialog.export_data"),
            mode="save", default_name=default_name,
            file_filter=tr("reduction.filter.data_all"),
            key="reduction_export",
        )
        if not file_path:
            return

        written_path = save_reduction_result(self._current_result, file_path)
        self.parent_app.show_status(
            tr("reduction.status.data_exported", path=written_path)
        )

    def _q_plot_bounds(self):
        """q_min/q_max to send: None (native SciAnalysis autoscale, matching
        matplotlib's own data-driven default) while "Auto crop to
        calibration" is checked, or the exact typed values once the user
        overrides it manually."""
        if self._op_bool("auto_crop", True):
            return None, None
        return self._op_float("q_min"), self._op_float("q_max")

    def _build_batch_payload(self) -> dict:
        """Build the canonical UI-shape recipe for push to Batch: exactly what
        this tab's widgets show (scale, q_min/q_max, angle_start/angle_end,
        chi0/dq/q0), no SciAnalysis-specific keys.

        SciAnalysis-native kwargs (xlog/ylog, plot_range, angle/dangle in
        SciAnalysis's own chi convention) are derived from this recipe only in
        sciview.processing.batch.reduction_canonical_to_scianalysis_kwargs, at
        the point Batch actually builds a SciAnalysis Protocol object — this
        is the single source of authority for what the user configured.
        """
        op = self._selected_operation()
        name = self._operation_labels[op]
        scale = self._current_scale()
        save_results = ["plots", "txt"]

        if op == "circular_average":
            q_min, q_max = self._q_plot_bounds()
            return {
                "operation": op, "name": name, "scale": scale,
                "bins_relative": self._op_float("bins_relative", 1.0),
                "q_min": q_min, "q_max": q_max,
                "save_results": save_results,
            }

        if op == "sector_average":
            q_min, q_max = self._q_plot_bounds()
            return {
                "operation": op, "name": name, "scale": scale,
                "bins_relative": self._op_float("bins_relative", 1.0),
                "angle_start": self._op_float("angle_start", 0.0),
                "angle_end": self._op_float("angle_end", 360.0),
                "q_min": q_min, "q_max": q_max,
                "save_results": save_results,
            }

        if op == "linecut_q":
            q_min, q_max = self._q_plot_bounds()
            return {
                "operation": op, "name": name, "scale": scale,
                "chi0": self._op_float("chi0", 0.0),
                "dq": self._op_float("dq", 0.01),
                "q_min": q_min, "q_max": q_max,
                "save_results": save_results,
            }

        if op == "linecut_angle":
            return {
                "operation": op, "name": name, "scale": scale,
                "q0": self._op_float("q0", 0.1),
                "dq": self._op_float("dq", 0.01),
                "save_results": save_results,
            }

        return {"operation": op, "name": name, "scale": scale, "save_results": save_results}

    def _build_recipe_payload(self) -> dict:
        """Full recipe for Export Recipe: SA-compatible params + context metadata."""
        return {
            **self._build_batch_payload(),
            "calibration_source": self.calibration_source_combo.currentData(),
            "mask_source": self.mask_source_combo.currentData(),
            "source_path": self.parent_app.get_image_path() if hasattr(self.parent_app, "get_image_path") else None,
        }

    def _build_payload_preview(self) -> dict:
        """Curated view shown in the YAML payload box: the exact canonical
        recipe (already SciAnalysis-agnostic — see _build_batch_payload),
        plus calibration_source/mask_source/calibration_q_range for context."""
        payload = {
            **self._build_batch_payload(),
            "calibration_source": self.calibration_source_combo.currentData(),
            "mask_source": self.mask_source_combo.currentData(),
        }
        if self._q_bounds:
            payload["calibration_q_range"] = [self._q_bounds["q_min"], self._q_bounds["q_max"]]
        return payload

    def _refresh_payload_view(self) -> None:
        if not hasattr(self, "payload_view") or self.payload_view.hasFocus():
            return
        text = tr("reduction.recipe.batch_header") + yaml.safe_dump(
            self._build_payload_preview(), sort_keys=False, default_flow_style=False
        )
        self.payload_view.setPlainText(text)

    def _apply_payload_edits(self) -> None:
        try:
            data = yaml.safe_load(self.payload_view.toPlainText()) or {}
        except yaml.YAMLError as exc:
            self.parent_app.show_status(
                tr("reduction.status.recipe_yaml_failed", error=exc)
            )
            return
        if not isinstance(data, dict):
            self.parent_app.show_status(tr("reduction.status.recipe_mapping_invalid"))
            return
        data.setdefault("scale", "linear")
        self.apply_recipe(data)
        self.parent_app.show_status(tr("reduction.status.recipe_applied"))

    def apply_recipe(self, data: dict) -> None:
        """Show one recipe in the controls: the form Batch receives and a Notebook figure records."""
        self._show_recipe(data)
        self._on_parameters_changed()

    def _show_recipe(self, data: dict) -> None:
        operation = data.get("operation")
        if operation in self._operation_buttons:
            self._operation_buttons[operation].setChecked(True)

        widgets = self._operation_param_widgets.get(self._selected_operation(), {})

        def _set(key, value):
            widget = widgets.get(key)
            if widget is not None and value is not None:
                value = float(value)
                widget.blockSignals(True)
                # A recorded number outside the usual range is shown as it is, never clamped.
                widget.setRange(min(widget.minimum(), value), max(widget.maximum(), value))
                widget.setValue(value)
                widget.blockSignals(False)

        _set("bins_relative", data.get("bins_relative"))
        _set("chi0", data.get("chi0"))
        _set("dq", data.get("dq"))
        _set("q0", data.get("q0"))
        _set("angle_start", data.get("angle_start"))
        _set("angle_end", data.get("angle_end"))

        auto_crop = widgets.get("auto_crop")
        if "q_min" in data or "q_max" in data:
            q_min, q_max = data.get("q_min"), data.get("q_max")
            if q_min is None and q_max is None:
                if auto_crop is not None:
                    auto_crop.setChecked(True)
            else:
                if auto_crop is not None:
                    auto_crop.setChecked(False)
                _set("q_min", q_min)
                _set("q_max", q_max)

        if "scale" in data:
            self._set_scale(str(data["scale"]))

    def settings(self) -> dict:
        """Everything this tab contributes to an analysis, so it can be shown again later."""
        return {
            "operation": self._selected_operation(),
            "scale": self._current_scale(),
            "controls": {
                operation: {
                    key: widget.isChecked() if isinstance(widget, QCheckBox) else widget.value()
                    for key, widget in widgets.items()
                }
                for operation, widgets in self._operation_param_widgets.items()
            },
            "calibration_source": self.calibration_source_combo.currentData(),
            "mask_source": self.mask_source_combo.currentData(),
            "custom_calibration": (self._custom_calibration, self._custom_calibration_label),
            "custom_mask": (self._custom_mask, self._custom_mask_label),
        }

    def restore_settings(self, settings: dict) -> None:
        """Show saved settings; a part that is not given stays as it is.

        ``recipe`` is a recipe in the form ``apply_recipe`` takes. The preview is not drawn
        here: settings arrive together with a calibration and a mask, and the shell draws once.
        """
        self._building_controls = True
        try:
            if "custom_calibration" in settings:
                self._custom_calibration, self._custom_calibration_label = settings["custom_calibration"]
            if "custom_mask" in settings:
                self._custom_mask, self._custom_mask_label = settings["custom_mask"]
            for combo, key in (
                (self.calibration_source_combo, "calibration_source"), (self.mask_source_combo, "mask_source"),
            ):
                index = combo.findData(settings.get(key))
                if index >= 0:
                    combo.setCurrentIndex(index)
            for operation, values in settings.get("controls", {}).items():
                for key, value in values.items():
                    widget = self._operation_param_widgets[operation][key]
                    if isinstance(widget, QCheckBox):
                        widget.setChecked(bool(value))
                    else:
                        widget.setRange(min(widget.minimum(), value), max(widget.maximum(), value))
                        widget.setValue(value)
            if settings.get("operation") in self._operation_buttons:
                self._operation_buttons[settings["operation"]].setChecked(True)
            if "scale" in settings:
                self._set_scale(settings["scale"])
            if "recipe" in settings:
                self._show_recipe(settings["recipe"])
        finally:
            self._building_controls = False
        self._sync_operation_group_visibility()
        self._refresh_source_status()
        self._settings_changed()


    def export_recipe(self):
        payload = self._build_recipe_payload()
        file_path, _ = choose_path(
            self,
            tr("reduction.dialog.export_recipe"),
            mode="save", default_name="reduction_recipe.yaml",
            file_filter=tr("reduction.filter.yaml_json_all"),
            key="reduction_recipe_export",
        )
        if not file_path:
            return

        path = Path(file_path)
        with path.open("w", encoding="utf-8") as handle:
            if path.suffix.lower() == ".json":
                json.dump(payload, handle, indent=2)
            else:
                yaml.safe_dump(payload, handle, sort_keys=False)
        self.parent_app.show_status(tr("reduction.status.recipe_exported", path=path))

    def _send_to_batch(self):
        payload = self._build_batch_payload()
        if hasattr(self.parent_app, "push_recipe_to_batch"):
            self.parent_app.push_recipe_to_batch(payload, source="reduction_tab")
        else:
            self.parent_app.show_status(tr("reduction.status.batch_unavailable"))

    def _remove_overlay_artists(self):
        if hasattr(self, 'image_viewer'):
            self.image_viewer.clear_overlays(group='reduction')
        self._overlay_artists = []

    def _draw_reduction_overlay(self, viewer):
        self._remove_overlay_artists()

        image = self._get_image_array()
        if image is None:
            return

        operation = self._selected_operation()
        cx, cy = self._active_center(image.shape)
        calibration = self._selected_calibration()
        overlay_note = ""
        q_min = self._op_float("q_min", 0.0)
        q_max = self._op_float("q_max", 0.1)
        styles = OVERLAY_STYLE
        angle_text = chi_convention_text(calibration)

        def _draw_angle_label(
            angle_deg: float,
            text: str,
            q_ref: float,
            radial_offset_px: float = 0.0,
            color: str = "#e5e7eb",
        ):
            point = chi_q_to_pixel(calibration, angle_deg, q_ref)
            if point is not None:
                px, py = point
                if radial_offset_px != 0.0:
                    vx = px - cx
                    vy = py - cy
                    norm = float(np.hypot(vx, vy))
                    if norm > 1e-9:
                        px += radial_offset_px * (vx / norm)
                        py += radial_offset_px * (vy / norm)
            else:
                radius_px = float(self._q_to_pixels(max(0.0, q_ref))) + float(radial_offset_px)
                dx, dy = chi_to_screen_vector(angle_deg, calibration=calibration)
                px = cx + dx * radius_px
                py = cy + dy * radius_px
            label_id = f"reduction-angle-label-{len(self._overlay_artists)}"
            label = viewer.add_text(
                label_id,
                px,
                py,
                text,
                group='reduction',
                color=color,
            )
            self._overlay_artists.append(label)

        def _draw_q_label(angle_deg: float, q_value: float, text: str, color: str = "#e5e7eb"):
            point = chi_q_to_pixel(calibration, angle_deg, q_value)
            if point is not None:
                px, py = point
            else:
                r = float(self._q_to_pixels(max(0.0, q_value)))
                dx, dy = chi_to_screen_vector(angle_deg, calibration=calibration)
                px = cx + dx * r
                py = cy + dy * r
            label_id = f"reduction-q-label-{len(self._overlay_artists)}"
            label = viewer.add_text(
                label_id,
                px,
                py,
                text,
                group='reduction',
                color=color,
                anchor=(0.0, 1.0),
            )
            self._overlay_artists.append(label)

        if operation == "circular_average":
            radius = float(self._q_to_pixels(q_max))
            circle = viewer.add_circle('reduction-qmax-circle', cx, cy, radius, group='reduction', color=styles["circular"]["edge"], width=1.6)
            self._overlay_artists.append(circle)
            if q_min > 0:
                r_min = float(self._q_to_pixels(q_min))
                circle_min = viewer.add_circle('reduction-qmin-circle', cx, cy, r_min, group='reduction', color=styles["circular"]["edge_soft"], width=1.0)
                self._overlay_artists.append(circle_min)
                _draw_q_label(0.0, q_min, f"qmin={q_min:.3f}")
            _draw_q_label(0.0, q_max, f"qmax={q_max:.3f}")
            overlay_note = f"Circular average: q <= {q_max:.4f} Å⁻¹"
        elif operation == "sector_average":
            start = self._op_float("angle_start", 0.0)
            end = self._op_float("angle_end", 360.0)
            span = (end - start) % 360.0
            dangle = 360.0 if np.isclose(span, 0.0) else span
            center = (start + 0.5 * dangle) % 360.0

            sector_mask = sector_roi_mask(calibration, start, end, q_min, q_max)
            if sector_mask is not None:
                sector_artist = viewer.add_mask_overlay('reduction-sector', sector_mask, group='reduction', color=styles["sector"]["color"], alpha=styles["sector"]["alpha"])
                self._overlay_artists.append(sector_artist)
            else:
                radius = float(self._q_to_pixels(q_max))
                sector_mask = self._screen_sector_mask(image.shape, cx, cy, radius, start, end)
                sector_artist = viewer.add_mask_overlay('reduction-sector-fallback', sector_mask, group='reduction', color=styles["sector"]["color"], alpha=styles["sector"]["alpha"])
                self._overlay_artists.append(sector_artist)

            _draw_angle_label(start, f"{start:.0f}\N{DEGREE SIGN}", q_max)
            _draw_angle_label(end, f"{end:.0f}\N{DEGREE SIGN}", q_max)
            _draw_q_label(center, q_min, f"qmin={q_min:.3f}")
            _draw_q_label(center, q_max, f"qmax={q_max:.3f}")
            overlay_note = f"Sector I(q): {start:.1f}\N{DEGREE SIGN} to {end:.1f}\N{DEGREE SIGN} ({angle_text})"
        else:
            line_mode = self._selected_line_mode()
            if line_mode == "angle":
                q0 = self._op_float("q0", 0.1)
                dq = self._op_float("dq", 0.01)
                r_inner = max(0.0, self._q_to_pixels(max(0.0, q0 - dq)))
                r_outer = max(r_inner + 1e-6, self._q_to_pixels(max(0.0, q0 + dq)))
                ring_mask = self._screen_ring_mask(image.shape, cx, cy, r_inner, r_outer)
                ring_artist = viewer.add_mask_overlay('reduction-line-chi-ring', ring_mask, group='reduction', color=styles["line_chi"]["color"], alpha=styles["line_chi"]["alpha"])
                self._overlay_artists.append(ring_artist)
                _draw_q_label(0.0, max(0.0, q0 - dq), f"q-={max(0.0, q0-dq):.3f}")
                _draw_q_label(0.0, q0 + dq, f"q+={q0+dq:.3f}")
                for ang, txt in ((0.0, "0"), (90.0, "90"), (270.0, "270")):
                    _draw_angle_label(ang, txt, q0 + dq, radial_offset_px=12.0, color="#fdba74")
                overlay_note = f"I(χ) at q: q0={q0:.4f} Å⁻¹, Δq={dq:.4f} Å⁻¹"
            else:
                # I(q) along line: radial stripe at azimuthal angle chi0 with half-width dq (Å⁻¹).
                chi0 = self._op_float("chi0", 0.0)
                dq_val = self._op_float("dq", 0.01)
                roi = line_q_roi_mask(calibration, chi0, dq_val, q_min, q_max)
                draw_guides = roi is None
                if roi is not None:
                    roi_artist = viewer.add_mask_overlay('reduction-line-q-roi', roi, group='reduction', color=styles["line_q"]["color"], alpha=styles["line_q"]["alpha"])
                    self._overlay_artists.append(roi_artist)

                # Draw the actual ROI: a radial stripe from beam center at angle chi0.
                # Extend a ray forward and backward from beam center to image edge.
                if draw_guides:
                    h, w = image.shape
                    ray_len = float(np.hypot(w, h))
                    dx, dy = chi_to_screen_vector(chi0, calibration=calibration)
                    # Centerline ray (bidirectional)
                    center_ray = viewer.add_polyline(
                        'reduction-line-q-center',
                        [cx - dx * ray_len, cx + dx * ray_len],
                        [cy - dy * ray_len, cy + dy * ray_len],
                        group='reduction',
                        color=styles["line_q"]["center"],
                        width=1.8,
                    )
                    self._overlay_artists.append(center_ray)

                    # Shaded band: offset perpendicular to chi0 by dq_px on each side
                    dq_px = self._q_to_pixels(dq_val)
                    if dq_px > 0:
                        perp_dx = -dy  # perpendicular unit vector
                        perp_dy = dx
                        for sign in (+1, -1):
                            band_line = viewer.add_polyline(
                                f'reduction-line-q-bound-{sign}',
                                [cx + sign * perp_dx * dq_px - dx * ray_len,
                                 cx + sign * perp_dx * dq_px + dx * ray_len],
                                [cy + sign * perp_dy * dq_px - dy * ray_len,
                                 cy + sign * perp_dy * dq_px + dy * ray_len],
                                group='reduction',
                                color=styles["line_q"]["bounds"],
                                width=1.0,
                            )
                            self._overlay_artists.append(band_line)
                _draw_angle_label(chi0, f"{chi0:.0f}\N{DEGREE SIGN}", q_max, radial_offset_px=10.0, color="#99f6e4")
                _draw_q_label(chi0, q_min, f"qmin={q_min:.3f}")
                _draw_q_label(chi0, q_max, f"qmax={q_max:.3f}")
                overlay_note = (
                    f"I(q) at χ: χ={chi0:.1f}\N{DEGREE SIGN}, Δq={dq_val:.4f} Å⁻¹ "
                    f"({angle_text})"
                )

        if overlay_note:
            note_artist = viewer.add_text(
                'reduction-note',
                8.0,
                18.0,
                overlay_note,
                group='reduction',
                color=styles["labels"]["note_text"],
                anchor=(0.0, 0.0),
            )
            self._overlay_artists.append(note_artist)

    def _screen_ring_mask(self, shape, cx, cy, r_inner, r_outer):
        yy, xx = np.indices(shape)
        rr = np.hypot(xx - float(cx), yy - float(cy))
        return (rr >= float(r_inner)) & (rr <= float(r_outer))

    def _screen_sector_mask(self, shape, cx, cy, radius, start_deg, end_deg):
        yy, xx = np.indices(shape)
        rr = np.hypot(xx - float(cx), yy - float(cy))
        angles = (np.degrees(np.arctan2(float(cy) - yy, xx - float(cx))) + 360.0) % 360.0
        span = (float(end_deg) - float(start_deg)) % 360.0
        if np.isclose(span, 0.0):
            in_angle = np.ones(shape, dtype=bool)
        else:
            center = (float(start_deg) + 0.5 * span) % 360.0
            delta = ((angles - center + 180.0) % 360.0) - 180.0
            in_angle = np.abs(delta) <= 0.5 * span
        return (rr <= float(radius)) & in_angle

    def update_plot(self, image_data=None):
        self._update_timer.stop()
        display_data = image_data if image_data is not None else self.image_data
        if display_data is None and hasattr(self.parent_app, "image_data"):
            display_data = self.parent_app.image_data

        if display_data is None:
            self._set_current_result(None)
            self._update_preview_plot(None)
            return

        self.image_data = display_data
        image_array, is_valid, error_msg = validate_and_prepare_image_array(display_data, use_converter=True)
        if not is_valid:
            self.result_summary.setText(
                error_msg or tr("reduction.status.display_update_failed")
            )
            self.parent_app.show_status(
                error_msg or tr("reduction.status.display_update_failed")
            )
            return

        self.result_summary.setText(
            tr("reduction.preview.image_loaded",
               width=image_array.shape[1], height=image_array.shape[0])
        )

        self._sync_geometry_controls(image_array.shape)
        self._compute_q_bounds(image_array.shape)
        self._refresh_auto_q_range(image_array.shape)
        self._refresh_source_status()
        super().update_plot(display_data)

        if self.auto_update_check.isChecked():
            self.refresh_preview()

    def _set_current_result(self, result, request=None) -> None:
        self._current_result = result
        self._current_request = request if result is not None else None
        self.export_button.setEnabled(result is not None)
        self.add_notebook_button.setEnabled(result is not None)

    def _add_to_notebook(self):
        if self._current_result is None:
            self.parent_app.show_status(tr("reduction.status.preview_before_export"))
            return
        plot_style = resolve_plot_style(self.parent_app)
        state = PlotState(curve_styles={0: CurveStyle(
            color=plot_style.line_color, line_width=min(8.0, max(1.0, plot_style.line_width)),
        )})
        try:
            figure = reduction_figure(
                self._current_request, self._current_result,
                title=tr(f"reduction.operation.{self._current_result.operation}"), state=state,
            )
            self.parent_app.add_to_notebook(figure)
        except Exception as exc:
            self.parent_app.report_error(tr("reduction.status.notebook_failed", error=exc), exc)
            return
        self.parent_app.show_status(tr("notebook.inserted", title=figure.title))

    def on_shared_state_activated(self):
        """Refresh reduction state when shared image/calibration/mask changes become active."""
        self.update_plot()

    def _add_tab_specific_status(self, info_lines):
        info_lines.append("")
        info_lines.append("=== REDUCTION STATUS ===")
        info_lines.append(f"Operation: {self._operation_labels[self._selected_operation()]}")
        info_lines.append(f"Mask enabled: {'Yes' if self._use_mask_enabled() else 'No'}")
        q_min = self._op_float("q_min")
        q_max = self._op_float("q_max")
        if q_min is not None and q_max is not None:
            info_lines.append(f"q crop: {q_min:.4f} to {q_max:.4f} 1/Å")
        if self._q_bounds:
            info_lines.append(
                f"qx range: {self._q_bounds['qx_min']:.4f} to {self._q_bounds['qx_max']:.4f} 1/Å"
            )
            info_lines.append(
                f"qz range: {self._q_bounds['qz_min']:.4f} to {self._q_bounds['qz_max']:.4f} 1/Å"
            )
        info_lines.append(f"Calibration source: {self.calibration_source_combo.currentData()}")
        info_lines.append(f"Mask source: {self.mask_source_combo.currentData()}")
        if self._current_result is not None:
            info_lines.append(f"Last preview: {self._current_result.operation}")
            info_lines.append(f"Preview points: {self._current_result.y.size}")
        else:
            info_lines.append("Last preview: None")
