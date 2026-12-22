"""Processing provenance shared by notebook results and raw exports."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from inspect import signature
import json
import logging
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

GEOMETRY_ANGLES = ("det_orient", "det_tilt", "det_phi", "incident_angle", "sample_normal")


def geometry_values(calibration: Any) -> dict[str, float]:
    """Capture the numbers that define a calibration, without its image size.

    Raises ValueError when they do not describe a usable geometry.
    """
    try:
        geometry = {
            "wavelength_A": float(calibration.wavelength_A),
            "pixel_size_um": float(calibration.pixel_size_um),
            "distance_m": float(calibration.distance_m),
            "beam_x": float(calibration.x0),
            "beam_y": float(calibration.y0),
        }
        for name in GEOMETRY_ANGLES:
            if getattr(calibration, name, None) is not None:
                geometry[name] = float(getattr(calibration, name))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError(str(exc)) from exc
    if not all(np.isfinite(list(geometry.values()))):
        raise ValueError("Detector dimensions and geometry must be finite.")
    if min(geometry[key] for key in ("wavelength_A", "pixel_size_um", "distance_m")) <= 0:
        raise ValueError("Wavelength, pixel size and distance must be positive.")
    return geometry


def detector_geometry(calibration: Any) -> tuple[tuple[int, int], dict[str, float]]:
    """Capture detector shape and geometry as plain numbers.

    Raises ValueError when the calibration cannot describe a usable detector.
    """
    try:
        shape = (int(calibration.height), int(calibration.width))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError(str(exc)) from exc
    if min(shape) < 1:
        raise ValueError("Detector dimensions and geometry must be finite.")
    return shape, geometry_values(calibration)


def calibration_from_geometry(geometry: dict[str, float], shape: tuple[int, int]) -> Any:
    """Rebuild the SciAnalysis calibration that ``detector_geometry`` described."""
    from sciview.profiles.cms_profile import get_calibration_class

    calibration = get_calibration_class()(wavelength_A=float(geometry["wavelength_A"]))
    calibration.set_image_size(int(shape[1]), height=int(shape[0]))
    calibration.set_pixel_size(pixel_size_um=float(geometry["pixel_size_um"]))
    calibration.set_beam_position(float(geometry["beam_x"]), float(geometry["beam_y"]))
    calibration.set_distance(float(geometry["distance_m"]))
    accepted = signature(calibration.set_angles).parameters
    angles = {name: float(geometry[name]) for name in GEOMETRY_ANGLES if name in geometry and name in accepted}
    # SciAnalysis leaves sample_normal unset until set_angles initializes its defaults.
    calibration.set_angles(**angles)
    return calibration


def mask_record(mask: np.ndarray | None) -> dict[str, Any] | None:
    if mask is None:
        return None
    return {
        "shape": list(mask.shape), "excluded_pixels": int(mask.sum()),
        "sha256": sha256(mask.tobytes()).hexdigest(),
    }


def software_versions() -> dict[str, str]:
    versions = {"numpy": np.__version__}
    try:
        versions["SciAnalysis"] = version("SciAnalysis")
    except PackageNotFoundError:
        logger.info("SciAnalysis distribution version is not available for this checkout.")
    return versions


def recorded_analysis(provenance: dict[str, Any]) -> str:
    """What a figure was calculated with - calibration, detector, mask and recipe - as one comparable value."""
    return json.dumps([
        provenance.get("backend"), provenance.get("calibration"), provenance.get("shape"),
        provenance.get("parameters"), (provenance.get("mask") or {}).get("sha256"),
    ], sort_keys=True, default=str)


def processing_provenance(
    *,
    backend: str,
    parameters: dict[str, Any],
    shape: tuple[int, int],
    calibration: dict[str, float] | None,
    mask: np.ndarray | None,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Describe one processing run so a saved result can be understood without rerunning it."""
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "recipe_version": 1,
        "backend": backend,
        "parameters": parameters,
        "calibration": calibration,
        "shape": list(shape),
        "calibration_source": metadata.get("calibration_source"),
        "mask_source": metadata.get("mask_source"),
        "calibration_label": metadata.get("calibration_label"),
        "mask_label": metadata.get("mask_label"),
        # Beam center and distance of the chosen calibration before a figure's local correction.
        "calibration_start": metadata.get("calibration_start"),
        "mask": mask_record(mask),
        "software_versions": software_versions(),
    }
