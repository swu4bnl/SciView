"""The Notebook tab: the document editor and the requests its figures send to the scientific tabs."""

from __future__ import annotations

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from sciview.core.notebook import CurveFigure, ImageFigure, ScientificObject
from sciview.interfaces.stable_qt.widgets.notebook_editor import NotebookEditor
from sciview.interfaces.text import tr
from sciview.processing.notebook_results import refresh_image_figure
from sciview.processing.waterfall import WaterfallInputError, failure_reason, load_waterfall_image


class ResultsTab(QWidget):
    def __init__(self, parent_app):
        super().__init__()
        self.parent_app = parent_app
        self._closing = False
        self._restore_notebook_path: str | None = None
        self._issue_destination = "reduction"

        layout = QVBoxLayout(self)
        self.issue_container = QWidget()
        issue_row = QHBoxLayout(self.issue_container)
        issue_row.setContentsMargins(0, 0, 0, 0)
        self.issue_label = QLabel()
        issue_row.addWidget(self.issue_label, 1)
        self.fix_button = QPushButton()
        self.fix_button.hide()
        self.fix_button.clicked.connect(lambda: self.parent_app.show_processing_tab(self._issue_destination))
        issue_row.addWidget(self.fix_button)
        self.issue_container.hide()
        layout.addWidget(self.issue_container)

        self.notebook = NotebookEditor(parent_app)
        self.notebook.ready.connect(lambda: QTimer.singleShot(0, self._notebook_ready))
        self.notebook.insert_waterfall_requested.connect(lambda: parent_app.new_waterfall(choose_images=True))
        self.notebook.update_requested.connect(self.update_figure)
        self.notebook.edit_analysis_requested.connect(parent_app.edit_figure)
        self.notebook.document_replaced.connect(self._document_replaced)
        self.notebook.text_changed.connect(parent_app.figure_edit.refresh)
        self.notebook.add_sources_requested.connect(parent_app.add_figure_sources)
        layout.addWidget(self.notebook, 1)

    # -- figures -----------------------------------------------------------------------------

    def add_scientific_object(self, scientific_object: ScientificObject, *, after: str | None = None) -> None:
        """Insert a result produced elsewhere; the notebook numbers it like its own figures."""
        scientific_object.title = tr(
            "notebook.figure_number", name=scientific_object.title,
            number=self.notebook.document.figure_count() + 1,
        )
        self.notebook.add_object(scientific_object, after=after)

    def update_figure(self, key: str):
        """Recalculate a map from Transform; a curve figure is recalculated from the scientific tabs."""
        if self._closing:
            return
        plot = self.notebook.document.objects.get(key)
        if isinstance(plot, CurveFigure):
            self.parent_app.edit_figure(key)
        elif isinstance(plot, ImageFigure):
            self._update_image_figure(key, plot)
        else:
            self.notebook._error(tr("notebook.missing_object"))

    def _update_image_figure(self, key: str, plot: ImageFigure):
        try:
            transform_tab = self.parent_app.processing_tab("transform")
            image = load_waterfall_image(plot.sources[0])
            request = transform_tab.build_transform_request(image, plot.sources[0])
            if request is None:
                raise WaterfallInputError("A calibration is required to update this map.", "calibration")
            refresh_image_figure(plot, request, transform_tab.backend.run(request))
        except WaterfallInputError as exc:
            self._issue_destination = exc.destination
            self._set_issue_message(tr("results.attention", error=str(exc)))
            self.fix_button.setText(tr(f"results.open.{exc.destination}"))
            self.fix_button.show()
            return
        except Exception as exc:
            reason = failure_reason(exc)
            self.parent_app.report_error(tr("results.failed", error=reason), exc)
            self._set_issue_message(tr("results.failed", error=reason))
            return
        self._set_issue_message("")
        self.notebook.set_stale(key, False)
        self.notebook.set_dirty()
        self.notebook.update_objects()

    def _set_issue_message(self, message: str):
        # The fix action belongs to one input issue; it is shown again after this for the next one.
        self.fix_button.hide()
        self.issue_label.setText(message)
        self.issue_container.setVisible(bool(message))

    @staticmethod
    def _figure_affected(plot: ScientificObject, kind: str) -> bool:
        """Only maps follow the tabs; a curve figure keeps its meaning until its own Update."""
        if not isinstance(plot, ImageFigure) or kind == "reduction":
            return False
        if kind == "transform":
            return True
        source = plot.provenance.get("mask_source" if kind == "mask_editing" else "calibration_source")
        return source in {"From mask tab", "From calibration tab"}

    def mark_settings_changed(self, kind: str):
        for key, plot in self.notebook.document.objects.items():
            if self._figure_affected(plot, kind):
                self.notebook.set_stale(key, True)

    # -- the document ------------------------------------------------------------------------

    def _notebook_ready(self):
        if self._restore_notebook_path:
            path, self._restore_notebook_path = self._restore_notebook_path, None
            self.notebook.open_document(path)

    def _document_replaced(self):
        self._set_issue_message("")
        self.parent_app.figure_edit.refresh()

    def get_session_state(self) -> dict:
        path = self.notebook.document.path
        return {"notebook_path": str(path)} if path else {}

    def restore_session_state(self, state: dict):
        path = state.get("notebook_path")
        if not isinstance(path, str) or not path:
            return
        if self.notebook.editor_ready:
            self.notebook.open_document(path)
        else:
            self._restore_notebook_path = path

    def refresh_theme(self):
        self.notebook.refresh_theme()

    def closeEvent(self, event):
        self._closing = True
        self.notebook.stop_additions()
        super().closeEvent(event)

    def confirm_close(self) -> bool:
        return self._closing or self.notebook.confirm_discard()
