"""The legend beside a curve figure: the list of its sources, what is done to them there, and how more are added.

These run the real page, the real tabs and the real reduction on small detector-like images.
"""
import shutil
import threading
import time
import warnings
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QListWidget, QStyleOptionViewItem

pytest.importorskip("SciAnalysis")

from sciview.core.notebook import CurveStyle
from sciview.data.notebook import load_notebook
from sciview.interfaces.stable_qt.widgets import figure_edit, notebook_editor
from sciview.interfaces.text import tr
from sciview.masking.layers import MaskLayer
from sciview.processing.plot_rendering import figure_preview_png
from sciview.processing.waterfall import default_spacing
from test_figure_edit import same_curve, shell, start, wait_until  # noqa: F401 - the fixtures start the application


def images(folder, names, first=1, shape=(240, 200)):
    """Detector images like the shell's own: the same rings, brighter from file to file."""
    folder.mkdir(parents=True, exist_ok=True)
    y, x = np.mgrid[:shape[0], :shape[1]]
    radius = np.hypot(x - 100, y - 120)
    rings = 400 * np.exp(-((radius - 60) / 6) ** 2) + 200 * np.exp(-((radius - 95) / 5) ** 2)
    paths = []
    for index, name in enumerate(names):
        Image.fromarray((50 + (first + index) * rings).astype(np.float32)).save(folder / name)
        paths.append(str(folder / name))
    return paths


class Legend:
    """The legend of the one figure in the text, through the page's own elements and events."""

    def __init__(self, shell):
        self.shell = shell

    def run(self, code):
        """Run ``code`` in the page once it shows the figure as the document has it.

        ``card`` is the figure, ``rows`` its legend rows and ``fire`` sends an element an event.
        """
        script = (
            "(() => { const card = document.querySelector('.plot-card[data-object-id=\"%s\"]');"
            " if (!card) return 'no figure';"
            " const rows = [...card.querySelectorAll('.legend-entry')];"
            " const kinds = {key: KeyboardEvent, pointer: PointerEvent, input: Event, change: Event};"
            " const fire = (element, type, more = {}) => element.dispatchEvent("
            "   new (kinds[Object.keys(kinds).find(kind => type.startsWith(kind))] || MouseEvent)("
            "     type, {bubbles: true, cancelable: true, ...more}));"
            " %s })()"
        ) % (self.shell.figure().id, code)
        deadline = time.monotonic() + 30
        while True:
            value = []
            self.shell.results.notebook.page.runJavaScript(script, value.append)
            wait_until(lambda: bool(value))
            if value[0] != "no figure":
                return value[0]
            assert time.monotonic() < deadline
            QTest.qWait(20)

    def change(self, code):
        """Do something in the page that changes the figure; the version that results."""
        before = self.shell.figure()
        self.run(code + "; return true;")
        wait_until(lambda: self.shell.figure() is not before)
        return self.shell.figure()

    def spot(self, selector):
        """Where an element of the figure is in the page, brought into view."""
        x, y = self.run(
            f"const element = card.querySelector({selector!r}); element.scrollIntoView({{block: 'nearest'}});"
            " const box = element.getBoundingClientRect(); return [box.left + box.width / 2, box.top + box.height / 2];"
        )
        return QPoint(round(x), round(y))

    def press(self, selector):
        """A real mouse click on an element of the figure."""
        QTest.mouseClick(self.shell.results.notebook.view.focusProxy(), Qt.MouseButton.LeftButton, pos=self.spot(selector))

    def rest_on(self, selector):
        """The pointer comes to rest on an element of the figure."""
        page, place = self.shell.results.notebook.view.focusProxy(), self.spot(selector)
        QTest.mouseMove(page, place + QPoint(0, 3))
        QTest.mouseMove(page, place)

    def names(self):
        return self.run("return rows.map(row => row.querySelector('.legend-name').textContent);")

    def status(self):
        """What the legend says about files being added; None while it says nothing."""
        return self.run(
            "const status = card.querySelector('.legend-status');"
            " return status.hidden ? null : status.querySelector('span').textContent;"
        )


def calculating():
    return [
        worker for worker in QApplication.instance().findChildren(figure_edit.Calculation) if worker.isRunning()
    ]


PANEL = "document.getElementById('figure-settings')"


def choose_sources(shell, legend):
    """Press the legend's Add sources: Image Browser comes up, and the strip is for this figure."""
    legend.run("card.querySelector('[data-legend-action=\"add-sources\"]').click(); return true;")
    wait_until(lambda: shell.edit.adding and shell.window.tab_widget.currentWidget() is shell.browser)


def listed(shell):
    """Image Browser's list as it is read from the top: each file with its checkbox.

    ``"x"`` is checked, ``""`` is not; None where rows have no checkbox.
    """
    files = shell.browser.folder_files_list
    rows = []
    for item in (files.item(index) for index in range(files.count())):
        if item.data(Qt.ItemDataRole.UserRole + 1) == "dir":
            continue
        if item.data(Qt.ItemDataRole.CheckStateRole) is None:
            mark = None
        else:
            mark = "x" if item.checkState() == Qt.CheckState.Checked else ""
        rows.append((item.data(Qt.ItemDataRole.UserRole), mark))
    return rows


def selection(shell):
    return list(shell.browser.session_manager.collection.selected_paths)


def looked_at(shell):
    """The image Image Browser holds as the one being looked at."""
    return (shell.browser.session_manager.get_current_image(load_data=False) or {}).get("path")


def on_screen(shell):
    """The files whose rows Image Browser marks as the image on screen, and the listed files its viewer shows.

    The viewer has a file's pixels as whole counts.
    """
    files, shown = shell.browser.folder_files_list, shell.browser.image_viewer.source_array
    marked = [
        item.data(Qt.ItemDataRole.UserRole) for item in (files.item(index) for index in range(files.count()))
        if item.data(Qt.ItemDataRole.UserRole + 2)
    ]
    return marked, [path for path, _mark in listed(shell) if np.allclose(np.asarray(Image.open(path)), shown, atol=1)]


def ink(shell, path):
    """The color Image Browser's list writes a file's name in; a theme's gray may be its text color made fainter."""
    files = shell.browser.folder_files_list
    option = QStyleOptionViewItem()
    option.initFrom(files)
    files.itemDelegate().initStyleOption(option, files.indexFromItem(shell.row(path)))
    return option.palette.color(QPalette.ColorRole.Text).name(QColor.NameFormat.HexArgb)


def test_the_legend_lists_a_figures_files_and_what_is_done_there_is_undone_saved_and_reopened(
    start, tmp_path, monkeypatch,
):
    shell = start()
    # A temperature series: eighteen long names that differ in the middle and at the end.
    long_names = [
        f"PEO-b-PS_thinfilm_annealed_th0.150_x-1.250_{30 + 10 * index:03d}C_10.00s_{1840000 + index}_waxs.tif"
        for index in range(18)
    ]
    shell.paths = paths = images(shell.folder, long_names)
    shell.load_images()
    shell.window.new_waterfall()
    first = shell.calculate()
    notebook, legend = shell.results.notebook, Legend(shell)
    arrays = {curve.source: (curve.x, curve.y) for curve in first.curves}
    versions = [first]

    def stands(plot):
        """A version of the figure: every file still has the very arrays that were calculated for it."""
        versions.append(plot)
        assert [curve.source for curve in plot.curves] == plot.sources
        assert [curve.index for curve in plot.curves] == list(range(len(plot.sources)))
        assert all(curve.x is arrays[curve.source][0] and curve.y is arrays[curve.source][1] for curve in plot.curves)
        return plot

    def place(path):
        return shell.figure().sources.index(path)

    # Nothing done in the legend below calculates anything.
    calculations = []
    for module in (figure_edit, notebook_editor):
        monkeypatch.setattr(module, "run_waterfall", lambda *args, **kwargs: calculations.append(args))

    # Each row goes by its file's name as it is; where the file is can be read by resting on the row.
    assert legend.names() == long_names
    assert legend.run("return rows[3].title;") == paths[3]
    assert legend.run("return card.querySelector('.legend-path, .legend-detail') === null;")

    # A row selects its curve and a curve in the plot selects its row; neither is a change to the figure,
    # and neither opens anything.
    legend.run("rows[3].click(); return true;")
    wait_until(lambda: first.state.selected_index == 3)
    legend.run("rows[4].querySelector('.legend-name').click(); return true;")
    wait_until(lambda: first.state.selected_index == 4)
    legend.run("fire(card.querySelector('svg path[data-curve-index=\"5\"]'), 'click'); return true;")
    wait_until(lambda: first.state.selected_index == 5)
    assert legend.run("return rows.map(row => row.classList.contains('active')).indexOf(true);") == 5
    assert legend.run(f"return {PANEL}.hidden && card.querySelector('.legend-rename') === null;")
    assert shell.figure() is first and len(shell.document.objects) == 1

    # The colored symbol of a row selects its curve and opens that curve's controls on the other side of the plot.
    legend.run("rows[7].querySelector('.curve-swatch').click(); return true;")
    wait_until(lambda: first.state.selected_index == 7)
    assert legend.run(
        f"const section = {PANEL}.querySelector('[data-settings-section=\"selected\"]');"
        f" return [card.contains({PANEL}), {PANEL}.hidden, section.hidden,"
        " section.querySelector('.selected-curve-name').textContent];"
    ) == [True, False, False, long_names[7]]
    # The panel closes and opens again; the selection is the legend's.
    legend.run("document.getElementById('close-figure-settings').click(); return true;")
    assert legend.run(f"return {PANEL}.hidden;") and first.state.selected_index == 7
    legend.run("rows[5].querySelector('.curve-swatch').click(); return true;")
    wait_until(lambda: first.state.selected_index == 5)
    assert legend.run(f"return {PANEL}.querySelector('.selected-curve-name').textContent;") == long_names[5]
    assert shell.figure() is first and len(shell.document.objects) == 1

    # Hiding keeps the file and its curve; the earlier version is as it was.
    hidden = stands(legend.change("rows[2].querySelector('[data-legend-action=\"visibility\"]').click()"))
    assert hidden.state.hidden_sources == [paths[2]] and not first.state.hidden_sources
    assert legend.run("return card.querySelector('svg g[data-curve-index=\"2\"]') === null;")
    assert legend.run("return rows[2].classList.contains('muted');")

    # With the mouse: a name selects its row, however often it is clicked, and never starts naming.
    legend.press(".legend-entry:nth-child(7) .legend-name")
    wait_until(lambda: hidden.state.selected_index == 6)
    for _ in range(2):
        legend.press(".legend-entry:nth-child(6) .legend-name")
        wait_until(lambda: hidden.state.selected_index == 5)
        QTest.qWait(450)
    assert legend.run("return card.querySelector('.legend-rename') === null;") and shell.figure() is hidden
    # The pencil beside the name is what names the curve; with the pointer on it the name is outlined as
    # text that can be edited. A name is for the figure only.
    pencil = ".legend-entry:nth-child(6) [data-legend-action=\"rename\"]"
    legend.rest_on(pencil)
    wait_until(lambda: legend.run(
        "const hint = card.querySelector('.figure-edit-hint'), name = rows[5].querySelector('.legend-name').getBoundingClientRect(),"
        " box = hint.getBoundingClientRect();"
        " return !hint.hidden && box.left <= name.left && box.right >= name.right;"
    ))
    legend.press(pencil)
    wait_until(lambda: legend.run("return rows[5].querySelector('.legend-rename') !== null;"))
    named = stands(legend.change(
        "const name = rows[5].querySelector('.legend-rename'); name.value = '100 °C, annealed';"
        " fire(name, 'keydown', {key: 'Enter'})"
    ))
    assert named.figure.legend_names == {5: "100 °C, annealed"} and named.sources == paths
    assert legend.names()[5] == "100 °C, annealed" and Path(paths[5]).is_file()

    # A color is shown while it is tried and is one change when it is chosen; so is a width while it is typed.
    color = f"{PANEL}.querySelector('[data-curve-control=\"color\"]')"
    assert legend.run(
        f"const color = {color}; color.value = '#ff0000'; fire(color, 'input');"
        " return card.querySelector('svg g[data-curve-index=\"5\"] path').getAttribute('stroke');"
    ) == "#ff0000"
    QTest.qWait(200)
    assert shell.figure() is named
    colored = stands(legend.change(f"fire({color}, 'change')"))
    assert colored.state.curve_styles[5].color == "#ff0000"
    assert legend.run("return rows[5].querySelector('.curve-swatch').style.backgroundColor;") == "rgb(255, 0, 0)"
    dashed = stands(legend.change(
        f"const style = {PANEL}.querySelector('select[data-curve-control=\"line_style\"]');"
        " style.value = 'dash'; fire(style, 'change')"
    ))
    assert dashed.state.curve_styles[5].line_style == "dash"
    width = f"{PANEL}.querySelector('input[data-curve-control=\"line_width\"]')"
    assert legend.run(
        f"const width = {width}; for (const value of ['2', '3', '4']) {{ width.value = value; fire(width, 'input'); }}"
        " return card.querySelector('svg g[data-curve-index=\"5\"] path').getAttribute('stroke-width');"
    ) == "6.8"
    QTest.qWait(200)
    assert shell.figure() is dashed
    wide = stands(legend.change(f"fire({width}, 'change')"))
    assert wide.state.curve_styles[5].line_width == 4 and len(shell.document.objects) == len(versions)

    def follows(plot, selected):
        """The name, the look and the selection are a file's, wherever it stands; so is what is hidden."""
        at = plot.sources.index(paths[5])
        assert plot.figure.legend_names == {at: "100 °C, annealed"}
        assert plot.state.selected_index == plot.sources.index(selected)
        assert list(plot.state.curve_styles) == [at] and plot.state.curve_styles[at].color == "#ff0000"
        assert plot.state.hidden_sources == [paths[2]]

    # The order of the list is the order of the figure: by the keyboard and by dragging.
    for expected in (4, 3):
        moved = stands(legend.change(
            f"rows[{place(paths[5])}].focus(); fire(rows[{place(paths[5])}], 'keydown', {{key: 'ArrowUp', altKey: true}})"
        ))
        assert place(paths[5]) == expected
        follows(moved, paths[5])
    assert moved.sources == paths[:3] + [paths[5], paths[3], paths[4]] + paths[6:]
    # The keyboard stays on the row it moved.
    assert legend.run("return rows.indexOf(document.activeElement);") == 3
    lowered = stands(legend.change("fire(rows[3], 'keydown', {key: 'ArrowDown', altKey: true})"))
    assert lowered.sources == paths[:3] + [paths[3], paths[5], paths[4]] + paths[6:]
    dragged = stands(legend.change(
        "const from = rows[0].getBoundingClientRect(), to = rows[2].getBoundingClientRect();"
        " fire(rows[0].querySelector('.legend-grip'), 'pointerdown', {button: 0, clientX: from.left + 4, clientY: from.top + 4});"
        " fire(window, 'pointermove', {clientX: to.left + 4, clientY: to.bottom - 2});"
        " fire(window, 'pointerup', {clientX: to.left + 4, clientY: to.bottom - 2})"
    ))
    order = [paths[1], paths[2], paths[0], paths[3], paths[5], paths[4]] + paths[6:]
    assert dragged.sources == order
    # The row that was dragged is the selected one.
    follows(dragged, paths[0])

    # Removing takes the file out of the figure, not off the disk.
    removed = stands(legend.change("rows[0].querySelector('[data-legend-action=\"remove\"]').click()"))
    assert removed.sources == order[1:] and Path(paths[1]).is_file()
    follows(removed, paths[0])
    assert legend.run("return card.querySelector('.plot-count').textContent;") == tr("notebook.curve_count", count=17)

    # Every one of these is a step of the document: Undo walks back through them and Redo forward again.
    legend.run("rows[0].focus(); fire(rows[0], 'keydown', {key: 'z', ctrlKey: true}); return true;")
    wait_until(lambda: shell.figure() is dragged)
    for earlier in reversed(versions[:-2]):
        shell.undo()
        wait_until(lambda: shell.figure() is earlier)
    assert shell.figure() is first and legend.names()[5] == long_names[5]
    for later in versions[1:]:
        shell.redo()
        wait_until(lambda: shell.figure() is later)
    assert not calculations

    # Saved, moved with its assets and reopened, the figure is as it was left.
    shown = legend.names()
    book = tmp_path / "book"
    book.mkdir()
    notebook.document.path = book / "notebook.md"
    assert notebook.save()
    assert list(load_notebook(book / "notebook.md").objects) == [removed.id]
    # The picture kept with the text has room for its plot beside names this long.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert figure_preview_png(removed, (455, 320))
    elsewhere = shutil.move(str(book), str(tmp_path / "elsewhere"))
    assert notebook.open_document(Path(elsewhere) / "notebook.md")
    wait_until(lambda: notebook.editor_ready and [item.id for item in shell.shown()] == [removed.id])
    reopened = shell.figure()
    assert reopened is not removed and reopened.sources == removed.sources
    assert reopened.figure.legend_names == removed.figure.legend_names
    assert reopened.state.curve_styles == removed.state.curve_styles
    assert reopened.state.hidden_sources == [paths[2]]
    for curve, original in zip(reopened.curves, removed.curves):
        assert curve.source == original.source
        np.testing.assert_array_equal(curve.x, original.x)
        np.testing.assert_array_equal(curve.y, original.y)
    assert legend.names() == shown
    assert legend.run("return rows[0].classList.contains('muted');")


def test_a_choice_for_all_curves_is_every_curves_and_undo_brings_their_own_back(shell):
    legend = Legend(shell)
    shell.window.new_waterfall()
    first = shell.calculate()

    def own(control, value, index=1):
        """Set one thing of one curve in the panel beside the plot."""
        legend.run(f"rows[{index}].querySelector('.curve-swatch').click(); return true;")
        wait_until(lambda: shell.figure().state.selected_index == index)
        return legend.change(
            f"const control = {PANEL}.querySelector('[data-curve-control=\"{control}\"]');"
            f" control.value = '{value}'; fire(control, 'change')"
        )

    def for_all(section, kind, value):
        return legend.change(
            f"const control = {PANEL}.querySelector('[data-settings-section=\"{section}\"] {kind}');"
            f" control.value = '{value}'; fire(control, 'change')"
        )

    own("color", "#ff0000")
    own("line_style", "dash")
    own("line_width", "5")
    own("gain", "2")
    styled = own("color", "#00ff00", index=2)
    assert styled.state.curve_styles[1] == CurveStyle("#ff0000", "dash", 5.0, 2.0, 1.0)

    # A width for all curves is the width of the one that had its own; its color, line and scaling stay.
    widened = for_all("curves", "input[type=\"number\"]", "2")
    assert widened.state.default_line_width == 2
    assert widened.state.curve_styles[1] == CurveStyle("#ff0000", "dash", None, 2.0, 1.0)
    # The selected curve, the last one, is drawn heavier than its width.
    assert legend.run(
        "return [0, 1, 2].map(index => card.querySelector(`svg g[data-curve-index=\"${index}\"] path`).getAttribute('stroke-width'));"
    ) == ["2", "2", "3.4"]
    # So with the line style, and with the palette for the colors.
    dotted = for_all("curves", "select", "dot")
    assert dotted.state.curve_styles[1] == CurveStyle("#ff0000", None, None, 2.0, 1.0)
    recolored = for_all("waterfall", "select", "plasma")
    assert recolored.state.curve_styles == {1: CurveStyle(gain=2.0)}
    strokes = legend.run(
        "return [0, 1, 2].map(index => card.querySelector(`svg g[data-curve-index=\"${index}\"] path`).getAttribute('stroke'));"
    )
    assert len(set(strokes)) == 3 and not {"#ff0000", "#00ff00"} & set(strokes)

    # A change to the selected curve afterwards is that curve's alone.
    alone = own("line_width", "6")
    assert alone.state.curve_styles == {1: CurveStyle(line_width=6.0, gain=2.0)}
    assert alone.state.default_line_width == 2

    # Undo is the way back: each step returns what the curves had of their own.
    for earlier in (recolored, dotted, widened, styled):
        shell.undo()
        wait_until(lambda: shell.figure() is earlier)
    assert shell.figure().state.curve_styles[1].line_width == 5 and shell.figure().state.curve_styles[2].color == "#00ff00"
    assert first.state.curve_styles == {}


def test_separation_follows_a_held_button_and_a_whole_press_is_one_step_of_undo(shell):
    legend = Legend(shell)
    shell.window.new_waterfall()
    first = shell.calculate()
    step = default_spacing(first) / 10

    def versions():
        return len(shell.document.versions(first.id))

    def button(which):
        return f"{PANEL}.querySelector('[data-spacing-step=\"{which}\"]')"

    def press(which):
        return f"fire({button(which)}, 'pointerdown'); fire({button(which)}, 'pointerup')"

    top_curve = "return card.querySelector('svg g[data-curve-index=\"2\"] path').getAttribute('d');"
    legend.run("card.querySelector('[data-plot-action=\"settings\"]').click(); return true;")
    wait_until(lambda: legend.run(f"return Boolean({button('more')});"))

    # A press and release is one step of the figure's own size, and one version.
    pressed = legend.change(press("more"))
    assert pressed.state.spacing == pytest.approx(first.state.spacing + step) and versions() == 2

    # Held, the plot follows at once while the document stays as it is.
    drawn = legend.run(top_curve)
    legend.run(f"fire({button('more')}, 'pointerdown'); return true;")
    assert legend.run(top_curve) != drawn
    QTest.qWait(1200)
    assert legend.run(top_curve) != drawn and shell.figure() is pressed and versions() == 2
    # Letting go is one change, of more steps than an even pace would have made in that time.
    held = legend.change(f"fire({button('more')}, 'pointerup')")
    steps = (held.state.spacing - pressed.state.spacing) / step
    assert steps == pytest.approx(round(steps)) and round(steps) >= 6 and versions() == 3

    # Undo takes back the whole hold, then the single press.
    for earlier in (pressed, first):
        shell.undo()
        wait_until(lambda: shell.figure() is earlier)

    # A held key repeats by itself and is one change as well; separation ends at zero.
    kept = versions()
    flat = legend.change(
        f"for (let repeat = 0; repeat < 40; repeat += 1) fire({button('less')}, 'keydown', {{key: ' '}});"
        f" fire({button('less')}, 'keyup', {{key: ' '}})"
    )
    assert flat.state.spacing == 0 and versions() == kept + 1
    # At zero there is nothing less to make a change of.
    legend.run(press("less") + "; return true;")
    QTest.qWait(300)
    assert shell.figure() is flat
    # Two quick presses are two steps, the second from where the first left the plot.
    legend.run(press("more") + "; " + press("more") + "; return true;")
    wait_until(lambda: shell.figure().state.spacing == pytest.approx(2 * step))
    assert versions() == kept + 3


def test_a_figures_files_are_changed_from_image_browser_with_the_analysis_it_records(shell, tmp_path, monkeypatch):
    notebook, legend, browser = shell.results.notebook, Legend(shell), shell.browser
    gap = np.zeros((240, 200), dtype=bool)
    gap[:, 150:154] = True
    shell.mask.set_layers([MaskLayer(gap, "Module gap")])
    shell.window.new_waterfall()
    first = shell.calculate()
    np.testing.assert_array_equal(first.mask, gap)

    # The tabs go on to something else: another beam centre, no mask, more bins.
    shell.window.show_processing_tab("calibration")
    shell.calibration.spin_x.setValue(90)
    shell.calibration.calibrate_and_update_status()
    shell.mask.set_layers([])
    bins = shell.reduction._operation_param_widgets["circular_average"]["bins_relative"]
    bins.setValue(bins.value() * 2)
    draft = shell.reduction.analysis()
    shell.window._show_notebook()

    # Another folder: files of the same names, one that is no image, one of another detector and one that will be gone.
    second = tmp_path / "second"
    good = images(second, [Path(path).name for path in shell.paths[:2]], first=5)
    broken = second / "interrupted_waxs.tif"
    broken.write_bytes(b"not an image")
    (other,) = images(second, ["other_detector_waxs.tif"], shape=(120, 100))
    (missing,) = images(second, ["never_kept_waxs.tif"])
    calculated = []
    run_waterfall = notebook_editor.run_waterfall

    def recorded(request, **options):
        calculated.append(list(request.paths))
        return run_waterfall(request, **options)

    monkeypatch.setattr(notebook_editor, "run_waterfall", recorded)

    # Add sources goes to Image Browser. The strip is for this figure; what was selected there before is
    # not taken for it: the checked rows are the files it has.
    shell.select(shell.paths[:2])
    choose_sources(shell, legend)
    edit = shell.edit
    assert selection(shell) == shell.paths and listed(shell) == [(path, "x") for path in shell.paths]
    assert edit.title.text() == first.title and edit.count.text() == tr("notebook.edit_select_to_add")
    assert edit.action.text() == tr("notebook.edit_add_to_figure") and not edit.action.isEnabled()
    assert edit.close_button.text() == tr("results.cancel") and not edit.revert_button.isVisible()
    assert figure_edit.changed_parts(shell.reduction.analysis(), draft) == []

    # The name of a file the figure has shows the image, as anywhere.
    shell.click(shell.paths[1])
    wait_until(lambda: looked_at(shell) == shell.paths[1])
    assert selection(shell) == shell.paths
    # With every row unchecked the figure is to have no file: a change like another, made when it is confirmed.
    shell.click(shell.paths[0], "checkbox")
    shell.click(shell.paths[2], "checkbox", Qt.KeyboardModifier.ShiftModifier)
    assert selection(shell) == [] and edit.count.text() == tr("notebook.edit_to_remove", count=3)
    assert edit.action.text() == tr("notebook.edit_update_sources") and edit.action.isEnabled()
    assert shell.figure() is first
    shell.click(shell.paths[0], "checkbox")
    shell.click(shell.paths[2], "checkbox", Qt.KeyboardModifier.ShiftModifier)
    assert selection(shell) == shell.paths and edit.count.text() == tr("notebook.edit_select_to_add")

    # In another folder the figure's files are rows above the folder's own. Files of their names there
    # are not the figure's.
    browser._go_to_folder(str(second))
    chosen = [str(broken), missing, other, good[0], good[1]]
    assert listed(shell) == [*((path, "x") for path in shell.paths), *((path, "") for path in chosen)]
    # Checked from the last row up, and by Space on the row that is looked at: their order is the folder's.
    for path in reversed(chosen[:4]):
        shell.click(path, "checkbox")
    shell.click(good[1])
    QTest.keyClick(browser.folder_files_list, Qt.Key.Key_Space)
    assert selection(shell) == [*shell.paths, *chosen]
    assert listed(shell) == [(path, "x") for path in (*shell.paths, *chosen)]
    assert edit.count.text() == tr("notebook.edit_to_add", count=5) and edit.action.isEnabled()
    Path(missing).unlink()

    edit.action.click()
    assert not edit.isVisible() and shell.window.tab_widget.currentWidget() is shell.results
    wait_until(lambda: shell.figure() is not first)
    added = shell.figure()

    # Only the files that were checked are calculated; they follow the figure's own in the order their folder lists them.
    assert calculated == [chosen] and added.sources == shell.paths + chosen
    for curve, original in zip(added.curves, first.curves):
        assert curve.x is original.x and curve.y is original.y
    assert [curve.x is None for curve in added.curves[3:]] == [True, True, True, False, False]
    assert added.curves[4].error == "file not found" and all(curve.error for curve in added.curves[3:6])
    np.testing.assert_array_equal(added.mask, gap)
    assert added.provenance == first.provenance
    # Rows go by their file names; two files of one name are two rows, each with its own place on it.
    assert legend.names() == [Path(path).name for path in added.sources]
    assert legend.names()[0] == legend.names()[6]
    assert legend.run("return rows.map(row => row.title.split('\\n')[0]);") == added.sources
    assert legend.run(
        "return rows.filter(row => row.classList.contains('failed')).map(row => row.querySelector('.legend-reason').textContent);"
    ) == [curve.error for curve in added.curves if curve.x is None]
    assert legend.run("return card.querySelector('.plot-count').textContent;") == tr(
        "notebook.curve_outcome", count=5, failed=3,
    )
    assert legend.status() is None
    # What the tabs were set to is still there. Image Browser is as it is without a figure taking images:
    # of what was checked, only the image that is looked at is selected.
    assert figure_edit.changed_parts(shell.reduction.analysis(), draft) == []
    assert selection(shell) == [good[1]] and all(mark is None for _path, mark in listed(shell))

    # The new curves are what the figure's own analysis gives: Update from the strip, with nothing changed, repeats them.
    shell.window.edit_figure(added.id)
    assert shell.edit.changed() == []
    updated = shell.calculate()
    assert updated.sources == added.sources
    for curve, original in zip(updated.curves, added.curves):
        assert (curve.x is None) == (original.x is None)
        if curve.x is not None:
            same_curve(curve, original)
    assert np.nanmax(updated.curves[6].y) > 2 * np.nanmax(updated.curves[0].y)
    shell.edit.leave()
    assert figure_edit.changed_parts(shell.reduction.analysis(), draft) == []
    shell.window._show_notebook()

    # Unchecked, a file of the figure is to be taken out of it, a failed one too. Nothing is, until that
    # is confirmed: Cancel leaves the figure as it is.
    choose_sources(shell, legend)
    for path in (str(broken), good[0]):
        shell.click(path, "checkbox")
    assert dict(listed(shell))[str(broken)] == "" and edit.count.text() == tr("notebook.edit_to_remove", count=2)
    assert edit.action.text() == tr("notebook.edit_update_sources") and edit.action.isEnabled()
    edit.close_button.click()
    assert not edit.isVisible() and shell.figure() is updated and len(calculated) == 1
    shell.window._show_notebook()
    # A change whose new file gives no curve is not made: the unchecked file stays too, and the legend says why.
    unreadable = second / "also_interrupted_waxs.tif"
    unreadable.write_bytes(b"not an image")
    (fresh,) = images(second, ["fresh_waxs.tif"], first=7)
    choose_sources(shell, legend)
    browser._go_to_folder(str(second))
    shell.click(str(unreadable), "checkbox")
    shell.click(good[0], "checkbox")
    assert edit.count.text() == f"{tr('notebook.edit_one_to_add')} · {tr('notebook.edit_one_to_remove')}"
    edit.action.click()
    wait_until(lambda: legend.status() is not None and not calculating())
    assert shell.figure() is updated and calculated == [chosen, [str(unreadable)]]
    assert len(shell.document.objects) == 3

    # Confirmed, files taken out and a file added are one change of the figure. An unchecked file of
    # another folder has no row any more. The files that stay keep their curves, and every file stays on disk.
    choose_sources(shell, legend)
    browser._go_to_folder(str(second))
    for path in (str(broken), shell.paths[1], fresh):
        shell.click(path, "checkbox")
    assert shell.paths[1] not in dict(listed(shell))
    assert edit.count.text() == f"{tr('notebook.edit_one_to_add')} · {tr('notebook.edit_to_remove', count=2)}"
    edit.action.click()
    wait_until(lambda: shell.figure() is not updated)
    changed = shell.figure()
    assert changed.sources == [
        source for source in updated.sources if source not in (str(broken), shell.paths[1])
    ] + [fresh]
    assert calculated[-1] == [fresh] and changed.curves[-1].x is not None
    before = {curve.source: curve for curve in updated.curves}
    assert all(curve.x is before[curve.source].x for curve in changed.curves[:-1])
    assert Path(shell.paths[1]).is_file() and broken.is_file() and len(shell.document.objects) == 4
    shell.undo()
    wait_until(lambda: shell.figure() is updated)
    shell.redo()
    wait_until(lambda: shell.figure() is changed)

    # Each of these is a step of the document like any other.
    for earlier in (updated, added):
        shell.undo()
        wait_until(lambda: shell.figure() is earlier)
    shell.undo()
    wait_until(lambda: shell.figure() is first)
    assert legend.names() == [Path(path).name for path in shell.paths]
    shell.redo()
    wait_until(lambda: shell.figure() is added)


def test_rows_keep_their_places_and_checks_outlast_folders_while_a_figure_is_given_images(shell, tmp_path):
    legend, browser = Legend(shell), shell.browser
    files, collection = browser.folder_files_list, browser.session_manager.collection
    paths = shell.paths
    shift, ctrl = Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier
    # More files beside the figure's, another folder with files of the same names, and a third one.
    spare = images(shell.folder, [f"spare_{index}_waxs.tif" for index in range(4)], first=4)
    there = images(tmp_path / "there", ["later_waxs.tif", Path(paths[0]).name, Path(spare[0]).name], first=5)
    (far,) = images(tmp_path / "far", ["far_waxs.tif"], first=9)

    # Ordinary browsing: rows have no checkbox, and what is selected is of the folder shown.
    shell.window.show_processing_tab("image_browser")
    assert listed(shell) == [(path, None) for path in paths] and selection(shell) == paths
    browser._go_to_folder(str(tmp_path / "there"))
    assert selection(shell) == []
    browser._go_to_folder(str(shell.folder))
    shell.select(paths)

    # A new Waterfall takes that selection: its images are checked where they stand, and unchecked there.
    shell.window.new_waterfall()
    shell.window.show_processing_tab("image_browser")
    in_folder = [*paths, *spare]
    assert listed(shell) == [*((path, "x") for path in paths), *((path, "") for path in spare)]
    shell.click(paths[2], "checkbox")
    assert selection(shell) == paths[:2] and [path for path, _mark in listed(shell)] == in_folder
    shell.click(paths[2], "checkbox")
    assert selection(shell) == paths
    # Next goes on to Reduction, where the figure is calculated.
    shell.edit.action.click()
    assert shell.window.tab_widget.currentWidget() is shell.reduction
    first = shell.calculate()
    assert first.sources == paths and all(mark is None for _path, mark in listed(shell))

    # A reference A is pinned for comparison: its row is the first of the list, whatever is looked at.
    shell.window.show_processing_tab("image_browser")
    shell.click(spare[3])
    wait_until(lambda: looked_at(shell) == spare[3])
    shell.click(spare[3], "icon")
    wait_until(lambda: collection.pinned_path == spare[3])
    reference = tr("image_browser.compare.reference_row.tooltip")
    pinned_first = [(path, None) for path in (spare[3], *paths, *spare[:3])]
    assert listed(shell) == pinned_first and reference in shell.row(spare[3]).toolTip()
    # Another image is looked at: its name let go, the reference is on screen and its row is the one marked.
    shell.click(spare[2])
    wait_until(lambda: looked_at(shell) == spare[2] and on_screen(shell) == ([spare[3]], [spare[3]]))
    assert listed(shell) == pinned_first and shell.row(spare[2]).isSelected()
    # Away to another tab and back, by the tabs themselves: the image that is looked at is the one on
    # screen and the one the list marks. The reference stays pinned; it is not put on screen for that.
    bar = shell.window.tab_widget.tabBar()
    for tab in (shell.results, browser):
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(shell.window.tab_widget.indexOf(tab)).center())
        assert shell.window.tab_widget.currentWidget() is tab
    wait_until(lambda: on_screen(shell) == ([spare[2]], [spare[2]]))
    assert collection.pinned_path == spare[3] and shell.row(spare[2]).isSelected() and listed(shell) == pinned_first
    # Another folder, which does not hold the image on screen: the reference is its first row too.
    browser._go_to_folder(str(tmp_path / "there"))
    assert listed(shell)[0] == (spare[3], None) and reference in shell.row(spare[3]).toolTip()
    # Keyboard focus coming to the list opens none of its files.
    shell.window._show_notebook()
    shell.window.show_processing_tab("image_browser")
    files.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.qWait(100)
    assert looked_at(shell) == spare[2] and files.currentRow() == -1
    shell.window._show_notebook()

    # Add sources: the figure's files are checked rows above this folder's own. The image on screen is
    # the one it was, and no row stands for it. Nothing is pinned while the figure is given images.
    choose_sources(shell, legend)
    assert listed(shell) == [*((path, "x") for path in paths), *((path, "") for path in there)]
    assert selection(shell) == paths and looked_at(shell) == spare[2] and not files.selectedItems()
    assert collection.pinned_path is None and browser.comparison_controls_widget.isHidden()
    assert len(browser.findChildren(type(files))) == 1
    # The name of a file the figure has is gray; the name of one that may be added is as anywhere.
    gray, plain = ink(shell, paths[0]), ink(shell, there[0])
    assert gray != plain and {ink(shell, path) for path in paths} == {gray}

    # A checkbox changes what is checked and not what is looked at.
    shell.click(there[0], "checkbox")
    assert selection(shell) == [*paths, there[0]] and looked_at(shell) == spare[2] and not files.selectedItems()
    # A name held while the pointer goes over further rows shows its own image, and none of those it passes.
    held = files.visualItemRect(shell.row(there[0]))
    QTest.mousePress(files.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(held.left() + 150, held.center().y()))
    wait_until(lambda: looked_at(shell) == there[0])
    for path in there[1:]:
        QTest.mouseMove(files.viewport(), QPoint(held.left() + 150, files.visualItemRect(shell.row(path)).center().y()))
    QTest.mouseRelease(
        files.viewport(), Qt.MouseButton.LeftButton,
        pos=QPoint(held.left() + 150, files.visualItemRect(shell.row(there[2])).center().y()),
    )
    QTest.qWait(100)
    assert looked_at(shell) == there[0] and shell.row(there[0]).isSelected() and selection(shell) == [*paths, there[0]]
    # A name shows the image and checks nothing; Space is the checkbox of that row, each time it is pressed.
    shell.click(there[1])
    wait_until(lambda: looked_at(shell) == there[1])
    assert selection(shell) == [*paths, there[0]] and shell.row(there[1]).isSelected()
    for expected in ([*paths, there[0], there[1]], [*paths, there[0]]):
        QTest.keyClick(files, Qt.Key.Key_Space)
        assert selection(shell) == expected and looked_at(shell) == there[1]
    # Ctrl and a click on a name checks that row, as it adds a row to an ordinary selection.
    shell.click(there[2], modifier=ctrl)
    assert selection(shell) == [*paths, there[0], there[2]] and looked_at(shell) == there[1]
    assert listed(shell) == [*((path, "x") for path in paths), (there[0], "x"), (there[1], ""), (there[2], "x")]
    # Checked again, a file is where its folder lists it, not after the ones checked before it.
    shell.click(there[1], "checkbox")
    assert selection(shell) == [*paths, *there]
    shell.click(there[1], "checkbox")
    # The arrow keys go to the next row and show it.
    QTest.keyClick(files, Qt.Key.Key_Down)
    wait_until(lambda: looked_at(shell) == there[2])
    assert shell.row(there[2]).isSelected() and selection(shell) == [*paths, there[0], there[2]]

    # In the figure's own folder its files are in their places, each once; what was checked elsewhere is
    # above. Equal names are different files. A name is gray for a file of the figure, checked or not, and
    # for no other, checked or not.
    browser._go_to_folder(str(shell.folder))
    assert listed(shell) == [(there[0], "x"), (there[2], "x"), *((path, "x") for path in paths), *((path, "") for path in spare)]
    assert shell.row(there[2]).text() == shell.row(spare[0]).text()
    assert shell.row(there[2]).toolTip() != shell.row(spare[0]).toolTip()
    assert shell.row(there[2]).isSelected()
    assert {ink(shell, path) for path in paths} == {gray} and {ink(shell, path) for path in (there[0], *spare)} == {plain}

    # Shift and a click give the rows from the one checked last to this one the state the clicked one gets.
    shell.click(spare[0], "checkbox")
    shell.click(spare[2], "checkbox", shift)
    assert selection(shell) == [*paths, there[0], there[2], *spare[:3]]
    shell.click(spare[1], "checkbox")
    shell.click(spare[2], modifier=shift)
    assert selection(shell) == [*paths, there[0], there[2], spare[0]]
    # Ctrl+A checks the rows of the folder shown, as it selects them otherwise: a file of the figure that
    # was unchecked is one of them. What is checked of other folders stays, and so does the image looked at.
    shell.click(paths[1], "checkbox")
    assert ink(shell, paths[1]) == gray and shell.row(paths[1]).flags() & Qt.ItemFlag.ItemIsEnabled
    assert shell.edit.count.text() == f"{tr('notebook.edit_to_add', count=3)} · {tr('notebook.edit_one_to_remove')}"
    QTest.keyClick(files, Qt.Key.Key_A, ctrl)
    assert selection(shell) == [*paths, there[0], there[2], *spare] and looked_at(shell) == there[2]
    assert listed(shell) == [(path, "x") for path in (there[0], there[2], *in_folder)]
    # A checkbox held while the pointer goes over further rows gives them its state. Checked from the last
    # row up, the images are still added in the folder's order.
    shell.click(spare[1], "checkbox")
    shell.click(spare[3], "checkbox", shift)
    assert selection(shell) == [*paths, there[0], there[2], spare[0]]
    box = files.visualItemRect(shell.row(spare[3]))
    QTest.mousePress(files.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(box.left() + 10, box.center().y()))
    for path in (spare[2], spare[1]):
        QTest.mouseMove(files.viewport(), QPoint(box.left() + 10, files.visualItemRect(shell.row(path)).center().y()))
    QTest.mouseRelease(
        files.viewport(), Qt.MouseButton.LeftButton,
        pos=QPoint(box.left() + 10, files.visualItemRect(shell.row(spare[1])).center().y()),
    )
    assert selection(shell) == [*paths, there[0], there[2], *spare]
    assert [path for path, _mark in listed(shell)] == [there[0], there[2], *in_folder]
    assert looked_at(shell) == there[2]

    shell.edit.action.click()
    wait_until(lambda: shell.figure() is not first)
    added = shell.figure()
    assert added.sources == [*paths, there[0], there[2], *spare]
    assert all(curve.x is not None for curve in added.curves)
    # The operation is over: Image Browser is as it is without one, and the reference is pinned again.
    assert listed(shell) == pinned_first
    assert collection.pinned_path == spare[3] and reference in shell.row(spare[3]).toolTip()
    assert not browser.comparison_controls_widget.isHidden()

    # Files unchecked and nothing checked: confirmed, they are out of the figure at once, and Undo brings them back.
    choose_sources(shell, legend)
    shell.click(paths[1], "checkbox")
    shell.click(there[0], "checkbox")
    assert shell.edit.count.text() == tr("notebook.edit_to_remove", count=2) and shell.figure() is added
    shell.edit.action.click()
    wait_until(lambda: shell.figure() is not added)
    fewer = shell.figure()
    assert fewer.sources == [source for source in added.sources if source not in (paths[1], there[0])]
    assert not calculating() and Path(paths[1]).is_file()
    shell.undo()
    wait_until(lambda: shell.figure() is added)

    # Cancel: neither what was checked nor what was unchecked changes the figure.
    choose_sources(shell, legend)
    shell.click(paths[0], "checkbox")
    browser._go_to_folder(str(tmp_path / "far"))
    shell.click(far, "checkbox")
    assert shell.edit.count.text() == f"{tr('notebook.edit_one_to_add')} · {tr('notebook.edit_one_to_remove')}"
    shell.edit.close_button.click()
    assert not shell.edit.isVisible() and shell.figure() is added
    assert all(mark is None for _path, mark in listed(shell))
    assert not calculating() and len(shell.document.objects) == 3

    # Every file unchecked, and that confirmed: the figure has no source and says so. It is given sources
    # the way any figure is, and Undo goes back through each of these.
    choose_sources(shell, legend)
    for path in added.sources:
        shell.click(path, "checkbox")
    assert selection(shell) == [] and shell.edit.count.text() == tr("notebook.edit_to_remove", count=len(added.sources))
    shell.edit.action.click()
    wait_until(lambda: shell.figure() is not added)
    empty = shell.figure()
    assert empty.sources == [] and legend.names() == [] and not calculating()
    assert legend.run("return card.querySelector('svg[role=\"img\"]').textContent;") == tr("notebook.no_sources")
    choose_sources(shell, legend)
    assert listed(shell) == [(far, "")] and shell.edit.count.text() == tr("notebook.edit_select_to_add")
    shell.click(far, "checkbox")
    shell.edit.action.click()
    wait_until(lambda: shell.figure() is not empty)
    assert shell.figure().sources == [far] and shell.figure().curves[0].x is not None
    for earlier in (empty, added):
        shell.undo()
        wait_until(lambda: shell.figure() is earlier)
    assert legend.names() == [Path(path).name for path in added.sources]


def test_a_cancelled_or_late_addition_changes_only_the_figure_it_still_belongs_to(shell, tmp_path, monkeypatch):
    notebook, legend = shell.results.notebook, Legend(shell)
    shell.window.new_waterfall()
    first = shell.calculate()
    extra = images(tmp_path / "later", [f"later_{index}_waxs.tif" for index in range(3)], first=5)
    reading, release = threading.Event(), threading.Event()
    run_waterfall = notebook_editor.run_waterfall

    def slow(request, **options):
        reading.set()
        release.wait(60)
        return run_waterfall(request, **options)

    monkeypatch.setattr(notebook_editor, "run_waterfall", slow)

    def add(path):
        """Start adding one file, as the strip does, as far as its calculation reading the image."""
        reading.clear()
        release.clear()
        notebook.change_sources(shell.figure().id, [path])
        wait_until(reading.is_set)

    def finish():
        release.set()
        wait_until(lambda: not calculating())
        QTest.qWait(100)

    # Cancelled from the legend: the figure stays, and so does the document.
    add(extra[0])
    assert legend.status() == tr("notebook.adding", done=0, total=1)
    assert legend.run("return card.querySelector('[data-legend-action=\"add-sources\"]').disabled;")
    legend.run("card.querySelector('[data-legend-action=\"status\"]').click(); return true;")
    wait_until(lambda: legend.status() is None)
    finish()
    assert shell.figure() is first and len(shell.document.objects) == 1

    # A file removed while another is being added: the new curve joins the figure as it is by then.
    add(extra[0])
    removed = legend.change("rows[1].focus(); fire(rows[1], 'keydown', {key: 'Delete'})")
    finish()
    wait_until(lambda: shell.figure() is not removed)
    joined = shell.figure()
    assert joined.sources == [shell.paths[0], shell.paths[2], extra[0]]
    assert [curve.x is original.x for curve, original in zip(joined.curves, (first.curves[0], first.curves[2]))] == [True, True]
    assert joined.curves[2].x is not None

    # The figure is recalculated with another calibration meanwhile: curves of the earlier analysis do not join it.
    add(extra[1])
    shell.window.edit_figure(joined.id)
    shell.window.show_processing_tab("calibration")
    shell.calibration.spin_x.setValue(104)
    shell.calibration.calibrate_and_update_status()
    updated = shell.calculate()
    shell.edit.leave()
    shell.window._show_notebook()
    finish()
    wait_until(lambda: legend.status() == tr("notebook.add_analysis_changed"))
    assert shell.figure() is updated and updated.sources == joined.sources

    # Another document is opened meanwhile: neither it nor the one that was left gets the curve.
    add(extra[2])
    left = shell.document
    count = len(left.objects)
    notebook.new_document()
    assert shell.document is not left
    finish()
    assert not shell.document.objects and len(left.objects) == count


def test_the_strip_goes_by_the_figure_as_the_legend_leaves_it(shell, monkeypatch):
    legend = Legend(shell)
    paths = shell.paths
    shell.window.new_waterfall()
    first = shell.calculate()
    bins = shell.reduction._operation_param_widgets["circular_average"]["bins_relative"]
    usual = bins.value()
    shell.window.edit_figure(first.id)
    shell.window._show_notebook()
    assert shell.edit.isVisible() and shell.edit.changed() == []

    # The legend changes the figure while its analysis is open: the strip is about the figure as it is now.
    legend.change("rows[0].querySelector('[data-legend-action=\"visibility\"]').click()")
    legend.change("rows[2].focus(); fire(rows[2], 'keydown', {key: 'Home', altKey: true})")
    edited = legend.change("rows[2].focus(); fire(rows[2], 'keydown', {key: 'Delete'})")
    assert edited.sources == [paths[2], paths[0]] and shell.edit.shown_figure() is edited
    assert shell.edit.count.text() == tr("notebook.edit_images", count=2)
    assert shell.edit.changed() == [] and not shell.edit.changes.text()

    # Update calculates the files the figure has now, in their order, and each keeps what the legend gave it.
    shell.window.show_processing_tab("reduction")
    bins.setValue(usual * 2)
    recipe_changed = tr("notebook.edit_changed", parts=tr("notebook.edit_recipe"))
    assert shell.edit.changes.text() == recipe_changed
    updated = shell.calculate()
    assert updated.sources == [paths[2], paths[0]] and updated.state.hidden_sources == [paths[0]]
    assert updated.curves[0].x.size > edited.curves[0].x.size and not shell.edit.changes.text()
    shell.select([paths[2]])
    same_curve(updated.curves[0], shell.preview())
    shell.window._show_notebook()

    # Undo goes back through the update and the legend alike; the strip compares the tabs with what the text shows.
    shell.undo()
    wait_until(lambda: shell.figure() is edited and shell.edit.changes.text() == recipe_changed)
    for _ in range(3):
        shell.undo()
    wait_until(lambda: shell.figure() is first and shell.edit.count.text() == tr("notebook.edit_images", count=3))
    assert shell.edit.changes.text() == recipe_changed
    for _ in range(4):
        shell.redo()
    wait_until(lambda: shell.figure() is updated and not shell.edit.changes.text())

    # A file taken out while an update is being calculated: that update was of another list and is not placed.
    reading, release = threading.Event(), threading.Event()
    run_waterfall = figure_edit.run_waterfall

    def slow(request, **options):
        reading.set()
        release.wait(60)
        return run_waterfall(request, **options)

    monkeypatch.setattr(figure_edit, "run_waterfall", slow)
    bins.setValue(usual * 3)
    shell.edit.action.click()
    wait_until(reading.is_set)
    fewer = legend.change("rows[1].focus(); fire(rows[1], 'keydown', {key: 'Delete'})")
    release.set()
    wait_until(lambda: shell.edit.worker is None)
    assert shell.edit.status.text() == tr("notebook.edit_files_changed")
    assert shell.figure() is fewer and fewer.sources == [paths[2]]
    assert shell.edit.count.text() == tr("notebook.edit_one_image")
    # The last file is taken out like any other, by the button of its row. The figure stands with no
    # source and says so, and the strip has no image to calculate.
    legend.press(".legend-entry [data-legend-action=\"remove\"]")
    wait_until(lambda: shell.figure() is not fewer)
    empty = shell.figure()
    assert empty.sources == [] and legend.names() == []
    assert legend.run("return card.querySelector('svg[role=\"img\"]').textContent;") == tr("notebook.no_sources")
    assert shell.edit.count.text() == tr("notebook.edit_select_images") and not shell.edit.action.isEnabled()
    # Its legend is where it is given sources, so that is open, though it was folded while the figure had one.
    add_shown = (
        "const add = card.querySelector('[data-legend-action=\"add-sources\"]');"
        " return card.classList.contains('legend-open') && add.offsetParent !== null && !add.disabled;"
    )
    assert legend.run(add_shown)
    shell.undo()
    wait_until(lambda: shell.figure() is fewer and legend.names() == [Path(paths[2]).name])
    legend.press("[data-legend-action=\"toggle\"]")
    wait_until(lambda: not legend.run(add_shown))
    shell.redo()
    wait_until(lambda: shell.figure() is empty and legend.run(add_shown))

    # The figure is deleted from the text: the operation has nothing left to act on, and the tabs are put back.
    legend.run(
        "fire(card, 'mousedown'); const text = document.querySelector('.ProseMirror'); text.focus();"
        " fire(text, 'keydown', {key: 'Delete', code: 'Delete', keyCode: 46}); return true;"
    )
    wait_until(lambda: not shell.edit.isVisible())
    assert not shell.shown() and bins.value() == usual
