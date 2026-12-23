"""Application-level settings that are not beamline profile definitions."""

from __future__ import annotations

import os
import sys
import importlib
from pathlib import Path

from .plot_style import AppearanceSettings, ImageDisplaySettings
from .scianalysis_source import (
    SciAnalysisSourceConfig,
    prepare_scianalysis_source,
    resolve_scianalysis_source,
)


_SCIANALYSIS_SOURCE = resolve_scianalysis_source()
prepare_scianalysis_source(_SCIANALYSIS_SOURCE)

SCIANALYSIS_SOURCE_MODE = _SCIANALYSIS_SOURCE.mode
SCIANALYSIS_SOURCE_ROOT = str(_SCIANALYSIS_SOURCE.root) if _SCIANALYSIS_SOURCE.root is not None else ""
SCIANALYSIS_PATH = str(_SCIANALYSIS_SOURCE.import_path) if _SCIANALYSIS_SOURCE.import_path is not None else ""


def _resolve_scianalysis_package_dir() -> Path | None:
    """Return installed SciAnalysis package directory when available."""
    try:
        scianalysis_module = importlib.import_module("SciAnalysis")
        package_file = getattr(scianalysis_module, "__file__", None)
        if package_file:
            return Path(package_file).resolve().parent
    except Exception:
        pass
    return None


def _resolve_mask_base_dir(package_dir: Path | None, source: SciAnalysisSourceConfig) -> str:
    """Resolve masks directory from installed package first, then source checkout paths."""
    candidates: list[Path] = []
    if package_dir is not None:
        candidates.append(package_dir / "XSAnalysis" / "masks")

    if source.root is not None:
        candidates.append(source.root / "SciAnalysis" / "XSAnalysis" / "masks")
        candidates.append(source.root / "XSAnalysis" / "masks")

    for path in candidates:
        if path.exists():
            return str(path)

    return str(candidates[0]) if candidates else ""


_SCIANALYSIS_PACKAGE_DIR = _resolve_scianalysis_package_dir()

# Mask directory within SciAnalysis.
MASK_BASE_DIR = _resolve_mask_base_dir(_SCIANALYSIS_PACKAGE_DIR, _SCIANALYSIS_SOURCE)

# SciAnalysis availability check.
# First try the package-installed version, then fall back to the
# optional beamline file-system path if configured.
try:
    importlib.import_module("SciAnalysis.XSAnalysis.DataRQconv")  # noqa: F401

    SCIANALYSIS_AVAILABLE = True
except ImportError:
    try:
        if SCIANALYSIS_PATH and SCIANALYSIS_PATH not in sys.path:
            sys.path.insert(0, SCIANALYSIS_PATH)
        importlib.import_module("SciAnalysis.XSAnalysis.DataRQconv")  # noqa: F401

        SCIANALYSIS_AVAILABLE = True
    except ImportError:
        print("Warning: SciAnalysis not available - using mock mode")
        SCIANALYSIS_AVAILABLE = False

SUPPORTED_FORMATS = {
    "image_files": "*.tiff *.tif *.h5 *.dat",
    "calibration_files": "*.yaml *.yml",
    "mask_files": "*.png *.tif *.tiff",
}

EXPORT_SETTINGS = {
    "default_format": "yaml",
    "precision": {
        "wavelength": 4,
        "energy": 1,
        "distance": 3,
        "pixel_size": 1,
        "beam_position": 2,
        "angles": 2,
    },
}

GUI_SETTINGS = {
    "default_window_size": (1200, 900),
    "default_window_screen_fraction": (0.9, 0.88),
    "minimum_window_size": (1024, 768),
    "minimum_window_screen_fraction": (0.75, 0.72),
    "minimum_window_floor": (720, 560),
    "visualization_ratio": 2,
    "controls_ratio": 1,
    "image_plot_ratio": 3,
    "plot_ratio": 1,
}

PHYSICAL_CONSTANTS = {
    "hc_over_e_eV_A": 12398.425,
}

IMAGE_BROWSER_SETTINGS = {
    "default_folder_patterns": ["*.tif", "*.tiff", "*.h5", "*saxs*.tif", "*waxs*.tif"],
    "max_recent_files": 10,
    "default_max_files": 500,
    "playback_rates_fps": (0.1, 1.0, 5.0),
    "default_playback_rate_fps": 1.0,
    "default_scan_id": 2334820,
    "show_tiled_progress": True,   # Set False to disable per-chunk progress bar and retry label
    "tiled_live_auto_load_delay_ms": 2500,
    "tiled_live_auto_load_max_attempts": 5,
}

DEFAULT_DISPLAY_SETTINGS = ImageDisplaySettings.snapshot(AppearanceSettings())

# Spin-box configuration for tabs that share similar controls.
# Each entry: (min, max, default, step, decimals)
#
# Grouped by *shape* (the value's valid sign/range), not by which tab uses
# it — reuse a key only if its shape actually matches (e.g. don't reuse a
# non-negative "magnitude" range for a signed axis; that caused a bug where
# Q Image's qx/qz min spinboxes couldn't go negative and clamped to 0).
SPINBOX_CONFIG = {
    # Non-negative |q| magnitude (radial q, or q-phi's q axis).
    "q_min": (0.0,   100.0, 0.0, 0.01, 4),
    "q_max": (0.001, 100.0, 2.0, 0.01, 4),
    "line_q0": (0.0, 100.0, 0.0, 0.01, 4),  # the ring an I(chi) cut follows
    # Signed axis crop for qx/qz/qr, which straddle zero — used by Q Image
    # and Qr-Qz Image crops.
    "crop_min": (-100.0, 100.0, -2.0, 0.01, 4),
    "crop_max": (-100.0, 100.0,  2.0, 0.01, 4),
    # Angles in degrees.
    "phi_min": (-360.0, 360.0, -180.0, 1.0, 2),
    "phi_max": (-360.0, 360.0,  180.0, 1.0, 2),
    "sector_start": (0.0, 360.0,  0.0, 1.0, 1),
    "sector_end":   (0.0, 360.0, 30.0, 1.0, 1),
    "line_chi0":    (-180.0, 180.0, 0.0, 1.0, 2),
    # Bin counts.
    "bins_phi": (16, 1440, 360, 1, None),
    "bins_relative": (0.1, 3.0, 1.0, 0.05, 2),  # SciAnalysis's native bins_relative (circular/sector/all 3 transforms)
    # Line-cut params.
    "line_dq":    (0.0001, 100.0, 0.01, 0.001, 4),
    # Grazing-incidence angle (GISAXS/GIWAXS), used only by Q Image / Qr-Qz Image —
    # SciAnalysis folds this into its qz/qr calculation (see CalibrationRQconv.calc_from_XY).
    "incident_angle_deg": (-90.0, 90.0, 0.0, 0.01, 3),
    # Azimuthal (phi) reference offset for sample-stage misalignment; feeds into
    # Qx/Qy/phi for all three transform maps (see CalibrationRQconv.calc_from_XY).
    "sample_normal_deg": (-180.0, 180.0, 0.0, 0.01, 3),
}