"""The strip that says which Notebook figure the scientific tabs are working on.

Calibration, Mask Editing and Reduction are the editor of a figure's analysis. Entering a
figure shows its calibration, mask and recipe in those tabs; Update figure calculates with
what they show now; Close abandons the operation and puts back what they showed before.
A new Waterfall is the same operation on a figure that does not exist yet: its images are
the ones selected in Image Browser, so the strip keeps no list of its own.

Adding sources to a figure is the third operation. The images are selected in Image Browser
too, and are calculated the way the figure records it was calculated: the tabs are not asked,
and nothing in them changes.

The strip names what the tabs show differently from the figure in the text - calibration,
mask or recipe - and Revert takes those changes back without ending the operation.
"""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import replace
import logging

import numpy as np
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton

from sciview.core.notebook import CurveFigure, PlotState
from sciview.interfaces.stable_qt.widgets.calculation import Calculation
from sciview.interfaces.text import tr
from sciview.interfaces.theme.app_style import apply_banner_button_style, apply_banner_style
from sciview.masking.layers import MaskLayer
from sciview.processing.notebook_results import reduction_figure
from sciview.processing.provenance import calibration_from_geometry, recorded_analysis
from sciview.processing.reduction import ReductionBackend, effective_bins_relative
from sciview.processing.waterfall import (
    default_spacing, failure_reason, load_waterfall_image, notebook_waterfall, run_waterfall,
    snapshot_waterfall,
)

logger = logging.getLogger(__name__)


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


def readable_image(paths: tuple[str, ...]) -> tuple[np.ndarray, str]:
    """The first of the images that can be read, with its path: its size is the detector's.

    An image that cannot be read becomes a failed curve of the figure, not the end of the calculation.
    """
    unreadable = None
    for path in paths:
        try:
            return np.asarray(load_waterfall_image(path)), path
        except Exception as exc:
            logger.info("Image %s cannot be read: %s", path, exc)
            unreadable = unreadable or exc
    raise unreadable


def own_calibration(calibration):
    """A calibration with the same numbers that shares nothing with the one the tabs go on changing."""
    twin = copy(calibration)
    # The maps are large and are calculated again when they are needed.
    twin.clear_maps()
    return deepcopy(twin)


def changed_parts(now: dict, then: dict) -> list[str]:
    """Which of calibration, mask and recipe differ between two ``ReductionTab.analysis`` values."""
    same_mask = (
        now["mask"] is then["mask"] if now["mask"] is None or then["mask"] is None
        else np.array_equal(now["mask"], then["mask"])
    )
    return [
        part for part, same in (
            ("calibration", now["calibration"] == then["calibration"]),
            ("mask", same_mask),
            ("recipe", now["recipe"] == then["recipe"]),
        ) if not same
    ]


class FigureEdit(QFrame):
    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        self.editing = False
        # The figure being worked on, by the id it was entered with. The document knows its versions and
        # which of them the text shows: the legend, Update, Undo and Redo all change that.
        self.figure_id: str | None = None
        # The operation is about which images the figure has; its analysis is not shown in the tabs.
        self.adding = False
        # What the tabs showed before the operation, kept apart from what they go on editing; Close puts it back.
        self.before: dict | None = None
        # What the tabs show for an analysis a version of the figure records, by ``recorded_analysis``;
        # None is a Waterfall not made yet. Versions that differ only in their legend share one entry.
        self.made_with: dict[str | None, dict] = {}
        self.document = None
        self.worker: Calculation | None = None
        # The analysis the running calculation was started with.
        self._calculating: dict | None = None
        self._done = self._total = 0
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
        row.addSpacing(10)
        self.changes = QLabel()
        row.addWidget(self.changes)
        row.addStretch(1)
        self.status = QLabel()
        row.addWidget(self.status)
        self.action = self._button(row, self.apply, main=True)
        self.revert_button = self._button(row, self.revert, tr("notebook.edit_revert"))
        self.close_button = self._button(row, self.leave, tr("notebook.edit_close"))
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
        if self.document is not self.notebook.document or self.figure_id is None:
            return None
        return self.document.current(self.figure_id)

    @property
    def paths(self) -> tuple[str, ...]:
        """The figure's images. A Waterfall not made yet is of the images selected in Image Browser now."""
        plot = self.shown_figure()
        if plot is not None:
            return tuple(plot.sources)
        return tuple(dict.fromkeys(self.tab("image_browser").session_manager.collection.selected_paths))

    def source_changes(self) -> tuple[list[str], list[str]]:
        """What the checkboxes in Image Browser ask of the figure: the images to add, in the order
        Image Browser lists them folder by folder, and its own files to take out."""
        selected = self.tab("image_browser").session_manager.collection.selected_paths
        return self.notebook.source_changes(self.shown_figure().id, selected)

    def _choosing(self) -> bool:
        """A new Waterfall while Image Browser is on screen: the step where its images are selected."""
        return self.figure_id is None and self.shell.tab_widget.currentWidget() is self.tab("image_browser")

    def changed(self) -> list[str]:
        """Which of calibration, mask and recipe the tabs show differently from the figure in the text.

        For a Waterfall not made yet the comparison is with what the tabs showed before it was started.
        """
        plot = self.shown_figure()
        made = self.made_with.get(recorded_analysis(plot.provenance) if plot is not None else None)
        if made is None:
            # Undo went back to a version calculated before this operation, with an analysis the tabs
            # never showed here: any part may differ, and Revert shows that version's own.
            return ["calibration", "mask", "recipe"]
        return changed_parts(self.tab("reduction").analysis(), made)

    # -- entering and leaving ------------------------------------------------------------

    def _start(self, figure: str | None):
        self.leave()
        calibration = self.shell.calibration
        self.before = {
            "calibration": own_calibration(calibration) if calibration is not None else None,
            "fields": self.tab("calibration").get_session_state(),
            "layers": [layer.copy() for layer in self.tab("mask_editing").mask_layers],
            "reduction": self.tab("reduction").settings(),
        }
        self.document, self.figure_id = self.notebook.document, figure

    def begin(self, key: str):
        """Show one figure's calibration, mask and recipe in the scientific tabs."""
        plot = self.notebook.document.objects.get(key)
        if not isinstance(plot, CurveFigure):
            return
        self._start(key)
        self._load(plot)
        self.editing = True
        self.refresh()
        self.shell.show_processing_tab("reduction")

    def begin_new(self, choose_images: bool = False):
        """Set up a Waterfall of the images selected in Image Browser; nothing is added until it is calculated.

        ``choose_images`` starts in Image Browser, for a request that did not come from a selection.
        """
        self._start(None)
        self.made_with[None] = self.tab("reduction").analysis()
        self.editing = True
        self.shell.show_processing_tab("image_browser" if choose_images or not self.paths else "reduction")
        self.refresh()

    def begin_add(self, key: str):
        """Check in Image Browser the images one figure is to have; the tabs keep what they show."""
        if not isinstance(self.notebook.document.objects.get(key), CurveFigure):
            return
        self.leave()
        self.document, self.figure_id = self.notebook.document, key
        self.adding = self.editing = True
        self.shell.show_processing_tab("image_browser")
        # The figure's files are the ones checked: what was selected before is not taken as meant for it.
        self.refresh()

    def _load(self, plot: CurveFigure):
        geometry, shape = plot.provenance.get("calibration"), plot.provenance.get("shape")
        layers = [MaskLayer(np.array(plot.mask, dtype=bool), plot.title)] if plot.mask is not None else []
        with self.shell.one_redraw():
            if geometry and shape:
                self.shell.use_calibration(calibration_from_geometry(geometry, tuple(shape)))
            self.tab("mask_editing").set_layers(layers)
            # The figure's analysis is what Calibration and Mask Editing show: a mask drawn there is the figure's mask.
            self.tab("reduction").restore_settings({
                "calibration_source": "From calibration tab", "mask_source": "From mask tab",
                "recipe": figure_recipe(plot),
            })
        # The tabs now show this version's analysis.
        self.made_with[recorded_analysis(plot.provenance)] = self.tab("reduction").analysis()

    def _restore(self):
        with self.shell.one_redraw():
            # Each time as a copy: after Revert the tabs go on editing what they were given.
            if self.before["calibration"] is not None:
                self.shell.use_calibration(own_calibration(self.before["calibration"]))
            else:
                self.shell.publish_shared_calibration(None)
            self.tab("calibration").show_values(self.before["fields"])
            self.tab("mask_editing").set_layers([layer.copy() for layer in self.before["layers"]])
            self.tab("reduction").restore_settings(self.before["reduction"])

    def revert(self):
        """Take back the changes made in the tabs; the operation goes on.

        A figure's own settings are shown again; a Waterfall not made yet returns to what
        the tabs showed before it was started.
        """
        plot = self.shown_figure()
        if plot is not None:
            self._load(plot)
        else:
            self._restore()
        self.status.clear()
        self.refresh()

    def leave(self):
        """Abandon the operation: the tabs return to what they showed before it, and nothing is added."""
        if self.editing:
            # Over before the tabs are put back: they report each change, and the strip no longer follows them.
            self.editing = False
            self._stop()
            if self.before is not None:
                self._restore()
            self._end()

    def _end(self):
        self.editing, self.before, self.document, self.figure_id = False, None, None, None
        self.adding = False
        self.tab("image_browser").keep_selection(False)
        self.made_with.clear()
        self.status.clear()
        self.changes.clear()
        self.hide()

    def _stop(self):
        if self.worker is not None:
            self.worker.cancel()
            self.worker = None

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
        if self.adding:
            figure, (added, removed) = self.shown_figure().id, self.source_changes()
            self._end()
            # The figure's legend reports the calculation and can stop it.
            self.notebook.change_sources(figure, added, removed)
            self.shell._show_notebook()
            return
        paths = self.paths
        self.status.clear()
        try:
            reduction = self.tab("reduction")
            analysis = reduction.analysis()
            template = reduction.analysis_request(*readable_image(paths))
            stopped = tr("results.cancel")
            if len(paths) == 1:
                # One file is the Reduction result itself; line cuts are calculated this way too.
                title = tr(f"reduction.operation.{template.operation}")

                def job(_cancelled, _step):
                    return reduction_figure(template, ReductionBackend().run(template), title=title)
            else:
                request, title = snapshot_waterfall(paths, template), tr("results.waterfall")

                def job(cancelled, step):
                    run = run_waterfall(request, cancelled=cancelled, on_curve=step)
                    # A run that was stopped or gave no curve leaves the figure in the text as it is.
                    if run.cancelled or not any(curve.result is not None for curve in run.curves):
                        raise ValueError(next((curve.error for curve in run.curves if curve.error), stopped))
                    return notebook_waterfall(run, PlotState(), title)
        except Exception as exc:
            logger.exception("The figure could not be calculated")
            self.status.setText(failure_reason(exc))
            return
        worker = Calculation(job)
        self.worker, self._calculating, self._done, self._total = worker, analysis, 0, len(paths)
        worker.step.connect(self._progress)
        worker.completed.connect(self._completed)
        worker.failed.connect(self._failed)
        worker.start()
        self.refresh()

    def _progress(self, _curve):
        if self.sender() is self.worker:
            self._done += 1
            self.status.setText(f"{self._done} / {self._total}")

    def _failed(self, reason):
        if self.sender() is self.worker:
            self.worker = None
            self.refresh()
            self.status.setText(reason)

    def _completed(self, calculated: CurveFigure):
        if self.sender() is not self.worker:
            return
        self.worker = None
        self.status.clear()
        try:
            self._place(calculated, self._calculating)
        except Exception as exc:
            logger.exception("The calculated figure could not be shown")
            self.status.setText(failure_reason(exc))
        self.refresh()

    def _place(self, calculated: CurveFigure, analysis: dict):
        """Put the calculation in the document: in place of the figure, or as a new one."""
        if self.document is not self.notebook.document:
            self.leave()
            return
        current = self.shown_figure()
        if current is None:
            if len(calculated.curves) > 1:
                calculated.state.spacing = default_spacing(calculated)
            self.shell.add_to_notebook(calculated)
            # The Waterfall is made: the operation ends and the tabs keep the settings that made it.
            self._end()
            return
        if list(calculated.sources) != list(dict.fromkeys(current.sources)):
            # The legend changed the figure's files meanwhile: this calculation is of an earlier list.
            self.status.setText(tr("notebook.edit_files_changed"))
            return
        _keep_presentation(calculated, current)
        self.made_with[recorded_analysis(calculated.provenance)] = analysis
        self.notebook.replace_object(current.id, calculated)
        self.shell._show_notebook()

    # -- what the strip shows ----------------------------------------------------------------

    def refresh(self):
        if not self.editing:
            return
        if self.document is not self.notebook.document or (
            self.figure_id is not None and not self.document.in_text(self.figure_id)
        ):
            # Another document, or the figure was taken out of the text: the operation has nothing to act on.
            self.leave()
            return
        plot = self.shown_figure()
        browser = self.tab("image_browser")
        self.close_button.setText(tr("results.cancel" if self.adding else "notebook.edit_close"))
        if self.adding:
            browser.keep_selection(True, plot.sources)
            added, removed = self.source_changes()
            self.title.setText(plot.title)
            # What confirming would do. The figure's files are the checked rows, and may be none.
            counts = [
                tr(f"notebook.edit_one_to_{verb}") if len(paths) == 1 else tr(f"notebook.edit_to_{verb}", count=len(paths))
                for verb, paths in (("add", added), ("remove", removed)) if paths
            ]
            self.count.setText(" · ".join(counts) or tr("notebook.edit_select_to_add"))
            self.changes.clear()
            self.action.setText(tr("notebook.edit_update_sources" if removed else "notebook.edit_add_to_figure"))
            self.action.setEnabled(bool(counts))
            self.revert_button.hide()
            self.show()
            return
        browser.keep_selection(plot is None)
        running = self.worker is not None
        count = len(self.paths)
        changed = self.changed()
        self.title.setText(plot.title if plot is not None else tr("results.waterfall"))
        images = (
            tr("notebook.edit_select_images") if not count
            else tr("notebook.edit_one_image") if count == 1
            else tr("notebook.edit_images", count=count)
        )
        # Images of the figure in the text that gave no curve; the figure itself says which and why.
        failed = sum(curve.x is None for curve in plot.curves) if plot is not None else 0
        self.count.setText(f"{images} · {tr('notebook.edit_failed', count=failed)}" if failed else images)
        self.changes.setText(tr(
            "notebook.edit_changed", parts=", ".join(tr(f"notebook.edit_{part}") for part in changed),
        ) if changed else "")
        self.action.setText(
            tr("results.cancel") if running
            else tr("notebook.edit_update") if self.figure_id is not None
            else tr("notebook.edit_next") if self._choosing()
            else tr("notebook.edit_add")
        )
        self.action.setEnabled(running or bool(count))
        self.revert_button.setVisible(bool(changed) and not running)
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
