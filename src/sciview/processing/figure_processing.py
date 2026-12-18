"""One notebook figure's inputs: those that produced its curves, and the edits waiting to replace them."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import lru_cache
from hashlib import sha256
import math
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from sciview.masking.io import coerce_mask_to_bool, load_mask_file
from sciview.processing.provenance import calibration_from_geometry, geometry_values, mask_record
from sciview.processing.reduction import ReductionRequest, effective_bins_relative, scianalysis_sector
from sciview.processing.waterfall import WaterfallRequest, load_waterfall_image, snapshot_waterfall
from sciview.profiles.cms_profile import DEFAULT_CALIBRATION
from sciview.settings.app_settings import SPINBOX_CONFIG


class ProcessingInputError(ValueError):
    """A typed value cannot be used for a processing parameter."""

    def __init__(self, reason: str, parameter: ProcessingParameter, text: str = ""):
        super().__init__(f"{parameter.name}: {reason}")
        self.reason = reason
        self.parameter = parameter
        # What was typed, so the refusal can name it after the field returns to its value.
        self.text = text


@dataclass(frozen=True, slots=True)
class ProcessingParameter:
    """One editable number with its limits; ``optional`` ones may be left empty."""

    name: str
    minimum: float
    maximum: float
    step: float
    decimals: int
    unit: str = ""
    optional: bool = False

    def normalized(self, value: float) -> float:
        return round(float(value), self.decimals)

    def parse(self, text: str | float | None) -> float | None:
        """Raise ProcessingInputError with reason ``not_a_number`` or ``out_of_range``."""
        typed = " ".join(str("" if text is None else text).split())
        if self.optional and not typed:
            return None
        try:
            value = float(typed)
        except ValueError:
            raise ProcessingInputError("not_a_number", self, typed) from None
        if not math.isfinite(value):
            raise ProcessingInputError("not_a_number", self, typed)
        value = self.normalized(value)
        if not self.minimum <= value <= self.maximum:
            raise ProcessingInputError("out_of_range", self, typed)
        return value

    def text(self, value: float | None) -> str:
        """Show the control's precision without hiding digits of an unrounded value."""
        if value is None:
            return ""
        if self.normalized(value) != value:
            return f"{value:.6g}"
        shown = f"{value:.{self.decimals}f}".rstrip("0")
        return shown + "0" if shown.endswith(".") else shown


def _reduction_parameter(name: str, control: str, unit: str = "", optional: bool = False) -> ProcessingParameter:
    minimum, maximum, _default, step, decimals = SPINBOX_CONFIG[control]
    return ProcessingParameter(name, float(minimum), float(maximum), float(step), int(decimals), unit, optional)


# Every number a figure can edit. Integration values are named after the ReductionRequest
# field they set and take their limits from the matching Reduction control.
PARAMETERS: dict[str, ProcessingParameter] = {
    parameter.name: parameter for parameter in (
        _reduction_parameter("bins_relative", "bins_relative"),
        _reduction_parameter("angle_start_deg", "sector_start", "°"),
        _reduction_parameter("angle_end_deg", "sector_end", "°"),
        _reduction_parameter("q_min", "q_min", "Å⁻¹", optional=True),
        _reduction_parameter("q_max", "q_max", "Å⁻¹", optional=True),
        ProcessingParameter("beam_x", -100000.0, 100000.0, 0.5, 2, "px"),
        ProcessingParameter("beam_y", -100000.0, 100000.0, 0.5, 2, "px"),
        ProcessingParameter("distance_m", 0.001, 100.0, 0.001, 4, "m"),
    )
}
# What each method reads. A new method lists its parameters here and in PARAMETERS.
METHODS: dict[str, tuple[str, ...]] = {
    "circular_average": ("bins_relative", "q_min", "q_max"),
    "sector_average": ("angle_start_deg", "angle_end_deg", "bins_relative", "q_min", "q_max"),
}
# The part of a calibration a figure may correct for itself.
LOCAL_GEOMETRY = ("beam_x", "beam_y", "distance_m")
INTEGRATION_PARAMETERS = tuple(dict.fromkeys(name for names in METHODS.values() for name in names))
DEFAULT_VALUES: dict[str, float | None] = {
    "bins_relative": float(SPINBOX_CONFIG["bins_relative"][2]),
    "angle_start_deg": float(SPINBOX_CONFIG["sector_start"][2]),
    "angle_end_deg": float(SPINBOX_CONFIG["sector_end"][2]),
    "q_min": None,
    "q_max": None,
}


@dataclass(frozen=True, slots=True)
class CalibrationInput:
    """A calibration as plain numbers, with the values it had before any local correction."""

    geometry: dict[str, float]
    start: dict[str, float]
    # Image size the calibration states, as (rows, columns); None when it does not say.
    # A run fills it with the size of its images, so it does not tell two calibrations apart.
    shape: tuple[int, int] | None = field(default=None, compare=False)
    source: str = ""
    label: str = ""

    @classmethod
    def of(cls, calibration: Any, source: str = "", label: str = "") -> CalibrationInput:
        """Raise ValueError when the object does not describe a usable geometry."""
        geometry = geometry_values(calibration)
        try:
            shape = (int(calibration.height), int(calibration.width))
        except (AttributeError, TypeError, ValueError):
            shape = None
        if shape is not None and min(shape) < 1:
            shape = None
        return cls(geometry, {name: geometry[name] for name in LOCAL_GEOMETRY}, shape, source, label or "")

    @property
    def corrected(self) -> bool:
        return any(self.geometry[name] != self.start[name] for name in LOCAL_GEOMETRY)

    def with_value(self, name: str, value: float) -> CalibrationInput:
        return replace(self, geometry={**self.geometry, name: value})

    def restored(self) -> CalibrationInput:
        return replace(self, geometry={**self.geometry, **self.start})


@dataclass(frozen=True, slots=True)
class MaskInput:
    """A mask in SciView's convention (True excludes a pixel); compared by content."""

    array: np.ndarray = field(compare=False, repr=False)
    digest: str = ""
    source: str = ""
    label: str = ""

    @classmethod
    def of(cls, mask: Any, source: str = "", label: str = "") -> MaskInput:
        array = np.array(coerce_mask_to_bool(mask), dtype=bool, copy=True)
        if array.ndim != 2:
            raise ValueError("A mask must be a two-dimensional image.")
        array.setflags(write=False)
        return cls(array, sha256(array.tobytes()).hexdigest(), source, label or "")

    @property
    def shape(self) -> tuple[int, int]:
        return tuple(self.array.shape)

    @property
    def excluded(self) -> int:
        return int(self.array.sum())


@dataclass(frozen=True, slots=True)
class AvailableInputs:
    """Calibrations and masks a figure may choose in this session, by a stable key."""

    calibrations: dict[str, CalibrationInput] = field(default_factory=dict)
    masks: dict[str, MaskInput] = field(default_factory=dict)


def load_calibration_file(path: str) -> CalibrationInput:
    """Read a calibration profile in the YAML form the Reduction tab loads."""
    payload = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(payload, dict):
        raise ValueError("The file does not contain calibration values.")
    beam = payload.get("beam_position") or (
        DEFAULT_CALIBRATION["beam_center_x"], DEFAULT_CALIBRATION["beam_center_y"],
    )
    geometry = {
        "wavelength_A": float(payload.get("wavelength_A", DEFAULT_CALIBRATION["wavelength_A"])),
        "pixel_size_um": float(payload.get("pixel_size_um", DEFAULT_CALIBRATION["pixel_size_um"])),
        "distance_m": float(payload.get("distance", payload.get("distance_m", DEFAULT_CALIBRATION["distance_m"]))),
        "beam_x": float(beam[0]),
        "beam_y": float(beam[1]),
    }
    if not all(math.isfinite(value) for value in geometry.values()) or min(
        geometry[name] for name in ("wavelength_A", "pixel_size_um", "distance_m")
    ) <= 0:
        raise ValueError("Wavelength, pixel size and distance must be positive numbers.")
    size = payload.get("image_size")
    shape = (int(size[1]), int(size[0])) if size and len(size) >= 2 else None
    return CalibrationInput(
        geometry, {name: geometry[name] for name in LOCAL_GEOMETRY}, shape, "Custom profile", Path(path).name,
    )


def load_mask_input(path: str) -> MaskInput:
    return MaskInput.of(load_mask_file(path), "Custom mask", Path(path).name)


@lru_cache(maxsize=512)
def _image_shape(path: str, _modified: int, _size: int) -> tuple[int, int] | None:
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
        return int(height), int(width)
    except Exception:
        pass
    try:
        shape = load_waterfall_image(path).shape
    except Exception:
        return None
    return tuple(int(value) for value in shape) if len(shape) == 2 else None


def image_shape(path: str) -> tuple[int, int] | None:
    """Detector size of one image file, read from its header; None when it cannot be read."""
    try:
        status = Path(path).stat()
    except OSError:
        return None
    return _image_shape(path, status.st_mtime_ns, status.st_size)


@dataclass(frozen=True, slots=True)
class WaterfallInputs:
    """Everything one Waterfall calculation reads, as values that can be compared and saved."""

    paths: tuple[str, ...] = ()
    operation: str = "circular_average"
    values: dict[str, float | None] = field(default_factory=lambda: dict(DEFAULT_VALUES))
    calibration: CalibrationInput | None = None
    mask: MaskInput | None = None
    use_mask: bool = True

    def __post_init__(self) -> None:
        # One form for "no mask applied", so equal inputs always compare equal.
        if self.mask is None and self.use_mask:
            object.__setattr__(self, "use_mask", False)

    @property
    def applied_mask(self) -> MaskInput | None:
        return self.mask if self.use_mask else None

    def record(self) -> dict[str, Any]:
        """The provenance form of these inputs, for a figure that has not been calculated.

        A mask that is turned off, or that does not fit the calibrated detector, is not recorded.
        """
        calibration, mask = self.calibration, self.applied_mask
        shape = calibration.shape if calibration is not None else None
        if mask is not None and shape is not None and mask.shape != shape:
            mask = None
        if shape is None and mask is not None:
            shape = mask.shape
        return {
            "recipe_version": 1,
            "backend": "SciAnalysis",
            "parameters": {"operation": self.operation, **self.values, "use_mask": mask is not None},
            "calibration": dict(calibration.geometry) if calibration is not None else None,
            "shape": list(shape) if shape is not None else None,
            "calibration_source": calibration.source if calibration is not None else None,
            "mask_source": mask.source if mask is not None else None,
            "calibration_label": calibration.label if calibration is not None else None,
            "mask_label": mask.label if mask is not None else None,
            "calibration_start": dict(calibration.start) if calibration is not None else None,
            "mask": mask_record(mask.array) if mask is not None else None,
        }

    @classmethod
    def from_record(
        cls, provenance: dict[str, Any], mask: np.ndarray | None, sources: list[str],
    ) -> WaterfallInputs:
        """Read back what ``record`` or a completed run saved; missing parts stay unset."""
        parameters = provenance.get("parameters") or {}
        values = dict(DEFAULT_VALUES)
        for name in INTEGRATION_PARAMETERS:
            saved = parameters.get(name)
            try:
                usable = not isinstance(saved, bool) and isinstance(saved, (int, float)) and math.isfinite(saved)
            except OverflowError:  # an integer of a hand-edited file that no float can hold
                usable = False
            if usable:
                values[name] = float(saved)
        bins = parameters.get("bins")
        if parameters.get("bins_relative") is None and isinstance(bins, int) and not isinstance(bins, bool):
            try:
                values["bins_relative"] = effective_bins_relative(None, bins)
            except OverflowError:
                pass

        def text(name: str) -> str:
            value = provenance.get(name)
            return value if isinstance(value, str) else ""

        calibration = None
        geometry = provenance.get("calibration")
        try:
            geometry = {name: float(value) for name, value in (geometry or {}).items()}
            start = {name: float((provenance.get("calibration_start") or geometry)[name]) for name in LOCAL_GEOMETRY}
            shape = provenance.get("shape")
            if all(name in geometry for name in ("wavelength_A", "pixel_size_um")):
                calibration = CalibrationInput(
                    geometry, start, (int(shape[0]), int(shape[1])) if shape else None,
                    text("calibration_source"), text("calibration_label"),
                )
        except (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError):
            calibration = None
        operation = parameters.get("operation")
        return cls(
            paths=tuple(sources),
            operation=operation if operation in METHODS else "circular_average",
            values=values,
            calibration=calibration,
            mask=MaskInput.of(mask, text("mask_source"), text("mask_label")) if mask is not None else None,
            use_mask=bool(parameters.get("use_mask", True)),
        )


def sector_truncated(inputs: WaterfallInputs) -> bool:
    """Whether the backend will average only part of the requested sector.

    SciAnalysis keeps the pixels with ``|angle_map - center| < width / 2`` and does not
    wrap, so a sector reaching past ±180° of the calibration's angle map loses that part.
    """
    if inputs.operation != "sector_average" or inputs.calibration is None:
        return False
    calibration = calibration_from_geometry(inputs.calibration.geometry, inputs.calibration.shape or (2, 2))
    angle, width = scianalysis_sector(
        inputs.values["angle_start_deg"], inputs.values["angle_end_deg"], calibration,
    )
    return abs(angle) + width / 2.0 > 180.0 + 1e-9


@dataclass(frozen=True, slots=True)
class Problem:
    """Why the inputs cannot run: the input to correct, a reason code and its details."""

    where: str
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)


class ProcessingBlocked(ValueError):
    """The inputs have a problem the user must correct before a run."""

    def __init__(self, problem: Problem):
        super().__init__(f"{problem.where}: {problem.reason}")
        self.problem = problem


@dataclass(slots=True)
class FigureProcessing:
    """One figure's applied inputs and the draft the interface edits.

    ``applied`` matches the curves on display and is None until the first calculation.
    A run takes its request from ``draft``; ``applied`` changes only when ``commit``
    receives the inputs of a run whose complete result replaced the figure.
    """

    draft: WaterfallInputs
    applied: WaterfallInputs | None = None
    running: bool = False
    message: str = ""
    # The file whose detector image the setup preview shows.
    focus: str = ""

    @classmethod
    def for_figure(cls, plot: Any) -> FigureProcessing | None:
        """Restore the inputs a Waterfall figure saved; None for a figure this workflow cannot rerun.

        A figure without curves has not been calculated. Single curves from the Reduction tab
        record line-cut settings and a beam center the Waterfall request does not carry.
        """
        parameters = plot.provenance.get("parameters")
        operation = parameters.get("operation") if isinstance(parameters, dict) else None
        if (
            getattr(plot, "kind", "") != "curves" or plot.provenance.get("backend") != "SciAnalysis"
            or not isinstance(operation, str) or operation not in METHODS or "line_mode" in parameters
        ):
            return None
        inputs = WaterfallInputs.from_record(plot.provenance, plot.mask, plot.sources)
        return cls(inputs, inputs if plot.curves else None)

    def sync_setup(self, plot: Any) -> None:
        """Keep a figure that was never calculated saveable as the setup it shows."""
        if self.applied is not None:
            return
        record = self.draft.record()
        plot.sources = list(self.draft.paths)
        plot.provenance = record
        plot.mask = self.draft.applied_mask.array if record["mask"] is not None else None

    @property
    def generated(self) -> bool:
        return self.applied is not None

    @property
    def changed(self) -> bool:
        return self.applied is not None and self.draft != self.applied

    @property
    def focus_path(self) -> str:
        paths = self.draft.paths
        return self.focus if self.focus in paths else (paths[0] if paths else "")

    def is_changed(self, name: str) -> bool:
        """Whether one part of the draft differs from the applied inputs."""
        if self.applied is None:
            return False
        if name in LOCAL_GEOMETRY:
            return self._geometry(self.draft, name) != self._geometry(self.applied, name)
        if name in PARAMETERS:
            return self.draft.values[name] != self.applied.values[name]
        return getattr(self.draft, name) != getattr(self.applied, name)

    @staticmethod
    def _geometry(inputs: WaterfallInputs, name: str) -> float | None:
        return inputs.calibration.geometry[name] if inputs.calibration is not None else None

    def value(self, name: str) -> float | None:
        if name in LOCAL_GEOMETRY:
            return self._geometry(self.draft, name)
        return self.draft.values[name]

    def applied_value(self, name: str) -> float | None:
        """The number the curves on display were calculated with; None before the first calculation."""
        if self.applied is None:
            return None
        if name in LOCAL_GEOMETRY:
            return self._geometry(self.applied, name)
        return self.applied.values[name]

    def edit(self, name: str, text: str | float | None) -> None:
        """Set one number; raises KeyError for an unknown field and ProcessingInputError for a bad value."""
        parameter = PARAMETERS[name]
        value = parameter.parse(text)
        if name in LOCAL_GEOMETRY:
            if self.draft.calibration is None:
                raise KeyError(name)
            self.draft = replace(self.draft, calibration=self.draft.calibration.with_value(name, value))
        else:
            self.draft = replace(self.draft, values={**self.draft.values, name: value})

    def set_operation(self, operation: str) -> None:
        if operation not in METHODS:
            raise KeyError(operation)
        self.draft = replace(self.draft, operation=operation)

    def add_paths(self, paths: list[str] | tuple[str, ...]) -> None:
        self.draft = replace(self.draft, paths=tuple(dict.fromkeys((*self.draft.paths, *paths))))

    def remove_path(self, path: str) -> None:
        self.draft = replace(self.draft, paths=tuple(item for item in self.draft.paths if item != path))

    def move_path(self, path: str, offset: int) -> None:
        paths = list(self.draft.paths)
        if path not in paths:
            return
        index = paths.index(path)
        target = min(max(index + offset, 0), len(paths) - 1)
        paths.insert(target, paths.pop(index))
        self.draft = replace(self.draft, paths=tuple(paths))

    def choose_calibration(self, calibration: CalibrationInput | None) -> None:
        self.draft = replace(self.draft, calibration=calibration)

    def restore_calibration(self) -> None:
        if self.draft.calibration is not None:
            self.draft = replace(self.draft, calibration=self.draft.calibration.restored())

    def choose_mask(self, mask: MaskInput | None) -> None:
        self.draft = replace(self.draft, mask=mask, use_mask=mask is not None)

    def set_use_mask(self, use_mask: bool) -> None:
        self.draft = replace(self.draft, use_mask=bool(use_mask))

    def reset(self) -> None:
        """Drop pending edits; a figure that was never calculated has nothing to return to."""
        if self.applied is not None:
            self.draft = self.applied
        self.message = ""

    def detector_shape(self, shape_of=image_shape) -> tuple[int, int] | None:
        """Size of the selected images, or the size the calibration states when none can be read."""
        for path in self.draft.paths:
            shape = shape_of(path)
            if shape is not None:
                return shape
        return self.draft.calibration.shape if self.draft.calibration is not None else None

    def file_problems(self, shape_of=image_shape) -> dict[str, str]:
        """Reason codes for the files that cannot take part in a run."""
        expected = self.detector_shape(shape_of)
        problems = {}
        for path in self.draft.paths:
            if "://" in path or not Path(path).is_file():
                problems[path] = "file_missing"
            elif shape_of(path) not in (None, expected):
                problems[path] = "file_shape"
        return problems

    def problems(self, shape_of=image_shape) -> list[Problem]:
        """Everything that must be corrected before these inputs can run, most basic first."""
        inputs, found = self.draft, []
        files = self.file_problems(shape_of)
        if not inputs.paths:
            found.append(Problem("files", "files_none"))
        for reason in ("file_missing", "file_shape"):
            names = [Path(path).name for path, value in files.items() if value == reason]
            if names:
                found.append(Problem("files", reason, {"count": len(names), "name": names[0]}))
        detector = self.detector_shape(shape_of)
        calibration = inputs.calibration
        if calibration is None:
            found.append(Problem("calibration", "calibration_none"))
        elif calibration.shape is not None and detector is not None and calibration.shape != detector:
            found.append(Problem("calibration", "calibration_shape", {
                "calibration": calibration.shape, "detector": detector,
            }))
        mask = inputs.applied_mask
        if mask is not None:
            if detector is not None and mask.shape != detector:
                found.append(Problem("mask", "mask_shape", {"mask": mask.shape, "detector": detector}))
            elif mask.array.all():
                found.append(Problem("mask", "mask_all"))
        q_min, q_max = inputs.values["q_min"], inputs.values["q_max"]
        if q_min is not None and q_max is not None and q_max <= q_min:
            found.append(Problem("q_max", "q_order"))
        return found

    def request(self, shape_of=image_shape) -> tuple[WaterfallRequest, WaterfallInputs]:
        """Freeze the draft into a validated job request detached from this record.

        Returns the request with the inputs it was built from, for ``commit`` once its
        run has replaced the figure. Raises ProcessingBlocked or WaterfallInputError.
        """
        problems = self.problems(shape_of)
        if problems:
            raise ProcessingBlocked(problems[0])
        inputs = self.draft
        shape = self.detector_shape(shape_of)
        if shape is None:
            raise ProcessingBlocked(Problem("files", "file_shape", {"count": 1, "name": Path(inputs.paths[0]).name}))
        inputs = replace(inputs, calibration=replace(inputs.calibration, shape=shape))
        calibration, mask = inputs.calibration, inputs.applied_mask
        template = ReductionRequest(
            image=None, operation=inputs.operation,
            center_x=calibration.geometry["beam_x"], center_y=calibration.geometry["beam_y"],
            **inputs.values, use_mask=mask is not None,
            calibration=calibration_from_geometry(calibration.geometry, shape),
            mask=mask.array if mask is not None else None,
            metadata={
                "calibration_source": calibration.source, "calibration_label": calibration.label,
                "mask_source": mask.source if mask is not None else "No mask",
                "mask_label": mask.label if mask is not None else "",
                "calibration_start": dict(calibration.start),
            },
        )
        return snapshot_waterfall(inputs.paths, template), inputs

    def commit(self, inputs: WaterfallInputs) -> None:
        """Adopt the inputs of a run whose complete result now replaces the figure.

        The draft cannot have moved since ``request``: edits are refused while a run is active.
        """
        self.draft = self.applied = inputs
        self.message = ""
