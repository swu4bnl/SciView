"""An analysis has an editable recipe and a separate, immutable last successful run."""
from dataclasses import dataclass, field
from uuid import uuid4
from copy import deepcopy

from sciview.core.notebook import CurveFigure, PlotState, object_signature
from sciview.processing.figure_processing import FigureProcessing, WaterfallInputs
from sciview.processing.waterfall import notebook_waterfall


@dataclass
class Workflow:
    name: str
    inputs: WaterfallInputs
    id: str = field(default_factory=lambda: uuid4().hex)
    result: CurveFigure | None = None
    undo: list = field(default_factory=list)
    redo: list = field(default_factory=list)
    message: str = ""

    def edit(self, inputs):
        if inputs != self.inputs:
            self.undo.append(self.inputs)
            del self.undo[:-50]
            self.redo.clear()
            self.inputs = inputs
            self.message = ""

    def step(self, backwards):
        source, target = (self.undo, self.redo) if backwards else (self.redo, self.undo)
        if source:
            target.append(self.inputs)
            self.inputs = source.pop()
            self.message = ""

    def request(self):
        return FigureProcessing(self.inputs).request()[0]

    def accept(self, run):
        if run.cancelled or len(run.curves) != len(run.request.paths) or not run.curves:
            raise ValueError("Calculation cancelled or incomplete")
        for curve in run.curves:
            if curve.result is None:
                raise ValueError(curve.error or "Incomplete calculation")
        result = notebook_waterfall(run, PlotState(), self.name)
        result.provenance["workflow_id"] = self.id
        result.provenance["run_id"] = result.id
        self.result = result
        self.message = ""

    def snapshot(self):
        if self.result is None:
            raise ValueError("No completed result")
        return deepcopy(self.result)

    def draft(self):
        plot = CurveFigure(self.name, [], [], {}, PlotState(), id=self.id)
        FigureProcessing(self.inputs).sync_setup(plot)
        if self.inputs.applied_mask is not None and plot.mask is None:
            raise ValueError("Mask and calibration have incompatible detector dimensions")
        return plot

    def signature(self):
        return (object_signature(self.draft()), object_signature(self.result) if self.result else None)

