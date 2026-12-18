"""Recover the Reduction procedure behind one saved notebook curve, detached from its figure.

Nothing is read from disk and nothing is calculated: the saved curve, settings, calibration
numbers and mask are checked against each other and returned as independent copies. A record
that is incomplete or contradicts itself is refused with the reason instead of being completed
by a guess.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import MISSING, dataclass, fields
import math
from typing import Any

import numpy as np

from sciview.processing.notebook_results import REDUCTION_PARAMETERS
from sciview.processing.provenance import (
    GEOMETRY_ANGLES, calibration_from_geometry, detector_geometry, mask_record,
)
from sciview.processing.reduction import ReductionRequest, ReductionResult

# The line definition each line operation uses, as the Reduction controls and backend pair them.
LINE_MODES = {"linecut_q": "q", "linecut_angle": "angle"}
OPERATIONS = ("circular_average", "sector_average", *LINE_MODES)
BACKENDS = ("SciAnalysis", "numpy")
REQUIRED_GEOMETRY = ("wavelength_A", "pixel_size_um", "distance_m", "beam_x", "beam_y")
# What a request used for a setting its figure had no reason to record.
_DEFAULTS = {field.name: field.default for field in fields(ReductionRequest) if field.default is not MISSING}


@dataclass(frozen=True, slots=True)
class ReductionOrigin:
    """One saved curve with the settings that produced it; shares nothing with its figure."""

    source: str
    title: str
    # Detector size as (rows, columns).
    shape: tuple[int, int]
    # Every ReductionRequest setting a figure records, keyed as in REDUCTION_PARAMETERS.
    parameters: dict[str, Any]
    # Rebuilt from the recorded geometry; None for an uncalibrated (numpy) average.
    calibration: Any | None
    # SciView convention: True excludes a pixel. None when no mask was applied.
    mask: np.ndarray | None
    result: ReductionResult
    provenance: dict[str, Any]


def _number(value: Any, name: str, *, optional: bool = False) -> float | None:
    if value is None and optional:
        return None
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(f"The figure does not record {name} as a number.")
    try:
        number = float(value)
    except OverflowError:  # an integer of a hand-edited file that no float can hold
        number = math.inf
    if not math.isfinite(number):
        raise ValueError(f"The recorded {name} is not a finite number.")
    return number


def _close(first: float, second: float) -> bool:
    return math.isclose(first, second, rel_tol=1e-9, abs_tol=1e-12)


def _selected_curve(plot: Any, source: str | None) -> Any:
    sources = list(plot.sources)
    if not plot.curves:
        raise ValueError("The figure has not been calculated.")
    if source is None:
        if len(sources) != 1:
            raise ValueError(f"The figure has {len(sources)} source files; choose one of them.")
        source = sources[0]
    count = sources.count(source)
    if count != 1:
        raise ValueError(
            f"{source} is not a source of this figure." if count == 0
            else f"{source} is listed {count} times in this figure."
        )
    index = sources.index(source)
    curves = [curve for curve in plot.curves if curve.index == index]
    if len(curves) != 1 or curves[0].source != source:
        raise ValueError(f"The figure has no single saved curve for {source}.")
    curve = curves[0]
    if curve.x is None or curve.y is None:
        raise ValueError(f"No curve was calculated for {source}" + (f": {curve.error}" if curve.error else "."))
    return curve


def _result(curve: Any, operation: str) -> ReductionResult:
    x, y = np.array(curve.x, copy=True), np.array(curve.y, copy=True)
    if x.ndim != 1 or x.shape != y.shape or not x.size or x.dtype.kind not in "fiu" or y.dtype.kind not in "fiu":
        raise ValueError("The saved curve does not have matching numeric coordinates and intensities.")
    return ReductionResult(operation, x, y, curve.x_label, curve.y_label, deepcopy(curve.metadata))


def _shape(provenance: dict[str, Any]) -> tuple[int, int]:
    shape = provenance.get("shape")
    if (
        not isinstance(shape, (list, tuple)) or len(shape) != 2
        or any(isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < 1 for value in shape)
    ):
        raise ValueError("The figure does not record the detector size.")
    return int(shape[0]), int(shape[1])


def _geometry(provenance: dict[str, Any]) -> dict[str, float]:
    recorded = provenance.get("calibration")
    if not isinstance(recorded, dict):
        raise ValueError("The figure does not record its calibration.")
    missing = [name for name in REQUIRED_GEOMETRY if name not in recorded]
    if missing:
        raise ValueError(f"The recorded calibration lacks: {', '.join(missing)}.")
    unknown = sorted(str(name) for name in set(recorded) - {*REQUIRED_GEOMETRY, *GEOMETRY_ANGLES})
    if unknown:
        raise ValueError(f"The calibration records values this version cannot apply: {', '.join(unknown)}.")
    return {name: _number(value, f"calibration {name}") for name, value in recorded.items()}


def _calibration(geometry: dict[str, float], shape: tuple[int, int]) -> Any:
    """A new calibration object that reports exactly the recorded geometry and detector size."""
    try:
        calibration = calibration_from_geometry(geometry, shape)
        rebuilt_shape, rebuilt = detector_geometry(calibration)
    except Exception as exc:
        raise ValueError(f"The recorded calibration cannot be rebuilt: {exc}") from exc
    # An angle a calibration leaves unset is its untilted zero, as when two inputs are compared.
    differing = sorted(
        name for name in {*geometry, *rebuilt}
        if not _close(geometry.get(name, 0.0), rebuilt.get(name, 0.0))
    )
    if rebuilt_shape != shape:
        differing.append("detector size")
    if differing:
        raise ValueError(f"The rebuilt calibration differs from the recorded one in: {', '.join(differing)}.")
    return calibration


def _point(value: Any, name: str) -> tuple[float, float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"The figure does not record {name} as a detector position.")
    return _number(value[0], name), _number(value[1], name)


def _parameters(provenance: dict[str, Any], backend: str, geometry: dict[str, float] | None) -> dict[str, Any]:
    recorded = provenance.get("parameters")
    if not isinstance(recorded, dict):
        raise ValueError("The figure does not record its processing settings.")
    operation = recorded.get("operation")
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise ValueError(f"Reduction cannot represent the recorded operation: {operation!r}.")
    unknown = sorted(str(name) for name in set(recorded) - set(REDUCTION_PARAMETERS))
    if unknown:
        raise ValueError(f"The figure records settings this version cannot apply: {', '.join(unknown)}.")
    if "line_mode" in recorded:
        # A single curve from Reduction records the whole request.
        missing = [name for name in REDUCTION_PARAMETERS if name not in recorded]
        if missing:
            raise ValueError(f"The figure does not record: {', '.join(missing)}.")
        values = {name: recorded[name] for name in REDUCTION_PARAMETERS}
    else:
        # A Waterfall records what its inputs set; its request left every other setting at its default.
        if operation in LINE_MODES:
            raise ValueError("The figure does not record how its line profile was defined.")
        if "bins" not in recorded and recorded.get("bins_relative") is None:
            raise ValueError("The figure does not record its binning.")
        if "use_mask" not in recorded:
            raise ValueError("The figure does not record whether a mask was applied.")
        values = {name: recorded.get(name, _DEFAULTS.get(name)) for name in REDUCTION_PARAMETERS}

    bins = values["bins"]
    if isinstance(bins, bool) or not isinstance(bins, (int, np.integer)) or bins < 1:
        raise ValueError("The figure does not record a usable bin count.")
    values["bins"] = int(bins)
    values["bins_relative"] = _number(values["bins_relative"], "relative binning", optional=True)
    if values["bins_relative"] is not None and values["bins_relative"] <= 0:
        raise ValueError("The recorded relative binning is not positive.")
    for name, label in (("q_min", "q minimum"), ("q_max", "q maximum"), ("radius_max", "maximum radius")):
        values[name] = _number(values[name], label, optional=True)
    for name, label in (("angle_start_deg", "sector start"), ("angle_end_deg", "sector end")):
        values[name] = _number(values[name], label)
    values["line_dq"] = _number(values["line_dq"], "line width")
    if values["line_dq"] <= 0:
        raise ValueError("The recorded line width is not positive.")
    values["line_chi0_deg"] = _number(values["line_chi0_deg"], "line angle", optional=True)
    values["line_value"] = _number(values["line_value"], "line position", optional=True)
    values["line_start"] = _point(values["line_start"], "line start")
    values["line_end"] = _point(values["line_end"], "line end")
    if not isinstance(values["use_mask"], (bool, np.bool_)):
        raise ValueError("The figure does not record whether a mask was applied.")
    values["use_mask"] = bool(values["use_mask"])
    if not isinstance(values["line_mode"], str):
        raise ValueError("The figure does not record how its line profile was defined.")

    if operation in LINE_MODES:
        if backend != "SciAnalysis" or values["line_start"] is not None or values["line_end"] is not None:
            raise ValueError("The line profile is defined by detector end points, which Reduction cannot represent.")
        if values["line_mode"] != LINE_MODES[operation]:
            raise ValueError(
                f"The recorded line definition {values['line_mode']!r} does not belong to {operation}.",
            )
        if operation == "linecut_q" and values["line_chi0_deg"] is None:
            raise ValueError("The figure does not record the angle of its line profile.")
        if operation == "linecut_angle" and values["line_value"] is None:
            raise ValueError("The figure does not record the q position of its line profile.")

    center = [values["center_x"], values["center_y"]]
    if geometry is None:
        if None in center:
            raise ValueError("The figure does not record the center of its uncalibrated average.")
        center = [_number(center[0], "center x"), _number(center[1], "center y")]
    else:
        # A calibrated reduction is centered on the beam position of its calibration.
        beam = [geometry["beam_x"], geometry["beam_y"]]
        if center == [None, None]:
            center = beam
        else:
            center = [_number(center[0], "center x"), _number(center[1], "center y")]
            if not all(_close(recorded_value, beam_value) for recorded_value, beam_value in zip(center, beam)):
                raise ValueError("The recorded center differs from the beam position of the recorded calibration.")
    values["center_x"], values["center_y"] = center
    return values


def _mask(plot: Any, provenance: dict[str, Any], shape: tuple[int, int], use_mask: bool) -> np.ndarray | None:
    record, saved = provenance.get("mask"), getattr(plot, "mask", None)
    if record is None and saved is None:
        return None
    if record is None or saved is None:
        raise ValueError("The applied mask and its record were not saved together.")
    if not use_mask:
        raise ValueError("The figure saves a mask although its settings apply none.")
    mask = np.array(saved, copy=True)
    if (
        mask.dtype != np.dtype(bool) or mask.shape != shape or not isinstance(record, dict)
        or mask_record(mask)["sha256"] != record.get("sha256")
    ):
        raise ValueError("The saved mask does not match the processing record.")
    return mask


def origin_from_figure(plot: Any, source: str | None = None) -> ReductionOrigin:
    """Return the saved curve of ``source`` with the validated settings that produced it.

    ``source`` may be omitted only for a figure with a single source. Supported are single
    Reduction curves and the circular or sector averages of a Waterfall, including an
    uncalibrated (numpy) average whose center is recorded. Raises ValueError with the cause
    for anything else; the figure is never changed and no source file is opened.
    """
    if getattr(plot, "kind", None) != "curves":
        raise ValueError("Only a curve figure records a Reduction procedure.")
    provenance = plot.provenance
    if not isinstance(provenance, dict):
        raise ValueError("The figure does not record how it was made.")
    curve = _selected_curve(plot, source)
    backend = provenance.get("backend")
    if backend not in BACKENDS:
        raise ValueError(f"The figure was made by a backend Reduction cannot repeat: {backend!r}.")
    shape = _shape(provenance)
    # An uncalibrated average did not use a geometry, even when one was at hand.
    geometry = _geometry(provenance) if backend == "SciAnalysis" else None
    parameters = _parameters(provenance, backend, geometry)
    mask = _mask(plot, provenance, shape, parameters["use_mask"])
    result = _result(curve, parameters["operation"])
    calibration = _calibration(geometry, shape) if geometry is not None else None
    return ReductionOrigin(
        source=curve.source, title=plot.title, shape=shape, parameters=parameters,
        calibration=calibration, mask=mask, result=result, provenance=deepcopy(provenance),
    )
