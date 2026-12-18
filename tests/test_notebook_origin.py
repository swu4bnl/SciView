"""A saved notebook curve gives back the Reduction procedure that produced it, as independent values.

REAL: ``test_real_scianalysis_*`` rebuilds a SciAnalysis calibration (skipped without it).
SIMULATED: everything else uses a stand-in calibration object that carries the geometry and computes
nothing. No test reads a detector image: the source paths do not exist.
"""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sciview.core.notebook import CurveFigure, Notebook, PlotState
from sciview.data.notebook import load_notebook, save_notebook
import sciview.processing.notebook_origin as notebook_origin
from sciview.processing.notebook_origin import ReductionOrigin, origin_from_figure
from sciview.processing.notebook_results import REDUCTION_PARAMETERS, reduction_figure
from sciview.processing.provenance import GEOMETRY_ANGLES, detector_geometry
from sciview.processing.reduction import ReductionRequest, ReductionResult
import sciview.processing.waterfall as waterfall
from sciview.processing.waterfall import WaterfallCurve, WaterfallRun, notebook_waterfall, snapshot_waterfall

SOURCE = "C:/beamtime/not_on_this_computer/sample_a.tif"
OTHER = "C:/beamtime/not_on_this_computer/sample_b.tif"
SHAPE = (16, 20)
X = np.linspace(0.02, 0.15, 5)


def _calibration(**angles):
    # Width, height and the two beam coordinates all differ, so a transposed fact cannot pass unnoticed.
    return SimpleNamespace(
        width=20, height=16, wavelength_A=0.9184, pixel_size_um=172.0, distance_m=5.0, x0=8.0, y0=6.0,
        clear_maps=lambda: None, **angles,
    )


def _stand_in_calibration(geometry, shape):
    """SIMULATED calibration object: carries the geometry, computes nothing."""
    return SimpleNamespace(
        width=int(shape[1]), height=int(shape[0]), wavelength_A=geometry["wavelength_A"],
        pixel_size_um=geometry["pixel_size_um"], distance_m=geometry["distance_m"],
        x0=geometry["beam_x"], y0=geometry["beam_y"],
        **{name: geometry[name] for name in GEOMETRY_ANGLES if name in geometry},
    )


@pytest.fixture
def stand_in(monkeypatch):
    monkeypatch.setattr(notebook_origin, "calibration_from_geometry", _stand_in_calibration)


def _mask():
    mask = np.zeros(SHAPE, dtype=bool)
    mask[:2] = True
    return mask


def _reduction_figure(operation="sector_average", *, backend="SciAnalysis", calibration=None, **settings):
    """A single curve as the Reduction tab adds it to the notebook."""
    request = replace(ReductionRequest(
        image=np.ones(SHAPE), operation=operation, center_x=8.0, center_y=6.0, bins_relative=1.5,
        q_min=0.02, q_max=0.15, radius_max=7.5, angle_start_deg=10.0, angle_end_deg=80.0,
        calibration=calibration if calibration is not None else _calibration(), mask=_mask(),
        metadata={
            "source_path": SOURCE, "calibration_source": "Custom profile", "calibration_label": "saxs.yaml",
            "mask_source": "Custom mask", "mask_label": "beamstop.npy",
        },
    ), **settings)
    metadata = {"x_err": [0.0] * X.size, **({"source": "scianalysis"} if backend == "SciAnalysis" else {})}
    result = ReductionResult(operation, X.copy(), X * 2, "q (Å⁻¹)", "I(q) (a.u.)", metadata)
    return reduction_figure(request, result, title="Sector Average")


def _waterfall_figure(monkeypatch, operation="sector_average"):
    """Two curves as a notebook Waterfall saves them, through the request and figure code it uses."""
    monkeypatch.setattr(waterfall, "_load_scianalysis_classes", lambda: (object, object, object))
    request = snapshot_waterfall((SOURCE, OTHER), ReductionRequest(
        image=None, operation=operation, center_x=8.0, center_y=6.0, bins_relative=1.5, q_min=0.02, q_max=0.15,
        angle_start_deg=10.0, angle_end_deg=80.0, calibration=_calibration(), mask=_mask(),
        metadata={"calibration_source": "From calibration tab", "mask_source": "From mask tab"},
    ))
    run = WaterfallRun(request, [
        WaterfallCurve(index, path, ReductionResult(
            operation, X.copy(), X * (index + 1), "q (Å⁻¹)", "I(q) (a.u.)", {"source": "scianalysis"},
        ))
        for index, path in enumerate(request.paths)
    ])
    return notebook_waterfall(run, PlotState(), "Waterfall 1")


def _science(plot):
    """Everything the figure preserves as evidence, copied so later comparisons cannot alias."""
    return (
        [None if curve.x is None else (curve.x.copy(), curve.y.copy(), deepcopy(curve.metadata)) for curve in plot.curves],
        deepcopy(plot.provenance), None if plot.mask is None else plot.mask.copy(), list(plot.sources),
    )


def _assert_science_equal(plot, expected):
    curves, provenance, mask, sources = _science(plot)
    assert provenance == expected[1] and sources == expected[3]
    np.testing.assert_array_equal(mask, expected[2])
    for (x, y, metadata), (expected_x, expected_y, expected_metadata) in zip(curves, expected[0], strict=True):
        np.testing.assert_array_equal(x, expected_x)
        np.testing.assert_array_equal(y, expected_y)
        assert metadata == expected_metadata


# --- Single Reduction curves ---------------------------------------------------------------------------------


def test_a_reduction_curve_gives_back_its_whole_request(stand_in):
    plot = _reduction_figure()
    origin = origin_from_figure(plot)

    assert isinstance(origin, ReductionOrigin)
    assert (origin.source, origin.title, origin.shape) == (SOURCE, "Sector Average", SHAPE)
    assert set(origin.parameters) == set(REDUCTION_PARAMETERS)
    assert origin.parameters == plot.provenance["parameters"]
    assert origin.parameters["operation"] == "sector_average" and origin.parameters["bins_relative"] == 1.5
    assert (origin.parameters["angle_start_deg"], origin.parameters["angle_end_deg"]) == (10.0, 80.0)
    # The settings are a complete request: nothing else is needed to state what was run.
    request = ReductionRequest(image=None, **origin.parameters, calibration=origin.calibration, mask=origin.mask)
    assert (request.center_x, request.center_y) == (8.0, 6.0)
    assert detector_geometry(origin.calibration) == (SHAPE, plot.provenance["calibration"])
    np.testing.assert_array_equal(origin.mask, _mask())
    assert origin.result.operation == "sector_average"
    assert (origin.result.x_label, origin.result.y_label) == ("q (Å⁻¹)", "I(q) (a.u.)")
    np.testing.assert_array_equal(origin.result.x, X)
    np.testing.assert_array_equal(origin.result.y, X * 2)
    assert origin.provenance == plot.provenance


def test_the_origin_and_its_figure_share_nothing(stand_in):
    plot = _reduction_figure()
    preserved = _science(plot)
    origin = origin_from_figure(plot)
    assert not np.shares_memory(origin.mask, plot.mask)
    assert not np.shares_memory(origin.result.x, plot.curves[0].x)
    assert not np.shares_memory(origin.result.y, plot.curves[0].y)

    # Working on the origin leaves the figure's evidence as it was saved.
    origin.mask[:] = True
    origin.result.x[:] = 0.0
    origin.result.y[:] = -1.0
    origin.result.metadata["x_err"].append(9.0)
    origin.parameters["bins_relative"] = 4.0
    origin.provenance["parameters"]["operation"] = "circular_average"
    origin.provenance["calibration"]["beam_x"] = 99.0
    origin.calibration.x0 = 99.0
    _assert_science_equal(plot, preserved)
    plot.validate()

    # Changing the figure afterwards does not reach an origin taken before.
    earlier = origin_from_figure(plot)
    plot.curves[0].y[:] = 7.0
    plot.provenance["parameters"]["bins_relative"] = 3.0
    plot.provenance["calibration"]["distance_m"] = 1.0
    assert earlier.parameters["bins_relative"] == 1.5 and earlier.provenance["parameters"]["bins_relative"] == 1.5
    assert earlier.calibration.distance_m == 5.0
    np.testing.assert_array_equal(earlier.result.y, X * 2)


@pytest.mark.parametrize("operation, settings, recorded", [
    ("linecut_q", {"line_mode": "q", "line_chi0_deg": 30.0, "line_dq": 0.02}, ("line_chi0_deg", 30.0)),
    ("linecut_angle", {"line_mode": "angle", "line_value": 0.1, "line_dq": 0.02}, ("line_value", 0.1)),
])
def test_line_profiles_the_reduction_controls_define_are_recovered(stand_in, operation, settings, recorded):
    origin = origin_from_figure(_reduction_figure(operation, **settings))
    assert origin.parameters["operation"] == origin.result.operation == operation
    assert origin.parameters[recorded[0]] == recorded[1] and origin.parameters["line_dq"] == 0.02
    assert origin.parameters["line_start"] is None and origin.parameters["line_end"] is None


@pytest.mark.parametrize("operation, settings, cause", [
    ("linecut_q", {"line_mode": "q", "line_start": (1.0, 2.0), "line_end": (9.0, 12.0)}, "end points"),
    ("linecut_q", {"line_mode": "q", "line_chi0_deg": 30.0, "line_start": (1.0, 2.0), "line_end": (9.0, 12.0)},
     "end points"),
    ("linecut_q", {"line_mode": "q"}, "angle of its line profile"),
    ("linecut_q", {"line_mode": "qr", "line_chi0_deg": 30.0, "line_value": 0.0}, "does not belong to linecut_q"),
    ("linecut_angle", {"line_mode": "angle"}, "q position"),
    ("linecut_angle", {"line_mode": "qz", "line_value": 0.1}, "does not belong to linecut_angle"),
    ("linecut_q", {"line_mode": "q", "line_chi0_deg": 30.0, "line_dq": 0.0}, "line width is not positive"),
])
def test_line_definitions_the_reduction_controls_cannot_show_are_refused(stand_in, operation, settings, cause):
    with pytest.raises(ValueError, match=cause):
        origin_from_figure(_reduction_figure(operation, **settings))


def test_an_uncalibrated_line_profile_is_refused():
    plot = _reduction_figure(
        "linecut_q", backend="numpy", line_mode="q", line_start=(1.0, 2.0), line_end=(9.0, 12.0),
    )
    with pytest.raises(ValueError, match="end points"):
        origin_from_figure(plot)


# --- Uncalibrated averages -----------------------------------------------------------------------------------


def test_an_uncalibrated_average_keeps_its_exact_center_and_no_calibration():
    # The stand-in is not installed: an uncalibrated record never asks for a calibration object.
    plot = _reduction_figure("circular_average", backend="numpy", center_x=7.25, center_y=5.5)
    assert plot.provenance["backend"] == "numpy" and plot.provenance["calibration"] is not None
    origin = origin_from_figure(plot)
    # The geometry was at hand but the pixel-coordinate fallback did not use it.
    assert origin.calibration is None
    assert (origin.parameters["center_x"], origin.parameters["center_y"]) == (7.25, 5.5)
    assert origin.parameters["radius_max"] == 7.5
    np.testing.assert_array_equal(origin.mask, _mask())


def test_an_uncalibrated_average_without_its_center_is_refused():
    plot = _reduction_figure("circular_average", backend="numpy")
    plot.provenance["parameters"]["center_y"] = None
    with pytest.raises(ValueError, match="center of its uncalibrated average"):
        origin_from_figure(plot)


# --- Waterfall curves ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["circular_average", "sector_average"])
def test_a_waterfall_curve_is_recovered_for_the_selected_source(stand_in, monkeypatch, operation):
    plot = _waterfall_figure(monkeypatch, operation)
    preserved = _science(plot)
    assert "center_x" not in plot.provenance["parameters"] and "line_mode" not in plot.provenance["parameters"]

    origin = origin_from_figure(plot, OTHER)
    assert (origin.source, origin.title, origin.shape) == (OTHER, "Waterfall 1", SHAPE)
    np.testing.assert_array_equal(origin.result.y, X * 2)
    np.testing.assert_array_equal(origin_from_figure(plot, SOURCE).result.y, X)
    # What the Waterfall recorded, completed with the beam center and the request defaults it ran with.
    assert origin.parameters == {
        "operation": operation, "center_x": 8.0, "center_y": 6.0, "bins": 200, "bins_relative": 1.5,
        "q_min": 0.02, "q_max": 0.15, "radius_max": None, "angle_start_deg": 10.0, "angle_end_deg": 80.0,
        "line_start": None, "line_end": None, "line_chi0_deg": None, "line_dq": 0.01, "line_mode": "q",
        "line_value": None, "use_mask": True,
    }
    assert detector_geometry(origin.calibration) == (SHAPE, plot.provenance["calibration"])
    np.testing.assert_array_equal(origin.mask, _mask())
    _assert_science_equal(plot, preserved)


def test_a_waterfall_needs_one_source_that_has_a_curve(stand_in, monkeypatch):
    plot = _waterfall_figure(monkeypatch)
    with pytest.raises(ValueError, match="2 source files; choose one"):
        origin_from_figure(plot)
    with pytest.raises(ValueError, match="is not a source of this figure"):
        origin_from_figure(plot, "C:/elsewhere/sample_c.tif")

    failed = plot.curves[1]
    failed.x = failed.y = None
    failed.error = "Image shape (8, 8) does not match detector (16, 20)."
    with pytest.raises(ValueError, match=r"No curve was calculated for .*sample_b\.tif: Image shape"):
        origin_from_figure(plot, OTHER)
    assert origin_from_figure(plot, SOURCE).source == SOURCE


def test_a_figure_that_was_never_calculated_is_refused():
    setup = CurveFigure(title="Waterfall 1", sources=[SOURCE], curves=[], provenance={}, state=PlotState())
    with pytest.raises(ValueError, match="has not been calculated"):
        origin_from_figure(setup)
    with pytest.raises(ValueError, match="Only a curve figure"):
        origin_from_figure(SimpleNamespace(kind="image", provenance={}, sources=[SOURCE]))


def test_a_waterfall_without_its_binning_is_refused(stand_in, monkeypatch):
    plot = _waterfall_figure(monkeypatch)
    del plot.provenance["parameters"]["bins"]
    assert origin_from_figure(plot, SOURCE).parameters["bins_relative"] == 1.5
    plot.provenance["parameters"]["bins_relative"] = None
    with pytest.raises(ValueError, match="does not record its binning"):
        origin_from_figure(plot, SOURCE)


def test_a_reopened_figure_is_recovered_without_its_raw_files(stand_in, monkeypatch, tmp_path):
    plot = _waterfall_figure(monkeypatch)
    plot.preview = b"preview"
    notebook = Notebook()
    notebook.add_object(plot)
    reopened = load_notebook(save_notebook(notebook, tmp_path / "findings.md")).objects[plot.id]
    assert not any(Path(source).exists() for source in reopened.sources)

    saved, restored = origin_from_figure(plot, OTHER), origin_from_figure(reopened, OTHER)
    assert (restored.source, restored.title, restored.shape) == (saved.source, saved.title, saved.shape)
    assert restored.parameters == saved.parameters
    assert detector_geometry(restored.calibration) == detector_geometry(saved.calibration)
    np.testing.assert_array_equal(restored.mask, saved.mask)
    np.testing.assert_array_equal(restored.result.x, saved.result.x)
    np.testing.assert_array_equal(restored.result.y, saved.result.y)


# --- Records that are incomplete or contradict themselves ----------------------------------------------------


def _parameters(plot):
    return plot.provenance["parameters"]


REFUSED = {
    "operation Reduction does not offer": (lambda plot: _parameters(plot).update(operation="q_image"), "operation"),
    "a setting is missing": (lambda plot: _parameters(plot).pop("radius_max"), "does not record: radius_max"),
    "a setting of a newer version": (
        lambda plot: _parameters(plot).update(polarization=0.95), "cannot apply: polarization",
    ),
    "unknown backend": (lambda plot: plot.provenance.update(backend="pyFAI"), "backend Reduction cannot repeat"),
    "no detector size": (lambda plot: plot.provenance.pop("shape"), "detector size"),
    "no calibration": (lambda plot: plot.provenance.update(calibration=None), "does not record its calibration"),
    "calibration lacks a value": (
        lambda plot: plot.provenance["calibration"].pop("distance_m"), "lacks: distance_m",
    ),
    "calibration value of a newer version": (
        lambda plot: plot.provenance["calibration"].update(detector_roll=1.0), "cannot apply: detector_roll",
    ),
    "calibration value is text": (
        lambda plot: plot.provenance["calibration"].update(beam_x="8"), "calibration beam_x as a number",
    ),
    "center contradicts the beam position": (
        lambda plot: _parameters(plot).update(center_x=9.0), "differs from the beam position",
    ),
    "only one center coordinate": (lambda plot: _parameters(plot).update(center_x=None), "center x"),
    "mask changed after the run": (lambda plot: setattr(plot, "mask", ~plot.mask), "does not match"),
    "mask of another detector": (
        lambda plot: setattr(plot, "mask", np.zeros((8, 8), dtype=bool)), "does not match",
    ),
    "mask record without its mask": (lambda plot: setattr(plot, "mask", None), "not saved together"),
    "mask without its record": (lambda plot: plot.provenance.update(mask=None), "not saved together"),
    "mask although none is applied": (lambda plot: _parameters(plot).update(use_mask=False), "apply none"),
    "bin count": (lambda plot: _parameters(plot).update(bins=0), "bin count"),
    "binning is not a number": (lambda plot: _parameters(plot).update(bins_relative=float("nan")), "finite"),
    "binning is not positive": (lambda plot: _parameters(plot).update(bins_relative=0.0), "not positive"),
    "sector angle is missing": (lambda plot: _parameters(plot).update(angle_end_deg=None), "sector end"),
    "curve arrays do not match": (
        lambda plot: setattr(plot.curves[0], "y", np.ones(3)), "matching numeric coordinates",
    ),
}


@pytest.mark.parametrize("change, cause", REFUSED.values(), ids=REFUSED.keys())
def test_a_record_that_is_incomplete_or_contradicts_itself_is_refused(stand_in, change, cause):
    plot = _reduction_figure()
    assert origin_from_figure(plot).source == SOURCE
    change(plot)
    with pytest.raises(ValueError, match=cause):
        origin_from_figure(plot)


def test_a_calibration_that_cannot_be_rebuilt_exactly_is_refused(monkeypatch):
    plot = _reduction_figure(calibration=_calibration(det_tilt=2.0))
    assert plot.provenance["calibration"]["det_tilt"] == 2.0

    def without_tilt(geometry, shape):
        return _stand_in_calibration({name: value for name, value in geometry.items() if name != "det_tilt"}, shape)

    monkeypatch.setattr(notebook_origin, "calibration_from_geometry", without_tilt)
    with pytest.raises(ValueError, match="differs from the recorded one in: det_tilt"):
        origin_from_figure(plot)

    monkeypatch.setattr(
        notebook_origin, "calibration_from_geometry",
        lambda geometry, shape: _stand_in_calibration(geometry, (shape[1], shape[0])),
    )
    with pytest.raises(ValueError, match="detector size"):
        origin_from_figure(plot)

    def unavailable(geometry, shape):
        raise ModuleNotFoundError("No module named 'SciAnalysis'")

    monkeypatch.setattr(notebook_origin, "calibration_from_geometry", unavailable)
    with pytest.raises(ValueError, match="cannot be rebuilt: No module named 'SciAnalysis'"):
        origin_from_figure(plot)


# --- REAL calibration ----------------------------------------------------------------------------------------


def test_real_scianalysis_calibration_is_rebuilt_exactly_with_its_angles():
    pytest.importorskip("SciAnalysis.XSAnalysis.Data")
    from sciview.processing.provenance import calibration_from_geometry

    recorded = calibration_from_geometry({
        "wavelength_A": 0.9184, "pixel_size_um": 172.0, "distance_m": 5.0, "beam_x": 8.0, "beam_y": 6.0,
        "det_orient": 1.5, "det_tilt": 2.0, "det_phi": 0.5,
    }, SHAPE)
    plot = _reduction_figure(calibration=recorded)
    geometry = deepcopy(plot.provenance["calibration"])

    origin = origin_from_figure(plot)
    assert origin.calibration is not recorded and type(origin.calibration) is type(recorded)
    shape, rebuilt = detector_geometry(origin.calibration)
    assert shape == SHAPE and rebuilt == pytest.approx(geometry, rel=1e-12, abs=1e-12)

    origin.calibration.set_beam_position(1.0, 2.0)
    origin.calibration.set_distance(1.0)
    assert plot.provenance["calibration"] == geometry
    assert (recorded.x0, recorded.y0, recorded.distance_m) == (8.0, 6.0, 5.0)
