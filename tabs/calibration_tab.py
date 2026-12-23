"""
Calibration Tab Module

This module contains the CalibrationApp class which provides the main
calibration interface for detector geometry and beam parameters.
"""

import os
import sys
import numpy as np

from PyQt6.QtWidgets import (
    QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout,
    QDoubleSpinBox, QLineEdit, QComboBox, QGridLayout, QCheckBox, QSpinBox, QFormLayout
)
from PyQt6.QtCore import Qt, QTimer

import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm
from matplotlib.backends.backend_qtagg import (
    FigureCanvasQTAgg as FigureCanvas,
    NavigationToolbar2QT as NavigationToolbar
)

# Import base class and configuration
from tabs.base_image_tab import BaseImageTab
from sciview.interfaces.theme.app_style import (
    AppStyle,
    apply_emphasis_button_style,
    apply_info_style,
    apply_status_led_style,
    apply_subtitle_style,
    setup_splitter_layout,
)
from sciview.interfaces.text import tr
from sciview.calibration.standards_db import STANDARDS
from sciview.interfaces.stable_qt.tools.ring_center import RingCenterCalculator
from sciview.session.session_cache import choose_path
from sciview.processing.calibration_geometry import q_to_pixel_radius
from sciview.processing.calibration_profiles import compute_calibration_profiles
from sciview.processing.provenance import geometry_values
from sciview.profiles.cms_profile import DEFAULT_CALIBRATION, get_file_status as get_profile_file_status
from sciview.settings.app_settings import MASK_BASE_DIR, PHYSICAL_CONSTANTS
from sciview.calibration.io import build_calibration_payload, write_calibration_yaml

# Get constants
HC_E = PHYSICAL_CONSTANTS['hc_over_e_eV_A']
# The beam may meet the detector plane far off the sensor; the fields only need some finite range.
BEAM_CENTER_LIMIT_PX = 1.0e6


class CalibrationApp(BaseImageTab):
    """Main calibration application widget"""

    MAX_RING_POINTS = 15  # ring-center pick slots; drives indicator count, cycling, and status text

    def __init__(self, parent_app):
        super().__init__(parent_app)
        
        # Initialize ring center calculator
        self.ring_calculator = RingCenterCalculator()

        # Picked ring points live here, not in the UI; the panel only shows pick-state dots.
        self._ring_points = [None] * self.MAX_RING_POINTS
        self.current_point_index = 0
        self.temp_markers = []  # Track temporary yellow markers
        self.ring_point_indicators = []

        # Load standards database
        self.standards_db = self._load_standards_db()
        self.selected_standard = None

        # Store 1D profile data for export
        self._profile_data = None
        self._last_profile_signature = None
        self._calibration_update_delay_ms = 150
        self._applying_ring_center = False
        # Numbers the fields show rounded: a shown calibration's, and the wavelength a typed energy stands for.
        self._shown_geometry = {}
        self._calibration_update_timer = QTimer(self)
        self._calibration_update_timer.setSingleShot(True)
        self._calibration_update_timer.timeout.connect(self.calibrate_and_update_status)
        self._profile_bins = 600
        
        # Build UI
        self._build_ui()

    def _build_ui(self):
        """Build the main user interface"""
        from PyQt6.QtWidgets import QSplitter
        
        # Main layout
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        # Main horizontal splitter: visualization area | controls area
        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        
        # Left side: Visualization area with vertical splitter for image | plot
        visualization_splitter = QSplitter(Qt.Orientation.Vertical)
        
        # Image panel (top)
        image_panel = self._create_image_panel()
        visualization_splitter.addWidget(image_panel)
        
        # Plot panel (bottom)
        plot_panel = self._create_plot_panel()
        visualization_splitter.addWidget(plot_panel)
        
        # Set initial sizes for visualization panels (image larger than plot)
        setup_splitter_layout(visualization_splitter, AppStyle.get_layout_ratios()['viz_splitter_ratio'])
        
        main_splitter.addWidget(visualization_splitter)

        # Right side: Controls area with vertical splitter for each panel
        controls_splitter = QSplitter(Qt.Orientation.Vertical)
        
        # Ring center calculation panel
        ring_center_panel = self._create_ring_center_panel()
        controls_splitter.addWidget(self.make_scrollable_panel(ring_center_panel))

        # Standards reference panel — pick a standard right after finding the ring
        # center, so its reference lines are up before fine-tuning parameters below.
        standards_panel = self._create_standards_panel()
        controls_splitter.addWidget(self.make_scrollable_panel(standards_panel))

        # Calibration parameters panel
        calibration_panel = self._create_calibration_panel()
        controls_splitter.addWidget(self.make_scrollable_panel(calibration_panel))
        
        # Set initial sizes for control panels with ring workflow first.
        control_ratios = [2, 1, 4]
        setup_splitter_layout(controls_splitter, control_ratios)
        
        main_splitter.addWidget(controls_splitter)

        # Set initial sizes for main areas (visualization larger than controls)
        setup_splitter_layout(main_splitter, AppStyle.get_layout_ratios()['main_splitter_ratio'])
        
        main_layout.addWidget(main_splitter)

        # Connect image viewer and matplotlib plot events
        self.image_viewer.mouse_pressed.connect(self.on_mouse_click)
        self.canvas_plot.mpl_connect('motion_notify_event', self.on_mouse_move)

    def _create_plot_panel(self):
        """Create the analysis plot panel"""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)  # Remove all spacing between elements
        
        # Title and plot scale controls in same line
        title_layout = QHBoxLayout()
        title_layout.setContentsMargins(0, 0, 0, 0)
        
        title = QLabel(tr("calibration.plot.title"))
        apply_subtitle_style(title)
        title_layout.addWidget(title)

        tip_label = QLabel(tr("calibration.plot.tip"))
        title_layout.addWidget(tip_label)
        
        title_layout.addStretch()  # Push scale controls to the right
        
        scale_label = QLabel(tr("calibration.plot.scale"))
        title_layout.addWidget(scale_label)
        
        self.scale_combo = QComboBox()
        for scale_id, label_id in (
            ("linear", "calibration.plot.scale_linear"),
            ("logx", "calibration.plot.scale_log_x"),
            ("logy", "calibration.plot.scale_log_y"),
            ("loglog", "calibration.plot.scale_log_xy"),
        ):
            self.scale_combo.addItem(tr(label_id), userData=scale_id)
        self.scale_combo.currentIndexChanged.connect(self.update_plot_calibration)
        self.scale_combo.setMinimumWidth(88)
        title_layout.addWidget(self.scale_combo)

        btn_export_1d = QPushButton(tr("calibration.plot.export"))
        btn_export_1d.setMinimumWidth(88)
        btn_export_1d.clicked.connect(self.export_1d_profiles)
        title_layout.addWidget(btn_export_1d)

        layout.addLayout(title_layout)

        # Create matplotlib plot with tighter margins
        self.fig_plot, self.ax_plot = plt.subplots(figsize=(6.0, 2.8))
        # Reduce margins around the plot
        self.fig_plot.subplots_adjust(left=0.08, bottom=0.15, right=0.99, top=0.99)
        
        self.canvas_plot = FigureCanvas(self.fig_plot)
        layout.addWidget(self.canvas_plot)
        
        # Use more compact navigation toolbar or remove it
        toolbar = NavigationToolbar(self.canvas_plot, self)
        layout.addWidget(toolbar)
        
        return panel

    def _create_calibration_panel(self):
        """Create the calibration parameters panel"""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(*([AppStyle.LAYOUT['panel_inner_margin']] * 4))
        
        # Title
        title = QLabel(tr("calibration.parameters.title"))
        apply_subtitle_style(title)
        layout.addWidget(title)
        
        # Parameter spinboxes using config defaults
        params_form = QFormLayout()
        self.configure_adaptive_form_layout(params_form)
        calibration_params = [
            ("spin_x", (tr("calibration.beam_center_x"), -BEAM_CENTER_LIMIT_PX, BEAM_CENTER_LIMIT_PX, DEFAULT_CALIBRATION['beam_center_x'], 1)),
            ("spin_y", (tr("calibration.beam_center_y"), -BEAM_CENTER_LIMIT_PX, BEAM_CENTER_LIMIT_PX, DEFAULT_CALIBRATION['beam_center_y'], 1)),
            ("spin_orient", (tr("calibration.detector_orientation"), -180, 180, DEFAULT_CALIBRATION['detector_orient_deg'], 1)),
            ("spin_tilt", (tr("calibration.detector_tilt"), -180, 180, DEFAULT_CALIBRATION['detector_tilt_deg'], 1)),
            ("spin_phi", (tr("calibration.detector_phi"), -180, 180, DEFAULT_CALIBRATION['detector_phi_deg'], 1)),
            ("spin_dist", (tr("calibration.distance"), 0.001, 200, DEFAULT_CALIBRATION['distance_m'], 0.001)),
            ("spin_pixel", (tr("calibration.pixel_size"), 0, 5000, DEFAULT_CALIBRATION['pixel_size_um'], 0.1)),
        ]
        
        for attr, params in calibration_params:
            setattr(self, attr, self._create_spin(*params, parent=params_form))
        self.spin_x.setToolTip(tr("calibration.beam_center.tooltip"))
        self.spin_y.setToolTip(tr("calibration.beam_center.tooltip"))

        # Wavelength/Energy section: two fields for one wavelength.
        self.spin_wl_ang = QDoubleSpinBox()
        self.spin_wl_ang.setDecimals(4)
        self.spin_energy_ev = QDoubleSpinBox()
        # Any positive value a field can show; each limit is the other field's limit for the same radiation,
        # so neither field can be given a value the other has to clamp.
        smallest_wavelength = 10.0 ** -self.spin_wl_ang.decimals()
        smallest_energy = 10.0 ** -self.spin_energy_ev.decimals()
        self.spin_wl_ang.setRange(smallest_wavelength, HC_E / smallest_energy)
        self.spin_energy_ev.setRange(smallest_energy, HC_E / smallest_wavelength)

        self.spin_wl_ang.setSingleStep(0.001)
        self.spin_wl_ang.setValue(DEFAULT_CALIBRATION['wavelength_A'])
        self.spin_wl_ang.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.spin_wl_ang.setMinimumWidth(AppStyle.wide_input_min_width())
        self.spin_wl_ang.setKeyboardTracking(False)
        self.spin_wl_ang.valueChanged.connect(self.on_wavelength_changed)
        self.spin_wl_ang.editingFinished.connect(self._apply_pending_update)
        params_form.addRow(QLabel(tr("calibration.wavelength")), self._right_aligned_field_row(self.spin_wl_ang))

        self.spin_energy_ev.setSingleStep(1.0)
        self.spin_energy_ev.setValue(DEFAULT_CALIBRATION['energy_eV'])
        self.spin_energy_ev.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.spin_energy_ev.setMinimumWidth(AppStyle.wide_input_min_width())
        self.spin_energy_ev.setKeyboardTracking(False)
        self.spin_energy_ev.valueChanged.connect(self.on_energy_changed)
        self.spin_energy_ev.editingFinished.connect(self._apply_pending_update)
        energy_label = QLabel(tr("calibration.energy"))
        params_form.addRow(energy_label, self._right_aligned_field_row(self.spin_energy_ev))

        layout.addLayout(params_form)

        # Action buttons
        btns_layout = QHBoxLayout()
        btn_cal = QPushButton(tr("calibration.action.calibrate"))
        btn_cal.clicked.connect(self.calibrate_and_update_status)
        btn_cal.setMinimumWidth(AppStyle.action_button_min_width())
        apply_emphasis_button_style(btn_cal)
        btns_layout.addWidget(btn_cal)
        btn_export = QPushButton(tr("calibration.action.export"))
        btn_export.clicked.connect(self.export_calibration)
        # btn_export.setMaximumWidth(90)
        btns_layout.addWidget(btn_export)
        layout.addLayout(btns_layout)
        
        layout.addStretch()
        return panel

    def _create_ring_center_panel(self):
        """Create the ring center calculation panel"""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(*([AppStyle.LAYOUT['panel_inner_margin']] * 4))
        
        # Title
        title = QLabel(tr("calibration.ring.title"))
        apply_subtitle_style(title)
        layout.addWidget(title)
        
        # Instructions
        instructions_label = QLabel(tr("calibration.ring.instructions"))
        instructions_label.setWordWrap(True)
        apply_info_style(instructions_label)
        layout.addWidget(instructions_label)

        # Snap options come first so they're set before the user starts picking.
        snap_row = QHBoxLayout()
        snap_row.setContentsMargins(0, 0, 0, 0)
        snap_row.setSpacing(AppStyle.LAYOUT['section_spacing'])
        self.snap_to_max_check = QCheckBox(tr("calibration.ring.snap_to_peak"))
        self.snap_to_max_check.setToolTip(tr("calibration.ring.snap_tooltip"))
        self.snap_to_max_check.setChecked(True)
        snap_row.addWidget(self.snap_to_max_check)

        window_label = QLabel(tr("calibration.ring.window"))
        window_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        window_label.setMinimumWidth(AppStyle.inline_label_width())
        snap_row.addWidget(window_label)

        self.snap_window_spin = QSpinBox()
        self.snap_window_spin.setRange(3, 15)
        self.snap_window_spin.setSingleStep(2)
        self.snap_window_spin.setValue(5)
        self.snap_window_spin.setToolTip(tr("calibration.ring.window_tooltip"))
        self.snap_window_spin.setFixedWidth(AppStyle.compact_input_min_width())
        snap_row.addWidget(self.snap_window_spin)

        px_label = QLabel(tr("calibration.ring.pixels"))
        px_label.setMinimumWidth(AppStyle.unit_label_width())
        snap_row.addWidget(px_label)
        snap_row.addStretch()
        layout.addLayout(snap_row)

        # Pick-state LEDs sit right under the snap options so picking progress
        # is visible before the user reaches the Calculate button below.
        # The actual (x, y) values live in self._ring_points, not in any widget.
        # Plain QLabel dots: this is a status readout, not a clickable control.
        indicators_row = QHBoxLayout()
        indicators_row.setContentsMargins(0, 0, 0, 0)
        indicators_row.setSpacing(AppStyle.LAYOUT['section_spacing'])
        self.ring_point_indicators = []
        for i in range(self.MAX_RING_POINTS):
            indicator = QLabel()
            tooltip_id = "calibration.ring.point_required" if i < 3 else "calibration.ring.point_optional"
            indicator.setToolTip(tr(tooltip_id, number=i + 1))
            apply_status_led_style(indicator, state='off')
            self.ring_point_indicators.append(indicator)
            indicators_row.addWidget(indicator)
        indicators_row.addStretch()
        layout.addLayout(indicators_row)

        # Calculate is only clickable once enough points are picked.
        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(AppStyle.LAYOUT['section_spacing'])
        self.calc_ring_button = QPushButton(tr("calibration.ring.calculate"))
        self.calc_ring_button.clicked.connect(self.calculate_ring_center)
        self.calc_ring_button.setMinimumWidth(AppStyle.action_button_min_width())
        self.calc_ring_button.setEnabled(False)
        apply_emphasis_button_style(self.calc_ring_button)
        controls_row.addWidget(self.calc_ring_button)

        clear_button = QPushButton(tr("calibration.action.clear"))
        clear_button.clicked.connect(self.clear_ring_points)
        controls_row.addWidget(clear_button)
        controls_row.addStretch()
        layout.addLayout(controls_row)

        # Result display
        self.ring_result_label = QLabel("")
        self.ring_result_label.setWordWrap(True)
        apply_info_style(self.ring_result_label)
        layout.addWidget(self.ring_result_label)

        self._update_ring_picking_state()

        return panel

    def _create_standards_panel(self):
        """Create the standards reference panel"""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(*([AppStyle.LAYOUT['panel_inner_margin']] * 4))

        title = QLabel(tr("calibration.standard.title"))
        apply_subtitle_style(title)
        layout.addWidget(title)

        # Dropdown menu
        self.standards_combo = QComboBox()
        self.standards_combo.addItem(tr("calibration.standard.none"), userData=None)
        for mat in sorted(self.standards_db.keys()):
            self.standards_combo.addItem(mat, userData=mat)
        self.standards_combo.currentIndexChanged.connect(
            lambda _index: self.on_standard_selected(self.standards_combo.currentData())
        )
        layout.addWidget(self.standards_combo)
        self.standards_combo.setMaximumHeight(32)

        self.show_standard_rings_check = QCheckBox(tr("calibration.standard.show_rings"))
        self.show_standard_rings_check.setChecked(False)
        self.show_standard_rings_check.setEnabled(False)
        self.show_standard_rings_check.setToolTip(tr("calibration.standard.show_rings_tooltip"))
        self.show_standard_rings_check.toggled.connect(self._refresh_standard_rings)
        layout.addWidget(self.show_standard_rings_check)

        # Info label
        self.standards_info_label = QLabel(tr("calibration.standard.instructions"))
        self.standards_info_label.setWordWrap(True)
        apply_info_style(self.standards_info_label)
        layout.addWidget(self.standards_info_label)

        panel.setMaximumHeight(AppStyle.LAYOUT['compact_panel_max_height'])

        return panel

    def _create_spin(self, label, mn, mx, default, step, *, parent):
        """Create a labeled spin box with status update connection"""
        form = parent if isinstance(parent, QFormLayout) else None
        if form is not None:
            row = None
            lay = None
        else:
            lay = QHBoxLayout()
            lay.addWidget(QLabel(label))

        spin = QDoubleSpinBox()
        spin.setRange(mn, mx)
        spin.setSingleStep(step)
        spin.setValue(default)
        spin.setDecimals(4 if step < 0.01 else 2)
        spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        spin.setMinimumWidth(AppStyle.wide_input_min_width())
        # A typed number counts once it is entered or the field is left, not digit by digit.
        spin.setKeyboardTracking(False)
        spin.valueChanged.connect(self._schedule_calibration_update)
        spin.editingFinished.connect(self._apply_pending_update)

        if form is not None:
            form.addRow(QLabel(label), self._right_aligned_field_row(spin))
        else:
            lay.addWidget(spin)
            parent.addLayout(lay)
        return spin

    @staticmethod
    def _right_aligned_field_row(widget):
        """Wrap a field widget so it stays aligned to the right edge of the form row."""
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addStretch()
        lay.addWidget(widget)
        return row

    def _schedule_calibration_update(self, *_args):
        if not self._applying_ring_center:
            self._clear_calculated_ring()
        if hasattr(self, 'image_viewer'):
            self.image_viewer.clear_overlays(group='standard-rings')
        self.parent_app.show_status(tr("calibration.status.pending"))
        self._calibration_update_timer.start(self._calibration_update_delay_ms)

    def _apply_pending_update(self):
        """Enter or leaving a field applies a waiting change without the delay that gathers held steps."""
        if self._calibration_update_timer.isActive():
            self._calibration_update_timer.start(0)

    def _clear_calculated_ring(self) -> None:
        if hasattr(self, 'calculated_ring_center'):
            del self.calculated_ring_center
        if hasattr(self, 'image_viewer'):
            self.image_viewer.clear_overlays(group='ring-center')
        if hasattr(self, 'ring_result_label'):
            self._update_ring_picking_state()

    def _load_standards_db(self):
        """Load standards database"""
        return dict(STANDARDS)

    def _draw_beam_center_overlay(self, viewer, center_x: float, center_y: float) -> None:
        viewer.add_crosshair(
            'shared-beam-center',
            center_x,
            center_y,
            group='shared-image-overlays',
            color='#ff0000',
        )

    def _set_ring_point_indicator(self, index, state):
        """Set a single pick-state LED: 'off', 'good', 'warn' (outlier), or 'error' (fit failed)."""
        apply_status_led_style(self.ring_point_indicators[index], state=state)

    def _update_ring_picking_state(self):
        """Gate the Calculate button and show a short picking-progress hint."""
        picked = sum(1 for point in self._ring_points if point is not None)
        self.calc_ring_button.setEnabled(picked >= 3)
        if picked < 3:
            self.ring_result_label.setText(
                tr("calibration.ring.points_needed", picked=picked, total=self.MAX_RING_POINTS)
            )
        else:
            self.ring_result_label.setText(
                tr("calibration.ring.points_picked", picked=picked, total=self.MAX_RING_POINTS)
            )

    def calculate_ring_center(self):
        """Calculate the center of a circle from multiple points, auto-excluding outliers on failure"""
        picked_indices = [i for i, point in enumerate(self._ring_points) if point is not None]
        points = [self._ring_points[i] for i in picked_indices]

        try:
            # calculate_center_robust retries with the worst point dropped if the plain fit fails.
            ux, uy, radius, used_positions, dropped_positions = self.ring_calculator.calculate_center_robust(points)
            used_indices = [picked_indices[p] for p in used_positions]
            dropped_indices = [picked_indices[p] for p in dropped_positions]
            used_points = [points[p] for p in used_positions]

            # Store the calculated center
            self.calculated_ring_center = (ux, uy)

            # Apply calculated center directly to beam position controls.
            self._applying_ring_center = True
            try:
                self.spin_x.setValue(ux)
                self.spin_y.setValue(uy)
            finally:
                self._applying_ring_center = False
            self.calibrate_and_update_status()

            for i in dropped_indices:
                self._set_ring_point_indicator(i, 'warn')  # auto-excluded outlier

            # Flag any used point whose fit residual stands out from the rest as an outlier,
            # reusing the calculator's own fit-quality tolerance (single source of truth).
            outlier_tolerance = radius * self.ring_calculator.max_relative_radius_std
            for i, (x, y) in zip(used_indices, used_points):
                residual = abs(((x - ux) ** 2 + (y - uy) ** 2) ** 0.5 - radius)
                self._set_ring_point_indicator(i, 'warn' if residual > outlier_tolerance else 'good')

            # Fit score reuses the calculator's own quality metric (0-1, higher is better).
            quality = self.ring_calculator.validate_ring_quality(used_points, (ux, uy))
            fit_score_pct = quality['quality_score'] * 100.0
            result_id = "calibration.ring.result_excluded" if dropped_indices else "calibration.ring.result"
            result_values = {
                "x": ux,
                "y": uy,
                "radius": radius,
                "score": fit_score_pct,
            }
            if dropped_indices:
                result_values["count"] = len(dropped_indices)
            result_text = tr(result_id, **result_values)
            self.ring_result_label.setText(result_text)
            
            # Mark points and center on the raw image
            if hasattr(self, 'image_viewer') and self.image_data is not None:
                self.image_viewer.clear_overlays(group='ring-center')

                # Plot the points used in the fit
                xs, ys = zip(*used_points)
                self.image_viewer.add_points('ring-points', xs, ys, group='ring-center', color='#00ffff', size=9.0, pen='#0000ff')
                
                # Plot the calculated center
                self.image_viewer.add_points('ring-center-point', [ux], [uy], group='ring-center', color='#ff0000', size=12.0, symbol='+')
                
                # Draw the circle
                self.image_viewer.add_circle('ring-center-circle', ux, uy, radius, group='ring-center', color='#ff0000', width=2.0)
            
            status_id = "calibration.ring.status_outliers" if dropped_indices else "calibration.ring.status_calculated"
            status_values = {
                "x": ux,
                "y": uy,
                "count": len(used_points),
            }
            if dropped_indices:
                status_values["excluded"] = len(dropped_indices)
            status_message = tr(status_id, **status_values)
            self.parent_app.show_status(status_message)
            
            # Update status info to show ring center calculation
            self.update_status_info()
            
        except ValueError as e:
            for i in picked_indices:
                self._set_ring_point_indicator(i, 'error')
            self.ring_result_label.setText(tr("calibration.ring.fit_failed", error=str(e)))
            self.parent_app.show_status(tr("calibration.ring.fit_error", error=str(e)))
        except Exception as e:
            for i in picked_indices:
                self._set_ring_point_indicator(i, 'error')
            self.ring_result_label.setText(tr("calibration.ring.fit_failed", error=str(e)))
            self.parent_app.show_status(tr("calibration.ring.fit_error", error=str(e)))

    def clear_ring_points(self):
        """Clear all picked ring points, indicators, and markers"""
        self._ring_points = [None] * self.MAX_RING_POINTS
        for index in range(len(self.ring_point_indicators)):
            self._set_ring_point_indicator(index, 'off')

        # Clear temporary yellow markers
        self.temp_markers = []
        if hasattr(self, 'image_viewer'):
            self.image_viewer.clear_overlays(group='ring-temp')
        self._clear_calculated_ring()

        self.current_point_index = 0
        self._update_ring_picking_state()
        self.parent_app.show_status(tr("calibration.ring.cleared"))

    def _add_tab_specific_status(self, info_lines):
        """Add calibration-specific status information"""
        info_lines.append("")  # Blank line separator
        
        # === RING CENTER STATUS ===
        info_lines.append(tr("calibration.ring.status_heading"))
        ring_points_count = sum(1 for point in self._ring_points if point is not None)
        info_lines.append(
            tr(
                "calibration.ring.status_count",
                count=ring_points_count,
                total=self.MAX_RING_POINTS,
            )
        )
        if hasattr(self, 'calculated_ring_center'):
            cx, cy = self.calculated_ring_center
            info_lines.append(tr("calibration.ring.status_center", x=cx, y=cy))
        else:
            info_lines.append(tr("calibration.ring.status_not_calculated"))
        
        # === STANDARDS STATUS ===
        if self.selected_standard:
            info_lines.append("")
            info_lines.append(tr("calibration.standard.status_heading"))
            info_lines.append(tr("calibration.status.selected", standard=self.selected_standard))
            qvals = self.standards_db.get(self.selected_standard, [])
            info_lines.append(tr("calibration.standard.reference_lines", count=len(qvals)))

    def calibrate_and_update_status(self):
        """Update calibration and status information"""
        self._calibration_update_timer.stop()
        self.update_plot_calibration()
        self.update_status_info()
        self.parent_app.show_status(tr("calibration.status.updated"))

    def on_wavelength_changed(self, *_args):
        """The wavelength field was edited: the energy field follows."""
        self._show_energy()
        self._schedule_calibration_update()

    def on_energy_changed(self, *_args):
        """The energy field was edited: its wavelength is used exactly, and the wavelength field shows it rounded."""
        wavelength = HC_E / self.spin_energy_ev.value()
        self._shown_geometry["wavelength_A"] = wavelength
        self.spin_wl_ang.blockSignals(True)
        self.spin_wl_ang.setValue(wavelength)
        self.spin_wl_ang.blockSignals(False)
        self._schedule_calibration_update()

    def _show_energy(self) -> None:
        """The energy field shows the wavelength the calculation uses."""
        self.spin_energy_ev.blockSignals(True)
        self.spin_energy_ev.setValue(HC_E / self._geometry_value("wavelength_A"))
        self.spin_energy_ev.blockSignals(False)

    def _geometry_fields(self) -> dict:
        return {
            "wavelength_A": self.spin_wl_ang,
            "beam_x": self.spin_x,
            "beam_y": self.spin_y,
            "det_orient": self.spin_orient,
            "det_tilt": self.spin_tilt,
            "det_phi": self.spin_phi,
            "distance_m": self.spin_dist,
            "pixel_size_um": self.spin_pixel,
        }

    def get_session_state(self) -> dict:
        """Serialize calibration parameters for restart restore."""
        return {key: self._geometry_value(key) for key in self._geometry_fields()}

    def restore_session_state(self, state: dict) -> None:
        """Restore calibration parameters from the last saved session."""
        saved = {key: float(state[key]) for key in self._geometry_fields() if state.get(key) is not None}
        for key, value in saved.items():
            self._geometry_fields()[key].setValue(value)
        # A field rounds what it shows; the saved number stays the one used.
        self._shown_geometry.update(saved)
        self._show_energy()

    def show_geometry(self, calibration) -> None:
        """Show a calibration's numbers in the fields; showing them is not an edit."""
        self.show_values(geometry_values(calibration))

    def show_values(self, geometry: dict) -> None:
        """Show these numbers in the fields, as read earlier with ``get_session_state``."""
        # An edit still waiting to be applied was to the numbers these replace.
        self._calibration_update_timer.stop()
        self._shown_geometry = dict(geometry)
        for key, spin in self._geometry_fields().items():
            value = self._shown_geometry.get(key)
            if value is None:
                continue
            spin.blockSignals(True)
            spin.setRange(min(spin.minimum(), value), max(spin.maximum(), value))
            spin.setValue(value)
            spin.blockSignals(False)
        self._show_energy()

    def _geometry_value(self, key: str) -> float:
        """A field that still displays a shown number stands for that number, not its rounding."""
        spin = self._geometry_fields()[key]
        shown = self._shown_geometry.get(key)
        if shown is not None and abs(spin.value() - shown) <= 0.5 * 10 ** -spin.decimals() * (1 + 1e-9):
            return shown
        return spin.value()


    def _draw_standard_lines(self):
        """Draw vertical lines for selected standard in 1D plot"""
        if self.selected_standard:
            qvals = self.standards_db.get(self.selected_standard, [])
            for q in qvals:
                self.ax_plot.axvline(q, color='magenta', linestyle='--', linewidth=1.5, alpha=0.7)

    def _refresh_standard_rings(self, *_args):
        """Draw the selected standard's q positions as detector rings."""
        if not hasattr(self, 'image_viewer'):
            return
        self.image_viewer.clear_overlays(group='standard-rings')
        if self.image_data is None or not self.show_standard_rings_check.isChecked() or not self.selected_standard:
            return

        calibration = getattr(self.image_data, 'calibration', None)
        if calibration is None:
            calibration = self.calibration
        if calibration is None:
            return

        center_x = self.spin_x.value()
        center_y = self.spin_y.value()
        for index, q_value in enumerate(self.standards_db.get(self.selected_standard, [])):
            radius = q_to_pixel_radius(calibration, q_value)
            if radius is not None:
                self.image_viewer.add_circle(
                    f'standard-ring-{index}',
                    center_x,
                    center_y,
                    radius,
                    group='standard-rings',
                    color='#ff00ff',
                    width=1.5,
                )

    def on_standard_selected(self, standard):
        """Handle standard material selection"""
        if standard is None:
            self.selected_standard = None
            self.show_standard_rings_check.setChecked(False)
            self.show_standard_rings_check.setEnabled(False)
            self.standards_info_label.setText(tr("calibration.standard.instructions"))
        else:
            self.selected_standard = standard
            self.show_standard_rings_check.setEnabled(True)
            qvals = self.standards_db.get(standard, [])
            self.standards_info_label.setText(
                tr("calibration.standard.showing", count=len(qvals), standard=standard)
            )
        self._refresh_standard_rings()
        self.update_plot_calibration()

        # === STANDARDS STATUS ===
        try:
            if self.selected_standard:
                self.info_lines.append("")
                self.info_lines.append(tr("calibration.standard.status_heading"))
                self.info_lines.append(
                    tr("calibration.status.selected", standard=self.selected_standard)
                )
                qvals = self.standards_db.get(self.selected_standard, [])
                self.info_lines.append(
                    tr("calibration.standard.reference_lines", count=len(qvals))
                )
        except Exception as e:
            print(f"Error updating standards status: {e}")

    def update_plot(self, image_data=None):
        """Update 2D image viewer and 1D calibration plots/crosshair."""
        super().update_plot(image_data)
        if self.image_data is not None:
            plot_xlim, plot_ylim = self.ax_plot.get_xlim(), self.ax_plot.get_ylim()
            plot_xlim_valid = not np.allclose(plot_xlim, (0, 1))
            plot_ylim_valid = not np.allclose(plot_ylim, (0, 1))
            self._update_1d_plots(plot_xlim, plot_ylim, plot_xlim_valid, plot_ylim_valid)

    def on_shared_state_activated(self):
        """Refresh calibration tab state when tab becomes active."""
        self.update_plot_calibration()

    def update_plot_calibration(self):
        """Update plots based on current calibration and image data"""
        if self.image_data is None:
            # With no image on screen the fields still are the shared calibration, as for a Notebook figure.
            shared = getattr(self.parent_app, "calibration", None)
            if shared is not None:
                self._apply_fields(shared)
                self.parent_app.publish_shared_calibration(shared, source_tab=self)
            self._refresh_standard_rings()
            return
        
        # Store current limits for 1D plot
        plot_xlim, plot_ylim = self.ax_plot.get_xlim(), self.ax_plot.get_ylim()
        plot_xlim_valid = not np.allclose(plot_xlim, (0, 1))
        plot_ylim_valid = not np.allclose(plot_ylim, (0, 1))

        if getattr(self.image_viewer, 'source_array', None) is None:
            super().update_plot()
        
        # Then, update the 1D plots
        self._update_1d_plots(plot_xlim, plot_ylim, plot_xlim_valid, plot_ylim_valid)
    
    def _apply_fields(self, calibration) -> None:
        """Give a calibration the numbers the fields show."""
        value = self._geometry_value
        calibration.set_beam_position(value("beam_x"), value("beam_y"))
        calibration.set_angles(det_orient=value("det_orient"), det_tilt=value("det_tilt"), det_phi=value("det_phi"))
        calibration.set_distance(value("distance_m"))
        calibration.set_pixel_size(pixel_size_um=value("pixel_size_um"))
        calibration.set_wavelength(value("wavelength_A"))
        calibration.clear_maps()

    def _update_1d_plots(self, plot_xlim, plot_ylim, plot_xlim_valid, plot_ylim_valid):
        """Update the 1D analysis plots"""
        # Update calibration if SciAnalysis is available
        if self.scianalysis_available and self.image_data:
            if not hasattr(self.image_data, 'calibration') or self.image_data.calibration is None:
                if hasattr(self.parent_app, 'calibration') and self.parent_app.calibration is not None:
                    self.image_data.calibration = self.parent_app.calibration
                elif hasattr(self, 'calibration') and self.calibration is not None:
                    self.image_data.calibration = self.calibration
                else:
                    from sciview.profiles.cms_profile import get_calibration_class
                    cal_cls = get_calibration_class()
                    self.image_data.calibration = cal_cls(wavelength_A=self.spin_wl_ang.value())

            height, width = self.image_data.data.shape
            self.image_data.calibration.width = width
            self.image_data.calibration.height = height

            self._apply_fields(self.image_data.calibration)

            # Publish updated calibration so other tabs consume the same object.
            if hasattr(self.parent_app, 'publish_shared_calibration'):
                self.parent_app.publish_shared_calibration(self.image_data.calibration, source_tab=self)

            self._refresh_shared_image_overlays()
            self._refresh_standard_rings()


            # cal = self.calibration
            # cal.set_beam_position(self.spin_x.value(), self.spin_y.value())
            # cal.set_angles(det_orient=self.spin_orient.value(), det_tilt=self.spin_tilt.value(), det_phi=self.spin_phi.value())
            # cal.set_distance(self.spin_dist.value())
            # cal.set_pixel_size(pixel_size_um=self.spin_pixel.value())
            # cal.set_wavelength(self.spin_wl_ang.value())
            
            # # Set detector dimensions if image data is available
            # if hasattr(self.image_data, 'data'):
            #     height, width = self.image_data.data.shape
            #     cal.width = width
            #     cal.height = height
            
            # cal.clear_maps()
            
            # Re-assign the updated calibration to the image data
            # This is crucial for Q-space calculations to use the new parameters
            # self.image_data.calibration = cal
            
            # Calculate Q-space preview profiles using the backend fast path.
            try:
                profiles = compute_calibration_profiles(
                    image=self.image_data.data,
                    calibration=self.image_data.calibration,
                    bins=self._profile_bins,
                    sector_dangle_deg=5.0,
                )
                circ = profiles.circular
                hor_1 = profiles.horizontal_0
                hor_2 = profiles.horizontal_180
                ver_1 = profiles.vertical_90
                ver_2 = profiles.vertical_270
            except Exception as e:
                # If Q-space analysis fails, clear the plot and show error
                print(f"Warning: Q-space analysis failed: {e}")
                self._profile_data = None
                self._clear_1d_plots()
                return
        else:
            # SciAnalysis not available - clear plots and show message
            self._profile_data = None
            self._clear_1d_plots()
            return

        # Store profile data for export
        self._profile_data = profiles.as_dict()

        # Update 1D plot with real data
        self._draw_1d_plots(circ, hor_1, hor_2, ver_1, ver_2, plot_xlim, plot_ylim, plot_xlim_valid, plot_ylim_valid)

    def _clear_1d_plots(self):
        """Clear 1D plots when SciAnalysis is not available or analysis fails"""
        self.ax_plot.clear()
        self._last_profile_signature = None
        body_font = AppStyle.matplotlib_font_size('body')
        caption_font = AppStyle.matplotlib_font_size('caption')
        small_font = AppStyle.matplotlib_font_size('small')
        self.ax_plot.text(0.5, 0.5, tr("calibration.plot.no_analysis"),
                         transform=self.ax_plot.transAxes, 
                         ha='center', va='center', 
                         fontsize=body_font, color='gray',
                         bbox=dict(boxstyle='round,pad=0.5', facecolor='lightgray', alpha=0.7))
        self.ax_plot.set_xlabel(tr("calibration.plot.q_axis"), fontsize=caption_font)
        self.ax_plot.set_ylabel(tr("calibration.plot.intensity_axis"), fontsize=caption_font)
        self.ax_plot.tick_params(labelsize=small_font)
        AppStyle.apply_matplotlib_figure_theme(self.fig_plot)
        self.canvas_plot.draw()
    
    def _draw_1d_plots(self, circ, hor_1, hor_2, ver_1, ver_2, plot_xlim, plot_ylim, plot_xlim_valid, plot_ylim_valid):
        """Draw the 1D plots with given data"""
        # Update 1D plot
        self.ax_plot.clear()
        caption_font = AppStyle.matplotlib_font_size('caption')
        small_font = AppStyle.matplotlib_font_size('small')
        self.ax_plot.plot(circ.x, circ.y, label=tr("calibration.plot.circular_average"), color='#44EE44', linewidth=1.5)
        self.ax_plot.plot(hor_1.x, hor_1.y, label=tr("calibration.plot.horizontal_0"), color='#EE6622', linewidth=1.2)
        self.ax_plot.plot(hor_2.x, hor_2.y, label=tr("calibration.plot.horizontal_180"), color='#EE2266', linewidth=1.2)
        self.ax_plot.plot(ver_1.x, ver_1.y, label=tr("calibration.plot.vertical_90"), color='#2266EE', linewidth=1.2)
        self.ax_plot.plot(ver_2.x, ver_2.y, label=tr("calibration.plot.vertical_270"), color='#6622EE', linewidth=1.2)

        # Draw standard lines if selected
        self._draw_standard_lines()

        # Set labels and legend with smaller fonts
        self.ax_plot.set_xlabel(tr("calibration.plot.q_axis"), fontsize=caption_font)
        self.ax_plot.set_ylabel(tr("calibration.plot.intensity_axis"), fontsize=caption_font)
        self.ax_plot.legend(fontsize=small_font, loc='best', frameon=False)
        self.ax_plot.tick_params(labelsize=small_font)
        
        # Apply scaling options properly
        ps = self.scale_combo.currentData()
        if ps == 'linear':
            self.ax_plot.set_xscale('linear')
            self.ax_plot.set_yscale('linear')
        elif ps == 'logx':
            self.ax_plot.set_xscale('log')
            self.ax_plot.set_yscale('linear')
        elif ps == 'logy':
            self.ax_plot.set_xscale('linear')
            self.ax_plot.set_yscale('log')
        elif ps == 'loglog':
            self.ax_plot.set_xscale('log')
            self.ax_plot.set_yscale('log')

        circ_x = np.asarray(circ.x)
        circ_y = np.asarray(circ.y)
        finite_x = circ_x[np.isfinite(circ_x)]
        finite_y = circ_y[np.isfinite(circ_y)]
        profile_signature = (
            ps,
            int(circ_x.size),
            float(np.min(finite_x)) if finite_x.size else None,
            float(np.max(finite_x)) if finite_x.size else None,
            float(np.min(finite_y)) if finite_y.size else None,
            float(np.max(finite_y)) if finite_y.size else None,
        )
        signature_changed = profile_signature != self._last_profile_signature
        
        # Restore limits only if they were meaningful and scale hasn't changed
        if plot_xlim_valid and plot_ylim_valid and not signature_changed:
            try:
                if ps in ['logx', 'loglog'] and plot_xlim[0] <= 0:
                    pass  # Log scale incompatible with stored limits
                elif ps in ['logy', 'loglog'] and plot_ylim[0] <= 0:
                    pass  # Log scale incompatible with stored limits
                else:
                    self.ax_plot.set_xlim(plot_xlim)
                    self.ax_plot.set_ylim(plot_ylim)
            except ValueError:
                pass  # If setting limits fails, let matplotlib autoscale
        
        # Ensure plot fills the canvas with custom tight margins
        self.fig_plot.subplots_adjust(left=0.05, bottom=0.10, right=0.99, top=0.99)
        AppStyle.apply_matplotlib_figure_theme(self.fig_plot)
        self.canvas_plot.draw()
        self._last_profile_signature = profile_signature

    def export_calibration(self):
        """Export current calibration parameters to a YAML file"""
        # Prompt for directory
        dir_path, _ = choose_path(
            self,
            tr("calibration.export.select_directory"),
            mode="directory",
            key="calibration_export",
        )
        if not dir_path:
            return
        
        # Get beamline-specific file status and naming
        filename = os.path.basename(self.parent_app.get_image_path()) if hasattr(self.parent_app, 'get_image_path') and self.parent_app.get_image_path() else ""
        file_status = get_profile_file_status(filename, mask_dir=MASK_BASE_DIR)
        
        # Gather parameters
        wavelength_A = self._geometry_value("wavelength_A")
        pixel_size_um = self.spin_pixel.value()
        beam_position = (self.spin_x.value(), self.spin_y.value())
        distance = self.spin_dist.value()
        if self.image_data is not None:
            image_size = list(self.image_data.data.shape[::-1])
        else:
            # No image is open: the size the shared calibration was last given, or none.
            calibration = getattr(self.parent_app, "calibration", None)
            image_size = [int(getattr(calibration, name, None) or 0) for name in ("width", "height")]

        # Write to YAML using beamline-specific naming
        yaml_path = os.path.join(dir_path, file_status['calibration_file'])
        payload = build_calibration_payload(
            wavelength_A=wavelength_A,
            pixel_size_um=pixel_size_um,
            beam_position=beam_position,
            distance_m=distance,
            image_size=image_size,
            hc_over_e_eV_A=HC_E,
        )
        written_path = write_calibration_yaml(payload, yaml_path)
        self.parent_app.show_status(tr("calibration.exported", path=written_path))

    def export_1d_profiles(self):
        """Export 1D profile curves to a CSV file"""
        if self._profile_data is None:
            self.parent_app.show_status(tr("calibration.export.no_profiles"))
            return

        # Build default filename from current image
        default_name = "1d_profiles.csv"
        if hasattr(self.parent_app, 'get_image_path') and self.parent_app.get_image_path():
            base = os.path.splitext(os.path.basename(self.parent_app.get_image_path()))[0]
            default_name = f"{base}_1d_profiles.csv"

        file_path, _ = choose_path(
            self,
            tr("calibration.export.profiles_title"),
            mode="save", default_name=default_name,
            file_filter=tr("calibration.export.profiles_filter"),
            key="profile_export",
        )

        if not file_path:
            return

        # Interpolate all curves onto a common Q grid (the circular average grid)
        profiles = self._profile_data
        q_ref = profiles['Circular Avg'].x
        header_cols = ['Q_inv_Angstrom']
        columns = [q_ref]

        for name, profile in profiles.items():
            # Use a tolerant float comparison to avoid unnecessary interpolation
            if profile.x.shape == q_ref.shape and np.allclose(profile.x, q_ref, rtol=1e-8, atol=1e-10):
                columns.append(profile.y)
            else:
                columns.append(np.interp(q_ref, profile.x, profile.y))
            header_cols.append(name.replace(' ', '_'))

        data = np.column_stack(columns)

        # Write CSV using a standard single-character comma delimiter
        header = ','.join(header_cols)
        np.savetxt(file_path, data, delimiter=',', header=header, comments='# ')

        self.parent_app.show_status(tr("calibration.exported_profiles", path=file_path))

    def on_mouse_click(self, event):
        """Pick the beam center with middle click or ring points with right click."""
        if not getattr(event, 'inside_image', False):
            return

        if event.button == Qt.MouseButton.MiddleButton:
            self.spin_x.setValue(event.x)
            self.spin_y.setValue(event.y)
            self.calibrate_and_update_status()
            return
        
        # Mouse button mapping: 1=left, 2=middle, 3=right
        if event.button == Qt.MouseButton.RightButton:  # Right click for coordinate selection (left click reserved for zoom/pan)
            x, y = event.x, event.y
            if x is not None and y is not None:
                display_x, display_y = x, y
                if getattr(self, 'snap_to_max_check', None) is not None and self.snap_to_max_check.isChecked():
                    snapped = self._snap_to_local_max(x, y, half_window=self._get_snap_window_half_size())
                    if snapped is not None:
                        display_x, display_y = snapped

                # Fill the next available point slot (cycles through the point slots)
                self._ring_points[self.current_point_index] = (display_x, display_y)
                self._set_ring_point_indicator(self.current_point_index, 'good')
                self._update_ring_picking_state()

                # Visual feedback - add yellow marker
                if hasattr(self, 'image_viewer'):
                    marker_id = f"ring-temp-{len(self.temp_markers)}"
                    self.image_viewer.add_points(marker_id, [display_x], [display_y], group='ring-temp', color='#ffff00', size=12.0)
                    self.temp_markers.append(marker_id)
                    
                    # Remove oldest marker if we exceed the point-slot cap
                    if len(self.temp_markers) > self.MAX_RING_POINTS:
                        oldest_marker_id = self.temp_markers.pop(0)
                        self.image_viewer.remove_overlay(oldest_marker_id)
                
                self.current_point_index = (self.current_point_index + 1) % self.MAX_RING_POINTS
                
                # Update status
                if self.current_point_index == 0:
                    self.parent_app.show_status(
                        tr(
                            "calibration.ring.all_points",
                            count=self.MAX_RING_POINTS,
                            button=tr("calibration.ring.title"),
                        )
                    )
                else:
                    self.parent_app.show_status(
                        tr(
                            "calibration.ring.point_filled",
                            point=self.current_point_index,
                            next_point=self.current_point_index + 1,
                        )
                    )

    def _get_image_array_for_click_tools(self):
        """Return a 2D image array for click-assist features, if available."""
        if self.image_data is None:
            return None
        data_array = self.image_data.data if hasattr(self.image_data, 'data') else self.image_data
        if not isinstance(data_array, np.ndarray):
            return None
        if data_array.ndim != 2:
            return None
        return data_array

    def _get_snap_window_half_size(self):
        """Return half-window size from the odd snap window value."""
        window_size = 5
        if hasattr(self, 'snap_window_spin') and self.snap_window_spin is not None:
            window_size = int(self.snap_window_spin.value())
        if window_size % 2 == 0:
            window_size += 1
        window_size = max(3, min(15, window_size))
        return window_size // 2

    def _snap_to_local_max(self, x, y, half_window=2):
        """Snap click coordinate to brightest finite pixel inside a local window."""
        image_array = self._get_image_array_for_click_tools()
        if image_array is None:
            return None

        height, width = image_array.shape
        px = int(round(x))
        py = int(round(y))
        if px < 0 or py < 0 or px >= width or py >= height:
            return None

        x0 = max(0, px - half_window)
        x1 = min(width, px + half_window + 1)
        y0 = max(0, py - half_window)
        y1 = min(height, py + half_window + 1)
        window = image_array[y0:y1, x0:x1]

        finite_mask = np.isfinite(window)
        if not np.any(finite_mask):
            return None

        window_for_argmax = np.where(finite_mask, window, -np.inf)
        max_index_flat = int(np.argmax(window_for_argmax))
        local_y, local_x = np.unravel_index(max_index_flat, window.shape)
        return float(x0 + local_x), float(y0 + local_y)

    def keyPressEvent(self, event):
        """Handle key press events"""
        # Enter key to update plot
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.calibrate_and_update_status()