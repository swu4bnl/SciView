# SciView Tests

## Run Tests

Run the required test suite:

```bash
pixi run test
```

Run one test file:

```bash
pixi run python -m pytest tests/test_image_viewer.py
```

## Test Scope

Keep a flat, feature-based suite:

| File | Retained coverage |
| --- | --- |
| [test_figure_edit.py](test_figure_edit.py) | A Notebook figure and the scientific tabs, on REAL SciAnalysis reductions of small synthetic images (skipped without SciAnalysis): Reduction, Batch and a Waterfall give the same curves; the strip's Changed, Revert, Close and Update; Undo/Redo, failed images, save, reopen and moved documents; shutdown during a calculation |
| [test_figure_legend.py](test_figure_legend.py) | The legend beside a curve figure, in the real page and tabs: long and equal file names, selection, the controls on the right, show/hide, the pencil that renames, color and line, reorder, remove, Undo/Redo, save and reopen; a choice for all curves after single ones; a figure's files changed from Image Browser, added with its recorded analysis while the tabs hold another draft and taken out by unchecking, as one Undo step; images checked for a figure with the mouse and the keyboard in Image Browser's one list: rows in their folder's order, checked rows of other folders above them, checkbox against name, Ctrl, Shift, Space, Ctrl+A, a held checkbox, a held name, equal names, gray names of the figure's files, additions in their folder's order, the pinned reference first in the list, set aside and back, what is on screen after going to another tab and back, no file opened by keyboard focus; a figure left with no source, given sources again, and Undo; cancelled and late additions; the strip while the legend changes the figure |
| [test_image_collection.py](test_image_collection.py) | Ordered selection, comparison arithmetic, frozen waterfall settings, raw export, notebook persistence and failed-save integrity |
| [test_image_io.py](test_image_io.py) | Local discovery, filtering/sorting, float-TIFF integrity and export rejection |
| [test_image_viewer.py](test_image_viewer.py) | Display/data separation, comparison/export and cross-tab workflows; in Image Browser, with the mouse and the keyboard: a row's pin offer against its pinned state, the displayed row's marker, a name filter marked at its field and cleared, Save data against Snapshot, a weight above 100%; color limits that leave the other tabs' plots alone |
| [test_image_playback.py](test_image_playback.py) | Selection/navigation, the Play button after each way playback stops, asynchronous reads, shutdown, annotation isolation and browser-to-notebook save/reopen workflow |
| [test_mask_drawing.py](test_mask_drawing.py) | Pixel footprints, transactional edits, cancellation and undo/redo |
| [test_numeric_fields.py](test_numeric_fields.py) | Number fields in Calibration, Reduction and Transform through the keyboard, the mouse and the wheel: a typed number applied on Enter or on leaving the field, held steps gathered into one recalculation, a wheel turn that scrolls the panel until a field has focus, energy and wavelength as one value, and bounds that are not scientific |
| [test_notebook_objects.py](test_notebook_objects.py) | Reduction/Transform results as notebook objects: provenance, previews, mixed-object save/reopen, legacy manifests, and the tab → Notebook → edit → save → reopen workflow |
| [test_tiled_workflow.py](test_tiled_workflow.py) | Mocked remote discovery/loading and local use without Tiled |
| [test_ui_messages.py](test_ui_messages.py) | Catalog integrity, translation boundaries and scientific glyph support |

Organize retained tests around user tasks and main workflows. Assert meaningful
outputs and scientific correctness, not one test per feature or helper.
Examples include:

- Image coordinates and display transformations.
- Source-data preservation.
- Shared image and display state.
- Mask composition and boundary handling.
- Connecting to a data source, finding a scan, and loading detector data.
- Continuing local work when an external data source is unavailable.
- Application installation and startup.

Keep focused scientific regressions when they protect interpretation or source
data; do not combine unrelated cases merely to reduce test counts. Remove
temporary probes after the focused change passes. Do not keep tests that only
assert private fields, exact callback counts, individual appearance controls,
cache mechanics, removed controls, or unfinished external-service behavior.

Mock external services. Do not require network access, authentication, live beamline services, or large detector files.

## Performance Diagnostics

Use `pixi run benchmark-ui` for native startup and appearance timings. This is
an opt-in developer tool, not a timing-gated pytest suite. See the
[benchmark guidance](../docs/UI_CONTROL_ARCHITECTURE.md#measuring-startup-and-appearance-changes)
for scope, isolation, and comparison limits.

## Test Installation

Check the current environment:

```bash
pixi run verify-installation
```

Test installation in a temporary workspace:

```bash
pixi run test-installation
```

The `Installation` workflow tests Windows, macOS, and Red Hat UBI 8.10.
