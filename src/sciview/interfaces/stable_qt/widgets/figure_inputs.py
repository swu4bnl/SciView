"""What the Notebook page shows for one figure's inputs: localized text and plain values, no arrays."""

from __future__ import annotations

from collections import Counter
from hashlib import sha1
import math
import os
from typing import Any

from sciview.core.notebook import CurveFigure
from sciview.interfaces.text import tr
from sciview.processing.figure_processing import (
    LOCAL_GEOMETRY, METHODS, PARAMETERS, AvailableInputs, CalibrationInput, FigureProcessing, MaskInput,
    Problem, ProcessingInputError, WaterfallInputs, sector_truncated,
)
from sciview.processing.provenance import GEOMETRY_ANGLES
from sciview.processing.reduction import effective_bins_relative

OPERATIONS = ("circular_average", "sector_average", "linecut_q", "linecut_angle")
BINNED_OPERATIONS = ("circular_average", "sector_average")
# Field labels carry their unit. Integration values reuse the labels of the Reduction controls they mirror.
PARAMETER_LABELS = {
    "bins_relative": "reduction.bins_relative",
    "angle_start_deg": "reduction.angle_start",
    "angle_end_deg": "reduction.angle_end",
    "q_min": "reduction.q_min",
    "q_max": "reduction.q_max",
    "beam_x": "notebook.input_beam_x",
    "beam_y": "notebook.input_beam_y",
    "distance_m": "notebook.input_distance",
}
INPUT_NAMES = {"From calibration tab": "notebook.input_calibration_tab", "From mask tab": "notebook.input_mask_tab"}
SHARED_SOURCES = {
    "From calibration tab": "notebook.processing_from_calibration_tab",
    "From mask tab": "notebook.processing_from_mask_tab",
}
CUSTOM_SOURCES = ("Custom profile", "Custom mask")
# Detector and sample angles change q; their labels are the ones of the tabs that set them.
ANGLE_LABELS = {
    "det_orient": "calibration.detector_orientation", "det_tilt": "calibration.detector_tilt",
    "det_phi": "calibration.detector_phi", "incident_angle": "transform.incident_angle",
    "sample_normal": "transform.sample_normal",
}


def _file_name(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or path


def distinguishing_names(paths: list[str] | tuple[str, ...], limit: int = 36) -> list[str]:
    """Short names for a file list that keep the part in which the names differ.

    Experimental names usually share a long prefix and suffix, so cutting each at a fixed
    length would hide the scan number that tells them apart. Files with the same name in
    different folders are shown with their folder.
    """
    names = [_file_name(path) for path in paths]
    repeated = Counter(names)
    for index, path in enumerate(paths):
        folders = path.replace("\\", "/").rstrip("/").split("/")
        if repeated[names[index]] > 1 and len(folders) > 1:
            names[index] = f"{folders[-2]}/{names[index]}"
    if all(len(name) <= limit for name in names):
        return names
    prefix = os.path.commonprefix(names) if len(names) > 1 else ""
    suffix = os.path.commonprefix([name[len(prefix):][::-1] for name in names])[::-1] if len(names) > 1 else ""
    # A number is read whole: "scan_10" and "scan_11" differ in "10" and "11", not in "0" and "1".
    while prefix and prefix[-1].isdigit():
        prefix = prefix[:-1]
    while suffix and suffix[0].isdigit():
        suffix = suffix[1:]
    shown = []
    for name in names:
        middle = name[len(prefix): len(name) - len(suffix)]
        room = limit - len(middle) - 2
        if len(name) <= limit:
            shown.append(name)
        elif not (prefix or suffix) or room < 4:
            head = (limit - 1) // 2
            shown.append(f"{name[:head]}…{name[len(name) - (limit - 1 - head):]}")
        else:
            tail = min(len(suffix), room // 2)
            head = min(len(prefix), room - tail)
            tail = min(len(suffix), room - head)
            start = prefix if head == len(prefix) else f"{prefix[:head]}…"
            end = suffix if tail == len(suffix) else f"…{suffix[len(suffix) - tail:]}"
            shown.append(f"{start}{middle}{end}")
    return shown


def field_reason(error: ProcessingInputError) -> str:
    """The short correction shown beside a field whose typed value was refused."""
    parameter = error.parameter
    if error.reason == "out_of_range":
        return tr(
            "notebook.field_out_of_range",
            minimum=parameter.text(parameter.minimum), maximum=parameter.text(parameter.maximum),
        )
    return tr("notebook.field_not_a_number")


def _size(shape: tuple[int, int]) -> str:
    return f"{shape[1]} × {shape[0]}"


def problem_text(problem: Problem) -> str:
    """One short sentence saying what to correct."""
    reason, detail = problem.reason, problem.detail
    if reason == "files_none":
        return tr("notebook.problem_files_none")
    if reason == "file_missing":
        if detail["count"] == 1:
            return tr("notebook.problem_file_missing", name=detail["name"])
        return tr("notebook.problem_files_missing", count=detail["count"], name=detail["name"])
    if reason == "file_shape":
        if detail["count"] == 1:
            return tr("notebook.problem_file_shape", name=detail["name"])
        return tr("notebook.problem_files_shape", count=detail["count"], name=detail["name"])
    if reason == "calibration_none":
        return tr("notebook.problem_calibration_none")
    if reason == "calibration_shape":
        return tr(
            "notebook.problem_calibration_shape",
            calibration=_size(detail["calibration"]), detector=_size(detail["detector"]),
        )
    if reason == "mask_shape":
        return tr("notebook.problem_mask_shape", mask=_size(detail["mask"]), detector=_size(detail["detector"]))
    if reason == "mask_all":
        return tr("notebook.problem_mask_all")
    if reason == "q_order":
        return tr("notebook.problem_q_order")
    return reason


def input_name(item: CalibrationInput | MaskInput) -> str:
    """How a calibration or mask is named in a list and in the caption."""
    if item.source in INPUT_NAMES:
        return tr(INPUT_NAMES[item.source])
    label = item.label if item.label and item.label != "None" else ""
    return _file_name(label) if label else tr("notebook.input_saved")


def _same(first: CalibrationInput | MaskInput, second: CalibrationInput | MaskInput) -> bool:
    """Whether two inputs are the same choice; a local correction does not make a calibration another one."""
    if isinstance(first, MaskInput) or isinstance(second, MaskInput):
        return first == second
    # A calibration read back from a saved figure lists angles that an imported file leaves at zero.
    names = set(first.geometry) - set(LOCAL_GEOMETRY) | set(second.geometry) - set(LOCAL_GEOMETRY)
    return (first.source, first.label) == (second.source, second.label) and all(
        math.isclose(first.start[name], second.start[name], rel_tol=1e-12, abs_tol=1e-12) for name in LOCAL_GEOMETRY
    ) and all(
        math.isclose(first.geometry.get(name, 0.0), second.geometry.get(name, 0.0), rel_tol=1e-12, abs_tol=1e-12)
        for name in names
    )


def _options(record: FigureProcessing, kind: str, available: dict[str, Any]) -> list[dict]:
    """The choices for a figure's calibration or mask: the session's, then the figure's own copies."""
    current = getattr(record.draft, kind)
    applied = getattr(record.applied, kind) if record.applied is not None else None
    options, matched = [], False
    for key, item in available.items():
        selected = not matched and current is not None and _same(current, item)
        matched = matched or selected
        options.append({"key": key, "label": input_name(item), "selected": selected})
    offered = {option["label"] for option in options}

    def own(item) -> str:
        name = input_name(item)
        return tr("notebook.input_kept", name=name) if name in offered else name

    if current is not None and not matched:
        options.append({"key": "current", "label": own(current), "selected": True})
    if (
        applied is not None and not (current is not None and _same(applied, current))
        and not any(_same(applied, item) for item in available.values())
    ):
        options.append({"key": "applied", "label": own(applied), "selected": False})
    if current is None:
        empty = tr("notebook.calibration_choose") if kind == "calibration" else tr("notebook.mask_none")
        options.insert(0, {"key": "", "label": empty, "selected": True})
    return options


def chosen_input(record: FigureProcessing, kind: str, available: dict[str, Any], key: str):
    """The calibration or mask a choice of ``_options`` stands for; KeyError when it is no longer offered."""
    if key == "current":
        return getattr(record.draft, kind)
    if key == "applied" and record.applied is not None:
        return getattr(record.applied, kind)
    return available[key]


def _files_text(count: int) -> str:
    return tr("notebook.processing_file_count_one") if count == 1 else tr("notebook.processing_file_count", count=count)


def _point_counts(plot: CurveFigure) -> str:
    counts = sorted({len(curve.x) for curve in plot.curves if curve.x is not None})
    if not counts:
        return ""
    return str(counts[0]) if len(counts) == 1 else tr(
        "notebook.processing_range", minimum=counts[0], maximum=counts[-1],
    )


def applied_caption(plot: CurveFigure, inputs: WaterfallInputs) -> str:
    """The method and inputs that produced the curves on display, on one line."""
    values = inputs.values
    text = {name: PARAMETERS[name].text(values[name]) for name in METHODS[inputs.operation]}
    parts = [tr(f"reduction.operation.{inputs.operation}"), _files_text(len(inputs.paths))]
    if inputs.operation == "sector_average":
        parts.append(tr(
            "notebook.processing_sector_value", start=text["angle_start_deg"], end=text["angle_end_deg"],
        ))
    parts.append(tr("notebook.caption_value", label=tr("reduction.bins_relative"), value=text["bins_relative"]))
    if text["q_min"] and text["q_max"]:
        parts.append(tr("notebook.caption_q_range", minimum=text["q_min"], maximum=text["q_max"]))
    elif text["q_min"]:
        parts.append(tr("notebook.caption_q_min", minimum=text["q_min"]))
    elif text["q_max"]:
        parts.append(tr("notebook.caption_q_max", maximum=text["q_max"]))
    if inputs.calibration is not None:
        name = input_name(inputs.calibration)
        parts.append(
            tr("notebook.caption_calibration_adjusted", name=name) if inputs.calibration.corrected
            else tr("notebook.caption_calibration", name=name)
        )
    mask = inputs.applied_mask
    parts.append(
        tr("notebook.caption_mask", name=input_name(mask)) if mask is not None else tr("notebook.processing_mask_none")
    )
    points = _point_counts(plot)
    if points:
        parts.append(tr("notebook.processing_points", count=points))
    return " · ".join(parts)


def _field(record: FigureProcessing, name: str, reasons: dict[str, str]) -> dict:
    parameter = PARAMETERS[name]
    changed = record.is_changed(name)
    empty = tr("notebook.field_full_range") if parameter.optional else tr("notebook.processing_unknown")
    return {
        "name": name, "label": tr(PARAMETER_LABELS[name]), "value": parameter.text(record.value(name)),
        "changed": changed,
        # What the curves on display were calculated with, shown while the field says something else.
        "applied": (parameter.text(record.applied_value(name)) or empty) if changed else "",
        "reason": reasons.get(name, ""),
        "placeholder": tr("notebook.field_full_range") if parameter.optional else "",
    }


def _fact(label_id: str, value: str | None, unit: str = "") -> str:
    text = tr("notebook.processing_unknown") if value is None else f"{value} {unit}".strip()
    return tr("notebook.processing_fact", label=tr(label_id), value=text)


def preview_token(record: FigureProcessing) -> str:
    """Changes whenever the detector preview would look different; empty when there is no image to show."""
    path, draft = record.focus_path, record.draft
    if not path:
        return ""
    mask = draft.applied_mask
    parts = (
        path, draft.operation, sorted(draft.values.items()),
        sorted(draft.calibration.geometry.items()) if draft.calibration is not None else None,
        mask.digest if mask is not None else None,
    )
    return sha1(repr(parts).encode("utf-8")).hexdigest()[:16]


def processing_presentation(
    plot: CurveFigure, record: FigureProcessing | None, resources: AvailableInputs,
) -> dict:
    """Describe a curve figure's inputs for the page.

    ``record`` holds the one set of applied inputs and pending edits; everything here is
    derived from it on each call, so the page keeps no values of its own. A figure without
    a record is described from its saved provenance and cannot be changed.
    """
    if record is None:
        return saved_description(plot)
    draft = record.draft
    problems = record.problems()
    reasons: dict[str, str] = {}
    for problem in problems:
        reasons.setdefault(problem.where, problem_text(problem))
    file_reasons = record.file_problems()
    reason_text = {"file_missing": tr("notebook.file_missing"), "file_shape": tr("notebook.file_shape")}
    names = distinguishing_names(draft.paths)
    generated = record.generated
    # Older figures may hold a cancelled or partly failed run: Update repeats it without any edit.
    incomplete = generated and (
        len(plot.curves) != len(plot.sources) or any(curve.x is None for curve in plot.curves)
    )
    note = ""
    try:
        if sector_truncated(draft):
            note = tr("notebook.sector_truncated")
    except Exception:  # the backend is unavailable; Generate reports that
        note = ""

    calibration, mask = draft.calibration, draft.mask
    applied_calibration = record.applied.calibration if generated else None
    calibration_detail = []
    if calibration is not None:
        calibration_detail = [
            _fact("notebook.processing_wavelength", f"{calibration.geometry['wavelength_A']:.6g}", "Å"),
            _fact("notebook.processing_pixel_size", f"{calibration.geometry['pixel_size_um']:.6g}", "µm"),
        ]
        if calibration.shape is not None:
            calibration_detail.append(_fact("notebook.processing_detector", _size(calibration.shape), "px"))
    return {
        "available": True,
        "generated": generated,
        "changed": generated and record.changed,
        "running": record.running,
        "incomplete": incomplete,
        "message": record.message,
        "caption": applied_caption(plot, record.applied) if generated else tr("notebook.setup_caption"),
        "needs": {
            "text": problem_text(problems[0]), "panel": "data" if problems[0].where == "files" else "processing",
        } if problems else None,
        "origin": "" if generated else tr("notebook.setup_origin"),
        "files": [
            {"path": path, "name": name, "reason": reason_text.get(file_reasons.get(path), "")}
            for path, name in zip(draft.paths, names)
        ],
        "files_changed": record.is_changed("paths"),
        "focus": record.focus_path,
        "methods": [
            {"name": name, "label": tr(f"reduction.operation.{name}"), "selected": name == draft.operation}
            for name in METHODS
        ],
        "method_changed": record.is_changed("operation"),
        "fields": [_field(record, name, reasons) for name in METHODS[draft.operation]],
        "note": note,
        "calibration": {
            "options": _options(record, "calibration", resources.calibrations),
            "detail": calibration_detail,
            "fields": [_field(record, name, reasons) for name in LOCAL_GEOMETRY] if calibration is not None else [],
            "restorable": calibration is not None and calibration.corrected,
            "reason": reasons.get("calibration", ""),
            "changed": generated and (
                (calibration is None) != (applied_calibration is None)
                or (calibration is not None and not _same(calibration, applied_calibration))
            ),
        },
        "mask": {
            "options": _options(record, "mask", resources.masks),
            "detail": [tr(
                "notebook.mask_detail", width=mask.shape[1], height=mask.shape[0], count=mask.excluded,
            )] if mask is not None else [],
            "enabled": draft.use_mask,
            "has_mask": mask is not None,
            "reason": reasons.get("mask", ""),
            "changed": record.is_changed("mask") or record.is_changed("use_mask"),
        },
        "preview": preview_token(record),
    }


def _recorded_number(value) -> str | None:
    """Text of a number found in saved provenance; None when it is absent or not a usable finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return f"{value:.6g}" if math.isfinite(value) else None
    except OverflowError:  # an integer of a hand-edited file that no float can hold
        return None


def _source_text(provenance: dict, kind: str) -> str:
    source = provenance.get(f"{kind}_source")
    if isinstance(source, str) and source in SHARED_SOURCES:
        return tr(SHARED_SOURCES[source])
    if isinstance(source, str) and source in CUSTOM_SOURCES:
        label = provenance.get(f"{kind}_label")
        if isinstance(label, str) and label and label != "None":
            return tr("notebook.processing_custom_file", name=_file_name(label))
        return tr("notebook.processing_custom")
    return tr("notebook.processing_unknown")


def saved_description(plot: CurveFigure) -> dict:
    """Describe a figure this workflow cannot rerun, from what its file records.

    Anything the figure does not record is reported as unknown.
    """
    provenance = plot.provenance
    unknown = tr("notebook.processing_unknown")
    parameters = provenance.get("parameters")
    parameters = parameters if isinstance(parameters, dict) else {}
    operation = parameters.get("operation")
    operation_text = (
        tr(f"reduction.operation.{operation}") if operation in OPERATIONS
        else tr("notebook.processing_operation_unknown")
    )
    # A cancelled or partly failed run was inserted with the curves it had: count those, not the request.
    curves = {curve.index: curve for curve in plot.curves}
    calculated = sum(curve.x is not None for curve in plot.curves)
    if calculated < len(plot.sources):
        files = tr("notebook.processing_file_count_partial", good=calculated, total=len(plot.sources))
    else:
        files = _files_text(len(plot.sources))

    def file_line(index: int, source: str) -> dict:
        name = _file_name(source)
        curve = curves.get(index)
        if curve is None:
            return {"text": tr("notebook.processing_file_not_processed", name=name), "tooltip": source}
        if curve.x is None:
            reason = curve.error or unknown
            return {
                "text": tr("notebook.processing_file_failed", name=name, error=reason),
                "tooltip": f"{source}\n{reason}",
            }
        return {"text": name, "tooltip": source}

    def line(text: str) -> dict:
        return {"text": text, "tooltip": ""}

    rows = [{
        "label": tr("notebook.processing_files"), "value": files,
        "detail": [file_line(index, source) for index, source in enumerate(plot.sources)],
    }]
    backend = provenance.get("backend")
    if backend == "numpy":
        # Reduction's fallback without a calibration: the geometry was not used, which is known, not unknown.
        rows.append({
            "label": tr("notebook.processing_calibration"), "detail": [],
            "value": tr("notebook.processing_calibration_none"),
        })
    else:
        geometry = provenance.get("calibration")
        geometry = geometry if isinstance(geometry, dict) else {}
        beam = [_recorded_number(geometry.get(name)) for name in ("beam_x", "beam_y")]
        shape = provenance.get("shape")
        size = (
            [_recorded_number(value) for value in shape]
            if isinstance(shape, (list, tuple)) and len(shape) == 2 else [None]
        )
        detail = [
            _fact("notebook.processing_wavelength", _recorded_number(geometry.get("wavelength_A")), "Å"),
            _fact("notebook.processing_distance", _recorded_number(geometry.get("distance_m")), "m"),
            _fact("notebook.processing_beam_center", None if None in beam else ", ".join(beam), "px"),
            _fact("notebook.processing_pixel_size", _recorded_number(geometry.get("pixel_size_um")), "µm"),
            _fact("notebook.processing_detector", None if None in size else f"{size[1]} × {size[0]}", "px"),
        ]
        for name in GEOMETRY_ANGLES:
            angle = _recorded_number(geometry.get(name))
            if angle is not None and geometry[name] != 0:  # zero is the untilted default; listing it adds nothing
                detail.append(_fact(ANGLE_LABELS[name], angle))
        rows.append({
            "label": tr("notebook.processing_calibration"), "value": _source_text(provenance, "calibration"),
            "detail": [line(text) for text in detail],
        })

    mask = provenance.get("mask")
    excluded = mask.get("excluded_pixels") if isinstance(mask, dict) else None
    if isinstance(excluded, int) and not isinstance(excluded, bool):
        mask_value = tr("notebook.processing_mask_excluded", count=excluded)
        mask_detail = [line(_fact("notebook.processing_source", _source_text(provenance, "mask")))]
    elif "mask" in provenance and mask is None:
        mask_value, mask_detail = tr("notebook.processing_mask_not_applied"), []
    else:
        mask_value, mask_detail = unknown, []
    rows.append({"label": tr("notebook.processing_mask"), "value": mask_value, "detail": mask_detail})

    if operation == "sector_average":
        angles = [_recorded_number(parameters.get(name)) for name in ("angle_start_deg", "angle_end_deg")]
        rows.append({
            "label": tr("notebook.processing_sector"), "detail": [],
            "value": unknown if None in angles else tr(
                "notebook.processing_sector_value", start=angles[0], end=angles[1],
            ),
        })

    binning = None
    if operation in BINNED_OPERATIONS:
        parameter = PARAMETERS["bins_relative"]
        saved, bins = parameters.get("bins_relative"), parameters.get("bins")
        if _recorded_number(saved) is not None:
            binning = parameter.text(float(saved))
        elif (
            backend == "SciAnalysis" and saved is None and "bins_relative" in parameters
            and _recorded_number(bins) is not None
        ):
            # Only SciAnalysis derives relative binning from the bin count.
            binning = tr(
                "notebook.processing_default_value", value=parameter.text(effective_bins_relative(None, bins)),
            )
        else:
            binning = unknown
        rows.append({"label": tr(PARAMETER_LABELS["bins_relative"]), "value": binning, "detail": []})

    caption = tr(
        "notebook.processing_caption", operation=operation_text, files=files,
        parameter=tr(PARAMETER_LABELS["bins_relative"]), value=binning,
    ) if binning is not None else tr("notebook.processing_caption_plain", operation=operation_text, files=files)
    # The sampling is what a binning change alters; curves that look alike still differ in it.
    points = _point_counts(plot)
    if points:
        rows.append({"label": tr("notebook.processing_points_label"), "value": points, "detail": []})
        caption = tr(
            "notebook.processing_caption_points", caption=caption, points=tr("notebook.processing_points", count=points),
        )
    return {
        "available": False,
        "caption": caption,
        "rows": rows,
        "reason": tr("notebook.processing_unavailable_reason"),
    }
