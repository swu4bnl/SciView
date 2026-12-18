"""Batch's named analyses. Only explicit actions import live tab settings."""
from dataclasses import replace
from sciview.interfaces.stable_qt.widgets.figure_inputs import saved_description
from threading import Event
import logging
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QApplication
from sciview.processing.waterfall import WaterfallRequest, run_waterfall, notebook_waterfall_run
from sciview.processing.figure_processing import CalibrationInput, MaskInput, DEFAULT_VALUES, METHODS, WaterfallInputs
logger = logging.getLogger(__name__)
from uuid import uuid4

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QListWidget,
    QSplitter, QDialog, QPlainTextEdit, QInputDialog, QComboBox,
)
from sciview.interfaces.text import tr
from sciview.processing.workflow import Workflow
from sciview.processing.figure_processing import FigureProcessing, ProcessingBlocked
from sciview.processing.waterfall import failure_reason
from sciview.interfaces.stable_qt.widgets.figure_inputs import distinguishing_names, problem_text


def label(key):
    return tr("notebook.workflow_" + key)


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
            result = run_waterfall(
                self.request, cancelled=self._cancel.is_set,
                on_curve=self.curve_ready.emit,
            )
        except Exception as exc:
            logger.exception("Waterfall job failed")
            self.failed.emit(failure_reason(exc))
        else:
            self.completed.emit(result)


class AnalysisPanel(QWidget):
    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        self.jobs = {}
        self.current = None
        self.source = None
        self.document = None
        self.undo_button = None
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)

        def button(key, action, target=row):
            control = QPushButton(label(key))
            control.clicked.connect(lambda: action())
            target.addWidget(control)
            return control

        self.selector = QComboBox()
        self.selector.setMinimumWidth(160)
        self.selector.currentIndexChanged.connect(self.select)
        row.addWidget(self.selector, 1)
        button("new", self.create)
        self.rename_button = button("rename", self.rename)
        self.undo_button = button("undo", lambda: self.step(True))
        self.redo_button = button("redo", lambda: self.step(False))
        self.running = QLabel()
        row.addWidget(self.running)
        self.history_button = button("history", self.history)
        button("save", lambda: self.pane.save())
        split = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(split, 1)
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(QLabel(label("inputs")))
        self.files = QListWidget()
        self.files.itemDoubleClicked.connect(lambda item: shell.show_waterfall_source(item.toolTip()))
        column.addWidget(self.files, 1)
        self.take_files = button("selection", self.adopt_files, column)
        from tabs.reduction_tab import AverageControls
        self.method = QComboBox()
        column.addWidget(self.method)
        self.groups = {}
        for operation in METHODS:
            self.method.addItem(tr("reduction.operation." + operation), operation)
            group = self.groups[operation] = AverageControls(operation)
            column.addWidget(group)
            for key, widget in group.fields.items():
                if key == "auto_crop":
                    widget.toggled.connect(self.edit_parameters)
                else:
                    widget.setKeyboardTracking(False)
                    widget.valueChanged.connect(self.edit_parameters)
        self.method.currentIndexChanged.connect(self.edit_parameters)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        column.addWidget(self.details, 2)
        self.take_recipe = button("recipe", self.adopt_recipe, column)
        self.resources = QComboBox()
        self.resources.activated.connect(self.use_resource)
        column.addWidget(self.resources)
        split.addWidget(left)
        right = QWidget()
        plot_layout = QVBoxLayout(right)
        plot_layout.setContentsMargins(0, 0, 0, 0)
        self.plot = pg.PlotWidget()
        self.plot.setBackground(self.palette().base().color())
        for side in ("bottom", "left"):
            self.plot.getAxis(side).setTextPen(self.palette().text().color())
        self.plot.showGrid(x=True, y=True, alpha=.18)
        self.view_mode = QComboBox()
        self.view_mode.addItems([label("curves"), label("heatmap")])
        self.view_mode.currentIndexChanged.connect(lambda _: self.refresh())
        plot_layout.addWidget(self.view_mode, 0, Qt.AlignmentFlag.AlignRight)
        plot_layout.addWidget(self.plot, 1)
        self.applied = QLabel()
        self.applied.setWordWrap(True)
        plot_layout.addWidget(self.applied)
        split.addWidget(right)
        split.setSizes([310, 750])
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.fork = button("reuse", self.reuse, actions)
        actions.addStretch()
        self.cancel = button("cancel", self.cancel_run, actions)
        self.run_button = button("run", self.run, actions)
        self.add = button("add", self.publish, actions)
        button("back", shell._show_notebook, actions)
        self.refresh()

    @property
    def results(self):
        return self.shell.processing_tab("results")

    @property
    def pane(self):
        return self.results.notebook

    def bind(self):
        if self.document is not self.pane.document:
            for worker in self.jobs:
                worker.cancel()
            self.document = self.pane.document
            self.current = next(iter(self.document.workflows.values()), None)
            self.source = None
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self.shell, "tab_widget"):
            try:
                self.bind()
            except ValueError:
                pass

    def capture(self, paths):
        reduction = self.shell.processing_tab("reduction")
        settings = reduction.waterfall_defaults()
        operation = settings["operation"]
        if operation not in METHODS:
            raise ValueError(label("unsupported"))
        cal_source = settings["calibration_source"]
        mask_source = settings["mask_source"]
        custom = cal_source == "Custom profile"
        cal = settings["custom_calibration"] if custom else self.shell.get_shared_calibration(reduction.image_data)
        mask = None
        if mask_source != "No mask":
            mask = settings["custom_mask"] if mask_source == "Custom mask" else self.shell.get_shared_mask()
        if mask_source == "Custom mask" and mask is None:
            raise ValueError(label("missing_mask"))
        values = {**DEFAULT_VALUES, **settings["values"]}
        captured = WaterfallInputs(tuple(dict.fromkeys(paths)), operation, values,
            CalibrationInput.of(cal, cal_source, settings["custom_calibration_label"] if custom else "") if cal is not None else None,
            MaskInput.of(mask, mask_source, settings["custom_mask_label"] if mask_source == "Custom mask" else "") if mask is not None else None)

        if captured.applied_mask and captured.calibration and captured.calibration.shape and captured.applied_mask.shape != captured.calibration.shape:
            raise ValueError(label("incompatible"))
        return captured

    def browser_paths(self):
        manager = self.shell.processing_tab("image_browser").session_manager
        paths = manager.collection.selected_paths
        if paths:
            return tuple(paths)
        image = manager.get_current_image(load_data=False)
        return (image["path"],) if image and image.get("path") else ()

    def open(self, paths=None, figure=None):
        self.bind()
        if figure is not None:
            self.source = figure
            self.current = None
        elif paths is not None or not self.document.workflows:
            self.create(paths)
            return
        else:
            self.source = None
            self.current = self.current or next(iter(self.document.workflows.values()))
        self.refresh()

    def create(self, paths=None, inputs=None):
        self.bind()
        if inputs is None:
            try:
                inputs = self.capture(tuple(paths) if paths is not None else self.browser_paths())
            except Exception as exc:
                self.status.setText(str(exc))
                return
        name = tr("results.waterfall") + " " + str(len(self.document.workflows) + 1)
        if inputs.applied_mask and inputs.calibration and inputs.calibration.shape and inputs.applied_mask.shape != inputs.calibration.shape:
            self.status.setText(label("incompatible"))
            return
        self.current = Workflow(name, inputs)
        self.document.workflows[self.current.id] = self.current
        self.source = None
        self.changed()

    def reuse(self):
        record = FigureProcessing.for_figure(self.source)
        if record:
            self.create(inputs=record.draft)

    def select(self, index):
        if index < 0 or self.document is None:
            return
        key = self.selector.itemData(index)
        if key in self.document.workflows:
            self.source = None
            self.current = self.document.workflows[key]
            self.refresh()

    def history(self):
        from sciview.data.notebook import saved_inputs

        item = self.current
        try:
            saved = list(saved_inputs(self.document.path, item.id))
        except Exception as exc:
            self.status.setText(str(exc))
            return
        if not saved:
            self.status.setText(label("no_history"))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(label("history") + " · " + item.name)
        layout = QVBoxLayout(dialog)
        choices = QComboBox()
        for date, title, inputs in saved:
            choices.addItem(date.replace("T", " ") + " · " + title)
        layout.addWidget(choices)
        compare = QHBoxLayout()
        layout.addLayout(compare)

        def details(inputs):
            return self.describe(inputs) + "\n\n" + "\n".join(distinguishing_names(inputs.paths))

        def preview(heading):
            column = QVBoxLayout()
            compare.addLayout(column)
            column.addWidget(QLabel(label(heading)))
            text = QPlainTextEdit()
            text.setReadOnly(True)
            column.addWidget(text)
            return text

        preview("current").setPlainText(details(item.inputs))
        previous = preview("saved")
        previous.setPlainText(details(saved[0][2]))
        choices.currentIndexChanged.connect(lambda i: previous.setPlainText(details(saved[i][2])))
        restore = QPushButton(label("restore"))
        restore.clicked.connect(dialog.accept)
        layout.addWidget(restore)
        dialog.resize(760, 520)
        if dialog.exec() and self.current is item and self.pane.document is self.document:
            item.edit(saved[choices.currentIndex()][2])
            self.changed()

    def rename(self):
        item = self.current
        name, ok = QInputDialog.getText(self, label("rename"), label("name"), text=item.name)
        if ok and name.strip():
            item.name = name.strip()[:150]
            self.changed()

    def changed(self):
        self.pane.set_dirty()
        self.refresh()

    def step(self, backwards):
        self.current.step(backwards)
        self.changed()

    def adopt_files(self):
        paths = self.browser_paths()
        if not paths:
            self.shell.show_processing_tab("image_browser")
            return
        self.current.edit(replace(self.current.inputs, paths=tuple(dict.fromkeys(paths))))
        self.changed()

    def edit_parameters(self, *_):
        item = self.current
        if not item:
            return
        operation = self.method.currentData()
        values = dict(item.inputs.values)
        if operation == item.inputs.operation:
            controls = self.groups[operation].fields
            for key, widget in controls.items():
                if key == "auto_crop":
                    continue
                field = key + "_deg" if key.startswith("angle_") else key
                values[field] = None if key.startswith("q_") and controls["auto_crop"].isChecked() else widget.value()
        item.edit(replace(item.inputs, operation=operation, values=values))
        self.changed()

    def display_parameters(self, item):
        self.method.setVisible(item is not None)
        for operation, group in self.groups.items():
            group.setVisible(item is not None and operation == item.inputs.operation)
        if item is None:
            return
        with QSignalBlocker(self.method):
            self.method.setCurrentIndex(self.method.findData(item.inputs.operation))
        values = item.inputs.values
        auto = values["q_min"] is None and values["q_max"] is None
        for key, widget in self.groups[item.inputs.operation].fields.items():
            with QSignalBlocker(widget):
                if key == "auto_crop":
                    widget.setChecked(auto)
                    continue
                if key.startswith("q_"):
                    widget.setEnabled(not auto)
                value = values[key + "_deg" if key.startswith("angle_") else key]
                if value is not None:
                    widget.setRange(min(widget.minimum(), value), max(widget.maximum(), value))
                    widget.setValue(value)
                elif key.startswith("q_"):
                    widget.setValue(0 if key == "q_min" else 1)

    def use_resource(self, index):
        choice = self.resources.itemData(index)
        if not choice or not self.current:
            return
        key, field = choice
        source = self.document.workflows[key]
        resource = getattr(source.inputs, field)
        if resource is None:
            return
        resource = replace(resource, label=resource.label or source.name)
        updates = {field: resource}
        if field == "mask":
            updates["use_mask"] = True
        new = replace(self.current.inputs, **updates)
        if new.calibration and new.calibration.shape and new.applied_mask and new.calibration.shape != new.applied_mask.shape:
            self.status.setText(label("incompatible"))
            self.resources.setCurrentIndex(0)
            return
        self.current.edit(new)
        self.changed()

    def adopt_recipe(self):
        try:
            self.current.edit(self.capture(self.current.inputs.paths))
        except Exception as exc:
            self.status.setText(str(exc))
            return
        self.changed()

    def run(self):
        item = self.current
        if item is None or any(owner is item for owner in self.jobs.values()):
            return
        try:
            worker = WaterfallWorker(item.request())
        except Exception as exc:
            item.message = problem_text(exc.problem) if isinstance(exc, ProcessingBlocked) else failure_reason(exc)
            self.refresh()
            return
        self.jobs[worker] = item
        item.message = ""
        worker.completed.connect(self.completed)
        worker.failed.connect(self.failed)
        worker.finished.connect(self.finished)
        worker.start()
        self.refresh()

    def cancel_run(self):
        for worker, owner in self.jobs.items():
            if owner is self.current:
                worker.cancel()

    def completed(self, run):
        item = self.jobs.get(self.sender())
        if item is None or self.pane.document.workflows.get(item.id) is not item:
            return
        try:
            item.accept(run)
        except Exception as exc:
            item.message = str(exc)
        else:
            self.pane.set_dirty()
        self.refresh(background=item is not self.current)

    def failed(self, reason):
        item = self.jobs.get(self.sender())
        if item:
            item.message = reason
        self.refresh(background=item is not self.current)

    def finished(self):
        item = self.jobs.pop(self.sender(), None)
        self.refresh(background=item is not self.current)

    def publish(self):
        if not self.current or not self.current.result or self.pane.document is not self.document:
            return
        plot = self.current.snapshot()
        plot.id = uuid4().hex
        plot.title = self.current.name
        if len(plot.curves) > 1:
            plot.state.spacing = self.results._spacing_for_run(notebook_waterfall_run(plot))
        try:
            self.shell.add_to_notebook(plot)
        except Exception as exc:
            self.status.setText(str(exc))
            return
        self.results._link_explorer(plot.id, plot)

    @staticmethod
    def describe(inputs):
        lines = [tr("reduction.operation." + inputs.operation)]
        for key, unit in (("bins_relative", ""), ("q_min", " Å⁻¹"), ("q_max", " Å⁻¹"),
                          ("angle_start_deg", "°"), ("angle_end_deg", "°")):
            value = inputs.values.get(key)
            if value is not None and ("angle" not in key or inputs.operation == "sector_average"):
                lines.append(f"{key.replace('_deg','').replace('_',' ')}   {value:g}{unit}")
        cal = inputs.calibration
        if cal:
            g = cal.geometry
            lines.extend(["", cal.label or cal.source, f"λ   {g['wavelength_A']:g} Å",
                          f"d   {g['distance_m']:g} m", f"Center   {g['beam_x']:g}, {g['beam_y']:g} px",
                          f"Pixel   {g['pixel_size_um']:g} µm"])
        else:
            lines.extend(["", label("no_calibration")])
        mask = inputs.applied_mask
        lines.extend(["", f"{mask.label or mask.source} · {mask.excluded} px" if mask else label("no_mask")])
        return "\n".join(lines)

    def refresh(self, *, background=False):
        item = self.current
        busy = {id(owner) for owner in self.jobs.values()}
        active = item is not None and id(item) in busy
        with QSignalBlocker(self.selector):
            self.selector.clear()
            if self.source:
                self.selector.addItem(label("recorded") + " · " + self.source.title, None)
            if self.document:
                for flow in self.document.workflows.values():
                    suffix = " · " + tr("notebook.processing_running") if id(flow) in busy else ""
                    self.selector.addItem(flow.name + suffix, flow.id)
                    if flow is item:
                        self.selector.setCurrentIndex(self.selector.count() - 1)
        self.running.setText(tr("notebook.running_count", count=len(busy)) if busy else "")
        if background:
            return
        self.resources.clear()
        self.resources.addItem(label("resources"))
        if item:
            for other in self.document.workflows.values():
                if other is item:
                    continue
                for field in ("calibration", "mask"):
                    if getattr(other.inputs, field) is not None:
                        self.resources.addItem(tr("notebook.processing_" + field) + " · " + other.name, (other.id, field))
        self.resources.setVisible(self.resources.count() > 1)
        self.display_parameters(item)
        self.files.clear()
        self.plot.clear()
        self.view_mode.hide()
        self.details.clear()
        self.applied.clear()
        self.status.setText(item.message if item else "")
        self.history_button.setEnabled(bool(item))
        self.rename_button.setEnabled(bool(item))
        self.take_files.setVisible(bool(item))
        self.take_recipe.setVisible(bool(item))
        self.undo_button.setEnabled(bool(item and item.undo))
        self.redo_button.setEnabled(bool(item and item.redo))
        self.run_button.setVisible(bool(item and not active))
        self.cancel.setVisible(active)
        self.fork.setVisible(bool(self.source and FigureProcessing.for_figure(self.source)))
        self.add.setEnabled(bool(item and item.result))
        plot = item.result if item else self.source
        self.add.setVisible(bool(item))
        if not item and not plot:
            return
        record = FigureProcessing.for_figure(plot) if plot else None
        inputs = item.inputs if item else record.draft if record else None
        if inputs is None:
            info = saved_description(plot)
            lines = [info["caption"]]
            for row in info["rows"][1:]:
                lines.append(row["label"] + "   " + row["value"])
                lines.extend(entry["text"] for entry in row["detail"])
            self.details.setPlainText("\n".join(lines))
        paths = inputs.paths if inputs else plot.sources
        for name, path in zip(distinguishing_names(paths), paths):
            self.files.addItem(name)
            self.files.item(self.files.count() - 1).setToolTip(path)
        if inputs:
            description = self.describe(inputs)
            self.details.setPlainText(description.partition("\n\n")[2] if item else description)
        if not plot:
            return
        curves = [curve for curve in plot.curves if curve.x is not None and curve.x.size]
        # Use exact q coordinates. Never resample different grids or infer missing measurements.
        compatible = (len(curves) > 1 and len(curves) == len(plot.curves)
                      and curves[0].x.size > 1 and np.all(np.isfinite(curves[0].x))
                      and np.all(np.diff(curves[0].x) > 0)
                      and all(np.array_equal(c.x, curves[0].x) for c in curves[1:])
                      and all(np.isfinite(c.y).any() for c in curves))
        self.view_mode.setVisible(bool(compatible))
        if compatible and self.view_mode.currentIndex() == 1:
            x = curves[0].x
            mid = (x[1:] + x[:-1]) / 2
            edges = np.r_[2*x[0]-mid[0], mid, 2*x[-1]-mid[-1]]
            xx, yy = np.meshgrid(edges, np.arange(len(curves)+1) + .5)
            intensity = np.stack([c.y for c in curves])
            self.plot.addItem(pg.PColorMeshItem(xx, yy, intensity, colorMap=pg.colormap.get("viridis")))
            self.plot.setLabel("bottom", curves[0].x_label)
            self.plot.setLabel("left", label("measurement"))
        else:
            self.draw_curves(plot)
        self.plot.autoRange()
        if record and item and inputs != record.draft:
            self.applied.setText(label("last") + " · " + self.describe(record.draft).replace("\n", "  "))
        else:
            self.applied.setText(plot.title)

    def draw_curves(self, plot):
        for index, curve in enumerate(plot.curves):
            if curve.x is not None:
                self.plot.plot(curve.x, curve.y, pen=pg.mkPen(pg.intColor(index, hues=max(3,len(plot.curves)), minHue=185, maxHue=495, sat=165, maxValue=215), width=2))
                self.plot.setLabel("bottom", curve.x_label)
                self.plot.setLabel("left", curve.y_label)
