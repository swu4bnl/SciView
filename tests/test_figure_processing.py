"""A notebook Waterfall figure owns its inputs: files, method, parameters, calibration and mask.

REAL: ``test_real_scianalysis_*`` integrates synthetic ring frames with SciAnalysis (skipped without it).
SIMULATED: everything else. The model and presentation tests calculate nothing; the ``lab`` tests drive the
real shell, worker and page bridge with stand-ins for the calibration object, detector reader and reduction.
"""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import threading
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from sciview.core.notebook import CurveData, CurveFigure, CurveStyle, Notebook, PlotState
from sciview.data.notebook import load_notebook, save_notebook
import sciview.processing.figure_processing as figure_processing
from sciview.processing.figure_processing import (
    AvailableInputs, CalibrationInput, FigureProcessing, MaskInput, PARAMETERS, ProcessingBlocked,
    ProcessingInputError, WaterfallInputs,
)
from sciview.processing.plot_rendering import figure_preview_png
from sciview.processing.reduction import ReductionBackend, ReductionResult
from sciview.processing.scientific_labels import reduction_axis_labels
import sciview.processing.waterfall as waterfall
from sciview.processing.waterfall import WaterfallCurve, WaterfallRun, refresh_waterfall, run_waterfall, within_q_limits


def _shared_calibration(beam_x=8.0, size=(20, 16)):
    # Width, height and the two beam coordinates all differ, so a transposed fact cannot pass unnoticed.
    width, height = size
    return SimpleNamespace(
        width=width, height=height, wavelength_A=1.0, pixel_size_um=172.0, distance_m=1.0,
        x0=beam_x, y0=6.0, clear_maps=lambda: None, get_q_per_pixel=lambda: 0.01,
    )


def _mask(rows):
    mask = np.zeros((16, 20), dtype=bool)
    mask[:rows] = True
    return mask


def _stand_in_calibration(geometry, shape):
    """SIMULATED calibration object: carries the geometry, computes nothing."""
    return SimpleNamespace(
        width=int(shape[1]), height=int(shape[0]), wavelength_A=geometry["wavelength_A"],
        pixel_size_um=geometry["pixel_size_um"], distance_m=geometry["distance_m"],
        x0=geometry["beam_x"], y0=geometry["beam_y"], clear_maps=lambda: None, get_q_per_pixel=lambda: 0.01,
    )


def _simulate_backend(monkeypatch):
    monkeypatch.setattr(figure_processing, "calibration_from_geometry", _stand_in_calibration)
    monkeypatch.setattr(waterfall, "_load_scianalysis_classes", lambda: (object, object, object))


def _frames(folder, count, shape=(16, 20)):
    """Placeholder detector frames on disk; a request is refused for files that cannot be read."""
    from PIL import Image

    paths = tuple(str(Path(folder) / f"sample_{index}.tif") for index in range(count))
    for index, path in enumerate(paths):
        Image.fromarray(np.full(shape, 10.0 * (index + 1), dtype=np.float32)).save(path)
    return paths


def _inputs(paths=("a.tif", "b.tif"), **changes):
    inputs = WaterfallInputs(
        paths=tuple(paths),
        calibration=CalibrationInput.of(_shared_calibration(), "From calibration tab"),
        mask=MaskInput.of(_mask(2), "From mask tab"),
    )
    return replace(inputs, **changes)


def _setup_figure(record, title="Waterfall 1"):
    plot = CurveFigure(title=title, sources=[], curves=[], provenance={}, state=PlotState())
    record.sync_setup(plot)
    return plot


def _completed_run(request, points=5):
    x = np.linspace(0.01, 0.2, points)
    return WaterfallRun(request, [
        WaterfallCurve(index, path, ReductionResult(
            request.reduction.operation, x, x * (index + 1), "q (Å⁻¹)", "I(q) (a.u.)", {"source": "scianalysis"},
        ))
        for index, path in enumerate(request.paths)
    ])


def _science(plot):
    """Everything an Update may replace, copied so later comparisons cannot alias."""
    return (
        [None if curve.x is None else (curve.x.copy(), curve.y.copy()) for curve in plot.curves],
        deepcopy(plot.provenance), None if plot.mask is None else plot.mask.copy(),
    )


def _assert_science_equal(plot, expected):
    curves, provenance, mask = _science(plot)
    assert provenance == expected[1]
    np.testing.assert_array_equal(mask, expected[2])
    for (x, y), (expected_x, expected_y) in zip(curves, expected[0], strict=True):
        np.testing.assert_array_equal(x, expected_x)
        np.testing.assert_array_equal(y, expected_y)


def _used(request):
    """What a submitted worker request would compute with."""
    return {
        "paths": request.paths, "operation": request.reduction.operation,
        "bins_relative": request.reduction.bins_relative,
        "beam_x": request.reduction.calibration.x0,
        "excluded_pixels": int(request.reduction.mask.sum()),
    }


def _reason(text, parameter="bins_relative"):
    with pytest.raises(ProcessingInputError) as refused:
        PARAMETERS[parameter].parse(text)
    return refused.value


# --- Model (SIMULATED: nothing is calculated) ---------------------------------------------------------------


def test_typed_numbers_are_rounded_to_the_control_and_refused_with_a_reason():
    from sciview.interfaces.stable_qt.widgets.figure_inputs import field_reason
    from sciview.interfaces.text import tr

    bins = PARAMETERS["bins_relative"]
    assert bins.parse(" 0.5 ") == 0.5
    assert bins.parse("1.004") == 1.0
    assert [bins.text(value) for value in (1.0, 0.5, 0.25, None)] == ["1.0", "0.5", "0.25", ""]
    assert bins.text(1.23456789) == "1.23457"

    for text in ("abc", "", "nan", "inf", "-inf"):
        assert _reason(text).reason == "not_a_number", text
    for text in ("0.09", "3.01", "-1"):
        assert _reason(text).reason == "out_of_range", text
    refused = _reason("  9  ")
    assert (refused.reason, refused.text) == ("out_of_range", "9")
    assert field_reason(refused) == tr("notebook.field_out_of_range", minimum="0.1", maximum="3.0")
    assert field_reason(_reason("abc")) == tr("notebook.field_not_a_number")

    # A q limit may be left empty (the whole curve); a typed one must still be in range.
    assert PARAMETERS["q_min"].parse("") is None
    assert _reason("0", "q_max").reason == "out_of_range"


def test_edits_stay_in_the_draft_until_a_request_is_committed(tmp_path, monkeypatch):
    _simulate_backend(monkeypatch)
    paths = _frames(tmp_path, 2)
    record = FigureProcessing(_inputs(paths))
    record.edit("bins_relative", "0.5")
    # Nothing has been calculated yet, so nothing can differ from it.
    assert not record.generated and not record.changed
    assert not record.is_changed("bins_relative") and record.applied_value("bins_relative") is None

    request, inputs = record.request()
    assert request.paths == paths and request.shape == (16, 20)
    assert request.reduction.bins_relative == request.provenance["parameters"]["bins_relative"] == 0.5
    assert request.reduction.calibration.x0 == 8.0
    assert int(request.reduction.mask.sum()) == 40 and not request.reduction.mask.flags.writeable
    assert request.provenance["calibration_source"] == "From calibration tab"
    assert request.provenance["mask_source"] == "From mask tab"
    assert request.provenance["calibration_start"] == {"beam_x": 8.0, "beam_y": 6.0, "distance_m": 1.0}

    record.commit(inputs)
    assert record.generated and not record.changed
    record.edit("bins_relative", "0.504")  # rounds to the applied value
    assert not record.changed
    record.edit("bins_relative", " 2 ")
    assert record.changed and record.is_changed("bins_relative") and not record.is_changed("q_min")
    assert (record.applied_value("bins_relative"), record.value("bins_relative")) == (0.5, 2.0)

    # Each request is detached: a worker cannot disturb the figure's inputs or another request.
    first, _ = record.request()
    second, _ = record.request()
    first.reduction.calibration.x0 = 99.0
    assert second.reduction.calibration.x0 == 8.0 and record.value("beam_x") == 8.0
    assert not np.shares_memory(first.reduction.mask, second.reduction.mask)
    assert not np.shares_memory(first.reduction.mask, record.draft.mask.array)
    assert record.applied.values["bins_relative"] == 0.5

    record.message = "previous failure"
    record.reset()
    assert not record.changed and record.value("bins_relative") == 0.5 and record.message == ""

    never_generated = FigureProcessing(_inputs(paths))
    never_generated.edit("bins_relative", "2")
    never_generated.reset()
    assert never_generated.value("bins_relative") == 2.0

    with pytest.raises(KeyError):
        record.edit("exposure", "1")
    with pytest.raises(KeyError):
        FigureProcessing(WaterfallInputs()).edit("beam_x", "1")  # no calibration to correct
    with pytest.raises(KeyError):
        record.set_operation("linecut_q")


def test_what_a_figure_still_needs_is_reported_in_the_order_it_is_fixed(tmp_path):
    from PIL import Image

    from sciview.interfaces.stable_qt.widgets.figure_inputs import problem_text
    from sciview.interfaces.text import tr

    def found(record):
        return [(problem.where, problem.reason) for problem in record.problems()]

    empty = FigureProcessing(WaterfallInputs())
    assert found(empty) == [("files", "files_none"), ("calibration", "calibration_none")]
    with pytest.raises(ProcessingBlocked) as blocked:
        empty.request()
    assert blocked.value.problem.reason == "files_none"
    assert problem_text(blocked.value.problem) == tr("notebook.problem_files_none")

    good, = _frames(tmp_path, 1)
    missing, odd = str(tmp_path / "gone.tif"), str(tmp_path / "odd.tif")
    Image.fromarray(np.zeros((8, 8), dtype=np.float32)).save(odd)
    files = FigureProcessing(_inputs((good, missing, odd)))
    assert files.file_problems() == {missing: "file_missing", odd: "file_shape"}
    assert found(files) == [("files", "file_missing"), ("files", "file_shape")]
    assert files.problems()[0].detail == {"count": 1, "name": "gone.tif"}
    assert problem_text(files.problems()[0]) == tr("notebook.problem_file_missing", name="gone.tif")

    wide = CalibrationInput.of(_shared_calibration(size=(30, 24)), "From calibration tab")
    calibration = FigureProcessing(_inputs((good,), calibration=wide))
    assert found(calibration) == [("calibration", "calibration_shape")]
    assert calibration.problems()[0].detail == {"calibration": (24, 30), "detector": (16, 20)}
    assert problem_text(calibration.problems()[0]) == tr(
        "notebook.problem_calibration_shape", calibration="30 × 24", detector="20 × 16",
    )

    small = MaskInput.of(np.zeros((8, 8), dtype=bool), "Custom mask", "small.npy")
    mask = FigureProcessing(_inputs((good,), mask=small))
    assert found(mask) == [("mask", "mask_shape")]
    assert mask.problems()[0].detail == {"mask": (8, 8), "detector": (16, 20)}
    mask.set_use_mask(False)
    assert found(mask) == []

    everything = MaskInput.of(np.ones((16, 20), dtype=bool), "Custom mask", "all.npy")
    assert found(FigureProcessing(_inputs((good,), mask=everything))) == [("mask", "mask_all")]

    limits = FigureProcessing(_inputs((good,)))
    limits.edit("q_min", "0.5")
    limits.edit("q_max", "0.5")
    assert found(limits) == [("q_max", "q_order")]
    assert problem_text(limits.problems()[0]) == tr("notebook.problem_q_order")


def test_the_file_list_keeps_its_order_and_holds_each_file_once():
    record = FigureProcessing(_inputs(("a.tif",)))
    record.add_paths(["b.tif", "c.tif", "c.tif"])
    assert record.draft.paths == ("a.tif", "b.tif", "c.tif")
    record.move_path("c.tif", -1)
    assert record.draft.paths == ("a.tif", "c.tif", "b.tif")
    record.move_path("c.tif", -5)  # clamped at the top
    assert record.draft.paths == ("c.tif", "a.tif", "b.tif")
    record.move_path("unknown.tif", 1)
    assert record.draft.paths == ("c.tif", "a.tif", "b.tif")

    assert record.focus_path == "c.tif"
    record.focus = "b.tif"
    assert record.focus_path == "b.tif"
    record.remove_path("b.tif")
    assert record.draft.paths == ("c.tif", "a.tif") and record.focus_path in record.draft.paths
    record.remove_path("c.tif")
    record.remove_path("a.tif")
    assert record.draft.paths == () and record.focus_path == ""


def test_a_local_correction_and_the_mask_switch_stay_with_the_figure():
    shared = CalibrationInput.of(_shared_calibration(), "From calibration tab")
    record = FigureProcessing(_inputs())
    record.edit("beam_x", "9.5")
    record.edit("distance_m", "1.2")
    assert record.draft.calibration.corrected and record.draft.calibration != shared
    assert (record.value("beam_x"), record.value("distance_m")) == (9.5, 1.2)
    assert record.draft.calibration.start["beam_x"] == 8.0
    with pytest.raises(ProcessingInputError) as refused:
        record.edit("distance_m", "0")
    assert refused.value.reason == "out_of_range" and record.value("distance_m") == 1.2
    record.restore_calibration()
    assert record.draft.calibration == shared and not record.draft.calibration.corrected

    # Switching the mask off keeps it at hand; removing it leaves nothing to switch on.
    record.set_use_mask(False)
    assert record.draft.mask is not None and record.draft.applied_mask is None
    record.set_use_mask(True)
    assert record.draft.applied_mask is not None
    record.choose_mask(None)
    assert record.draft.mask is None and not record.draft.use_mask
    record.set_use_mask(True)
    assert not record.draft.use_mask
    assert WaterfallInputs(use_mask=True) == WaterfallInputs(use_mask=False)


def test_a_setup_figure_is_saved_and_reopened_as_a_setup(tmp_path):
    record = FigureProcessing(_inputs((str(tmp_path / "a.tif"), str(tmp_path / "b.tif"))))
    record.set_operation("sector_average")
    record.edit("angle_end_deg", "80")
    record.edit("q_max", "1.5")
    record.edit("beam_x", "9.5")
    plot = _setup_figure(record)
    assert plot.curves == [] and plot.sources == list(record.draft.paths)
    plot.preview = figure_preview_png(plot)
    notebook = Notebook(markdown=f'![figure](figure.png "sciview:{plot.id}")\n\n')
    notebook.add_object(plot)

    reopened = load_notebook(save_notebook(notebook, tmp_path / "setup.md")).objects[plot.id]
    restored = FigureProcessing.for_figure(reopened)
    assert reopened.curves == [] and restored is not None and not restored.generated
    assert restored.draft == record.draft
    assert restored.draft.calibration.corrected and restored.draft.calibration.start["beam_x"] == 8.0
    assert restored.draft.mask.excluded == 40

    unmasked = _setup_figure(FigureProcessing(_inputs(use_mask=False)))
    assert unmasked.provenance["mask"] is None and unmasked.mask is None
    assert unmasked.provenance["parameters"]["use_mask"] is False


def test_q_limits_crop_a_curve_and_what_belongs_to_its_points():
    x = np.linspace(0.01, 0.10, 10)
    whole = ReductionResult(
        "circular_average", x, x * 2, "q (Å⁻¹)", "I(q) (a.u.)", {"source": "scianalysis", "y_err": list(range(10))},
    )
    assert within_q_limits(whole, None, None) is whole

    cut = within_q_limits(whole, 0.025, 0.065)
    np.testing.assert_array_equal(cut.x, x[2:6])
    np.testing.assert_array_equal(cut.y, (x * 2)[2:6])
    assert cut.metadata["y_err"] == [2, 3, 4, 5] and cut.metadata["source"] == "scianalysis"
    assert (cut.x_label, cut.y_label) == (whole.x_label, whole.y_label)
    np.testing.assert_array_equal(within_q_limits(whole, None, 0.025).x, x[:2])
    with pytest.raises(ValueError):
        within_q_limits(whole, 0.5, None)


def test_an_update_replaces_the_curves_and_keeps_the_figure(tmp_path, monkeypatch):
    _simulate_backend(monkeypatch)
    paths = _frames(tmp_path, 3)
    record = FigureProcessing(_inputs(paths))
    plot = _setup_figure(record, "My series")
    request, inputs = record.request()
    refresh_waterfall(plot, _completed_run(request))
    record.commit(inputs)
    # A first generation takes its axis labels from the curves.
    assert (plot.figure.x_label, plot.figure.x_units) == ("q", "Å⁻¹")
    assert [len(curve.x) for curve in plot.curves] == [5, 5, 5]

    identity = plot.id
    plot.state = replace(
        plot.state, curve_styles={0: CurveStyle(color="#112233"), 2: CurveStyle(line_width=3.0)},
        hidden_sources=[paths[1]], marks=[[0, 1]], selected_index=2,
    )
    plot.figure = replace(plot.figure, legend_names={2: "third"}, x_label="Scattering vector")
    record.move_path(paths[2], -5)
    record.remove_path(paths[1])
    request, inputs = record.request()
    refresh_waterfall(plot, _completed_run(request, points=7))
    record.commit(inputs)

    assert plot.id == identity and plot.title == "My series"
    assert plot.sources == [paths[2], paths[0]]
    assert [len(curve.x) for curve in plot.curves] == [7, 7]
    # Styles and legend names follow their source file; the user's axis label is kept.
    assert plot.state.curve_styles == {0: CurveStyle(line_width=3.0), 1: CurveStyle(color="#112233")}
    assert plot.figure.legend_names == {0: "third"} and plot.figure.x_label == "Scattering vector"
    # Marks and the selection pointed at curves that no longer exist as they were.
    assert plot.state.hidden_sources == [] and plot.state.marks == [] and plot.state.selected_index is None

    before = _science(plot)
    with pytest.raises(ValueError):
        refresh_waterfall(plot, WaterfallRun(request, _completed_run(request).curves[:1]))
    _assert_science_equal(plot, before)
    assert plot.sources == [paths[2], paths[0]]


def _saved_figure(provenance, sources, failed=(), reached=None):
    """A figure as an earlier version saved it; ``reached`` is where a cancelled run stopped."""
    x = np.linspace(0.01, 0.2, 5)
    curves = [
        CurveData(index, source, None, None, error="detector frame is corrupt") if index in failed
        else CurveData(index, source, x, x * (index + 2), "q (Å⁻¹)", "I(q) (a.u.)")
        for index, source in enumerate(sources[:reached])
    ]
    plot = CurveFigure(
        title="Saved", sources=list(sources), curves=curves, provenance=provenance, state=PlotState(),
        cancelled=reached is not None,
    )
    plot.preview = figure_preview_png(plot)
    return plot


def test_saved_and_older_figures_are_rerun_or_described_from_what_they_record(tmp_path, monkeypatch):
    from sciview.interfaces.stable_qt.widgets.figure_inputs import processing_presentation, saved_description
    from sciview.interfaces.text import tr

    _simulate_backend(monkeypatch)
    record = FigureProcessing(_inputs(_frames(tmp_path, 2), mask=None))
    record.edit("bins_relative", "0.5")
    applied = record.request()[0].provenance
    assert applied["mask"] is None and applied["mask_source"] == "No mask"
    assert applied["parameters"]["use_mask"] is False

    # The figures name files that are no longer there: a saved notebook outlives its data folder.
    sources = [str(tmp_path / "gone" / name) for name in ("a.tif", "b.tif", "c.tif")]
    stopped_provenance, single_provenance = deepcopy(applied), deepcopy(applied)
    stopped_provenance["parameters"].update(bins_relative=None, bins=150)
    single_provenance["parameters"]["line_mode"] = "q"
    single_provenance["calibration"].update(det_tilt=25.0, det_phi=0.0)
    figures = {
        "complete": _saved_figure(deepcopy(applied), sources[:2]),
        "stopped": _saved_figure(stopped_provenance, sources, failed={1}, reached=2),
        # Reduction's single curves carry settings this workflow does not offer.
        "single": _saved_figure(single_provenance, sources[:1]),
        "partial": _saved_figure(
            {"parameters": {"operation": "sector_average"}, "calibration": {"distance_m": 5.0}},
            sources, failed={1}, reached=2,
        ),
        "bare": _saved_figure({}, sources[:1]),
        "pixels": _saved_figure({
            "backend": "numpy", "parameters": {"operation": "circular_average", "bins": 150, "bins_relative": None},
            "calibration": None, "calibration_source": "From calibration tab", "mask": None, "shape": [16, 20],
        }, sources[:1]),
        # A hand-edited file: numbers no float can hold and values of the wrong kind.
        "odd": _saved_figure({
            "backend": "SciAnalysis", "shape": [10 ** 400, 20],
            "parameters": {"operation": "circular_average", "bins": 10 ** 400, "bins_relative": None},
            "calibration": {"beam_x": 10 ** 400, "beam_y": 6.0},
            "calibration_source": ["From calibration tab"], "mask_source": {"tab": "mask"},
        }, sources[:1]),
    }
    notebook = Notebook(markdown="".join(
        f'![figure](figure.png "sciview:{plot.id}")\n\n' for plot in figures.values()
    ))
    for plot in figures.values():
        notebook.add_object(plot)
    saved = save_notebook(notebook, tmp_path / "older.md")
    manifest_path = saved.parent / yaml.safe_load(saved.read_text(encoding="utf-8").split("---\n")[1])["sciview"]["manifest"]
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["version"] = 1
    for entry in manifest["objects"].values():
        del entry["kind"]
    manifest_path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    loaded = load_notebook(saved).objects
    reopened = {name: loaded[plot.id] for name, plot in figures.items()}
    records = {name: FigureProcessing.for_figure(plot) for name, plot in reopened.items()}

    unknown = tr("notebook.processing_unknown")
    binning_label, operation = tr("reduction.bins_relative"), tr("reduction.operation.circular_average")

    def fact(label_id, value):
        return tr("notebook.processing_fact", label=tr(label_id), value=value)

    def described(name):
        """The read-only description, by row label."""
        processing = processing_presentation(reopened[name], None, AvailableInputs())
        assert not processing["available"]
        assert processing["reason"] == tr("notebook.processing_unavailable_reason")
        return processing["caption"], {row["label"]: row for row in processing["rows"]}

    def facts(rows):
        return [line["text"] for line in rows[tr("notebook.processing_calibration")]["detail"]]

    # A complete Waterfall can be run again with what it recorded.
    complete = records["complete"]
    assert complete is not None and complete.generated and not complete.changed
    assert complete.value("bins_relative") == 0.5 and complete.draft.mask is None
    processing = processing_presentation(reopened["complete"], complete, AvailableInputs())
    assert processing["available"] and processing["generated"] and not processing["incomplete"]
    for part in (
        operation, tr("notebook.caption_value", label=binning_label, value="0.5"),
        tr("notebook.processing_points", count="5"), tr("notebook.processing_mask_none"),
    ):
        assert part in processing["caption"]
    assert processing["needs"] == {
        "text": tr("notebook.problem_files_missing", count=2, name="a.tif"), "panel": "data",
    }

    # A cancelled run of an older version: the binning is derived as SciAnalysis derived it.
    stopped = records["stopped"]
    assert stopped is not None and stopped.generated and stopped.value("bins_relative") == 1.5
    assert processing_presentation(reopened["stopped"], stopped, AvailableInputs())["incomplete"]

    assert records["single"] is None
    caption, rows = described("single")
    assert caption == tr(
        "notebook.processing_caption_points",
        caption=tr(
            "notebook.processing_caption", operation=operation, files=tr("notebook.processing_file_count_one"),
            parameter=binning_label, value="0.5",
        ),
        points=tr("notebook.processing_points", count="5"),
    )
    assert rows[binning_label]["value"] == "0.5"
    assert rows[tr("notebook.processing_points_label")]["value"] == "5"
    files = rows[tr("notebook.processing_files")]["detail"]
    assert [line["text"] for line in files] == ["a.tif"]
    assert [line["tooltip"] for line in files] == reopened["single"].sources
    assert rows[tr("notebook.processing_calibration")]["value"] == tr("notebook.processing_from_calibration_tab")
    geometry = facts(rows)
    assert fact("notebook.processing_beam_center", "8, 6 px") in geometry
    assert fact("notebook.processing_detector", "20 × 16 px") in geometry
    assert fact("calibration.detector_tilt", "25") in geometry
    assert len(geometry) == 6 and not any(unknown in text for text in geometry)  # a zero angle is not listed
    assert rows[tr("notebook.processing_mask")]["value"] == tr("notebook.processing_mask_not_applied")

    # What a figure does not record is unknown, never guessed.
    assert records["partial"] is None
    caption, rows = described("partial")
    assert tr("notebook.processing_file_count_partial", good=1, total=3) in caption
    assert [line["text"] for line in rows[tr("notebook.processing_files")]["detail"]] == [
        "a.tif",
        tr("notebook.processing_file_failed", name="b.tif", error="detector frame is corrupt"),
        tr("notebook.processing_file_not_processed", name="c.tif"),
    ]
    for label in ("notebook.processing_calibration", "notebook.processing_mask", "notebook.processing_sector"):
        assert rows[tr(label)]["value"] == unknown, label
    assert rows[binning_label]["value"] == unknown
    assert facts(rows) == [
        fact("notebook.processing_wavelength", unknown), fact("notebook.processing_distance", "5 m"),
        fact("notebook.processing_beam_center", unknown), fact("notebook.processing_pixel_size", unknown),
        fact("notebook.processing_detector", unknown),
    ]

    assert records["bare"] is None
    caption, rows = described("bare")
    assert tr("notebook.processing_operation_unknown") in caption and binning_label not in rows

    assert records["pixels"] is None
    _, rows = described("pixels")
    calibration = rows[tr("notebook.processing_calibration")]
    assert calibration["value"] == tr("notebook.processing_calibration_none") and calibration["detail"] == []
    assert rows[binning_label]["value"] == unknown

    # Unusable numbers neither stop the notebook from opening nor reach the page as numbers.
    odd = records["odd"]
    assert odd is not None and odd.draft.calibration is None and odd.value("bins_relative") == 1.0
    assert processing_presentation(reopened["odd"], odd, AvailableInputs())["available"]
    rows = {row["label"]: row for row in saved_description(reopened["odd"])["rows"]}
    assert rows[tr("notebook.processing_calibration")]["value"] == unknown
    assert rows[binning_label]["value"] == unknown
    assert len(facts(rows)) == 5 and all(text.endswith(unknown) for text in facts(rows))


# --- Presentation (SIMULATED: nothing is calculated) --------------------------------------------------------


def test_calibration_and_mask_choices_list_the_session_then_the_figures_own_copies():
    from sciview.interfaces.stable_qt.widgets.figure_inputs import chosen_input, input_name, processing_presentation
    from sciview.interfaces.text import tr

    record = FigureProcessing(_inputs())
    plot = _setup_figure(record)
    record.commit(record.draft)
    shared = CalibrationInput.of(_shared_calibration(), "From calibration tab")
    mask = MaskInput.of(_mask(2), "From mask tab")
    session = AvailableInputs(calibrations={"shared": shared}, masks={"shared": mask})

    def options(kind, available):
        return processing_presentation(plot, record, available)[kind]["options"]

    def keys(kind, available):
        return [(option["key"], option["selected"]) for option in options(kind, available)]

    assert keys("calibration", session) == [("shared", True)]
    record.edit("beam_x", "9.5")  # a local correction does not make it another calibration
    assert keys("calibration", session) == [("shared", True)]
    record.restore_calibration()

    # The Calibration tab moves on: the figure keeps the calibration it was calculated with.
    moved = AvailableInputs(
        calibrations={"shared": CalibrationInput.of(_shared_calibration(beam_x=7.0), "From calibration tab")},
        masks={"shared": mask},
    )
    assert keys("calibration", moved) == [("shared", False), ("current", True)]
    assert options("calibration", moved)[1]["label"] == tr(
        "notebook.input_kept", name=tr("notebook.input_calibration_tab"),
    )
    record.choose_calibration(chosen_input(record, "calibration", moved.calibrations, "shared"))
    assert record.value("beam_x") == 7.0 and record.changed
    assert keys("calibration", moved) == [("shared", True), ("applied", False)]
    record.choose_calibration(chosen_input(record, "calibration", moved.calibrations, "applied"))
    assert record.value("beam_x") == 8.0 and not record.changed

    with pytest.raises(KeyError):
        chosen_input(record, "calibration", moved.calibrations, "imported")
    with pytest.raises(KeyError):
        chosen_input(FigureProcessing(_inputs()), "calibration", {}, "applied")  # nothing was applied yet

    record.choose_mask(None)
    assert [option["key"] for option in options("mask", session)] == ["", "shared"]
    assert options("mask", session)[0] == {"key": "", "label": tr("notebook.mask_none"), "selected": True}

    imported = CalibrationInput.of(_shared_calibration(), "Custom profile", "C:/profiles/run12.yaml")
    assert input_name(imported) == "run12.yaml"
    assert input_name(shared) == tr("notebook.input_calibration_tab")
    assert input_name(MaskInput.of(_mask(1), "", "")) == tr("notebook.input_saved")


def test_the_page_is_told_what_a_figure_has_what_it_needs_and_what_would_change(tmp_path, monkeypatch):
    from sciview.interfaces.stable_qt.widgets.figure_inputs import chosen_input, processing_presentation
    from sciview.interfaces.text import tr

    _simulate_backend(monkeypatch)
    paths = _frames(tmp_path, 2)
    session = AvailableInputs(
        calibrations={"shared": CalibrationInput.of(_shared_calibration(), "From calibration tab")},
        masks={"shared": MaskInput.of(_mask(2), "From mask tab")},
    )
    record = FigureProcessing(_inputs(paths, calibration=None))
    plot = _setup_figure(record)

    def shown():
        return processing_presentation(plot, record, session)

    def field(processing, name):
        return next(item for item in processing["fields"] if item["name"] == name)

    processing = shown()
    assert processing["available"]
    assert not processing["generated"] and not processing["changed"] and not processing["running"]
    assert processing["caption"] == tr("notebook.setup_caption")
    assert processing["origin"] == tr("notebook.setup_origin")
    assert processing["needs"] == {"text": tr("notebook.problem_calibration_none"), "panel": "processing"}
    assert processing["calibration"]["options"][0] == {
        "key": "", "label": tr("notebook.calibration_choose"), "selected": True,
    }
    assert processing["calibration"]["fields"] == []
    assert [item["name"] for item in processing["files"]] == ["sample_0.tif", "sample_1.tif"]
    assert [item["name"] for item in processing["fields"]] == ["bins_relative", "q_min", "q_max"]
    assert processing["focus"] == paths[0] and processing["preview"]
    assert processing["mask"]["detail"] == [tr("notebook.mask_detail", width=20, height=16, count=40)]
    assert processing["mask"]["enabled"] and processing["mask"]["has_mask"]

    record.choose_calibration(chosen_input(record, "calibration", session.calibrations, "shared"))
    processing = shown()
    assert processing["needs"] is None
    assert [item["value"] for item in processing["calibration"]["fields"]] == ["8.0", "6.0", "1.0"]
    record.set_operation("sector_average")
    assert [item["name"] for item in shown()["fields"]] == [
        "angle_start_deg", "angle_end_deg", "bins_relative", "q_min", "q_max",
    ]
    record.set_operation("circular_average")

    request, inputs = record.request()
    refresh_waterfall(plot, _completed_run(request))
    record.commit(inputs)
    record.edit("bins_relative", "0.5")
    record.edit("q_min", "0.02")
    processing = shown()
    assert processing["generated"] and processing["changed"] and processing["origin"] == ""
    bins, q_min, q_max = (field(processing, name) for name in ("bins_relative", "q_min", "q_max"))
    assert (bins["value"], bins["applied"], bins["changed"]) == ("0.5", "1.0", True)
    assert (q_min["value"], q_min["applied"]) == ("0.02", tr("notebook.field_full_range"))
    assert not q_max["changed"] and q_max["applied"] == ""
    assert q_max["placeholder"] == tr("notebook.field_full_range")
    # The caption still describes the curves on display, not the edits.
    assert tr("notebook.caption_value", label=tr("reduction.bins_relative"), value="1.0") in processing["caption"]
    assert tr("notebook.processing_points", count="5") in processing["caption"]

    record.edit("q_max", "0.01")
    processing = shown()
    assert processing["needs"] == {"text": tr("notebook.problem_q_order"), "panel": "processing"}
    assert field(processing, "q_max")["reason"] == tr("notebook.problem_q_order")
    record.edit("q_max", "")
    assert shown()["needs"] is None

    assert not shown()["files_changed"]
    record.remove_path(paths[1])
    assert shown()["files_changed"]
    record.set_use_mask(False)
    mask = shown()["mask"]
    assert mask["changed"] and not mask["enabled"] and mask["has_mask"]


def test_the_caption_names_the_method_and_every_input_of_the_curves_on_display():
    from sciview.interfaces.stable_qt.widgets.figure_inputs import applied_caption
    from sciview.interfaces.text import tr

    plot = CurveFigure(title="Waterfall 1", sources=[], curves=[], provenance={}, state=PlotState())
    inputs = _inputs(
        ("a.tif", "b.tif", "c.tif"), operation="sector_average",
        values={"bins_relative": 0.5, "angle_start_deg": 10.0, "angle_end_deg": 80.0, "q_min": 0.02, "q_max": 0.15},
    )
    calibration_tab, binning = tr("notebook.input_calibration_tab"), tr("reduction.bins_relative")
    assert applied_caption(plot, inputs) == " · ".join([
        tr("reduction.operation.sector_average"),
        tr("notebook.processing_file_count", count=3),
        tr("notebook.processing_sector_value", start="10.0", end="80.0"),
        tr("notebook.caption_value", label=binning, value="0.5"),
        tr("notebook.caption_q_range", minimum="0.02", maximum="0.15"),
        tr("notebook.caption_calibration", name=calibration_tab),
        tr("notebook.caption_mask", name=tr("notebook.input_mask_tab")),
    ])

    corrected = replace(inputs, calibration=inputs.calibration.with_value("beam_x", 9.0))
    assert tr("notebook.caption_calibration_adjusted", name=calibration_tab) in applied_caption(plot, corrected)
    assert applied_caption(plot, replace(inputs, use_mask=False)).endswith(tr("notebook.processing_mask_none"))
    one_file = applied_caption(plot, replace(inputs, paths=("a.tif",)))
    assert one_file.split(" · ")[1] == tr("notebook.processing_file_count_one")
    lower_limit = applied_caption(plot, replace(inputs, values={**inputs.values, "q_max": None}))
    assert tr("notebook.caption_q_min", minimum="0.02") in lower_limit


def test_long_file_names_keep_the_part_that_tells_them_apart():
    from sciview.interfaces.stable_qt.widgets.figure_inputs import distinguishing_names

    scans = [f"/data/sample_AgBH_calibration_th0.200_x0.000_scan_{number}_000001_saxs.tiff" for number in (9, 10, 11)]
    names = distinguishing_names(scans)
    assert len(set(names)) == 3 and all(len(name) <= 36 for name in names)
    for name, number in zip(names, (9, 10, 11)):
        assert f"…{number}…" in name
    assert distinguishing_names(["/a/run1/img.tif", "/a/run2/img.tif"]) == ["run1/img.tif", "run2/img.tif"]
    assert distinguishing_names(["a.tif", "b.tif"]) == ["a.tif", "b.tif"]


# --- REAL: SciAnalysis integrates the frames -----------------------------------------------------------------


@pytest.mark.parametrize("operation, edits", [
    ("circular_average", {}),
    ("sector_average", {"angle_start_deg": "10", "angle_end_deg": "80"}),
])
def test_real_scianalysis_reduces_ring_frames_with_the_figures_own_inputs(tmp_path, operation, edits):
    """REAL reduction of synthetic rings: binning changes the sampling, q limits crop, the ring stays put."""
    pytest.importorskip("SciAnalysis.XSAnalysis.Data")
    from PIL import Image

    rows, columns = np.indices((80, 96))
    radius = np.hypot(columns - 40.0, rows - 36.0)
    frames = {
        "ring_a.tif": 1000.0 * np.exp(-((radius - 25.0) ** 2) / 18.0) + 5.0,
        "ring_b.tif": 400.0 * np.exp(-((radius - 25.0) ** 2) / 18.0) + 5.0,
    }
    for name, frame in frames.items():
        Image.fromarray(frame.astype(np.float32)).save(tmp_path / name)
    geometry = {"wavelength_A": 0.9184, "pixel_size_um": 172.0, "distance_m": 5.0, "beam_x": 40.0, "beam_y": 36.0}
    mask = np.zeros((80, 96), dtype=bool)
    mask[:3] = True
    record = FigureProcessing(WaterfallInputs(
        paths=tuple(str(tmp_path / name) for name in frames),
        calibration=CalibrationInput(
            geometry=geometry, start={name: geometry[name] for name in ("beam_x", "beam_y", "distance_m")},
            shape=(80, 96), source="Custom profile", label="ring.yaml",
        ),
        mask=MaskInput.of(mask, "Custom mask", "ring_mask.npy"),
    ))
    record.set_operation(operation)
    for name, text in edits.items():
        record.edit(name, text)

    def reduce():
        request, _ = record.request()
        run = run_waterfall(
            request, load_image=lambda path: np.asarray(Image.open(path)), backend=ReductionBackend(),
        )
        assert not run.cancelled and [curve.error for curve in run.curves] == ["", ""]
        assert all(curve.result.metadata["source"] == "scianalysis" for curve in run.curves)
        return run

    applied = reduce()
    record.edit("bins_relative", "0.5")
    coarse = reduce()
    assert coarse.request.provenance["parameters"]["bins_relative"] == 0.5
    for fine_curve, coarse_curve in zip(applied.curves, coarse.curves, strict=True):
        fine, wide = fine_curve.result, coarse_curve.result
        assert fine.x_label == wide.x_label == "q (Å⁻¹)"
        assert len(wide.x) < 0.6 * len(fine.x)  # half the relative binning: about half the q points
        bin_width = float(np.median(np.diff(wide.x)))
        assert abs(wide.x.min() - fine.x.min()) < bin_width and abs(wide.x.max() - fine.x.max()) < bin_width
        # The ring stays where the geometry puts it; only its sampling changes.
        assert abs(wide.x[np.nanargmax(wide.y)] - fine.x[np.nanargmax(fine.y)]) < bin_width
    assert coarse.curves[0].result.y.max() > coarse.curves[1].result.y.max()

    # The ring sits near q = 0.0059 Å⁻¹; limits around it crop the same curve, they do not recalculate it.
    record.edit("bins_relative", "1")
    record.edit("q_min", "0.004")
    record.edit("q_max", "0.008")
    cropped = reduce()
    parameters = cropped.request.provenance["parameters"]
    assert (parameters["q_min"], parameters["q_max"]) == (0.004, 0.008)
    for whole_curve, cropped_curve in zip(applied.curves, cropped.curves, strict=True):
        whole, cut = whole_curve.result, cropped_curve.result
        keep = (whole.x >= 0.004) & (whole.x <= 0.008)
        assert keep.any() and not keep.all()
        np.testing.assert_allclose(cut.x, whole.x[keep])
        np.testing.assert_allclose(cut.y, whole.y[keep], equal_nan=True)


# --- The shell, worker and page bridge (SIMULATED reduction) -------------------------------------------------


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """The real shell with Reduction and Notebook; the calibration object, detector reading and SciAnalysis are stand-ins."""
    from PIL import Image
    from PyQt6.QtWidgets import QApplication, QMessageBox

    import sciview.interfaces.stable_qt.widgets.notebook_editor as notebook_editor
    import sciview.interfaces.stable_qt.widgets.analysis_panel as results_module
    from main import SciAnaApp
    from sciview.interfaces.theme.app_style import AppStyle
    from sciview.session import session_cache
    from tabs.reduction_tab import ReductionTab
    from tabs.results_tab import ResultsTab
    from test_image_playback import wait_until

    app = QApplication.instance() or QApplication(["sciview-tests"])
    AppStyle.apply_bundled_fonts(app)
    monkeypatch.setattr(SciAnaApp, "_setup_resource_monitor", lambda self: None)
    monkeypatch.setattr(SciAnaApp, "save_session_state", lambda self: None)
    monkeypatch.setattr(session_cache, "clear_scratch", lambda: None)
    # A modal prompt would block a failing test forever; what is discarded is asserted explicitly.
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args, **_kwargs: QMessageBox.StandardButton.Discard)

    paths = tuple(str(tmp_path / f"sample_{index}.tif") for index in range(3))
    for path, value in zip(paths, (10, 20, 30)):
        Image.fromarray(np.full((16, 20), value, dtype=np.float32)).save(path)

    class Detector:
        def __init__(self, path):
            with Image.open(path) as image:
                self.data = np.asarray(image)

    monkeypatch.setattr(figure_processing, "calibration_from_geometry", _stand_in_calibration)
    monkeypatch.setattr(waterfall, "_load_scianalysis_classes", lambda: (object, Detector, object))
    lab = SimpleNamespace(
        paths=paths, submitted=[], calls=[], before_reduce=None, wait_until=wait_until, add_files=[],
        notebook_path=tmp_path / "findings.md",
    )

    def reduce_image(_backend, request):
        if lab.before_reduce is not None:
            lab.before_reduce(request)
        lab.calls.append(request)
        points = max(2, round(10 * request.bins_relative))
        return ReductionResult(
            request.operation, np.linspace(0.01, 0.2, points), np.full(points, float(request.image.mean())),
            *reduction_axis_labels(request.operation), {"source": "scianalysis"},
        )

    monkeypatch.setattr(ReductionBackend, "run", reduce_image)
    start_worker = results_module.WaterfallWorker.__init__

    def record_submission(worker, request):
        lab.submitted.append(request)
        start_worker(worker, request)

    monkeypatch.setattr(results_module.WaterfallWorker, "__init__", record_submission)

    def choose_path(*_args, mode=None, **_kwargs):
        """The file dialogs: image files for a figure, otherwise the notebook file."""
        return (list(lab.add_files), "") if mode == "open_files" else (str(lab.notebook_path), "")

    monkeypatch.setattr(notebook_editor, "choose_path", choose_path)

    window = SciAnaApp()
    reduction = ReductionTab(window)
    reduction.auto_update_check.setChecked(False)
    window.add_tab(reduction, "Reduction", icon_key="reduction")
    from tabs.batch_tab import BatchTab
    batch = BatchTab(window)
    window.add_tab(batch, "Batch", icon_key="batch")
    lab.panel = batch.analyses
    results = ResultsTab(window)
    window.add_tab(results, "Notebook", icon_key="results")
    window.show()
    lab.window, lab.reduction, lab.results, lab.notebook = window, reduction, results, results.notebook
    lab.idle = lambda: wait_until(lambda: not lab.panel.jobs)

    def hold():
        """Keep the next reduction waiting until ``release`` is set; returns (started, release)."""
        started, release = threading.Event(), threading.Event()

        def wait(_request):
            lab.before_reduce = None
            started.set()
            assert release.wait(5)

        lab.before_reduce = wait
        return started, release

    lab.hold = hold
    try:
        # Starting Chromium is the slow step when several test sessions share the machine.
        wait_until(lambda: results.notebook.editor_ready, timeout=20)
        window.publish_shared_calibration(_shared_calibration())
        window.publish_shared_mask(_mask(2))
        yield lab
    finally:
        lab.before_reduce = None
        for worker in lab.panel.jobs:
            worker.cancel()
        lab.idle()
        window.close()
