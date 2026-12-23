"""
Base Image Tab Module

This module contains the BaseImageTab class which provides common
image-related functionality that can be reused across different tabs.
"""

from sciview.interfaces.text import tr

import os
import sys
import numpy as np
import datetime

from PyQt6.QtWidgets import (
    QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout,
    QDoubleSpinBox, QLineEdit, QComboBox, QGridLayout, QFileDialog,
    QTextEdit, QFormLayout, QScrollArea, QSizePolicy
)
from PyQt6.QtCore import Qt

# Import configuration from package modules.
from sciview.interfaces.theme.app_style import (
    AppStyle,
    apply_info_style,
    apply_subtitle_style,
    apply_title_style,
    apply_input_style,
)
from sciview.profiles.cms_profile import DEFAULT_CALIBRATION, get_detector_config, get_file_status as get_profile_file_status
from sciview.settings.app_settings import DEFAULT_DISPLAY_SETTINGS, MASK_BASE_DIR, PHYSICAL_CONSTANTS, SCIANALYSIS_AVAILABLE
from sciview.interfaces.stable_qt.utils.image_utils import validate_and_prepare_image_array, get_image_info
from sciview.interfaces.stable_qt.widgets.colormap_items import show_colormap_previews
from sciview.interfaces.stable_qt.widgets.image_viewer import ImageViewer
from sciview.interfaces.stable_qt.widgets.wheel_focus import leave_wheel_to_scrolling
from sciview.settings.viewer_config import SUPPORTED_IMAGE_COLORMAPS, SUPPORTED_IMAGE_SCALES

# Get constants
HC_E = PHYSICAL_CONSTANTS['hc_over_e_eV_A']

class BaseImageTab(QWidget):
    """Base class for tabs that work with images and provide status information"""
    
    def __init__(self, parent_app):
        super().__init__()
        self.parent_app = parent_app
        self.image_data = None
        
        # Initialize SciAnalysis availability from config
        self.scianalysis_available = SCIANALYSIS_AVAILABLE
        
        # Initialize calibration from config
        self._init_calibration()
        
        # Shared display state - all tabs use the main app dictionary when available.
        if hasattr(self.parent_app, 'display_settings'):
            self.display_settings = self.parent_app.display_settings
        else:
            self.display_settings = DEFAULT_DISPLAY_SETTINGS.copy()
        self.display_settings.setdefault('show_beam_center', DEFAULT_DISPLAY_SETTINGS['show_beam_center'])
        self.display_settings.setdefault('show_mask', DEFAULT_DISPLAY_SETTINGS['show_mask'])
        
        # Image-related attributes that will be set by load_image
        self.export_cali_path = None
        self.mask_path = None
        self.custom_mask_path = None
        self.mask_dir = None
        self.measurement_type = None

        # Image information lines
        self.info_lines = []
        
        # Display hooks for tab-specific extensions
        self.pre_display_hooks = []
        self.post_display_hooks = []
        self._last_image_shape = None

    def _set_image_info_text(self, text):
        """Update image info text when an info widget is available."""
        if hasattr(self, 'image_info_text') and self.image_info_text is not None:
            self.image_info_text.setPlainText(text)

    @staticmethod
    def configure_adaptive_form_layout(form_layout: QFormLayout) -> None:
        """Apply responsive defaults to forms used in side control panels."""
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form_layout.setFormAlignment(Qt.AlignmentFlag.AlignTop)

    @staticmethod
    def make_scrollable_panel(panel: QWidget) -> QScrollArea:
        """Wrap a panel in a scroll area to keep all controls reachable."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setMinimumHeight(AppStyle.LAYOUT.get('control_panel_min_height', 96))
        scroll.setWidget(panel)
        leave_wheel_to_scrolling(panel)
        return scroll

    def _sanitize_log_limits(self, img_array, vmin, vmax):
        """Return safe positive limits for log display or (None, None) if unavailable."""
        finite_positive = img_array[np.isfinite(img_array) & (img_array > 0)]
        if finite_positive.size == 0:
            return None, None

        min_positive = float(np.min(finite_positive))
        max_positive = float(np.max(finite_positive))

        safe_vmin = float(vmin) if vmin is not None and vmin > 0 else min_positive
        safe_vmax = float(vmax) if vmax is not None and vmax > safe_vmin else max_positive

        if safe_vmax <= safe_vmin:
            safe_vmax = max_positive
        if safe_vmax <= safe_vmin:
            safe_vmax = safe_vmin * 10.0

        return safe_vmin, safe_vmax

    def _init_calibration(self):
        """Initialize calibration object"""
        if hasattr(self, 'parent_app') and hasattr(self.parent_app, 'calibration') and self.parent_app.calibration is not None:
            self.calibration = self.parent_app.calibration
            return

        if self.scianalysis_available:
            try:
                from sciview.profiles.cms_profile import get_calibration_class
                cal_cls = get_calibration_class()
                self.calibration = cal_cls(wavelength_A=DEFAULT_CALIBRATION['wavelength_A'])
                self.calibration.set_pixel_size(pixel_size_um=DEFAULT_CALIBRATION['pixel_size_um'])
                self.calibration.set_distance(DEFAULT_CALIBRATION['distance_m'])
                self.calibration.set_beam_position(
                    DEFAULT_CALIBRATION['beam_center_x'],
                    DEFAULT_CALIBRATION['beam_center_y'],
                )
                if hasattr(self.calibration, 'set_angles'):
                    self.calibration.set_angles(
                        det_orient=DEFAULT_CALIBRATION['detector_orient_deg'],
                        det_tilt=DEFAULT_CALIBRATION['detector_tilt_deg'],
                        det_phi=DEFAULT_CALIBRATION['detector_phi_deg'],
                    )
            except Exception as e:
                self.parent_app.report_error(tr('base_image.could_not_initialize_the_calibration_error', error=e), exc=e)
                self.calibration = None
        else:
            self.calibration = None

    def _create_calibration_for_detector(self, measurement_type):
        """
        Create or reuse calibration object for specific detector type
        
        Args:
            measurement_type: 'saxs', 'waxs', 'maxs', or None
            
        Returns:
            Calibration object configured for the detector
        """
        if not self.scianalysis_available:
            return None
            
        try:
            # 1. Prefer shared calibration from parent_app if already active
            if hasattr(self, 'parent_app') and hasattr(self.parent_app, 'calibration') and self.parent_app.calibration is not None:
                return self.parent_app.calibration

            # 2. Or reuse local calibration if available
            if hasattr(self, 'calibration') and self.calibration is not None:
                return self.calibration

            # 3. Otherwise create initial calibration from detector defaults
            from sciview.profiles.cms_profile import get_calibration_class
            cal_cls = get_calibration_class()
            detector_config = get_detector_config(measurement_type or 'waxs')

            calibration = cal_cls(wavelength_A=DEFAULT_CALIBRATION['wavelength_A'])
            calibration.set_pixel_size(pixel_size_um=detector_config['pixel_size_um'])
            calibration.set_distance(detector_config['default_distance_m'])
            calibration.set_beam_position(detector_config['beam_center_x'], detector_config['beam_center_y'])
            
            # Set angles to prevent None values
            if hasattr(calibration, 'set_angles'):
                calibration.set_angles(
                    det_orient=DEFAULT_CALIBRATION['detector_orient_deg'],
                    det_tilt=DEFAULT_CALIBRATION['detector_tilt_deg'], 
                    det_phi=DEFAULT_CALIBRATION['detector_phi_deg']
                )
            
            return calibration
            
        except Exception as e:
            self.parent_app.report_error(tr('base_image.could_not_create_the_calibration_error', error=e), exc=e)
            return None

    def create_data2d_object(self, image_array, file_path):
        """
        Create a properly configured Data2DScattering object from image array
        
        Uses beamline configuration to automatically detect measurement type (SAXS/WAXS/MAXS)
        and apply appropriate detector configuration.
        
        Args:
            image_array: numpy array with image data
            file_path: path to the image file (for type detection)
            
        Returns:
            Data2DScattering object or numpy array if SciAnalysis not available
        """
        if not self.scianalysis_available:
            return image_array
        
        try:
            from SciAnalysis.XSAnalysis.Data import Data2DScattering

            # Detect measurement type and get appropriate configuration
            filename = os.path.basename(file_path)
            file_status = get_profile_file_status(filename, mask_dir=MASK_BASE_DIR)
            measurement_type = file_status['measurement_type']
            print(f"Creating Data2DScattering for {measurement_type}")
            
            # Create or reuse calibration for the specific detector
            calibration = self._create_calibration_for_detector(measurement_type)
            if calibration is None:
                return image_array
            
            # Create Data2DScattering object (correctly)
            if isinstance(image_array, np.ndarray):
                # Create empty Data2DScattering object, then set data and calibration
                data_obj = Data2DScattering(name=filename)
                data_obj.data = image_array
                data_obj.calibration = calibration
                
                # Update calibration with actual image size
                h, w = image_array.shape
                calibration.set_image_size(w, height=h)
                calibration.clear_maps()
                
                return data_obj
            else:
                # Already a Data2DScattering object
                return image_array
                
        except Exception as e:
            # logger.exception (inside report_error) already captures the traceback.
            self.parent_app.report_error(
                tr('base_image.could_not_attach_calibration_to_the', error=e),
                exc=e,
            )
            return image_array

    def add_display_hook(self, hook_func, position='post'):
        """
        Add a display hook function for tab-specific customizations
        
        Args:
            hook_func: Function to call during display update
            position: 'pre' or 'post' - when to call the hook
        """
        if position == 'pre':
            self.pre_display_hooks.append(hook_func)
        else:
            self.post_display_hooks.append(hook_func)

    def update_display_settings(self, **kwargs):
        """Update shared display settings and refresh all tabs"""
        self.display_settings.update(kwargs)

        if hasattr(self.parent_app, 'publish_shared_display_settings'):
            # Only what changed: the other tabs redraw their plots for a colormap or a scale,
            # not for every step of a color limit.
            self.parent_app.publish_shared_display_settings(kwargs, source_tab=self)
            self._apply_display_settings_to_viewer()
        elif hasattr(self.parent_app, 'update_all_displays'):
            self.parent_app.update_all_displays()
        else:
            self._apply_display_settings_to_viewer()

    def get_display_values(self):
        """Get current display values with validation"""
        try:
            vmin = float(self.display_settings['vmin'])
            vmax = float(self.display_settings['vmax'])
        except (ValueError, TypeError):
            vmin = vmax = None
        
        return {
            'vmin': vmin,
            'vmax': vmax,
            'cmap': self.display_settings['cmap'],
            'scale': self.display_settings['scale']
        }

    def _on_vmin_changed(self):
        """Handle vmin change"""
        try:
            vmin = float(self.vmin_input.text())
            self.update_display_settings(vmin=vmin)
        except ValueError:
            pass

    def _on_vmax_changed(self):
        """Handle vmax change"""
        try:
            vmax = float(self.vmax_input.text())
            self.update_display_settings(vmax=vmax)
        except ValueError:
            pass

    def _on_cmap_changed(self, cmap):
        """Handle colormap change"""
        self.update_display_settings(cmap=cmap)

    def _on_scale_changed(self, scale):
        """Handle scale change"""
        self.update_display_settings(scale=self.img_scale_combo.currentData())

    def sync_display_controls(self):
        """Sync display controls with current settings"""
        if not hasattr(self, 'vmin_input'):
            return
        self.vmin_input.blockSignals(True)
        self.vmax_input.blockSignals(True)
        self.cmap_selector.blockSignals(True)
        self.img_scale_combo.blockSignals(True)
        if hasattr(self, 'image_viewer'):
            self.image_viewer.beam_center_overlay_button.blockSignals(True)
            self.image_viewer.mask_overlay_button.blockSignals(True)
        self.vmin_input.setText(str(self.display_settings['vmin']))
        self.vmax_input.setText(str(self.display_settings['vmax']))
        self.cmap_selector.setCurrentText(self.display_settings['cmap'])
        self.img_scale_combo.setCurrentIndex(self.img_scale_combo.findData(self.display_settings['scale']))
        if hasattr(self, 'image_viewer'):
            self.image_viewer.beam_center_overlay_button.setChecked(
                bool(self.display_settings.get('show_beam_center', False))
            )
            self.image_viewer.mask_overlay_button.setChecked(bool(self.display_settings.get('show_mask', False)))
        self.vmin_input.blockSignals(False)
        self.vmax_input.blockSignals(False)
        self.cmap_selector.blockSignals(False)
        self.img_scale_combo.blockSignals(False)
        if hasattr(self, 'image_viewer'):
            self.image_viewer.beam_center_overlay_button.blockSignals(False)
            self.image_viewer.mask_overlay_button.blockSignals(False)
        self._show_leading_limit_digits()

    def _show_leading_limit_digits(self) -> None:
        """Keep the leading digits of long color limits visible in the compact fields."""
        for field in (self.vmax_input, self.vmin_input):
            # A focused field is being edited: leave its caret where the user put it.
            if not field.hasFocus():
                field.setCursorPosition(0)

    def apply_shared_display_settings(self, settings):
        """Receive display settings from the main app and refresh local controls."""
        if hasattr(self.parent_app, 'display_settings'):
            self.display_settings = self.parent_app.display_settings
            if self.display_settings is not settings:
                self.display_settings.update(settings)
        else:
            self.display_settings.update(settings)
        self.sync_display_controls()
        self._apply_display_settings_to_viewer()

    def _on_viewer_levels_changed(self, vmin: float, vmax: float):
        """Handle vmin/vmax changes made with the PyQtGraph histogram handles."""
        levels = {'vmin': float(vmin), 'vmax': float(vmax)}
        self.display_settings.update(levels)
        self.sync_display_controls()
        if hasattr(self.parent_app, 'publish_shared_display_settings'):
            self.parent_app.publish_shared_display_settings(levels, source_tab=self)

    def _on_viewer_colormap_changed(self, cmap: str):
        """Handle colormap changes made inside the PyQtGraph viewer toolbar."""
        self.display_settings.update(cmap=cmap)
        self.sync_display_controls()
        if hasattr(self.parent_app, 'publish_shared_display_settings'):
            self.parent_app.publish_shared_display_settings({'cmap': cmap}, source_tab=self)

    def _on_overlay_visibility_changed(self) -> None:
        overlays = {
            'show_beam_center': self.image_viewer.beam_center_overlay_button.isChecked(),
            'show_mask': self.image_viewer.mask_overlay_button.isChecked(),
        }
        self.display_settings.update(overlays)
        if hasattr(self.parent_app, 'publish_shared_display_settings'):
            self.parent_app.publish_shared_display_settings(overlays, source_tab=self)
        self._refresh_shared_image_overlays()

    def _apply_display_settings_to_viewer(self) -> None:
        """Apply contrast and colormap to the existing viewer image without reloading it."""
        if not hasattr(self, 'image_viewer') or self.image_viewer.image_shape is None:
            return
        display_vals = self.get_display_values()
        self.image_viewer.set_colormap(display_vals['cmap'])
        self.image_viewer.set_scale(display_vals['scale'])
        self.image_viewer.set_levels(display_vals['vmin'], display_vals['vmax'])
        self._refresh_shared_image_overlays()

    def _create_image_panel(self, show_header: bool = False):
        """Create the image display panel"""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)  # Remove all spacing

        if show_header:
            title = QLabel(tr('base_image.raw_image_display'))
            apply_subtitle_style(title)
            layout.addWidget(title)

            self.filename_label = QLabel(tr('base_image.file_name_no_image_loaded'))
            apply_info_style(self.filename_label)
            layout.addWidget(self.filename_label)
        else:
            self.filename_label = QLabel(tr('base_image.no_image_loaded'))
            self.filename_label.setVisible(False)

        self.image_viewer = ImageViewer(self)
        self.image_viewer.cursor_moved.connect(self._on_viewer_cursor_moved)
        self.image_viewer.levels_changed.connect(self._on_viewer_levels_changed)
        self.image_viewer.colormap_changed.connect(self._on_viewer_colormap_changed)
        self.image_viewer.enable_overlay_tools()
        self.image_viewer.beam_center_overlay_button.setChecked(
            bool(self.display_settings.get('show_beam_center', False))
        )
        self.image_viewer.mask_overlay_button.setChecked(bool(self.display_settings.get('show_mask', False)))
        self.image_viewer.overlay_visibility_changed.connect(self._on_overlay_visibility_changed)
        layout.addWidget(self.image_viewer)

        display_controls = QWidget()
        display_controls.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        display_layout = QGridLayout(display_controls)
        display_layout.setContentsMargins(0, 0, 0, 0)
        display_layout.setSpacing(AppStyle.LAYOUT['toolbar_spacing'])

        # Colormap and scale lead. The limits follow, Max above Min like the color bar, and end
        # beside the viewer's Auto button that sets them. Each label stands against its field.
        style_columns, limit_columns = (0, 1), (3, 4)
        display_layout.setColumnMinimumWidth(2, AppStyle.LAYOUT['toolbar_spacing'])
        beside_field = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

        color_label = QLabel(tr('base_image.color'))
        color_label.setToolTip(tr('base_image.colormap'))
        display_layout.addWidget(color_label, 0, style_columns[0], beside_field)
        self.cmap_selector = QComboBox()
        self.cmap_selector.setProperty("sciview_input_width", "colormap_min_width")
        self.cmap_selector.setMinimumWidth(AppStyle.control_px(AppStyle.FORM_UI['colormap_min_width']))
        self.cmap_selector.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cmap_selector.setAccessibleName(tr('base_image.colormap'))
        self.cmap_selector.setToolTip(tr('base_image.colormap'))
        self.cmap_selector.addItems(list(SUPPORTED_IMAGE_COLORMAPS))
        show_colormap_previews(self.cmap_selector)
        self.cmap_selector.setCurrentText(self.display_settings['cmap'])
        self.cmap_selector.currentTextChanged.connect(self._on_cmap_changed)
        display_layout.addWidget(self.cmap_selector, 0, style_columns[1])

        scale_label = QLabel(tr('base_image.scale'))
        scale_label.setToolTip(tr('base_image.intensity_scale_linear_or_log'))
        display_layout.addWidget(scale_label, 1, style_columns[0], beside_field)
        self.img_scale_combo = QComboBox()
        self.img_scale_combo.setProperty("sciview_input_width", "compact_input_min_width")
        self.img_scale_combo.setMinimumWidth(AppStyle.compact_input_min_width())
        self.img_scale_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.img_scale_combo.setAccessibleName(tr('base_image.intensity_scale'))
        self.img_scale_combo.setToolTip(tr('base_image.intensity_scale_linear_or_log'))
        for scale in SUPPORTED_IMAGE_SCALES:
            self.img_scale_combo.addItem(tr(f"base_image.scale.{scale}"), scale)
        self.img_scale_combo.setCurrentIndex(self.img_scale_combo.findData(self.display_settings['scale']))
        self.img_scale_combo.currentTextChanged.connect(self._on_scale_changed)
        display_layout.addWidget(self.img_scale_combo, 1, style_columns[1])

        vmax_label = QLabel(tr('base_image.max'))
        vmax_label.setToolTip(tr('base_image.color_map_maximum'))
        display_layout.addWidget(vmax_label, 0, limit_columns[0], beside_field)
        self.vmax_input = QLineEdit(str(self.display_settings['vmax']))
        self.vmax_input.setProperty("sciview_input_width", "compact_input_min_width")
        self.vmax_input.setMinimumWidth(AppStyle.compact_input_min_width())
        self.vmax_input.setAccessibleName(tr('base_image.color_maximum'))
        self.vmax_input.setToolTip(tr('base_image.color_map_maximum'))
        self.vmax_input.editingFinished.connect(self._on_vmax_changed)
        self.vmax_input.editingFinished.connect(self._show_leading_limit_digits)
        display_layout.addWidget(self.vmax_input, 0, limit_columns[1])

        vmin_label = QLabel(tr('base_image.min'))
        vmin_label.setToolTip(tr('base_image.color_map_minimum'))
        display_layout.addWidget(vmin_label, 1, limit_columns[0], beside_field)
        self.vmin_input = QLineEdit(str(self.display_settings['vmin']))
        self.vmin_input.setProperty("sciview_input_width", "compact_input_min_width")
        self.vmin_input.setMinimumWidth(AppStyle.compact_input_min_width())
        self.vmin_input.setAccessibleName(tr('base_image.color_minimum'))
        self.vmin_input.setToolTip(tr('base_image.color_map_minimum'))
        self.vmin_input.editingFinished.connect(self._on_vmin_changed)
        self.vmin_input.editingFinished.connect(self._show_leading_limit_digits)
        display_layout.addWidget(self.vmin_input, 1, limit_columns[1])

        for column in (limit_columns[1], style_columns[1]):
            display_layout.setColumnStretch(column, 1)
        for control in (self.cmap_selector, self.img_scale_combo, self.vmin_input, self.vmax_input):
            control.setProperty("sciview_display_control", True)
            apply_input_style(control)
            # As tall as a symbol button, which follows the text size.
            control.setFixedHeight(AppStyle.toolbar_symbol_button_size().height())
        self._show_leading_limit_digits()
        self.image_viewer.set_display_controls(display_controls)

        return panel

    def _overlay_calibration(self):
        if hasattr(self.parent_app, 'get_shared_calibration'):
            calibration = self.parent_app.get_shared_calibration(self.image_data)
            if calibration is not None:
                return calibration
        calibration = getattr(self.image_data, 'calibration', None)
        return calibration if calibration is not None else self.calibration

    def _overlay_mask(self):
        if hasattr(self.parent_app, 'get_shared_mask'):
            return self.parent_app.get_shared_mask()
        return getattr(self.parent_app, 'mask', None)

    def _draw_beam_center_overlay(self, viewer, center_x: float, center_y: float) -> None:
        viewer.add_points(
            'shared-beam-center',
            [center_x],
            [center_y],
            group='shared-image-overlays',
            color='#00d1ff',
            size=7.0,
        )

    def _draw_shared_image_overlays(self, viewer):
        viewer.clear_overlays(group='shared-image-overlays')
        shape = viewer.image_shape
        if shape is None:
            return

        if self.image_viewer.beam_center_overlay_button.isChecked():
            calibration = self._overlay_calibration()
            center_x = getattr(calibration, 'x0', None) if calibration is not None else None
            center_y = getattr(calibration, 'y0', None) if calibration is not None else None
            if center_x is not None and center_y is not None:
                self._draw_beam_center_overlay(viewer, float(center_x), float(center_y))

        if self.image_viewer.mask_overlay_button.isChecked():
            from sciview.masking.io import coerce_mask_to_bool
            mask = coerce_mask_to_bool(self._overlay_mask(), shape)
            if mask is not None:
                viewer.add_mask_overlay(
                    'shared-mask',
                    mask,
                    group='shared-image-overlays',
                    color='#ef4444',
                    alpha=0.50,
                )

    def _refresh_shared_image_overlays(self, *_args):
        if hasattr(self, 'image_viewer'):
            self._draw_shared_image_overlays(self.image_viewer)

    def _create_image_info_panel(self):
        """Create the image information display panel (reusable across tabs)"""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(*([AppStyle.LAYOUT['panel_inner_margin']] * 4))
        layout.setSpacing(1)

        # Title
        title = QLabel(tr('base_image.image_information'))
        apply_title_style(title)
        layout.addWidget(title)
        
        # Scrollable text area for image info
        self.image_info_text = QTextEdit()
        self.image_info_text.setReadOnly(True)
        apply_info_style(self.image_info_text)
        
        # Set initial text
        self._set_initial_image_info_text()
        
        layout.addWidget(self.image_info_text)
        
        return panel

    def _set_initial_image_info_text(self):
        """Set initial text for image info panel"""
        initial_text = tr('base_image.no_image_loaded_load_an_image')
        self._set_image_info_text(initial_text)

    def load_image(self):
        """Load image using shared application method"""
        if self.scianalysis_available:
            image_data, path = self.parent_app.load_image(calibration=self.calibration)
        else:
            image_data, path = self.parent_app.load_image(calibration=None)
        
        if image_data is not None and path is not None:
            self.image_data = image_data
            
            # Update filename display if available
            if hasattr(self, 'filename_label'):
                self.filename_label.setText(tr('base_image.file_name_basename_path', basename_path=os.path.basename(path)))
            
            # Reset canvas views when loading new image
            self._reset_canvas_views()
            
            # Get file status for mask and export settings
            file_status = get_profile_file_status(os.path.basename(path), mask_dir=MASK_BASE_DIR)
            self.export_cali_path = file_status['calibration_file']
            self.mask_path = file_status['mask_file']
            self.custom_mask_path = file_status.get('custom_mask')
            self.mask_dir = file_status['mask_dir']
            self.measurement_type = file_status['measurement_type']
            
            # Populate image information panel
            self.populate_image_info(image_data, path)
            
            # Trigger plot update if method exists
            if hasattr(self, 'update_plot'):
                self.update_plot()

    def update_plot(self, image_data=None, *, display_name: str | None = None):
        """Update plots based on current image data - THE SINGLE METHOD FOR ALL IMAGE DISPLAY
        
        Args:
            image_data: Optional image data to display. If None, uses self.image_data.
                       Allows passing data directly without storing in self.image_data,
                       which improves memory efficiency for on-demand loading.
            display_name: Optional title for locally rendered data. Shared data falls
                          back to its source path when no name is provided.
        """
        # Use provided data or fall back to instance variable
        display_data = image_data if image_data is not None else self.image_data
        
        # If no local image_data, pull from parent_app (synced by Image Browser)
        if display_data is None and hasattr(self, 'parent_app') and hasattr(self.parent_app, 'image_data'):
            display_data = self.parent_app.image_data
        
        if display_data is None:
            return

        resolved_name = display_name or getattr(display_data, 'name', '')
        if not resolved_name and display_data is getattr(self.parent_app, 'image_data', None):
            image_path = getattr(self.parent_app, 'image_path', None)
            resolved_name = os.path.basename(image_path) if image_path else ''
        self.image_viewer.set_title(str(resolved_name or ''))

        # Call pre-display hooks
        for hook in self.pre_display_hooks:
            hook(self.image_viewer)
        
        # Get display settings
        display_vals = self.get_display_values()
        vmin, vmax, cmap, scale = display_vals['vmin'], display_vals['vmax'], display_vals['cmap'], display_vals['scale']
        
        # Validate and prepare image array using utility function
        # Handles: SciAnalysis objects, memoryview (Tiled), stacked arrays, etc.
        img_array, is_valid, error_msg = validate_and_prepare_image_array(display_data, use_converter=True)
        
        if not is_valid:
            print(f"ERROR: {error_msg}")
            print(f"  display_data type: {type(display_data)}")
            return

        current_shape = tuple(img_array.shape)
        preserve_view = self._last_image_shape == current_shape
        # Scale first: a viewer still in log scale would clamp non-positive
        # limits meant for a linear view, such as a signed difference.
        self.image_viewer.set_scale(scale)
        self.image_viewer.set_levels(vmin, vmax)
        self.image_viewer.set_colormap(cmap)
        self.image_viewer.set_image(img_array, preserve_view=preserve_view)

        # Call post-display hooks for tab-specific customizations
        self._draw_shared_image_overlays(self.image_viewer)
        for hook in self.post_display_hooks:
            hook(self.image_viewer)

        self._last_image_shape = current_shape

    def _reset_canvas_views(self):
        """Reset canvas views to default when loading new image"""
        try:
            # Reset raw image viewer to auto-scale
            if hasattr(self, 'image_viewer'):
                self._last_image_shape = None
                self.image_viewer.clear_overlays()
                self.image_viewer.reset_view()
            
            # Reset plot axes to auto-scale  
            if hasattr(self, 'ax_plot'):
                self.ax_plot.clear()
                self.ax_plot.set_xlim(None, None)  # Auto-scale
                self.ax_plot.set_ylim(None, None)  # Auto-scale
                if hasattr(self, 'canvas_plot'):
                    self.canvas_plot.draw()
                    
            if hasattr(self, 'canvas_plot') and hasattr(self.canvas_plot, 'toolbar'):
                try:
                    self.canvas_plot.toolbar.home()
                except:
                    pass
                    
        except Exception as e:
            # Silently handle any errors during reset
            pass

    def populate_image_info(self, image_data, image_path):
        """Populate the image information panel with file details and status"""
        try:
            info_lines = []
            
            # === APPLICATION STATUS ===
            info_lines.append(tr('base_image.application_status'))
            info_lines.append(tr('base_image.timestamp_now_strftime_y_m_d', now_strftime_y_m_d_h_m_s=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            
            # File information
            if image_path:
                info_lines.append(tr('base_image.loaded_basename_image_path', basename_image_path=os.path.basename(image_path)))
                info_lines.append(tr('base_image.path_image_path', image_path=image_path))
                if os.path.exists(image_path):
                    file_size = os.path.getsize(image_path)
                    info_lines.append(tr('base_image.size_file_size_bytes', file_size=file_size))
                    mod_time = os.path.getmtime(image_path)
                    mod_time_str = datetime.datetime.fromtimestamp(mod_time).strftime("%Y-%m-%d %H:%M:%S")
                    info_lines.append(tr('base_image.modified_mod_time_str', mod_time_str=mod_time_str))
            
            # Beamline configuration status
            if hasattr(self, 'measurement_type') and self.measurement_type:
                info_lines.append(tr('base_image.measurement_measurement_type', measurement_type=self.measurement_type))
            if hasattr(self, 'export_cali_path') and self.export_cali_path:
                info_lines.append(tr('base_image.calibration_file_export_cali_path', export_cali_path=self.export_cali_path))
            if hasattr(self, 'mask_path') and self.mask_path:
                info_lines.append(tr('base_image.mask_file_mask_path', mask_path=self.mask_path))
            
            info_lines.append("")  # Blank line separator
            
            # === IMAGE DATA ===
            info_lines.append(tr('base_image.image_data'))
            if image_data is not None:
                # Use shared utility function to extract image info (handles SciAnalysis objects & raw arrays)
                img_info = get_image_info(image_data)
                if img_info:
                    shape = img_info['shape']
                    dtype = img_info['dtype']
                    info_lines.append(tr('base_image.dimensions_shape_x_shape_pixels', shape_1=shape[1], shape_0=shape[0]))
                    info_lines.append(tr('base_image.data_type_dtype', dtype=dtype))
                    info_lines.append(tr('base_image.value_range_img_info_min_value', img_info_min_value=img_info['min_value'], img_info_max_value=img_info['max_value']))
                    info_lines.append(tr('base_image.mean_img_info_mean_value_f', img_info_mean_value=img_info['mean_value']))
                    info_lines.append(tr('base_image.std_dev_img_info_std_value', img_info_std_value=img_info['std_value']))
                else:
                    info_lines.append(tr('base_image.unable_to_extract_image_information'))
            else:
                info_lines.append(tr('base_image.no_image_data_loaded'))
            
            info_lines.append("")  # Blank line separator
            
            # === CALIBRATION STATUS ===
            info_lines.append(tr('base_image.calibration_status'))
            availability = tr("base_image.available") if self.scianalysis_available else tr("base_image.not_available")
            info_lines.append(tr('base_image.scianalysis_availability', availability=availability))
            if hasattr(self, 'spin_wl_ang'):
                # If wavelength control exists, show calibration parameters
                info_lines.append(tr('base_image.wavelength_spin_wl_ang_value_f', spin_wl_ang_value=self.spin_wl_ang.value()))
                info_lines.append(tr('base_image.energy_spin_energy_ev_value_f', spin_energy_ev_value=self.spin_energy_ev.value()))
                info_lines.append(tr('base_image.beam_center_spin_x_value_f', spin_x_value=self.spin_x.value(), spin_y_value=self.spin_y.value()))
                info_lines.append(tr('base_image.distance_spin_dist_value_f_m', spin_dist_value=self.spin_dist.value()))
                info_lines.append(tr('base_image.pixel_size_spin_pixel_value_f', spin_pixel_value=self.spin_pixel.value()))
                if hasattr(self, 'spin_orient'):
                    info_lines.append(tr('base_image.detector_orient_spin_orient_value_f', spin_orient_value=self.spin_orient.value()))
                    info_lines.append(tr('base_image.detector_tilt_spin_tilt_value_f', spin_tilt_value=self.spin_tilt.value()))
                    info_lines.append(tr('base_image.detector_phi_spin_phi_value_f', spin_phi_value=self.spin_phi.value()))
            else:
                info_lines.append(tr('base_image.calibration_parameters_using_defaults'))
                info_lines.append(tr('base_image.wavelength_default_calibration_wavelength_a_f', default_calibration_wavelength_a=DEFAULT_CALIBRATION['wavelength_A']))
                info_lines.append(tr('base_image.energy_default_calibration_energy_ev_f', default_calibration_energy_ev=DEFAULT_CALIBRATION['energy_eV']))
            
            # Add tab-specific status information
            self._add_tab_specific_status(info_lines)
            
            # Set the text in the info panel
            info_text = '\n'.join(info_lines)
            self.info_lines = info_lines
            self._set_image_info_text(info_text)

            if hasattr(self.parent_app, 'publish_shared_info_text'):
                self.parent_app.publish_shared_info_text(info_text, source_tab=self)
            
        except Exception as e:
            error_info = tr('base_image.error_loading_image_info_error', error=str(e))
            error_info += tr('base_image.exception_type_type_e_name', type_e___name=type(e).__name__)
            error_info += tr('base_image.timestamp_now_strftime_y_m_d', now_strftime_y_m_d_h_m_s=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            self._set_image_info_text(error_info)

            if hasattr(self.parent_app, 'publish_shared_info_text'):
                self.parent_app.publish_shared_info_text(error_info, source_tab=self)

    def _add_tab_specific_status(self, info_lines):
        """Override this method in subclasses to add tab-specific status information"""
        # This method should be overridden by subclasses to add their own status sections
        pass

    def update_status_info(self):
        """Update status information without changing image data"""
        if hasattr(self, 'image_data') and self.image_data is not None:
            # Get the current image path if available
            image_path = getattr(self.parent_app, '_current_image_path', None) if hasattr(self.parent_app, '_current_image_path') else None
            self.populate_image_info(self.image_data, image_path)
        else:
            # Just update timestamp and show no image loaded
            info_text = (
                tr('base_image.no_image_loaded_last_update_now', now_strftime_y_m_d_h_m_s=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            )
            self._set_image_info_text(info_text)

            if hasattr(self.parent_app, 'publish_shared_info_text'):
                self.parent_app.publish_shared_info_text(info_text, source_tab=self)

    def on_mouse_move(self, event):
        """Handle mouse movement over plots (common functionality)"""
        # Display pixel value or plot coordinates
        if not event.inaxes:
            return
        if hasattr(self, 'ax_plot') and event.inaxes == self.ax_plot:
            x, y = event.xdata, event.ydata
            self.parent_app.show_status(tr('base_image.q_x_f_i_y_f', x=x, y=y))

    def _on_viewer_cursor_moved(self, x, y, value):
        """Handle cursor movement over the PyQtGraph image viewer."""
        if value is None:
            return
        self.parent_app.show_status(
            tr('base_image.raw_pixel_x_int_x_y', int_x=int(x), int_y=int(y), value_text=self._pixel_value_text(value))
        )

    @staticmethod
    def _pixel_value_text(value) -> str:
        """A pixel's value as the status bar writes it."""
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            return str(value)

    def create_filename_label(self, parent_layout=None):
        """Create a standardized filename display label"""
        self.filename_label = QLabel(tr('base_image.file_name_no_image_loaded'))
        apply_info_style(self.filename_label)
        if parent_layout:
            parent_layout.addWidget(self.filename_label)
        return self.filename_label
