"""Offline Milkdown document editor and its deliberately small Qt bridge."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import asdict, dataclass, replace
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import numpy as np
from PyQt6.QtCore import QEventLoop, QObject, QTimer, QUrl, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import (
    QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QLabel, QMessageBox, QVBoxLayout, QWidget

from sciview.core.notebook import (
    IMAGE_COLORMAPS, CurveData, CurveFigure, CurveStyle, ImageFigure, Notebook, PlotState, ScientificObject,
    object_signature, source_name,
)
from sciview.data.notebook import load_notebook, save_notebook
from sciview.interfaces.stable_qt.widgets.calculation import Calculation
from sciview.interfaces.text import tr
from sciview.interfaces.theme.app_style import AppStyle
from sciview.processing.plot_rendering import curve_appearances, figure_preview_png
from sciview.processing.provenance import recorded_analysis
from sciview.processing.waterfall import (
    can_add_files, default_spacing, failure_reason, recorded_request, run_waterfall,
)
from sciview.session.session_cache import choose_path
from sciview.settings.plot_style import resolve_plot_style
from sciview.settings.viewer_config import SUPPORTED_IMAGE_SCALES, colormap_lut


EDITOR_ROOT = Path(__file__).resolve().parents[1] / "notebook" / "dist"
EDITOR_STRINGS = (
    "preview_failed", "image_failed", "resize", "edit_analysis",
    "placeholder", "plot_block", "scientific_group", "outline", "untitled_heading",
    "outline_heading", "empty_intro", "empty_write", "empty_write_detail",
    "empty_insert_result", "empty_plot_detail", "empty_add_image", "empty_add_image_detail",
    "new", "open", "save_as", "save", "saved_state", "unsaved_state", "saving_state",
    "save_failed_state",
    "figure_controls", "separation", "separation_less", "separation_more",
    "palette", "line_style", "line_width", "display_gain",
    "color", "use_palette", "close_inspector", "solid", "dash",
    "dot", "dash_dot", "missing_object", "expand", "collapse",
    "outline_show", "outline_hide", "outline_empty",
    "pan", "zoom", "home", "mark", "undo_mark", "formatting",
    "figure_title", "x_label", "x_units", "y_label", "y_units",
    "legend", "legend_name", "legend_show", "legend_hide", "legend_resize", "curve_visible",
    "add_sources", "no_sources", "move", "remove_file", "dismiss", "rename_hint", "curve_appearance",
    "default_line_style", "default_line_width", "opacity",
    "waterfall_section", "all_curves", "selected_curve",
    "style", "width", "edit_title_hint", "edit_axis_hint", "scaling_hint",
    "image_section", "colormap", "intensity_scale", "intensity_min", "intensity_max",
    "auto_intensity", "linear", "log", "intensity", "hover_map",
    "insert_waterfall",
)


def is_allowed_request(url: QUrl) -> bool:
    """Only the bundled editor files and inline data may be loaded by the editor page.

    Notebooks are shared files, so a link inside one must never make the embedded
    browser read another local file or contact a remote server. External links are
    opened in the system browser through the bridge instead.
    """
    if url.isLocalFile():
        return Path(url.toLocalFile()).resolve().is_relative_to(EDITOR_ROOT.resolve())
    return url.scheme() in {"data", "qrc", "about"}


class LocalRequests(QWebEngineUrlRequestInterceptor):
    def interceptRequest(self, info):
        info.block(not is_allowed_request(info.requestUrl()))


class EditorPage(QWebEnginePage):
    error = pyqtSignal(str)

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        return is_main_frame and url == QUrl.fromLocalFile(str(EDITOR_ROOT / "index.html"))

    def javaScriptConsoleMessage(self, level, message, line, source):
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            self.error.emit(f"{message} ({Path(source).name}:{line})")


class NotebookBridge(QObject):
    def __init__(self, pane):
        super().__init__(pane)
        self.pane = pane

    @pyqtSlot(result=str)
    def configuration(self):
        strings = {key: tr(f"notebook.{key}") for key in EDITOR_STRINGS}
        strings["adding"] = tr("notebook.adding", done="{done}", total="{total}")
        strings["hover_empty"] = tr("results.hover.empty")
        strings["update_stale"] = tr("results.update_changed")
        strings["update_stale_hint"] = tr("results.recalculate.tooltip")
        strings["cancel"] = tr("results.cancel")
        strings["field_applied"] = tr("notebook.field_applied", value="{value}")
        return json.dumps({
            "strings": strings, "colormaps": list(IMAGE_COLORMAPS), "scales": list(SUPPORTED_IMAGE_SCALES),
        })

    @pyqtSlot()
    def ready(self):
        self.pane.editor_ready = True
        self.pane.refresh_theme()
        self.pane._show_document()
        self.pane.status.clear()
        self.pane.ready.emit()

    @pyqtSlot(str, int)
    def changed(self, markdown, applied):
        """The page's text, with how many of the application's own changes to it the page had applied."""
        if applied != self.pane._text_changes or markdown == self.pane.document.markdown:
            return
        self.pane.document.markdown = markdown
        self.pane.set_dirty()
        self.pane.text_changed.emit()

    @pyqtSlot(str)
    def failed(self, message):
        self.pane._error(message)

    @pyqtSlot()
    def insertWaterfall(self):
        QTimer.singleShot(0, self.pane.insert_waterfall_requested.emit)

    @pyqtSlot(str)
    def updateFigure(self, key):
        if key not in self.pane.document.objects:
            self.pane._error(tr("notebook.missing_object"))
            return
        self.pane.update_requested.emit(key)

    @pyqtSlot(str)
    def editAnalysis(self, key):
        if key not in self.pane.document.objects:
            self.pane._error(tr("notebook.missing_object"))
            return
        document = self.pane.document
        QTimer.singleShot(0, lambda: self.pane.edit_analysis_requested.emit(key)
                          if self.pane.document is document and key in document.objects else None)

    @pyqtSlot()
    def newDocument(self):
        QTimer.singleShot(0, self.pane.new_document)

    @pyqtSlot()
    def openDocument(self):
        QTimer.singleShot(0, self.pane.open_dialog)

    @pyqtSlot()
    def saveDocument(self):
        QTimer.singleShot(0, self.pane.save)

    @pyqtSlot()
    def saveAs(self):
        QTimer.singleShot(0, lambda: self.pane.save(save_as=True))

    def _edit(self, key: str, change) -> None:
        """One edit of the figure version ``key``. A refusal is reported and the page shows the figure as it is."""
        document = self.pane.document
        if key in document.objects and document.current(key).id != key:
            # The text shows a later version by now: the page asked for this on a list of files, in an
            # order, that is no longer the figure's.
            return
        try:
            change(document.objects[key])
        except (KeyError, TypeError, ValueError) as exc:
            self.pane._error(str(exc))
            if key in self.pane.document.objects:
                self.pane.update_plot_state(key)
            return
        self.pane.status.hide()

    @staticmethod
    def _curve_state(plot: CurveFigure, control: str, value: str) -> PlotState:
        state = deepcopy(plot.state)
        if control == "spacing":
            state.spacing = float(value)
        elif control == "palette":
            state.palette = value
            for_all_curves(state, "color")
        elif control == "visibility":
            source = plot.sources[int(value)]
            if source in state.hidden_sources:
                state.hidden_sources.remove(source)
            else:
                state.hidden_sources.append(source)
        elif control == "mark":
            point = json.loads(value)
            if (
                not isinstance(point, list) or len(point) != 2
                or any(not isinstance(item, int) for item in point)
            ):
                raise ValueError("Invalid curve annotation.")
            if point not in state.marks:
                state.marks.append(point)
        elif control == "undo_mark":
            if state.marks:
                state.marks.pop()
        elif control == "default_line_style":
            state.default_line_style = value
            for_all_curves(state, "line_style")
        elif control == "default_line_width":
            state.default_line_width = float(value)
            for_all_curves(state, "line_width")
        else:
            raise ValueError("Unknown notebook plot control.")
        state.validate(plot.curves)
        return state

    @staticmethod
    def _image_control(plot: ImageFigure, control: str, value: str):
        state = deepcopy(plot.state)
        if control == "colormap":
            state.colormap = value
        elif control == "scale":
            state.scale = value
        elif control == "limits":
            if value == "auto":
                state.vmin = state.vmax = None
            else:
                low, high = (float(item) for item in json.loads(value))
                state.vmin, state.vmax = low, high
        elif control == "view_range":
            state.view_range = None if value == "auto" else json.loads(value)
        else:
            raise ValueError("Unknown notebook image control.")
        state.validate()
        replace(plot, state=state).intensity_limits()
        return state

    @pyqtSlot(str, str, str)
    def setPlotControl(self, key, control, value):
        def change(plot):
            if isinstance(plot, ImageFigure):
                state = self._image_control(plot, control, value)
                if state != plot.state:
                    plot.state = state
                    self.pane.set_dirty()
                    self.pane.update_plot_state(key)
            elif control == "view_range":
                self.pane.look_at(key, view_range=None if value == "auto" else json.loads(value))
            elif control == "show_legend":
                self.pane.look_at(key, show_legend=json.loads(value))
            else:
                state = self._curve_state(plot, control, value)
                if state != plot.state:
                    self.pane.revise(plot, state=state)

        if control == "spacing" and key in self.pane.document.objects:
            # Separation is one number of the whole figure: a press made before the last one
            # came back to the page is to the version that one left.
            key = self.pane.document.current(key).id
        self._edit(key, change)

    @pyqtSlot(str, int, str, str)
    def setCurveStyle(self, key, index, control, value):
        """One curve's own appearance; the color ``palette`` gives it back its place in the figure's palette."""
        def change(plot):
            state = deepcopy(plot.state)
            style = state.curve_styles.get(index, CurveStyle())
            if control == "color":
                style.color = None if value == "palette" else value
            elif control == "line_style":
                style.line_style = value
            elif control in {"line_width", "gain", "opacity"}:
                setattr(style, control, float(value))
            else:
                raise ValueError("Unknown notebook plot control.")
            state.curve_styles[index] = style
            state.validate(plot.curves)
            if state != plot.state:
                self.pane.revise(plot, state=state)

        self._edit(key, change)

    @pyqtSlot(str, str, str)
    def setFigureText(self, key, field, value):
        value = value.strip()

        def change(plot):
            title, figure = plot.title, deepcopy(plot.figure)
            if field == "title":
                if not value or len(value) > 256 or "\n" in value:
                    raise ValueError("Figure title must be nonempty single-line text up to 256 characters.")
                title = value
            elif field in {"x_label", "x_units", "y_label", "y_units"}:
                setattr(figure, field, value)
            elif field.startswith("legend:"):
                # A display name only; without one the curve goes by its file name again.
                index = int(field.split(":", 1)[1])
                if value and value != source_name(plot.sources[index]):
                    figure.legend_names[index] = value
                else:
                    figure.legend_names.pop(index, None)
            else:
                raise ValueError("Unknown scientific figure label.")
            figure.validate(getattr(plot, "curves", []))
            if title == plot.title and figure == plot.figure:
                return
            if isinstance(plot, CurveFigure):
                self.pane.revise(plot, title=title, figure=figure)
            else:
                plot.title, plot.figure = title, figure
                self.pane.set_dirty()
                self.pane.update_plot_state(key)

        self._edit(key, change)

    @pyqtSlot(str, int)
    def curveSelected(self, key, index):
        """The curve the legend's appearance controls show; -1 selects none. A selection is not an edit."""
        def change(plot):
            state = replace(plot.state, selected_index=index if index >= 0 else None)
            state.validate(plot.curves)
            if state != plot.state:
                plot.state = state
                self.pane.update_plot_state(key)

        if isinstance(self.pane.document.objects.get(key), CurveFigure):
            self._edit(key, change)

    @pyqtSlot(str, int, int)
    def moveCurve(self, key, index, position):
        """Move one source to another place in the figure's sequence."""
        def change(plot):
            order = list(range(len(plot.sources)))
            if not (0 <= index < len(order) and 0 <= position < len(order)):
                raise ValueError("Unknown source curve.")
            order.insert(position, order.pop(index))
            if order != sorted(order):
                self.pane.replace_object(key, plot.arranged(order))

        self._edit(key, change)

    @pyqtSlot(str, int)
    def removeCurve(self, key, index):
        """Take one source out of the figure, which may be its last; the file stays where it is."""
        def change(plot):
            if not 0 <= index < len(plot.sources):
                raise ValueError("The figure has no such file.")
            self.pane.replace_object(key, plot.arranged([item for item in range(len(plot.sources)) if item != index]))

        self._edit(key, change)

    @pyqtSlot(str)
    def addSources(self, key):
        document = self.pane.document
        QTimer.singleShot(0, lambda: self.pane.add_sources_requested.emit(key)
                          if self.pane.document is document and key in document.objects else None)

    @pyqtSlot(str)
    def cancelAdd(self, key):
        self.pane.cancel_addition(key)

    @pyqtSlot(str)
    def openLink(self, address):
        url = QUrl(address)
        if not url.isValid() or url.scheme() not in {"https", "http", "mailto"}:
            self.pane._error(tr("notebook.link_failed"))
        elif not QDesktopServices.openUrl(url):
            self.pane._error(tr("notebook.link_failed"))

    @pyqtSlot(str, int, int)
    def resizePlot(self, key, width, height):
        self._edit(key, lambda _plot: self.pane.look_at(key, width=width, height=height))

    @pyqtSlot(str, int, int)
    def previewSize(self, key, width, height):
        if key not in self.pane.document.objects or width <= 0 or height <= 0:
            return
        scale = min(1.0, 4096 / width, 2400 / height, (16_777_216 / (width * height)) ** 0.5)
        self.pane._preview_sizes[key] = (max(1, round(width * scale)), max(1, round(height * scale)))


@dataclass(slots=True)
class Addition:
    """Files being calculated for one figure, the way it records it was calculated."""

    figure: str
    worker: Calculation
    analysis: str
    total: int
    # The figure's own files that are taken out when the new ones are put in.
    removed: frozenset[str] = frozenset()
    done: int = 0


def same_file(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def for_all_curves(state: PlotState, part: str) -> None:
    """A figure-wide choice of color, line style or width is every curve's: none keeps its own ``part``."""
    for index, style in list(state.curve_styles.items()):
        style = replace(style, **{part: None})
        if style == CurveStyle():
            del state.curve_styles[index]
        else:
            state.curve_styles[index] = style


class NotebookEditor(QWidget):
    ready = pyqtSignal()
    document_replaced = pyqtSignal()
    # The text shows another version of a figure, or other words: an edit, Undo or Redo.
    text_changed = pyqtSignal()
    insert_waterfall_requested = pyqtSignal()
    # A figure's legend asks for more sources: they are selected in Image Browser. The figure's id.
    add_sources_requested = pyqtSignal(str)
    update_requested = pyqtSignal(str)
    edit_analysis_requested = pyqtSignal(str)

    def __init__(self, parent_app):
        super().__init__()
        self.parent_app = parent_app
        self.document = Notebook()
        self._saved_signature = self.document.content_signature()
        self.dirty = False
        self.editor_ready = False
        self._preview_sizes: dict[str, tuple[int, int]] = {}
        self._rendered_previews: dict[str, tuple[str, tuple[int, int] | None]] = {}
        # Figures whose inputs changed since they were computed; session state, never saved.
        self.stale: set[str] = set()
        # The name the page knows each curve array by, so an array is sent to it once however many
        # versions of a figure share it.
        self._sample_names: dict[int, str] = {}
        # Files being added, by the first id of the figure they are for.
        self._additions: dict[str, Addition] = {}
        # How often the application itself changed the text: a document shown, a figure added, a version
        # put in place of another. The page counts along, so a report of its text that was on its way
        # while such a change was made is told from one that has it.
        self._text_changes = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        self.view = QWebEngineView()
        # An unnamed profile keeps browser state in memory and separate from user browsing.
        self.profile = QWebEngineProfile()
        self.view.destroyed.connect(self.profile.deleteLater)
        self.interceptor = LocalRequests(self.profile)
        self.profile.setUrlRequestInterceptor(self.interceptor)
        self.page = EditorPage(self.profile, self.view)
        self.page.error.connect(self._error)
        self.view.setPage(self.page)
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        # LocalRequests confines file access to the bundled editor resources.
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        self.channel = QWebChannel(self.page)
        self.bridge = NotebookBridge(self)
        self.channel.registerObject("notebook", self.bridge)
        self.page.setWebChannel(self.channel)
        self.view.loadFinished.connect(self._load_finished)
        layout.addWidget(self.view, 1)
        self.view.load(QUrl.fromLocalFile(str(EDITOR_ROOT / "index.html")))
        self._save_shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
        self._save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._save_shortcut.activated.connect(self.save)

    def _error(self, message: str):
        self.status.setText(tr("notebook.failed", error=message))
        self.status.show()
        self.parent_app.report_error(self.status.text())

    def _load_finished(self, success):
        if not success:
            self._error(tr("notebook.load_failed"))

    def set_dirty(self):
        self.dirty = self.document.content_signature() != self._saved_signature
        self._update_title()

    def _update_title(self):
        name = self.document.path.name if self.document.path else tr("notebook.untitled")
        if self.editor_ready:
            self.page.runJavaScript(
                f"sciview.setDocumentTitle({json.dumps(name)}, {str(self.dirty).lower()})",
            )

    def _set_save_state(self, state: str):
        if self.editor_ready:
            self.page.runJavaScript(f"sciview.setSaveState({json.dumps(state)})")

    def _curve_presentation(self, plot: CurveFigure) -> dict:
        default_width = resolve_plot_style(self.parent_app).line_width
        failed = sum(curve.x is None for curve in plot.curves)
        return {
            # One press of a Separation button: a tenth of the spacing a Waterfall starts with.
            "spacing_step": default_spacing(plot) / 10,
            "curves": [
                {
                    **asdict(look), "source": curve.source,
                    "name": plot.figure.legend_names.get(curve.index, source_name(curve.source)),
                    # Why this file gave no curve; empty for a curve that was calculated.
                    "error": curve.error,
                    "own_color": getattr(plot.state.curve_styles.get(curve.index), "color", None) is not None,
                }
                for look, curve in zip(curve_appearances(plot, default_width), plot.curves)
            ],
            "state": {
                "spacing": plot.state.spacing,
                "palette": plot.state.palette,
                "hidden_sources": plot.state.hidden_sources,
                "view_range": plot.state.view_range,
                "selected_index": plot.state.selected_index,
                "marks": plot.state.marks,
                "default_line_style": plot.state.default_line_style,
                "default_line_width": plot.state.default_line_width or default_width,
            },
            "can_add": can_add_files(plot),
            "failed": failed,
            "summary": (
                tr("notebook.curve_outcome", count=len(plot.curves) - failed, failed=failed) if failed
                else tr("notebook.curve_count", count=len(plot.curves))
            ),
        }

    @staticmethod
    def _image_presentation(plot: ImageFigure) -> dict:
        low, high = plot.intensity_limits()
        return {
            "state": {
                "colormap": plot.state.colormap,
                "scale": plot.state.scale,
                "auto": plot.state.vmin is None,
                "vmin": plot.state.vmin,
                "vmax": plot.state.vmax,
                "view_range": plot.state.view_range,
            },
            "limits": [low, high],
            "lut": ["#" + "".join(f"{int(channel):02x}" for channel in rgb) for rgb in colormap_lut(plot.state.colormap)],
            "summary": tr("notebook.image_size", width=plot.image.shape[1], height=plot.image.shape[0]),
        }

    def _presentation(self, plot: ScientificObject) -> dict:
        """Everything the page shows of a figure except its arrays."""
        payload = {
            "kind": plot.kind,
            # The same for every version of one figure.
            "figure_id": self.document.first.get(plot.id, plot.id),
            "title": plot.title,
            "width": plot.state.width,
            "height": plot.state.height,
            "figure": asdict(plot.figure),
            "stale": plot.id in self.stale,
        }
        if isinstance(plot, CurveFigure):
            payload.update(self._curve_presentation(plot))
        elif isinstance(plot, ImageFigure):
            payload.update(self._image_presentation(plot))
        return payload

    def _samples(self, values: np.ndarray | None, unseen: dict) -> str:
        """The name the page knows an array by; one it has not been sent yet is put in ``unseen``."""
        if values is None:
            return ""
        name = self._sample_names.get(id(values))
        if name is None:
            name = self._sample_names[id(values)] = str(len(self._sample_names))
            unseen[name] = values.tolist()
        return name

    def object_payload(self, keys=None) -> dict:
        """What the page needs to show these figures, by default every one of the document."""
        samples, entries = {}, {}
        for key in self.document.objects if keys is None else keys:
            plot = self.document.objects[key]
            entry = self._presentation(plot)
            if isinstance(plot, CurveFigure):
                for shown, curve in zip(entry["curves"], plot.curves):
                    shown.update(x=self._samples(curve.x, samples), y=self._samples(curve.y, samples))
            elif isinstance(plot, ImageFigure):
                height, width = plot.image.shape
                entry["image"] = {
                    "data": b64encode(np.ascontiguousarray(plot.image, dtype="<f4").tobytes()).decode("ascii"),
                    "width": width,
                    "height": height,
                    "extent": plot.extent(),
                }
            entries[key] = entry
        return {"samples": samples, "objects": entries}

    def preview_size(self, key: str) -> tuple[int, int] | None:
        return self._preview_sizes.get(key)

    def update_objects(self):
        if self.editor_ready:
            self.page.runJavaScript(f"sciview.updateObjects({json.dumps(self.object_payload())})")

    def update_plot_state(self, key: str):
        """Show a figure on the page as it is now; its arrays are the ones the page has."""
        if self.editor_ready and key in self.document.objects:
            presentation = self._presentation(self.document.objects[key])
            self.page.runJavaScript(f"sciview.updatePlotState({json.dumps(key)}, {json.dumps(presentation)})")

    def set_stale(self, key: str, stale: bool):
        if stale:
            self.stale.add(key)
        else:
            self.stale.discard(key)
        if self.editor_ready and key in self.document.objects:
            self.page.runJavaScript(f"sciview.setStale({json.dumps(key)}, {str(stale).lower()})")

    def _show_document(self):
        if self.editor_ready:
            document = self.document
            was_clean = not self.dirty
            # The page starts again from nothing.
            self._sample_names.clear()

            def normalized(markdown):
                if self.document is document and isinstance(markdown, str):
                    document.markdown = markdown
                    if was_clean:
                        self._saved_signature = document.content_signature()
                    self.set_dirty()

            self._text_changes += 1
            self.page.runJavaScript(
                f"sciview.setDocument({json.dumps(self.document.markdown)}, {json.dumps(self.object_payload())}, "
                f"{self._text_changes}); sciview.flush()",
                normalized,
            )
            self.page.runJavaScript(
                f"sciview.setDocumentTitle("
                f"{json.dumps(self.document.path.name if self.document.path else tr('notebook.untitled'))}, "
                f"{str(self.dirty).lower()})",
            )
        self._update_title()
        self.status.hide()

    def add_object(self, plot: ScientificObject, *, after: str | None = None):
        """Insert a completed scientific snapshot at the cursor."""
        if not self.editor_ready:
            raise RuntimeError(tr("notebook.loading"))
        self.document.add_object(plot)
        self._render_preview(plot.id)
        self.page.runJavaScript(f"sciview.updateObjects({json.dumps(self.object_payload([plot.id]))})")
        self._text_changes += 1
        self.page.runJavaScript(f"sciview.addPlot({json.dumps(plot.id)}, {json.dumps(after)}, {self._text_changes})")
        # The page reports its text a moment later; the document says at once that the figure is in it.
        self.document.markdown += f'\n\n![](sciview-object:{plot.id} "sciview:{plot.id}")\n'
        self.set_dirty()

    def replace_object(self, key: str, plot: ScientificObject):
        """Show ``plot`` where the text shows the figure version ``key``, as one step of the text's history.

        Every change to a curve figure comes this way. The version that was there stays in memory,
        so Undo in the document brings it back, and Redo this one.
        """
        if not self.editor_ready:
            raise RuntimeError(tr("notebook.loading"))
        self.document.replace_object(key, plot)
        if key in self._preview_sizes:
            self._preview_sizes[plot.id] = self._preview_sizes[key]
        self._text_changes += 1
        self.page.runJavaScript(
            f"sciview.replacePlot({json.dumps(self.object_payload([plot.id]))}, {json.dumps(key)}, "
            f"{json.dumps(plot.id)}, {self._text_changes})",
        )
        self.set_dirty()
        self.text_changed.emit()

    def revise(self, plot: ScientificObject, **changes):
        """Show the figure with ``changes`` in place of ``plot``."""
        self.replace_object(plot.id, replace(plot, id=uuid4().hex, preview=b"", **changes))

    def look_at(self, key: str, *, show_legend: bool | None = None, **view):
        """Set how a figure is looked at: ``view_range``, ``width`` and ``height``, or whether its legend is open.

        This is the same for every version of the figure and no step of its history, so Undo of
        something else leaves the view where it is.
        """
        plot = self.document.objects[key]
        state = replace(plot.state, **view)
        if isinstance(plot, CurveFigure):
            state.validate(plot.curves)
        else:
            state.validate()
        if show_legend is not None and not isinstance(show_legend, bool):
            raise ValueError("Invalid figure legend visibility.")
        for version in (self.document.objects[item] for item in self.document.versions(key)):
            version.state = replace(version.state, **view)
            if show_legend is not None:
                version.figure = replace(version.figure, show_legend=show_legend)
        self.set_dirty()
        self.update_plot_state(key)

    # -- adding files to a figure ------------------------------------------------------------

    def _show_addition(self, figure: str, message: str = ""):
        """Tell the figure's legend what is being added, or why nothing was."""
        addition = self._additions.get(figure)
        state = {"running": addition is not None, "message": message}
        if addition is not None:
            state.update(done=addition.done, total=addition.total)
        if self.editor_ready:
            self.page.runJavaScript(f"sciview.setAddition({json.dumps(figure)}, {json.dumps(state)})")

    def new_sources(self, key: str, paths) -> list[str]:
        """Those of ``paths`` the figure does not have yet, each once, in their order."""
        present = {same_file(source) for source in self.document.current(key).sources}
        return list({same_file(path): str(path) for path in paths if same_file(path) not in present}.values())

    def source_changes(self, key: str, paths) -> tuple[list[str], list[str]]:
        """What makes ``paths`` the figure's files: those to add, and the figure's own that are not among them."""
        wanted = {same_file(path) for path in paths}
        sources = self.document.current(key).sources
        return self.new_sources(key, paths), [source for source in sources if same_file(source) not in wanted]

    def change_sources(self, key: str, added, removed=()):
        """Give the figure more files and take ``removed`` out of it, as one change of the figure.

        The new files are calculated the way the figure records it was calculated, and their curves
        follow its own. The scientific tabs are not asked: what they show now may be a draft for
        something else. A file the figure already has is not calculated again, and a file that is
        taken out stays on disk. The change is made when the calculation is done, or not at all.
        """
        plot = self.document.current(key)
        figure = self.document.first.get(plot.id, plot.id)
        paths = self.new_sources(key, added)
        removed = frozenset(same_file(path) for path in removed)
        if figure in self._additions:
            return
        if not paths:
            staying = [index for index, source in enumerate(plot.sources) if same_file(source) not in removed]
            if len(staying) < len(plot.sources):
                self.replace_object(plot.id, plot.arranged(staying))
            return
        try:
            request = recorded_request(plot, paths)
        except Exception as exc:
            self._show_addition(figure, failure_reason(exc))
            return
        worker = Calculation(lambda cancelled, step: run_waterfall(request, cancelled=cancelled, on_curve=step))
        self._additions[figure] = Addition(figure, worker, recorded_analysis(plot.provenance), len(paths), removed)
        worker.step.connect(self._addition_step)
        worker.completed.connect(self._addition_done)
        worker.failed.connect(self._addition_failed)
        worker.start()
        self._show_addition(figure)

    def _addition(self) -> Addition | None:
        """The addition whose calculation is reporting; None once it was cancelled or its document closed."""
        worker = self.sender()
        return next((addition for addition in self._additions.values() if addition.worker is worker), None)

    def _addition_step(self, _curve):
        addition = self._addition()
        if addition is not None:
            addition.done += 1
            self._show_addition(addition.figure)

    def _addition_failed(self, reason: str):
        addition = self._addition()
        if addition is not None:
            del self._additions[addition.figure]
            self._show_addition(addition.figure, reason)

    def _addition_done(self, run):
        """Put the new curves in the figure as the text shows it now, unless they no longer belong there."""
        addition = self._addition()
        if addition is None:
            return
        figure = addition.figure
        del self._additions[figure]
        if run.cancelled or not self.document.in_text(figure):
            self._show_addition(figure)
            return
        plot = self.document.current(figure)
        if recorded_analysis(plot.provenance) != addition.analysis:
            self._show_addition(figure, tr("notebook.add_analysis_changed"))
            return
        present = {same_file(source) for source in plot.sources}
        curves = [curve for curve in run.curves if same_file(curve.path) not in present]
        failed = [curve for curve in curves if curve.result is None]
        if len(failed) == len(curves):
            # Nothing was calculated: the figure stays as it is, with the files that were to go, and says why.
            self._show_addition(figure, failed[0].error if failed else "")
            return
        try:
            self.replace_object(plot.id, plot.arranged([
                index for index, source in enumerate(plot.sources) if same_file(source) not in addition.removed
            ], [
                CurveData(
                    index=0, source=curve.path,
                    x=curve.result.x if curve.result is not None else None,
                    y=curve.result.y if curve.result is not None else None,
                    x_label=curve.result.x_label if curve.result is not None else "",
                    y_label=curve.result.y_label if curve.result is not None else "",
                    metadata=deepcopy(curve.result.metadata) if curve.result is not None else {},
                    error=curve.error, runtime_s=curve.runtime_s,
                ) for curve in curves
            ]))
        except Exception as exc:
            self._show_addition(figure, failure_reason(exc))
            return
        self._show_addition(figure)

    def cancel_addition(self, key: str):
        """Stop adding files to the figure ``key`` is a version of; what was calculated so far is not used."""
        figure = self.document.first.get(key, key)
        addition = self._additions.pop(figure, None)
        if addition is not None:
            addition.worker.cancel()
            self._show_addition(figure)

    def stop_additions(self):
        for addition in self._additions.values():
            addition.worker.cancel()
        self._additions.clear()

    def _render_preview(self, key: str):
        plot = self.document.objects[key]
        size = self._preview_sizes.get(key)
        rendered = (object_signature(plot), size)
        if plot.preview and self._rendered_previews.get(key) == rendered:
            return
        plot.preview = figure_preview_png(plot, size)
        self._rendered_previews[key] = rendered

    def snapshot_markdown(self) -> str:
        if not self.editor_ready:
            raise RuntimeError(tr("notebook.loading"))
        result = []
        active = True
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)

        def received(value):
            if not active:
                return
            result.append(value)
            loop.quit()

        self.page.runJavaScript("sciview.flush()", received)
        timer.start(5000)
        loop.exec()
        active = False
        timer.stop()
        if not result or not isinstance(result[0], str):
            raise RuntimeError(tr("notebook.snapshot_failed"))
        self.document.markdown = result[0]
        return result[0]

    def save(self, *, save_as=False) -> bool:
        path = self.document.path
        if save_as or path is None:
            name, _ = choose_path(
                self, tr("notebook.save"), mode="save",
                default_name=path.name if path is not None else "notebook.md",
                file_filter=tr("notebook.markdown_filter"),
            )
            if not name:
                return False
            path = Path(name)
            if path.suffix.lower() != ".md":
                path = path.with_suffix(".md")
        try:
            self._set_save_state("saving")
            markdown = self.snapshot_markdown()
            for key in self.document.objects:
                if f"sciview:{key}" in markdown:
                    self._render_preview(key)
            save_notebook(self.document, path)
        except Exception as exc:
            self._set_save_state("failed")
            self._error(str(exc))
            return False
        self.dirty = False
        self._saved_signature = self.document.content_signature()
        self.status.hide()
        self._update_title()
        self.parent_app.show_status(tr("notebook.saved", path=str(path)))
        return True

    def confirm_discard(self) -> bool:
        if self.editor_ready:
            previous = self.document.markdown
            try:
                current = self.snapshot_markdown()
            except Exception as exc:
                self._error(str(exc))
                return False
            else:
                if current != previous:
                    self.set_dirty()
        self.set_dirty()
        if not self.dirty:
            return True
        buttons = QMessageBox.StandardButton
        response = QMessageBox.warning(
            self, tr("notebook.unsaved"), tr("notebook.unsaved_detail"),
            buttons.Save | buttons.Discard | buttons.Cancel, buttons.Save,
        )
        if response == buttons.Save:
            return self.save()
        if response == buttons.Discard:
            self.dirty = False
            return True
        return False

    def _replace_document(self, document: Notebook):
        self.stop_additions()
        self.document = document
        self.dirty = False
        self._saved_signature = document.content_signature()
        self._preview_sizes.clear()
        self._rendered_previews.clear()
        self.stale.clear()
        self._show_document()
        self.document_replaced.emit()

    def new_document(self):
        if self.confirm_discard():
            self._replace_document(Notebook())

    def open_dialog(self):
        path, _ = choose_path(
            self, tr("notebook.open"), mode="open", file_filter=tr("notebook.markdown_filter"),
        )
        if path:
            self.open_document(path)

    def open_document(self, path: str | Path) -> bool:
        if not self.confirm_discard():
            return False
        try:
            document = load_notebook(path)
        except Exception as exc:
            self._error(str(exc))
            return False
        self._replace_document(document)
        return True

    def refresh_theme(self):
        if not self.editor_ready:
            return
        colors = AppStyle.theme_colors()
        font = AppStyle.make_font("body")
        properties = {f"--{key}": value.name() for key, value in colors.items()}
        properties["--font"] = f'{font.pixelSize()}px "{font.family()}", sans-serif'
        properties["--font-family"] = f'"{font.family()}", sans-serif'
        self.page.runJavaScript(
            "Object.entries(" + json.dumps(properties) + ").forEach(([key,value]) => "
            "document.documentElement.style.setProperty(key,value))",
        )
