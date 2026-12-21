"""The strip that says which Notebook figure the scientific tabs are working on.

Calibration, Mask Editing and Reduction are the editor of a figure's analysis. Entering a
figure shows its calibration, mask and recipe in those tabs; Update figure calculates with
what they show now; Close abandons the operation and puts back what they showed before.
A new Waterfall is the same operation on a figure that does not exist yet: its images are
the ones selected in Image Browser, so the strip keeps no list of its own.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import logging
from threading import Event
from uuid import uuid4

import numpy as np
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton

from sciview.core.notebook import CurveFigure, PlotState
from sciview.interfaces.text import tr
from sciview.interfaces.theme.app_style import apply_banner_button_style, apply_banner_style
from sciview.masking.layers import MaskLayer
from sciview.processing.notebook_results import reduction_figure
from sciview.processing.provenance import calibration_from_geometry
from sciview.processing.reduction import effective_bins_relative
from sciview.processing.waterfall import (
    WaterfallRequest, failure_reason, load_waterfall_image, notebook_waterfall, notebook_waterfall_run,
    run_waterfall, snapshot_waterfall,
)

logger = logging.getLogger(__name__)


class WaterfallWorker(QThread):
    curve_ready = pyqtSignal(object)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, request: WaterfallRequest):
        super().__init__(QApplication.instance())
        self.request = request
        self._cancel = Event()
        self.setObjectName("waterfall-processing")
        self.finished.connect(self.deleteLater)

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            result = run_waterfall(self.request, cancelled=self._cancel.is_set, on_curve=self.curve_ready.emit)
        except Exception as exc:
            logger.exception("Waterfall job failed")
            self.failed.emit(failure_reason(exc))
        else:
            self.completed.emit(result)


def figure_recipe(plot: CurveFigure) -> dict:
    """A figure's recorded parameters in the recipe form the Reduction controls read."""
    recorded = plot.provenance.get("parameters") or {}
    recipe = {
        "operation": recorded.get("operation"),
        "q_min": recorded.get("q_min"), "q_max": recorded.get("q_max"),
        "angle_start": recorded.get("angle_start_deg"), "angle_end": recorded.get("angle_end_deg"),
        "chi0": recorded.get("line_chi0_deg"), "dq": recorded.get("line_dq"), "q0": recorded.get("line_value"),
    }
    if recorded.get("bins_relative") is not None or recorded.get("bins") is not None:
        recipe["bins_relative"] = effective_bins_relative(recorded.get("bins_relative"), recorded.get("bins") or 100)
    return recipe


class FigureEdit(QFrame):
    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        self.editing = False
        # Every id the figure has had, newest last: Undo in the document can bring an earlier one back.
        self.lineage: list[str] = []
        self.before: dict | None = None
        self.document = None
        self.worker: WaterfallWorker | None = None
        self._done = 0
        self.setObjectName("figure-edit")
        # The accent band says the strip is here for now and waits for a decision.
        apply_banner_style(self)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 5, 12, 5)
        self.title = QLabel()
        font = self.title.font()
        font.setBold(True)
        self.title.setFont(font)
        row.addWidget(self.title)
        row.addSpacing(10)
        self.count = QLabel()
        row.addWidget(self.count)
        row.addStretch(1)
        self.status = QLabel()
        row.addWidget(self.status)
        self.action = self._button(row, self.apply, main=True)
        self.revert_button = self._button(row, self.revert, tr("notebook.edit_revert"))
        self._button(row, self.leave, tr("notebook.edit_close"))
        self.hide()

    @staticmethod
    def _button(row, pressed, text="", *, main=False):
        button = QPushButton(text)
        apply_banner_button_style(button, action=main)
        button.clicked.connect(lambda: pressed())
        row.addWidget(button)
        return button

    def tab(self, key):
        return self.shell.processing_tab(key)

    @property
    def notebook(self):
        return self.tab("results").notebook

    def shown_figure(self) -> CurveFigure | None:
        """The version of the figure the text shows now; None while a new Waterfall is being set up."""
        if self.document is not self.notebook.document or not self.lineage:
            return None
        # The text arrives from the editor a moment after a change; until then the newest version stands.
        shown = [key for key in self.lineage if f"sciview:{key}" in self.document.markdown]
        return self.document.objects[(shown or self.lineage)[-1]]

    @property
    def paths(self) -> tuple[str, ...]:
        """The figure's images. A Waterfall not made yet is of the images selected in Image Browser now."""
        plot = self.shown_figure()
        if plot is not None:
            return tuple(plot.sources)
        return tuple(dict.fromkeys(self.tab("image_browser").session_manager.collection.selected_paths))

    def _choosing(self) -> bool:
        """A new Waterfall while Image Browser is on screen: the step where its images are selected."""
        return not self.lineage and self.shell.tab_widget.currentWidget() is self.tab("image_browser")

    # -- entering and leaving ------------------------------------------------------------

    def begin(self, key: str):
        """Show one figure's calibration, mask and recipe in the scientific tabs."""
        plot = self.notebook.document.objects.get(key)
        if not isinstance(plot, CurveFigure):
            return
        self.leave()
        self.before = {
            "calibration": self.shell.calibration,
            "fields": self.tab("calibration").get_session_state(),
            "layers": list(self.tab("mask_editing").mask_layers),
            "reduction": self.tab("reduction").settings(),
        }
        self.document, self.lineage = self.notebook.document, [key]
        self._load(plot)
        self.editing = True
        self.refresh()
        self.shell.show_processing_tab("reduction")

    def begin_new(self, choose_images: bool = False):
        """Set up a Waterfall of the images selected in Image Browser; nothing is added until it is calculated.

        ``choose_images`` starts in Image Browser, for a request that did not come from a selection.
        """
        self.leave()
        self.document, self.lineage, self.before = self.notebook.document, [], None
        self.editing = True
        self.shell.show_processing_tab("image_browser" if choose_images or not self.paths else "reduction")
        self.refresh()

    def _load(self, plot: CurveFigure):
        geometry, shape = plot.provenance.get("calibration"), plot.provenance.get("shape")
        layers = [MaskLayer(np.array(plot.mask, dtype=bool), plot.title)] if plot.mask is not None else []
        with self.shell.one_redraw():
            if geometry and shape:
                self.shell.use_calibration(calibration_from_geometry(geometry, tuple(shape)))
            self.tab("mask_editing").set_layers(layers)
            self.tab("reduction").restore_settings({
                "calibration_source": "From calibration tab",
                "mask_source": "From mask tab" if layers else "No mask",
                "recipe": figure_recipe(plot),
            })

    def revert(self):
        """Show the figure's own settings again, dropping the changes made since."""
        plot = self.shown_figure()
        if plot is not None:
            self._load(plot)
            self.refresh()

    def leave(self):
        """Abandon the operation: the tabs return to what they showed before it."""
        if not self.editing:
            return
        self._stop()
        if self.before is not None:
            with self.shell.one_redraw():
                if self.before["calibration"] is not None:
                    self.shell.use_calibration(self.before["calibration"])
                self.tab("calibration").show_values(self.before["fields"])
                self.tab("mask_editing").set_layers(self.before["layers"])
                self.tab("reduction").restore_settings(self.before["reduction"])
        self.editing, self.before, self.document, self.lineage = False, None, None, []
        self.status.clear()
        self.hide()

    def _stop(self):
        if self.worker is not None:
            self.worker.cancel()
            self.worker = None

    def selection_changed(self):
        """Image Browser's selection or the tab on screen changed."""
        if self.editing:
            self.refresh()

    # -- calculating -------------------------------------------------------------------------

    def apply(self):
        """The strip's main button: go on to Reduction, or calculate with what the tabs show now."""
        if self.worker is not None:
            self._stop()
            self.refresh()
            return
        if self._choosing():
            self.shell.show_processing_tab("reduction")
            return
        paths = self.paths
        self.status.clear()
        try:
            reduction = self.tab("reduction")
            image = np.asarray(load_waterfall_image(paths[0]))
            template = reduction.analysis_request(image, paths[0])
            if len(paths) == 1:
                # One file needs no worker; line cuts are calculated this way too.
                self._place(reduction_figure(
                    template, reduction.backend.run(template),
                    title=tr(f"reduction.operation.{template.operation}"),
                ))
                return
            worker = WaterfallWorker(snapshot_waterfall(paths, template))
        except Exception as exc:
            logger.exception("The figure could not be calculated")
            self.status.setText(failure_reason(exc))
            return
        self.worker, self._done = worker, 0
        worker.curve_ready.connect(self._progress)
        worker.completed.connect(self._completed)
        worker.failed.connect(self._failed)
        worker.start()
        self.refresh()

    def _progress(self, _curve):
        if self.sender() is self.worker:
            self._done += 1
            self.status.setText(f"{self._done} / {len(self.worker.request.paths)}")

    def _failed(self, reason):
        if self.sender() is self.worker:
            self.worker = None
            self.refresh()
            self.status.setText(reason)

    def _completed(self, run):
        if self.sender() is not self.worker:
            return
        self.worker = None
        self.status.clear()
        try:
            if run.cancelled or not any(curve.result is not None for curve in run.curves):
                reasons = [curve.error for curve in run.curves if curve.error]
                raise ValueError(reasons[0] if reasons else tr("results.cancel"))
            self._place(notebook_waterfall(run, PlotState(), tr("results.waterfall")))
        except Exception as exc:
            logger.exception("The calculated figure could not be shown")
            self.status.setText(failure_reason(exc))
        self.refresh()

    def _place(self, calculated: CurveFigure):
        """Put the calculation in the document: in place of the figure, or as a new one."""
        if self.document is not self.notebook.document:
            self.leave()
            return
        current = self.shown_figure()
        if current is None:
            if len(calculated.curves) > 1:
                calculated.state.spacing = self.tab("results")._spacing_for_run(notebook_waterfall_run(calculated))
            self.shell.add_to_notebook(calculated)
            self.leave()
            return
        _keep_presentation(calculated, current)
        calculated.id = uuid4().hex
        self.notebook.replace_object(self.lineage, calculated)
        self.lineage.append(calculated.id)
        self.shell._show_notebook()

    # -- what the strip shows ----------------------------------------------------------------

    def refresh(self):
        if not self.editing:
            return
        if self.document is not self.notebook.document:
            self.leave()
            return
        plot = self.shown_figure()
        running = self.worker is not None
        count = len(self.paths)
        self.title.setText(plot.title if plot is not None else tr("results.waterfall"))
        self.count.setText(
            tr("notebook.edit_select_images") if not count
            else tr("notebook.edit_one_image") if count == 1
            else tr("notebook.edit_images", count=count)
        )
        self.action.setText(
            tr("results.cancel") if running
            else tr("notebook.edit_update") if self.lineage
            else tr("notebook.edit_next") if self._choosing()
            else tr("notebook.edit_add")
        )
        self.action.setEnabled(running or bool(count))
        self.revert_button.setVisible(bool(self.lineage) and not running)
        self.show()


def _keep_presentation(calculated: CurveFigure, previous: CurveFigure) -> None:
    """A recalculated figure keeps its title, size and the look of each file that is still in it."""
    calculated.title = previous.title
    position = {source: index for index, source in enumerate(calculated.sources)}

    def follow(by_index: dict) -> dict:
        return {
            position[previous.sources[index]]: deepcopy(value) for index, value in by_index.items()
            if index < len(previous.sources) and previous.sources[index] in position
        }

    calculated.state = replace(
        deepcopy(previous.state), marks=[], selected_index=None,
        hidden_sources=[source for source in previous.state.hidden_sources if source in position],
        curve_styles=follow(previous.state.curve_styles),
    )
    same_axes = [(curve.x_label, curve.y_label) for curve in calculated.curves[:1]] == [
        (curve.x_label, curve.y_label) for curve in previous.curves[:1]
    ]
    calculated.figure = replace(
        deepcopy(previous.figure) if same_axes else calculated.figure,
        legend_names=follow(previous.figure.legend_names), show_legend=previous.figure.show_legend,
    )
    calculated.validate()
