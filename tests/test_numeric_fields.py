"""Number fields in the scientific tabs: typed, stepped and scrolled past, and the two fields for one wavelength."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractSpinBox, QApplication, QScrollArea, QSlider

from sciview.settings.app_settings import PHYSICAL_CONSTANTS
from test_image_viewer import DummyParentApp

HC_E = PHYSICAL_CONSTANTS["hc_over_e_eV_A"]


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(["sciview-tests"])


class Geometry:
    """The shared calibration, recording what Calibration gives it and how often."""

    applied = 0

    def set_beam_position(self, x, y):
        self.beam = (x, y)

    def set_angles(self, **angles):
        self.angles = angles

    def set_distance(self, distance):
        self.distance = distance

    def set_pixel_size(self, pixel_size_um):
        self.pixel_size = pixel_size_um

    def set_wavelength(self, wavelength):
        self.wavelength = wavelength

    def clear_maps(self):
        self.applied += 1


def on_screen(tab, width=1000, height=700):
    tab.resize(width, height)
    tab.show()
    tab.activateWindow()
    QTest.qWaitForWindowActive(tab)
    return tab


def type_number(field, text):
    """Click into a field and type over what it shows; nothing is entered yet."""
    QTest.mouseClick(field, Qt.MouseButton.LeftButton)
    assert field.hasFocus()
    field.selectAll()
    QTest.keyClicks(field, text)


def turn_wheel(widget, notches=-1):
    """One wheel notch over a widget; the widget that takes it, or None.

    Qt offers a real turn to the widget under the pointer and then to each parent until one accepts it.
    A turn sent from a test is not passed on by Qt, so this walks the same way.
    """
    target = widget
    while target is not None:
        position = QPointF(target.rect().center())
        event = QWheelEvent(
            position, QPointF(target.mapToGlobal(position.toPoint())), QPoint(), QPoint(0, 120 * notches),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        QApplication.sendEvent(target, event)
        if event.isAccepted():
            return target
        target = target.parentWidget()
    return None


def scroll_area_of(widget):
    while not isinstance(widget, QScrollArea):
        widget = widget.parentWidget()
    return widget


@pytest.fixture
def calibration(qapp):
    from tabs.calibration_tab import CalibrationApp

    parent = DummyParentApp()
    parent.calibration = Geometry()
    tab = on_screen(CalibrationApp(parent))
    yield tab, parent.calibration
    tab.close()


def test_a_wheel_turn_scrolls_the_panel_until_a_field_is_clicked_or_tabbed_into(qapp, calibration):
    from tabs.mask_tab import MaskApp
    from tabs.reduction_tab import ReductionTab
    from tabs.transform_tab import TransformTab

    tab, _geometry = calibration
    # Short enough that the parameters do not fit and their panel scrolls.
    tab.resize(1000, 320)
    QApplication.processEvents()
    distance = tab.spin_dist
    panel = scroll_area_of(distance)
    bar = panel.verticalScrollBar()
    assert bar.maximum() > 0
    panel.ensureWidgetVisible(tab.spin_x)
    tab.calc_ring_button.setFocus()
    before, top = distance.value(), bar.value()

    taker = turn_wheel(distance)
    assert distance.value() == before and not distance.hasFocus()
    assert taker is not None and panel.isAncestorOf(taker) and bar.value() > top

    # Clicked, the field follows the wheel and the panel stays where it is; the keyboard steps it as before.
    panel.ensureWidgetVisible(distance)
    QTest.mouseClick(distance, Qt.MouseButton.LeftButton)
    top = bar.value()
    assert turn_wheel(distance) is distance
    assert distance.value() == pytest.approx(before - distance.singleStep()) and bar.value() == top
    QTest.keyClick(distance, Qt.Key.Key_Up)
    assert distance.value() == pytest.approx(before)
    # Tabbed into, the next field follows it too.
    QTest.keyClick(distance, Qt.Key.Key_Tab)
    following = QApplication.focusWidget()
    assert isinstance(following, QAbstractSpinBox) and following is not distance
    value = following.value()
    assert turn_wheel(following) is following and following.value() != value

    # So with every number field and slider of every scrolling parameter panel, shown or not.
    others = [MaskApp(DummyParentApp()), ReductionTab(DummyParentApp()), TransformTab(DummyParentApp())]
    try:
        for other in (tab, *others):
            fields = [
                field for area in other.findChildren(QScrollArea)
                for field in (*area.widget().findChildren(QAbstractSpinBox), *area.widget().findChildren(QSlider))
                if field is not following
            ]
            assert fields, type(other).__name__
            for field in fields:
                value = field.value()
                # Not at an end of its range, where a turn could not show.
                field.setValue(field.minimum() + field.singleStep() if value == field.minimum() else value)
                value = field.value()
                assert turn_wheel(field, 1) is not field and turn_wheel(field, -1) is not field
                assert field.value() == value, (type(other).__name__, field.objectName())
                # The wheel itself cannot give a field the focus that would let it through.
                assert field.focusPolicy() == Qt.FocusPolicy.StrongFocus
    finally:
        for other in others:
            other.close()


def test_calibration_applies_a_typed_number_when_entered_or_left_and_held_steps_once(calibration):
    tab, geometry = calibration
    delay = tab._calibration_update_delay_ms
    distance = tab.spin_dist
    applied = geometry.applied

    # Half-typed digits are not a distance: nothing is calculated or published while typing.
    type_number(distance, "0.3")
    QTest.qWait(2 * delay)
    assert geometry.applied == applied
    # Enter applies it, once, though Enter also asks the tab to recalculate.
    QTest.keyClick(distance, Qt.Key.Key_Return)
    QTest.qWait(2 * delay)
    assert geometry.applied == applied + 1 and geometry.distance == 0.3

    # Leaving the field applies it without the wait that gathers steps.
    type_number(distance, "0.4")
    QTest.keyClick(distance, Qt.Key.Key_Tab)
    QTest.qWait(delay // 5)
    assert geometry.applied == applied + 2 and geometry.distance == 0.4
    QTest.qWait(2 * delay)
    assert geometry.applied == applied + 2

    # Held arrow steps show at once in the field and are calculated once, when they stop.
    distance.setFocus()
    for _ in range(6):
        QTest.keyClick(distance, Qt.Key.Key_Up)
    assert distance.value() == pytest.approx(0.406) and geometry.applied == applied + 2
    QTest.qWait(3 * delay)
    assert geometry.applied == applied + 3 and geometry.distance == pytest.approx(0.406)

    # A step still waiting when other numbers are shown is not applied to them afterwards.
    QTest.keyClick(distance, Qt.Key.Key_Up)
    tab.show_values({**tab.get_session_state(), "distance_m": 5.0})
    QTest.qWait(3 * delay)
    assert geometry.applied == applied + 3 and distance.value() == 5.0

    # The beam may lie off the sensor on either side: the fields take it as typed.
    for field, text, value in ((tab.spin_x, "5000.5", 5000.5), (tab.spin_y, "-2500", -2500.0)):
        type_number(field, text)
        QTest.keyClick(field, Qt.Key.Key_Return)
        assert field.value() == value
    assert geometry.beam == (5000.5, -2500.0)


def test_energy_and_wavelength_show_one_wavelength_and_the_calculation_uses_it(qapp, calibration):
    from tabs.calibration_tab import CalibrationApp

    tab, geometry = calibration
    energy, wavelength = tab.spin_energy_ev, tab.spin_wl_ang

    def enter(field, text):
        type_number(field, text)
        QTest.keyClick(field, Qt.Key.Key_Return)

    # The beamline's wavelength is what the fields start with.
    assert wavelength.value() == 0.9184 and energy.value() == pytest.approx(HC_E / 0.9184, abs=0.005)

    # A soft X-ray energy is the wavelength used, far beyond what the wavelength field once allowed.
    enter(energy, "285")
    assert geometry.wavelength == HC_E / 285 and (energy.value(), wavelength.value()) == (285.0, 43.5032)
    # An energy between two wavelengths the field can show is used exactly; both fields go on showing it.
    for typed in (13501.0, 13502.0, 17001.0):
        enter(energy, f"{typed:.0f}")
        assert geometry.wavelength == HC_E / typed and energy.value() == typed
        assert wavelength.value() == round(HC_E / typed, 4)
    # Typing the wavelength that is shown changes nothing: the pair stays the energy that was entered.
    enter(wavelength, "0.7293")
    assert geometry.wavelength == HC_E / 17001 and energy.value() == 17001.0
    # Another wavelength is used as typed, and the energy field shows it.
    enter(wavelength, "0.7294")
    assert geometry.wavelength == 0.7294 and energy.value() == round(HC_E / 0.7294, 2)
    enter(energy, f"{energy.value():.2f}")
    assert geometry.wavelength == 0.7294 and wavelength.value() == 0.7294

    # The pair is the same after a restart, and when a figure's calibration is shown.
    enter(energy, "13501")
    saved = tab.get_session_state()
    assert saved["wavelength_A"] == HC_E / 13501
    other = CalibrationApp(tab.parent_app)
    try:
        other.restore_session_state(saved)
        assert other.spin_energy_ev.value() == 13501.0 and other.get_session_state() == saved
        other.show_values({**saved, "wavelength_A": HC_E / 17001})
        assert other.spin_energy_ev.value() == 17001.0 and other.get_session_state()["wavelength_A"] == HC_E / 17001
    finally:
        other.close()

    # Neither field can be given a value the other has to clamp.
    for field, partner in ((energy, wavelength), (wavelength, energy)):
        for limit in (field.minimum(), field.maximum()):
            field.setValue(limit)
            assert partner.value() == pytest.approx(HC_E / limit, rel=1e-9)


@pytest.fixture
def counted(qapp, monkeypatch):
    """A tab in the real window, where its image and plot are laid out, and the list its recalculations are counted in."""
    from main import SciAnaApp
    from sciview.session import session_cache

    monkeypatch.setattr(SciAnaApp, "_setup_resource_monitor", lambda self: None)
    monkeypatch.setattr(SciAnaApp, "save_session_state", lambda self: None)
    monkeypatch.setattr(session_cache, "clear_scratch", lambda: None)
    window = SciAnaApp()

    def make(tab_class, method, key):
        calls = []
        original = getattr(tab_class, method)

        def counting(self, *args, **kwargs):
            calls.append(None)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(tab_class, method, counting)
        tab = tab_class(window)
        window.add_tab(tab, key, icon_key=key)
        on_screen(window, 1300, 850)
        window.show_processing_tab(key)
        return tab, calls

    yield make
    window.close()


def test_reduction_recalculates_for_an_entered_number_and_once_for_held_steps(counted):
    from tabs.reduction_tab import ReductionTab

    tab, updates = counted(ReductionTab, "update_plot", "reduction")
    delay = tab._update_delay_ms
    crop = tab._operation_param_widgets["circular_average"]
    crop["auto_crop"].setChecked(False)
    q_max = crop["q_max"]
    done = len(updates)

    type_number(q_max, "0.25")
    QTest.qWait(2 * delay)
    assert len(updates) == done and q_max.value() == 2.0
    QTest.keyClick(q_max, Qt.Key.Key_Return)
    assert len(updates) == done + 1 and q_max.value() == 0.25
    # The recipe shows the number as soon as it is one.
    assert "0.25" in tab.payload_view.toPlainText()

    type_number(q_max, "0.5")
    QTest.keyClick(q_max, Qt.Key.Key_Tab)
    assert len(updates) == done + 2 and q_max.value() == 0.5

    q_max.setFocus()
    for _ in range(5):
        QTest.keyClick(q_max, Qt.Key.Key_Up)
    assert q_max.value() == pytest.approx(0.55) and len(updates) == done + 2
    QTest.qWait(3 * delay)
    assert len(updates) == done + 3
    QTest.qWait(2 * delay)
    assert len(updates) == done + 3

    # The ring an I(chi) cut follows is a |q|: it cannot be typed or stepped below zero.
    tab._operation_buttons["linecut_angle"].setChecked(True)
    ring = tab._operation_param_widgets["linecut_angle"]["q0"]
    type_number(ring, "-0.5")
    QTest.keyClick(ring, Qt.Key.Key_Return)
    QTest.keyClick(ring, Qt.Key.Key_Down)
    assert ring.value() >= 0
    type_number(ring, "12.5")
    QTest.keyClick(ring, Qt.Key.Key_Return)
    assert ring.value() == 12.5


def test_transform_previews_an_entered_number_at_once_and_held_steps_once(counted):
    from tabs.transform_tab import TransformTab

    tab, previews = counted(TransformTab, "refresh_preview", "transform")
    delay = tab._preview_delay_ms
    tab.update_plot(np.ones((24, 32)))
    bins = tab.q_bins_relative_spin
    done = len(previews)

    type_number(bins, "1.5")
    QTest.qWait(delay + 200)
    assert len(previews) == done and bins.value() == 1.0
    QTest.keyClick(bins, Qt.Key.Key_Return)
    assert len(previews) == done + 1 and bins.value() == 1.5
    QTest.qWait(delay + 200)
    assert len(previews) == done + 1

    for _ in range(4):
        QTest.keyClick(bins, Qt.Key.Key_Up)
    assert bins.value() == pytest.approx(1.7) and len(previews) == done + 1
    QTest.qWait(delay + 200)
    assert len(previews) == done + 2
