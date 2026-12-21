"""A Notebook figure and the scientific tabs: the numbers agree, and a figure survives save and reopen.

These run the real tabs and the real reduction on small detector-like images.
"""
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

pytest.importorskip("SciAnalysis")

from sciview.data.notebook import load_notebook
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
    """The real window with the tabs a figure's analysis lives in."""

    def __init__(self, folder):
        from main import SciAnaApp
        from tabs.calibration_tab import CalibrationApp
        from tabs.image_browser_tab import ImageBrowserApp
        from tabs.mask_tab import MaskApp
        from tabs.reduction_tab import ReductionTab
        from tabs.results_tab import ResultsTab

        self.window = window = SciAnaApp()
        self.browser = ImageBrowserApp(window)
        self.browser.selection_changed.connect(window.figure_edit.selection_changed)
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
        self.paths = detector_images(folder)
        self.browser.folder_path_input.setText(str(folder))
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

    def calculate(self):
        """Press the strip's main button and wait for the figure to stand in the text."""
        known = set(self.document.objects)
        self.edit.action.click()
        wait_until(lambda: self.edit.worker is None and any(item.id not in known for item in self.shown()))
        assert not self.edit.status.text()
        return next(item for item in self.shown() if item.id not in known)

    def undo(self):
        self.results.notebook.page.runJavaScript(
            "(() => { const view = document.querySelector('.ProseMirror'); view.focus(); view.dispatchEvent("
            "new KeyboardEvent('keydown', {key: 'z', code: 'KeyZ', ctrlKey: true, bubbles: true, cancelable: true})); })()"
        )

    def preview(self):
        """What Reduction shows for the image on screen."""
        self.window.show_processing_tab("reduction")
        self.reduction.update_plot()
        wait_until(lambda: self.reduction._current_result is not None)
        return self.reduction._current_result


@pytest.fixture
def shell(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(["sciview-tests"])
    AppStyle.apply_bundled_fonts(app)
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Discard))
    folder = tmp_path / "images"
    folder.mkdir()
    shell = Shell(folder)
    yield shell
    shell.window.close()


def same_curve(curve, result):
    np.testing.assert_allclose(curve.x, result.x, rtol=1e-12)
    np.testing.assert_allclose(curve.y, result.y, rtol=1e-12, equal_nan=True)


def test_reduction_batch_and_a_notebook_figure_give_the_same_curves(shell, tmp_path):
    """Each curve of a Waterfall is what Reduction shows, and what Batch writes, for that file."""
    # Image Browser's own Waterfall button: the images are already selected, so Reduction is next.
    shell.window.show_processing_tab("image_browser")
    shell.browser.waterfall_button.click()
    assert shell.edit.isVisible() and shell.window.tab_widget.currentWidget() is shell.reduction
    assert shell.edit.action.text() == tr("notebook.edit_add")
    assert not shell.document.objects
    waterfall = shell.calculate()
    assert not shell.edit.isVisible()
    assert list(waterfall.sources) == shell.paths and len(waterfall.curves) == 3
    for path, curve in zip(shell.paths, waterfall.curves):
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

    # One image: a sector average added from Reduction, then recalculated from the strip.
    shell.reduction._operation_buttons["sector_average"].setChecked(True)
    shell.preview()
    shell.reduction.add_notebook_button.click()
    sector = next(item for item in shell.document.objects.values() if item is not waterfall)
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
    beamstop = np.zeros((240, 200), dtype=bool)
    beamstop[100:140, 80:120] = True
    shell.mask.set_layers([MaskLayer(beamstop, "Beamstop")])

    # The Notebook's Waterfall button starts in Image Browser; the Waterfall is of what is selected there.
    notebook = shell.results.notebook
    shell.window._show_notebook()
    notebook.page.runJavaScript("document.querySelector('[data-action=\"insert-waterfall\"]').click()")
    wait_until(shell.edit.isVisible)
    assert shell.window.tab_widget.currentWidget() is shell.browser
    assert shell.edit.action.text() == tr("notebook.edit_next")
    assert shell.edit.count.text() == tr("notebook.edit_images", count=3)
    shell.browser.folder_files_list.clearSelection()
    assert shell.edit.count.text() == tr("notebook.edit_select_images") and not shell.edit.action.isEnabled()
    shell.select(shell.paths[:2])
    assert shell.edit.count.text() == tr("notebook.edit_images", count=2)
    shell.select(shell.paths)
    shell.edit.action.click()
    assert shell.window.tab_widget.currentWidget() is shell.reduction
    assert shell.edit.action.text() == tr("notebook.edit_add") and not shell.document.objects
    first = shell.calculate()
    np.testing.assert_array_equal(first.mask, beamstop)
    assert first.provenance["calibration"]["beam_x"] == 100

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
    assert [layer.data.tolist() for layer in shell.mask.mask_layers] == [beamstop.tolist()]

    shell.window.show_processing_tab("calibration")
    shell.calibration.spin_x.setValue(104)
    shell.calibration.calibrate_and_update_status()
    second = shell.calculate()
    assert second.id != first.id and second.title == first.title
    assert second.provenance["calibration"]["beam_x"] == 104
    assert [item.id for item in shell.shown()] == [second.id]
    assert not np.array_equal(second.curves[0].y, first.curves[0].y)

    shell.undo()
    wait_until(lambda: [item.id for item in shell.shown()] == [first.id])
    assert shell.edit.shown_figure() is first

    # Closing abandons the operation: the tabs are back where they were.
    shell.edit.leave()
    assert not shell.edit.isVisible()
    assert shell.window.calibration is shared and shell.calibration.get_session_state() == browsing
    assert not shell.mask.mask_layers

    notebook.document.path = tmp_path / "notebook.md"
    assert notebook.save()
    saved = load_notebook(notebook.document.path)
    assert list(saved.objects) == [first.id]
    kept = saved.objects[first.id]
    assert kept.title == first.title and list(kept.sources) == shell.paths
    assert kept.provenance["calibration"] == first.provenance["calibration"]
    np.testing.assert_array_equal(kept.mask, beamstop)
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
