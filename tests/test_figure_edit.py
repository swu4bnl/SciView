"""A Notebook figure and the scientific tabs: the numbers agree, and a figure survives save and reopen.

These run the real tabs and the real reduction on small detector-like images.
"""
import shutil
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton, QToolButton

pytest.importorskip("SciAnalysis")

from sciview.data.notebook import load_notebook
from sciview.interfaces.stable_qt.widgets import figure_edit
from sciview.interfaces.stable_qt.widgets.image_viewer import ImagePointerEvent
from sciview.interfaces.text import tr
from sciview.interfaces.theme.app_style import AppStyle
from sciview.masking.layers import MaskLayer
from sciview.processing.provenance import geometry_values


def wait_until(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(20)
    assert predicate()


def detector_images(folder, count=3):
    """Two rings around a beam centre at (100, 120), brighter from file to file."""
    y, x = np.mgrid[:240, :200]
    radius = np.hypot(x - 100, y - 120)
    rings = 400 * np.exp(-((radius - 60) / 6) ** 2) + 200 * np.exp(-((radius - 95) / 5) ** 2)
    noise = np.random.default_rng(0).normal(0, 2, radius.shape)
    paths = []
    for index in range(count):
        path = folder / f"sample_{index}_waxs.tif"
        Image.fromarray((50 + (1 + index) * rings + noise).astype(np.float32)).save(path)
        paths.append(str(path))
    return paths


class Shell:
    """The real window with the tabs a figure's analysis lives in; no image is on screen until ``load_images``."""

    def __init__(self, folder):
        from main import SciAnaApp
        from tabs.calibration_tab import CalibrationApp
        from tabs.image_browser_tab import ImageBrowserApp
        from tabs.mask_tab import MaskApp
        from tabs.reduction_tab import ReductionTab
        from tabs.results_tab import ResultsTab

        self.window = window = SciAnaApp()
        self.browser = ImageBrowserApp(window)
        self.browser.selection_changed.connect(window.figure_edit.refresh)
        self.browser.folder_auto_refresh_button.setChecked(False)
        self.calibration, self.mask = CalibrationApp(window), MaskApp(window)
        self.reduction, self.results = ReductionTab(window), ResultsTab(window)
        for tab, key in (
            (self.browser, "image_browser"), (self.calibration, "calibration"), (self.mask, "mask_editing"),
            (self.reduction, "reduction"), (self.results, "results"),
        ):
            window.add_tab(tab, key, icon_key=key)
        self.edit = window.figure_edit
        window.resize(1300, 850)
        window.show()
        wait_until(lambda: self.results.notebook.editor_ready)
        self.folder, self.paths = folder, detector_images(folder)

    def load_images(self):
        window = self.window
        self.browser.folder_path_input.setText(str(self.folder))
        self.browser._refresh_folder_browser(force=True)
        files = self.browser.folder_files_list
        self.rows = {
            files.item(row).data(Qt.ItemDataRole.UserRole): row for row in range(files.count())
            if files.item(row).data(Qt.ItemDataRole.UserRole) in self.paths
        }
        self.select(self.paths)
        # The geometry these images were drawn with.
        window.show_processing_tab("calibration")
        self.calibration.spin_x.setValue(100)
        self.calibration.spin_y.setValue(120)
        self.calibration.calibrate_and_update_status()

    @property
    def document(self):
        return self.results.notebook.document

    def shown(self):
        return list(self.document.shown().values())

    def figure(self):
        """The one figure the text shows, as it is now: every change to it is a later version."""
        (plot,) = self.shown()
        return plot

    def select(self, paths):
        files = self.browser.folder_files_list
        files.clearSelection()
        self.browser._select_folder_browser_row(self.rows[paths[0]])
        wait_until(lambda: (self.browser.session_manager.get_current_image(load_data=False) or {}).get("path") == paths[0])
        if self.window.image_path != paths[0]:
            self.browser._sync_to_parent(show_status=False)
        wait_until(lambda: self.window.image_path == paths[0])
        for path in paths[1:]:
            files.item(self.rows[path]).setSelected(True)
        assert list(self.browser.session_manager.collection.selected_paths) == list(paths)

    def row(self, path):
        """The row of a file in Image Browser's list, brought into view."""
        files = self.browser.folder_files_list
        item = files.item(self.browser._folder_row_for_path(path))
        files.scrollToItem(item)
        return item

    def click(self, path, part="name", modifier=Qt.KeyboardModifier.NoModifier):
        """A real mouse click on a file's row: on its name, or at its head, where its checkbox or its icon is."""
        files = self.browser.folder_files_list
        box = files.visualItemRect(self.row(path))
        QTest.mouseClick(
            files.viewport(), Qt.MouseButton.LeftButton, modifier,
            QPoint(box.left() + (150 if part == "name" else 10), box.center().y()),
        )

    def layers(self):
        """Everything Mask Editing holds of each layer."""
        return [
            (layer.name, layer.visible, layer.combine_mode, layer.source, layer.data.tolist())
            for layer in self.mask.mask_layers
        ]

    def eye(self, index) -> QToolButton:
        """The button in a layer's row that shows or hides it."""
        return self.mask.layer_list.itemWidget(self.mask.layer_list.item(2 * index)).findChild(QToolButton)

    def operator(self, index) -> QPushButton:
        """The OR / AND button between a layer and the one before it."""
        return self.mask.layer_list.itemWidget(self.mask.layer_list.item(2 * index - 1)).findChild(QPushButton)

    def brush(self, *points):
        """One brush stroke on the active layer, through the pointer events the image canvas sends."""
        self.window.show_processing_tab("mask_editing")
        if not self.mask.tool_buttons["Brush"].isChecked():
            self.mask.tool_buttons["Brush"].click()
        events = [
            ImagePointerEvent(x, y, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, True, True)
            for x, y in points
        ]
        session = self.mask.drawing_session
        session.handle_press(events[0])
        for event in events[1:]:
            session.handle_motion(event)
        session.handle_release(events[-1])

    def calculate(self):
        """Press the strip's main button and wait for the figure to stand in the text."""
        known = set(self.document.objects)
        self.edit.action.click()
        wait_until(lambda: self.edit.worker is None and any(item.id not in known for item in self.shown()))
        assert not self.edit.status.text()
        return next(item for item in self.shown() if item.id not in known)

    def undo(self, key="z"):
        self.results.notebook.page.runJavaScript(
            "(() => { const view = document.querySelector('.ProseMirror'); view.focus(); view.dispatchEvent("
            f"new KeyboardEvent('keydown', {{key: '{key}', code: 'Key{key.upper()}', ctrlKey: true, bubbles: true, "
            "cancelable: true})); })()"
        )

    def redo(self):
        self.undo("y")

    def page_text(self, selector):
        """The text the Notebook page shows in one element; None while it is not there."""
        value = []
        self.results.notebook.page.runJavaScript(
            f"(document.querySelector({selector!r}) || {{textContent: null}}).textContent", value.append,
        )
        wait_until(lambda: bool(value))
        return value[0]

    def preview(self):
        """What Reduction shows for the image on screen."""
        self.window.show_processing_tab("reduction")
        self.reduction.update_plot()
        wait_until(lambda: self.reduction._current_result is not None)
        return self.reduction._current_result


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Starts the application beside a folder of detector images, as often as a test asks."""
    app = QApplication.instance() or QApplication(["sciview-tests"])
    AppStyle.apply_bundled_fonts(app)
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Discard))
    folder = tmp_path / "images"
    folder.mkdir()
    started = []

    def start():
        started.append(Shell(folder))
        return started[-1]

    yield start
    for shell in started:
        shell.window.close()


@pytest.fixture
def shell(start):
    shell = start()
    shell.load_images()
    return shell


def same_curve(curve, result):
    np.testing.assert_allclose(curve.x, result.x, rtol=1e-12)
    np.testing.assert_allclose(curve.y, result.y, rtol=1e-12, equal_nan=True)


def test_reduction_batch_and_a_notebook_figure_give_the_same_curves(shell, tmp_path):
    """Each curve of a Waterfall is what Reduction shows, and what Batch writes, for that file."""
    # A typed q range is part of the recipe: every calculation reports the same samples, those inside it.
    full = shell.preview()
    crop = shell.reduction._operation_param_widgets["circular_average"]
    crop["auto_crop"].setChecked(False)
    crop["q_min"].setValue(float(np.quantile(full.x, 0.3)))
    crop["q_max"].setValue(float(np.quantile(full.x, 0.6)))
    low, high = crop["q_min"].value(), crop["q_max"].value()
    inside = (full.x >= low) & (full.x <= high)
    cropped = shell.preview()
    assert 0 < cropped.x.size == inside.sum() < full.x.size
    np.testing.assert_array_equal(cropped.x, full.x[inside])
    np.testing.assert_array_equal(cropped.y, full.y[inside])

    # Image Browser's own Waterfall button: the images are already selected, so Reduction is next.
    shell.window.show_processing_tab("image_browser")
    shell.browser.waterfall_button.click()
    assert shell.edit.isVisible() and shell.window.tab_widget.currentWidget() is shell.reduction
    assert shell.edit.action.text() == tr("notebook.edit_add")
    assert not shell.document.objects
    waterfall = shell.calculate()
    assert not shell.edit.isVisible()
    assert list(waterfall.sources) == shell.paths and len(waterfall.curves) == 3
    assert (waterfall.provenance["parameters"]["q_min"], waterfall.provenance["parameters"]["q_max"]) == (low, high)
    for path, curve in zip(shell.paths, waterfall.curves):
        assert curve.x.size == cropped.x.size and low <= curve.x.min() and curve.x.max() <= high
        shell.select([path])
        same_curve(curve, shell.preview())
    assert np.nanmax(waterfall.curves[2].y) > 2 * np.nanmax(waterfall.curves[0].y) > 0

    # Batch, given the recipe Reduction sends it, writes the same curve for each file.
    from sciview.interfaces.theme.app_style import AppStyle as Theme
    from sciview.processing.batch import BatchJob, BatchProtocol, run_batch

    job = BatchJob(
        file_paths=shell.paths, protocols=[BatchProtocol(shell.reduction._build_batch_payload())],
        output_dir=str(tmp_path / "batch"), calibration=shell.window.calibration, mask=shell.window.mask,
        output_mode="preview", preview_theme={key: color.name() for key, color in Theme.theme_colors().items()},
    )
    written = []
    run_batch(job, on_file_done=written.append)
    assert [(item.status, item.message) for item in written] == [("ok", "")] * 3
    for path, curve in zip(shell.paths, waterfall.curves):
        (table,) = (tmp_path / "batch").rglob(f"{Path(path).stem}_*.csv")
        x, y = np.loadtxt(table, delimiter=",", unpack=True, encoding="utf-8")
        np.testing.assert_allclose(x, curve.x, rtol=1e-12)
        np.testing.assert_allclose(y, curve.y, rtol=1e-12, equal_nan=True)

    # One image added from Reduction is that file's curve of the Waterfall; so is its recalculation from the strip.
    shell.select(shell.paths[:1])
    shell.preview()
    shell.reduction.add_notebook_button.click()
    single = next(item for item in shell.document.objects.values() if item is not waterfall)
    assert single.provenance["parameters"]["q_min"] == low
    same_curve(single.curves[0], waterfall.curves[0])
    crop["auto_crop"].setChecked(True)
    shell.window.edit_figure(single.id)
    assert not crop["auto_crop"].isChecked() and (crop["q_min"].value(), crop["q_max"].value()) == (low, high)
    same_curve(shell.calculate().curves[0], waterfall.curves[0])
    shell.edit.leave()
    assert crop["auto_crop"].isChecked()

    # A sector average added from Reduction, then recalculated from the strip.
    shell.reduction._operation_buttons["sector_average"].setChecked(True)
    shell.preview()
    shell.reduction.add_notebook_button.click()
    sector = next(
        item for item in shell.document.objects.values()
        if item.provenance["parameters"]["operation"] == "sector_average"
    )
    shell.reduction._operation_buttons["circular_average"].setChecked(True)
    shell.window.edit_figure(sector.id)
    assert shell.reduction._selected_operation() == "sector_average"
    # The q range followed the calibration when the figure was made, and still does.
    assert sector.provenance["parameters"]["q_max"] is None
    assert shell.reduction._operation_param_widgets["sector_average"]["auto_crop"].isChecked()
    shell.reduction._operation_param_widgets["sector_average"]["angle_end"].setValue(60)
    updated = shell.calculate()
    assert updated.title == sector.title and shell.edit.isVisible()
    assert updated.provenance["parameters"]["angle_end_deg"] == 60
    same_curve(updated.curves[0], shell.preview())
    assert not np.array_equal(updated.curves[0].y, sector.curves[0].y)


def test_a_figure_is_edited_undone_saved_and_reopened(shell, tmp_path):
    beamstop, gap = np.zeros((240, 200), dtype=bool), np.zeros((240, 200), dtype=bool)
    beamstop[100:140, 80:120] = True
    gap[:, 150:154] = True
    module_gap = MaskLayer(gap, "Module gap")
    module_gap.source = "generated"
    shell.mask.set_layers([MaskLayer(beamstop, "Beamstop"), module_gap])
    masked, layers = beamstop | gap, shell.layers()

    # The Notebook's Waterfall button starts in Image Browser; the Waterfall is of what is selected there,
    # and there its images are checked and unchecked.
    notebook = shell.results.notebook
    shell.window._show_notebook()
    notebook.page.runJavaScript("document.querySelector('[data-action=\"insert-waterfall\"]').click()")
    wait_until(shell.edit.isVisible)
    assert shell.window.tab_widget.currentWidget() is shell.browser
    assert shell.edit.action.text() == tr("notebook.edit_next")
    assert shell.edit.count.text() == tr("notebook.edit_images", count=3)
    for path in shell.paths:
        shell.click(path, "checkbox")
    assert shell.edit.count.text() == tr("notebook.edit_select_images") and not shell.edit.action.isEnabled()
    for path in shell.paths[:2]:
        shell.click(path, "checkbox")
    assert shell.edit.count.text() == tr("notebook.edit_images", count=2)
    shell.click(shell.paths[2], "checkbox")
    shell.edit.action.click()
    assert shell.window.tab_widget.currentWidget() is shell.reduction
    assert shell.edit.action.text() == tr("notebook.edit_add") and not shell.document.objects

    # The strip names what was changed since the Waterfall was started; Revert takes it back and goes on.
    assert shell.edit.changed() == [] and not shell.edit.revert_button.isVisible()
    bins = shell.reduction._operation_param_widgets["circular_average"]["bins_relative"]
    usual = bins.value()
    bins.setValue(usual * 2)
    assert shell.edit.changes.text() == tr("notebook.edit_changed", parts=tr("notebook.edit_recipe"))
    shell.edit.revert_button.click()
    assert bins.value() == usual and shell.edit.isVisible() and not shell.edit.changes.text()
    # The layers and the calibration that were there before are edited in their own tabs, then taken back
    # from Reduction: what was there before is whole again, and Mask Editing's Undo has nothing left of the edits.
    shell.window.show_processing_tab("mask_editing")
    shell.eye(0).click()
    shell.operator(1).click()
    shell.brush((20, 20), (60, 40))
    assert not shell.mask.mask_layers[0].visible and shell.mask.mask_layers[1].combine_mode == "AND"
    assert shell.mask.mask_layers[1].data.sum() > gap.sum() and shell.mask.undo_button.isEnabled()
    shell.window.show_processing_tab("calibration")
    shell.calibration.spin_x.setValue(104)
    shell.window.show_processing_tab("reduction")
    wait_until(lambda: shell.edit.changes.text() == tr(
        "notebook.edit_changed", parts=f"{tr('notebook.edit_calibration')}, {tr('notebook.edit_mask')}",
    ))
    shell.edit.revert_button.click()
    assert shell.layers() == layers and not shell.mask.undo_button.isEnabled()
    np.testing.assert_array_equal(shell.window.mask, masked)
    assert geometry_values(shell.window.calibration)["beam_x"] == shell.calibration.spin_x.value() == 100
    assert shell.edit.isVisible() and shell.edit.changed() == []
    # Closing abandons the Waterfall: the tabs are as they were and nothing was added.
    bins.setValue(usual * 2)
    shell.eye(0).click()
    shell.brush((20, 200), (60, 220))
    assert shell.edit.changed() == ["mask", "recipe"]
    shell.edit.leave()
    assert not shell.edit.isVisible() and not shell.document.objects
    assert bins.value() == usual and shell.layers() == layers
    np.testing.assert_array_equal(shell.window.mask, masked)

    shell.window.new_waterfall()
    assert shell.window.tab_widget.currentWidget() is shell.reduction
    first = shell.calculate()
    np.testing.assert_array_equal(first.mask, masked)
    assert first.provenance["calibration"]["beam_x"] == 100

    # A curve's own look, set in the legend, is a later version of the figure; the one before it is kept as it was.
    notebook.bridge.setCurveStyle(first.id, 1, "line_width", "3")
    assert not first.state.curve_styles and shell.figure().state.curve_styles[1].line_width == 3
    first = shell.figure()

    # What the tabs show while no figure is being edited.
    shell.mask.set_layers([])
    shell.window.show_processing_tab("calibration")
    shell.calibration.spin_x.setValue(90)
    shell.calibration.calibrate_and_update_status()
    browsing = shell.calibration.get_session_state()
    shared = shell.window.calibration

    # The figure's own Edit analysis link in the document.
    shell.window._show_notebook()
    notebook.page.runJavaScript("document.querySelector('[data-plot-action=\"analysis\"]').click()")
    wait_until(shell.edit.isVisible)
    assert shell.edit.title.text() == first.title and shell.window.tab_widget.currentWidget() is shell.reduction
    assert shell.edit.count.text() == tr("notebook.edit_images", count=3)
    # Switching the app's theme restyles every widget, the strip included.
    shell.window._toggle_dark_light_theme()
    shell.window._toggle_dark_light_theme()
    assert shell.edit.isVisible()
    assert shell.window.calibration is not shared and shell.window.calibration.x0 == 100
    assert shell.calibration.get_session_state() == {
        key: first.provenance["calibration"][key] for key in browsing
    }
    assert [layer.data.tolist() for layer in shell.mask.mask_layers] == [masked.tolist()]
    assert shell.edit.changed() == [] and not shell.edit.revert_button.isVisible()

    shell.window.show_processing_tab("calibration")
    shell.calibration.spin_x.setValue(104)
    shell.calibration.calibrate_and_update_status()
    calibration_changed = tr("notebook.edit_changed", parts=tr("notebook.edit_calibration"))
    assert shell.edit.changes.text() == calibration_changed and shell.edit.revert_button.isVisible()
    second = shell.calculate()
    assert second.id != first.id and second.title == first.title
    assert second.provenance["calibration"]["beam_x"] == 104
    assert [item.id for item in shell.shown()] == [second.id]
    assert not np.array_equal(second.curves[0].y, first.curves[0].y)
    assert second.state.curve_styles[1].line_width == 3
    assert not shell.edit.changes.text()

    # Undo shows the earlier figure while the tabs still hold the newer calibration: the strip says so.
    shell.undo()
    wait_until(lambda: [item.id for item in shell.shown()] == [first.id])
    assert shell.edit.shown_figure() is first
    wait_until(lambda: shell.edit.changes.text() == calibration_changed)
    shell.redo()
    wait_until(lambda: [item.id for item in shell.shown()] == [second.id] and not shell.edit.changes.text())
    shell.undo()
    wait_until(lambda: shell.edit.changes.text() == calibration_changed)
    # Revert shows the figure's own analysis again.
    shell.edit.revert_button.click()
    assert geometry_values(shell.window.calibration)["beam_x"] == 100
    assert shell.edit.isVisible() and not shell.edit.changes.text()
    shell.brush((20, 20), (60, 40))
    shell.window.show_processing_tab("reduction")
    bins.setValue(usual * 2)
    assert shell.edit.changes.text() == tr(
        "notebook.edit_changed", parts=f"{tr('notebook.edit_mask')}, {tr('notebook.edit_recipe')}",
    )
    shell.edit.revert_button.click()
    assert bins.value() == usual and [layer.data.tolist() for layer in shell.mask.mask_layers] == [masked.tolist()]
    assert shell.edit.changed() == []

    # Closing abandons the operation: the tabs are back where they were.
    shell.eye(0).click()
    shell.edit.leave()
    assert not shell.edit.isVisible()
    assert geometry_values(shell.window.calibration) == geometry_values(shared)
    assert shell.calibration.get_session_state() == browsing and not shell.mask.mask_layers

    notebook.document.path = tmp_path / "notebook.md"
    assert notebook.save()
    saved = load_notebook(notebook.document.path)
    assert list(saved.objects) == [first.id]
    kept = saved.objects[first.id]
    assert kept.title == first.title and list(kept.sources) == shell.paths
    assert kept.provenance["calibration"] == first.provenance["calibration"]
    np.testing.assert_array_equal(kept.mask, masked)
    for curve, original in zip(kept.curves, first.curves):
        np.testing.assert_array_equal(curve.x, original.x)
        np.testing.assert_array_equal(curve.y, original.y)

    # The reopened figure still knows its analysis: calculating it again gives the same curves.
    shell.window.edit_figure(first.id)
    assert notebook.open_document(notebook.document.path)
    assert not shell.edit.isVisible()
    wait_until(lambda: notebook.editor_ready and [item.id for item in shell.shown()] == [first.id])
    shell.window.edit_figure(first.id)
    assert geometry_values(shell.window.calibration)["beam_x"] == 100
    again = shell.calculate()
    assert len(again.curves) == len(first.curves)
    for curve, original in zip(again.curves, first.curves):
        np.testing.assert_allclose(curve.x, original.x, rtol=1e-12)
        np.testing.assert_allclose(curve.y, original.y, rtol=1e-12, equal_nan=True)


def test_failed_images_are_shown_and_a_saved_notebook_stands_without_its_raw_images(shell, tmp_path):
    notebook = shell.results.notebook
    shell.window.new_waterfall()
    first = shell.calculate()
    shell.window.edit_figure(first.id)

    # The figure was made without a mask; one drawn in Mask Editing now belongs to its analysis.
    shell.window.show_processing_tab("mask_editing")
    shell.mask._add_empty_layer()
    shell.brush((20, 20), (60, 40))
    assert shell.edit.changes.text() == tr("notebook.edit_changed", parts=tr("notebook.edit_mask"))
    shell.edit.revert_button.click()
    assert not shell.mask.mask_layers and not shell.edit.changes.text()

    # A q range with no data in it leaves no curve at all: the figure in the text stays as it is.
    crop = shell.reduction._operation_param_widgets["circular_average"]
    crop["auto_crop"].setChecked(False)
    crop["q_min"].setValue(50)
    crop["q_max"].setValue(60)
    shell.edit.action.click()
    wait_until(lambda: shell.edit.worker is None)
    assert shell.edit.status.text() == "The q limits leave no points of this curve."
    assert shell.edit.shown_figure() is first and list(shell.document.objects) == [first.id]
    shell.edit.revert_button.click()
    assert crop["auto_crop"].isChecked() and not shell.edit.status.text()

    # One image is gone: the update keeps the curves that can be calculated and says which image failed, and why.
    Path(shell.paths[0]).unlink()
    shell.edit.action.click()
    wait_until(lambda: shell.edit.worker is None and shell.edit.shown_figure() is not first)
    partial = shell.edit.shown_figure()
    assert partial is not first and [curve.x is None for curve in partial.curves] == [True, False, False]
    reason = partial.curves[0].error
    assert reason == "file not found"
    assert shell.edit.count.text() == f"{tr('notebook.edit_images', count=3)} · {tr('notebook.edit_failed', count=1)}"
    assert not shell.edit.status.text()
    for curve, original in zip(partial.curves[1:], first.curves[1:]):
        same_curve(curve, original)
    outcome = tr("notebook.curve_outcome", count=2, failed=1)
    card = f".plot-card[data-object-id='{partial.id}']"
    wait_until(lambda: shell.page_text(f"{card} .plot-count") == outcome)
    # The legend keeps the failed image in its place, with the reason under its name.
    assert shell.page_text(f"{card} .legend-entry.failed .legend-name") == Path(shell.paths[0]).name
    assert shell.page_text(f"{card} .legend-entry.failed .legend-reason") == reason
    assert shell.page_text(f"{card} .legend-entry:not(.failed) .legend-name") == Path(shell.paths[1]).name

    # No image can be read any more: nothing is calculated and the figure stays.
    for path in shell.paths[1:]:
        Path(path).unlink()
    unreadable = f"{Path(shell.paths[0]).name}: {reason}"
    shell.edit.action.click()
    assert shell.edit.worker is None and shell.edit.status.text() == unreadable
    assert shell.edit.shown_figure() is partial and len(shell.document.objects) == 2
    shell.edit.leave()

    # The document and its assets move together; the saved figure needs neither its old place nor the raw images.
    book = tmp_path / "book"
    book.mkdir()
    notebook.document.path = book / "notebook.md"
    assert notebook.save()
    moved = shutil.move(str(book), str(tmp_path / "elsewhere"))
    text = (Path(moved) / "notebook.md").read_text(encoding="utf-8")
    assert "](notebook.assets/" in text and tmp_path.name not in text
    assert notebook.open_document(Path(moved) / "notebook.md")
    wait_until(lambda: notebook.editor_ready and [item.id for item in shell.shown()] == [partial.id])
    reopened = shell.document.objects[partial.id]
    assert reopened is not partial and reopened.curves[0].x is None and reopened.curves[0].error == reason
    for curve, original in zip(reopened.curves[1:], partial.curves[1:]):
        np.testing.assert_array_equal(curve.x, original.x)
        np.testing.assert_array_equal(curve.y, original.y)
    wait_until(lambda: shell.page_text(f"{card} .plot-count") == outcome)
    # Its analysis can still be shown; with no raw image an update changes nothing.
    shell.window.edit_figure(partial.id)
    assert geometry_values(shell.window.calibration)["beam_x"] == 100 and shell.edit.changed() == []
    shell.edit.action.click()
    assert shell.edit.status.text() == unreadable and list(shell.document.objects) == [partial.id]


def test_a_reopened_figure_is_edited_with_no_image_on_screen_and_closing_waits_for_its_calculation(
    start, shell, tmp_path, monkeypatch,
):
    shell.window.new_waterfall()
    first = shell.calculate()
    shell.results.notebook.document.path = tmp_path / "notebook.md"
    assert shell.results.notebook.save()
    shell.window.close()

    # Another day: the notebook is opened before any image is.
    shell = start()
    notebook = shell.results.notebook
    assert shell.window.image_data is None and shell.window.calibration is None
    assert notebook.open_document(tmp_path / "notebook.md")
    wait_until(lambda: notebook.editor_ready and [item.id for item in shell.shown()] == [first.id])
    shell.window.edit_figure(first.id)
    shell.window.show_processing_tab("calibration")
    assert shell.edit.changed() == []
    # A number typed in Calibration reaches the figure's analysis after the tab's short delay.
    shell.calibration.spin_x.setValue(104)
    wait_until(lambda: shell.edit.changes.text() == tr("notebook.edit_changed", parts=tr("notebook.edit_calibration")))
    second = shell.calculate()
    assert second.provenance["calibration"]["beam_x"] == 104 and not shell.edit.changes.text()
    assert not np.array_equal(second.curves[0].y, first.curves[0].y)

    # A calculation that takes long, as with images on a slow disk, and can no longer be stopped.
    reading, release = threading.Event(), threading.Event()

    def slow(request, *, cancelled, on_curve):
        reading.set()
        release.wait(60)
        return run_waterfall(request, on_curve=on_curve)

    run_waterfall = figure_edit.run_waterfall
    monkeypatch.setattr(figure_edit, "run_waterfall", slow)
    shell.edit.action.click()
    wait_until(reading.is_set)
    assert shell.edit.action.text() == tr("results.cancel")
    # Cancel leaves the operation open; a second calculation is started and the strip is closed during it.
    shell.edit.action.click()
    assert shell.edit.worker is None and shell.edit.action.text() == tr("notebook.edit_update")
    reading.clear()
    shell.edit.action.click()
    wait_until(reading.is_set)
    shell.edit.leave()
    assert shell.window.calibration is None

    def running():
        return [worker for worker in QApplication.instance().findChildren(figure_edit.Calculation) if worker.isRunning()]

    assert len(running()) == 2
    # The application stays, and goes on answering, until both have ended; their figures arrive too late to be placed.
    assert not shell.window.close() and shell.window.isVisible()
    QTest.qWait(200)
    assert shell.window.isVisible()
    release.set()
    wait_until(lambda: not shell.window.isVisible())
    assert not running()
    assert list(shell.document.objects) == [first.id, second.id]
