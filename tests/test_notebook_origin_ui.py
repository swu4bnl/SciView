"""Exercise the native workflow boundary using simulated detector reductions."""
from dataclasses import replace
from pathlib import Path

import numpy as np

from test_figure_processing import lab, _assert_science_equal, _science
from test_image_playback import read_editor_value
from sciview.core.notebook import Notebook
from sciview.data.notebook import load_notebook


def start(lab):
    lab.window.explore_waterfall(lab.paths)
    panel = lab.panel
    assert panel.current.inputs.paths == lab.paths
    assert not lab.notebook.document.objects
    panel.run()
    lab.idle()
    assert panel.current.result is not None, panel.current.message
    return panel


def test_publish_is_explicit_and_preserved_when_workflow_changes(lab):
    panel = start(lab)
    flow = panel.current
    assert not lab.notebook.document.objects
    panel.publish()
    plot, = lab.notebook.document.objects.values()
    lab.wait_until(lambda: plot.id in lab.notebook.document.markdown)
    before = _science(plot)
    values = dict(flow.inputs.values, bins_relative=0.5)
    flow.edit(replace(flow.inputs, values=values))
    panel.step(True)
    assert flow.inputs.values != values
    panel.step(False)
    panel.run()
    lab.idle()
    assert len(flow.result.curves[0].x) == 5
    _assert_science_equal(plot, before)
    assert read_editor_value(lab.notebook.page, 'document.querySelectorAll(".plot-panel-toggles").length') == 0
    lab.notebook.page.runJavaScript('document.querySelector("[data-plot-action=origin]").click()')
    lab.wait_until(lambda: panel.source is plot)
    panel.reuse()
    assert panel.current.inputs.values != values
    assert flow.inputs.values == values


def test_running_calculation_uses_frozen_recipe(lab):
    panel = start(lab)
    first = panel.current
    started, release = lab.hold()
    panel.run()
    try:
        lab.wait_until(started.is_set)
        first.edit(replace(first.inputs, values=dict(first.inputs.values, bins_relative=.5)))
        panel.create(lab.paths[:2])
        second = panel.current
        panel.run()
        lab.wait_until(lambda: second.result is not None)
        assert len(second.result.curves) == 2
    finally:
        release.set()
    lab.idle()
    assert panel.current is second
    assert first.inputs.values["bins_relative"] == .5
    assert len(first.result.curves[0].x) == 10


def test_cancel_preserves_previous_run(lab):
    panel = start(lab)
    previous = panel.current.result
    started, release = lab.hold()
    panel.run()
    try:
        lab.wait_until(started.is_set)
        panel.cancel_run()
    finally:
        release.set()
    lab.idle()
    assert panel.current.result is previous and panel.current.message


def test_replaced_document_rejects_pending_job(lab):
    panel = start(lab)
    started, release = lab.hold()
    panel.run()
    try:
        lab.wait_until(started.is_set)
        lab.notebook._replace_document(Notebook())
    finally:
        release.set()
    lab.idle()
    assert not lab.notebook.document.workflows and not lab.notebook.document.objects
    assert panel.current is None


def test_save_reopens_draft_and_last_result_offline(lab):
    panel = start(lab)
    flow = panel.current
    panel.publish()
    lab.wait_until(lambda: "sciview:" in lab.notebook.document.markdown)
    flow.edit(replace(flow.inputs, values=dict(flow.inputs.values, bins_relative=.5)))
    assert lab.notebook.save()
    for path in lab.paths:
        Path(path).rename(path + ".offline")
    reopened = load_notebook(lab.notebook_path)
    saved = reopened.workflows[flow.id]
    assert saved.inputs == flow.inputs
    _assert_science_equal(saved.result, _science(flow.result))
    assert len(reopened.objects) == 1
    lab.notebook._replace_document(reopened)
    panel.run()
    assert panel.current.message and not panel.jobs
    _assert_science_equal(saved.result, _science(flow.result))


def test_save_is_the_history_boundary_and_restoring_is_undoable(lab):
    from sciview.data.notebook import saved_inputs
    panel = start(lab)
    flow = panel.current
    assert lab.notebook.save()
    original = flow.inputs
    changed = replace(original, values=dict(original.values, bins_relative=.5))
    flow.edit(changed)
    panel.run()
    lab.idle()
    assert [r[2] for r in saved_inputs(lab.notebook_path, flow.id)] == [original]
    assert lab.notebook.save()
    versions = list(saved_inputs(lab.notebook_path, flow.id))
    assert [r[2] for r in versions] == [changed, original]
    flow.edit(versions[1][2])
    assert flow.inputs == original
    flow.step(True)
    assert flow.inputs == changed


def test_heatmap_and_native_edits_share_values_without_rerunning(lab):
    panel = start(lab)
    flow = panel.current
    before = _science(flow.result)
    submitted = len(lab.submitted)
    panel.view_mode.setCurrentIndex(1)
    assert any(type(entry).__name__ == "PColorMeshItem" for entry in panel.plot.items())
    panel.groups["circular_average"].fields["bins_relative"].setValue(.5)
    assert flow.inputs.values["bins_relative"] == .5
    panel.view_mode.setCurrentIndex(0)
    assert len(lab.submitted) == submitted
    _assert_science_equal(flow.result, before)
    panel.create(lab.paths[:2])
    panel.use_resource(1)
    assert panel.current.inputs.calibration.geometry == flow.inputs.calibration.geometry
