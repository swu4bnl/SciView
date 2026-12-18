"""Batch processing tab - minimal working version."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import yaml
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QProgressBar, QPushButton, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from sciview.session.session_cache import choose_path
from sciview.interfaces.text import tr
from sciview.interfaces.theme.app_style import (
    AppStyle, apply_emphasis_button_style, apply_info_style,
    apply_subtitle_style, apply_title_style, setup_splitter_layout,
)
from sciview.processing.batch import (
    REDUCTION_OPERATIONS, TRANSFORM_OPERATIONS,
    BatchFileResult, BatchJob, BatchProtocol, BatchRunner,
)
from sciview.settings.plot_style import PlotStyle, resolve_plot_style
from tabs.base_image_tab import BaseImageTab


# Param names match SciAnalysis Protocol __init__ kwargs exactly (ref: runMAXS.py).
# plot_range is NOT stored here — it is injected at run time from calibration.
_DEFAULT_PARAMS: dict[str, dict[str, Any]] = {
    "circular_average": {
        "bins_relative": 1.0,
        "ylog": True,
        "gridlines": True,
        "save_results": ["plots", "txt"],
    },
    "sector_average": {
        "angle": 90.0,     # center angle (deg); 0=horizontal, 90=vertical
        "dangle": 20.0,    # full angular width (deg)
        "bins_relative": 1.0,
        "ylog": True,
        "save_results": ["plots", "txt"],
    },
    "linecut_q": {
        "chi0": 0.0,       # azimuthal angle (deg)
        "dq": 0.01,        # q half-width (1/Å)
        "save_results": ["plots", "txt"],
    },
    "linecut_angle": {
        "q0": 0.1,         # q reference ring (1/Å)
        "dq": 0.01,        # q half-width (1/Å)
        "save_results": ["plots", "txt"],
    },
    "q_image": {
        # plot_range=[qx_min, qx_max, qz_min, qz_max] injected from calibration at run time
        "save_results": ["plots", "npz"],
    },
    "q_phi_image": {
        "bins_relative": 0.5,
        "phi_min": -180.0,  # consumed by apply_q_bounds_to_protocol → plot_range[2]
        "phi_max":  180.0,  # consumed by apply_q_bounds_to_protocol → plot_range[3]
        "save_results": ["plots", "npz"],
    },
    "qr_qz_image": {
        "bins_relative": 0.5,
        # plot_range=[qx_min, qx_max, qz_min, qz_max] injected from calibration at run time
        "save_results": ["plots", "npz"],
    },
    "thumbnails": {
        "resize": 1,
        "blur": 0.0,
        "ztrim": [0.05, 0.001],
        "save_results": ["plots"],
    },
}

_STATUS_SYMBOL = {"ok": "OK", "error": "ERR", "skipped": "---", "running": "..."}
_OPERATION_LABELS = {
    "circular_average": "batch.operation.circular_average",
    "sector_average": "batch.operation.sector_average",
    "linecut_q": "batch.operation.linecut_q",
    "linecut_angle": "batch.operation.linecut_angle",
    "q_image": "batch.operation.q_image",
    "q_phi_image": "batch.operation.q_phi_image",
    "qr_qz_image": "batch.operation.qr_qz_image",
    "thumbnails": "batch.operation.thumbnails",
}


class BatchTab(QWidget):
    """Minimal batch tab: load files explicitly, configure protocols, run."""

    def __init__(self, parent_app):
        super().__init__()
        self.parent_app = parent_app

        # Batch-owned file list — kept in sync with the shared session (see
        # on_shared_file_list_changed) and refreshable on demand.
        self._file_paths: list[str] = []

        self._protocols: list[BatchProtocol] = []
        self._runner: BatchRunner | None = None
        self._running_job: BatchJob | None = None
        self._results: list[BatchFileResult] = []
        self._selected_proto_row: int = -1  # tracks row for auto-save on switch
        self._running_plot_style: PlotStyle | None = None
        self._running_output_mode = "scianalysis"

        self._build_ui()
        self._load_from_session()  # pull whatever the shared session already has, if any

    # ------------------------------------------------------------------
    # Session helper
    # ------------------------------------------------------------------

    def _find_image_browser(self):
        """Return the tab that owns session_manager, or None."""
        for i in range(self.parent_app.tab_widget.count()):
            tab = self.parent_app.tab_widget.widget(i)
            if hasattr(tab, "session_manager"):
                return tab
        return None

    def _load_from_session(self) -> None:
        """Manually pull the current shared file list — auto-sync (see
        on_shared_file_list_changed) covers ongoing changes; this covers the
        case Batch was opened before any list was ever published."""
        paths = list(self.parent_app.get_shared_file_list()) if hasattr(self.parent_app, "get_shared_file_list") else []

        if not paths:
            browser = self._find_image_browser()
            if browser is not None and hasattr(browser, "get_current_file_list"):
                paths = browser.get_current_file_list()

        self._apply_file_list(paths)

    def on_shared_file_list_changed(self, file_paths: list[str], info: dict[str, str]) -> None:
        """Live auto-sync: users work by folder/pattern in Image Browser, so
        Batch's file list should always reflect the current session without
        requiring a manual reload click."""
        self._apply_file_list(file_paths)

    def _apply_file_list(self, paths_in: list[str]) -> None:
        paths = []
        skipped = 0
        for item in paths_in:
            p = str(item).strip()
            if not p:
                continue
            if p.startswith("tiled://"):
                skipped += 1  # Tiled browsing isn't wired into Batch yet
                continue
            paths.append(p)

        self._file_paths = paths
        self._file_list_widget.clear()
        self._file_list_widget.addItems([os.path.basename(p) for p in paths])

        suffix = tr("batch.files.tiled_skipped", count=skipped) if skipped else ""
        if paths:
            self._file_count_label.setText(tr("batch.files.loaded", count=len(paths), suffix=suffix))
        else:
            self._file_count_label.setText(tr("batch.files.empty", suffix=suffix))


    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QSplitter(Qt.Orientation.Vertical)
        left.addWidget(self._build_file_panel())
        left.addWidget(self._build_log_panel())
        setup_splitter_layout(left, [1, 1])
        splitter.addWidget(left)

        right_widget = QWidget()
        rl = QVBoxLayout(right_widget)
        m = AppStyle.LAYOUT["panel_inner_margin"]
        rl.setContentsMargins(m, m, m, m)
        rl.setSpacing(AppStyle.LAYOUT["section_spacing"])
        rl.addWidget(BaseImageTab.make_scrollable_panel(self._build_controls_panel()))
        splitter.addWidget(right_widget)

        setup_splitter_layout(splitter, [3, 2])
        from PyQt6.QtWidgets import QTabWidget
        from sciview.interfaces.stable_qt.widgets.analysis_panel import AnalysisPanel
        self.modes = QTabWidget()
        self.analyses = AnalysisPanel(self.parent_app)
        self.modes.addTab(splitter, tr("notebook.workflow_exports"))
        self.modes.addTab(self.analyses, tr("notebook.workflow_title"))
        root.addWidget(self.modes)

    def _build_file_panel(self) -> QWidget:
        panel = QWidget()
        lay = QVBoxLayout(panel)
        m = AppStyle.LAYOUT["panel_inner_margin"]
        lay.setContentsMargins(m, m, m, m)
        lay.setSpacing(AppStyle.LAYOUT["section_spacing"])

        title = QLabel(tr("batch.input_files.title"))
        apply_title_style(title)
        lay.addWidget(title)

        group = QGroupBox(tr("batch.file_list.title"))
        form = QVBoxLayout(group)

        btn_load = QPushButton(tr("batch.file_list.refresh"))
        apply_emphasis_button_style(btn_load)
        btn_load.clicked.connect(self._load_from_session)
        form.addWidget(btn_load)

        self._file_count_label = QLabel(tr("batch.files.empty", suffix=""))
        apply_info_style(self._file_count_label)
        form.addWidget(self._file_count_label)

        self._file_list_widget = QListWidget()
        self._file_list_widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._file_list_widget.setUniformItemSizes(True)
        self._file_list_widget.setMinimumHeight(80)
        form.addWidget(self._file_list_widget, 1)

        lay.addWidget(group, 1)
        return panel

    def _build_log_panel(self) -> QWidget:
        panel = QWidget()
        lay = QVBoxLayout(panel)
        m = AppStyle.LAYOUT["panel_inner_margin"]
        lay.setContentsMargins(m, m, m, m)
        lay.setSpacing(AppStyle.LAYOUT["section_spacing"])

        hdr = QHBoxLayout()
        lbl = QLabel(tr("batch.output_log.title"))
        apply_subtitle_style(lbl)
        hdr.addWidget(lbl)
        hdr.addStretch()
        btn_clear = QPushButton(tr("batch.clear"))
        btn_clear.clicked.connect(self._clear_log)
        hdr.addWidget(btn_clear)
        lay.addLayout(hdr)

        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(True)
        lay.addWidget(self.progress_bar)

        self.status_label = QLabel(tr("batch.status.ready"))
        apply_info_style(self.status_label)
        lay.addWidget(self.status_label)

        self.results_table = QTableWidget()
        self.results_table.setColumnCount(5)
        self.results_table.setHorizontalHeaderLabels(
            [tr("batch.table.file"), tr("batch.table.protocol"), tr("batch.table.status"),
             tr("batch.table.time"), tr("batch.table.message")]
        )
        self.results_table.horizontalHeader().setStretchLastSection(True)
        self.results_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.results_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.results_table.setMinimumHeight(AppStyle.LAYOUT['record_list_min_height'])
        lay.addWidget(self.results_table, 1)
        return panel

    def _build_controls_panel(self) -> QWidget:
        panel = QWidget()
        lay = QVBoxLayout(panel)
        m = AppStyle.LAYOUT["panel_inner_margin"]
        lay.setContentsMargins(m, m, m, m)
        lay.setSpacing(AppStyle.LAYOUT["section_spacing"])

        title = QLabel(tr("batch.controls.title"))
        apply_title_style(title)
        lay.addWidget(title)

        out_group = QGroupBox(tr("batch.output.title"))
        out_form = QFormLayout(out_group)
        BaseImageTab.configure_adaptive_form_layout(out_form)

        self.output_mode_combo = QComboBox()
        self.output_mode_combo.addItem(tr("batch.output.mode.scianalysis"), "scianalysis")
        self.output_mode_combo.addItem(tr("batch.output.mode.preview"), "preview")
        self.output_mode_combo.setToolTip(
            tr("batch.output.mode.preview.tooltip")
        )
        out_form.addRow(tr("batch.output.plot_output"), self.output_mode_combo)
        lay.addWidget(out_group)

        # Protocol queue
        proto_group = QGroupBox(tr("batch.protocol_queue.title"))
        pv = QVBoxLayout(proto_group)

        tb = QHBoxLayout()
        self.proto_combo = QComboBox()
        for operation in list(REDUCTION_OPERATIONS) + list(TRANSFORM_OPERATIONS):
            label_id = _OPERATION_LABELS.get(operation)
            self.proto_combo.addItem(tr(label_id) if label_id else operation, operation)
        tb.addWidget(self.proto_combo, 1)
        btn_add = QPushButton(tr("batch.protocol_queue.add"))
        btn_add.clicked.connect(self._add_protocol_from_combo)
        tb.addWidget(btn_add)
        pv.addLayout(tb)

        self.protocol_list = QListWidget()
        self.protocol_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.protocol_list.itemSelectionChanged.connect(self._on_protocol_selected)
        self.protocol_list.model().rowsMoved.connect(self._sync_protocol_order)
        pv.addWidget(self.protocol_list)

        br = QHBoxLayout()
        self.btn_remove = QPushButton(tr("batch.remove"))
        self.btn_remove.clicked.connect(self._remove_protocol)
        self.btn_clear_queue = QPushButton(tr("batch.protocol_queue.clear"))
        self.btn_clear_queue.clicked.connect(self._clear_protocol_queue)
        self.btn_up = QPushButton("↑"); self.btn_up.clicked.connect(self._move_up)
        self.btn_dn = QPushButton("↓"); self.btn_dn.clicked.connect(self._move_down)
        for b in (self.btn_remove, self.btn_clear_queue, self.btn_up, self.btn_dn):
            br.addWidget(b)
        br.addStretch()
        pv.addLayout(br)
        lay.addWidget(proto_group)

        # Param editor
        pg = QGroupBox(tr("batch.recipe.edit_title"))
        pgl = QVBoxLayout(pg)
        self.param_name_label = QLabel(tr("batch.protocol.none_selected"))
        apply_info_style(self.param_name_label)
        pgl.addWidget(self.param_name_label)
        self.param_editor = QTextEdit()
        self.param_editor.setPlaceholderText(tr("batch.recipe.placeholder"))
        self.param_editor.setFontFamily("monospace")
        self.param_editor.setMinimumHeight(220)
        pgl.addWidget(self.param_editor, 1)
        btn_row = QHBoxLayout()
        btn_apply = QPushButton(tr("batch.recipe.apply_params"))
        btn_apply.clicked.connect(self._apply_params)
        btn_row.addWidget(btn_apply)
        btn_reset = QPushButton(tr("batch.recipe.reset"))
        btn_reset.clicked.connect(self._reset_params)
        btn_row.addWidget(btn_reset)
        pgl.addLayout(btn_row)
        lay.addWidget(pg)

        # Recipe I/O
        rr = QHBoxLayout()
        btn_ld = QPushButton(tr("batch.recipe.load")); btn_ld.clicked.connect(self._load_recipe)
        btn_sv = QPushButton(tr("batch.recipe.save")); btn_sv.clicked.connect(self._save_recipe)
        rr.addWidget(btn_ld); rr.addWidget(btn_sv)
        lay.addLayout(rr)

        # Run / Stop
        run_row = QHBoxLayout()
        self.run_button = QPushButton(tr("batch.run"))
        apply_emphasis_button_style(self.run_button)
        self.run_button.clicked.connect(lambda: self._start_batch())
        self.stop_button = QPushButton(tr("batch.stop"))
        self.stop_button.clicked.connect(self._stop_batch)
        self.stop_button.setEnabled(False)
        run_row.addWidget(self.run_button)
        run_row.addWidget(self.stop_button)
        lay.addLayout(run_row)

        lay.addStretch()
        return panel

    # ------------------------------------------------------------------
    # Protocol queue
    # ------------------------------------------------------------------

    @staticmethod
    def _proto_label(p: BatchProtocol) -> str:
        return f"[{p.kind()[:3].upper()}] {p.name}"

    def _show_protocol_params(self, row: int) -> None:
        if 0 <= row < len(self._protocols):
            proto = self._protocols[row]
            self._selected_proto_row = row
            self.param_name_label.setText(
                tr("batch.protocol.selected", name=proto.name, operation=proto.operation)
            )
            self.param_editor.setPlainText(yaml.safe_dump(proto.recipe, sort_keys=False))

    def _add_protocol(self, proto: BatchProtocol, select: bool = True) -> None:
        self._protocols.append(proto)
        item = QListWidgetItem(self._proto_label(proto))
        item.setCheckState(Qt.CheckState.Checked)
        self.protocol_list.addItem(item)
        if select:
            new_row = len(self._protocols) - 1
            self.protocol_list.setCurrentRow(new_row)
            self._show_protocol_params(new_row)

    def _add_protocol_from_combo(self) -> None:
        op = self.proto_combo.currentData()
        recipe = {"name": op, "operation": op, "source": "manual", **dict(_DEFAULT_PARAMS.get(op, {}))}
        self._add_protocol(BatchProtocol(recipe=recipe), select=True)

    def receive_recipe(self, key: str, payload: dict[str, Any]) -> None:
        """Store a recipe pushed from a processing tab exactly as sent — the
        recipe IS the payload, with no split/reshape (single source of
        authority: what's shown/edited here always matches what's sent)."""
        op = payload.get("operation", "")
        if not op:
            return
        proto = BatchProtocol(recipe=dict(payload))
        for i, ex in enumerate(self._protocols):
            if ex.name == proto.name:
                self._protocols[i] = proto
                self.protocol_list.item(i).setText(self._proto_label(proto))
                self.protocol_list.setCurrentRow(i)
                self._show_protocol_params(i)
                self.parent_app.show_status(tr("batch.status.protocol_updated", name=proto.name))
                return
        self._add_protocol(proto, select=True)
        self.parent_app.show_status(tr("batch.status.protocol_added", name=proto.name))

    def _remove_protocol(self) -> None:
        row = self.protocol_list.currentRow()
        if row < 0:
            return
        self._selected_proto_row = -1
        self.protocol_list.takeItem(row)
        del self._protocols[row]
        if self._protocols:
            new_row = min(row, len(self._protocols) - 1)
            self.protocol_list.setCurrentRow(new_row)
            self._show_protocol_params(new_row)
        else:
            self.param_name_label.setText(tr("batch.protocol.none_selected"))
            self.param_editor.clear()

    def _clear_protocol_queue(self) -> None:
        """Remove every queued protocol after confirmation."""
        if not self._protocols:
            return
        reply = QMessageBox.question(
            self, tr("batch.protocol_queue.clear.title"),
            tr("batch.protocol_queue.clear.confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._selected_proto_row = -1
        self.protocol_list.clear()
        self._protocols.clear()
        self.param_name_label.setText(tr("batch.protocol.none_selected"))
        self.param_editor.clear()
        self.parent_app.show_status(tr("batch.status.queue_cleared"))

    def _move_up(self) -> None:
        row = self.protocol_list.currentRow()
        if row <= 0:
            return
        self._selected_proto_row = -1
        self._protocols[row - 1], self._protocols[row] = self._protocols[row], self._protocols[row - 1]
        item = self.protocol_list.takeItem(row)
        self.protocol_list.insertItem(row - 1, item)
        self.protocol_list.setCurrentRow(row - 1)
        self._show_protocol_params(row - 1)

    def _move_down(self) -> None:
        row = self.protocol_list.currentRow()
        if row < 0 or row >= len(self._protocols) - 1:
            return
        self._selected_proto_row = -1
        self._protocols[row], self._protocols[row + 1] = self._protocols[row + 1], self._protocols[row]
        item = self.protocol_list.takeItem(row)
        self.protocol_list.insertItem(row + 1, item)
        self.protocol_list.setCurrentRow(row + 1)
        self._show_protocol_params(row + 1)

    def _sync_protocol_order(self) -> None:
        new_order: list[BatchProtocol] = []
        for i in range(self.protocol_list.count()):
            label = self.protocol_list.item(i).text()
            for proto in self._protocols:
                if self._proto_label(proto) == label and proto not in new_order:
                    new_order.append(proto)
                    break
        if len(new_order) == len(self._protocols):
            self._protocols = new_order
            row = self.protocol_list.currentRow()
            if 0 <= row < len(self._protocols):
                self._show_protocol_params(row)

    def _on_protocol_selected(self) -> None:
        # Auto-save edits for the protocol that was just deselected.
        prev = self._selected_proto_row
        row = self.protocol_list.currentRow()
        if 0 <= prev < len(self._protocols) and prev != row:
            try:
                saved = yaml.safe_load(self.param_editor.toPlainText()) or {}
                if isinstance(saved, dict):
                    self._protocols[prev].recipe = saved
            except Exception:
                pass  # skip invalid YAML mid-edit

        if row < 0 or row >= len(self._protocols):
            self._selected_proto_row = -1
            self.param_name_label.setText(tr("batch.protocol.none_selected"))
            self.param_editor.clear()
            return

        self._show_protocol_params(row)

    def _apply_params(self) -> None:
        row = self.protocol_list.currentRow()
        if row < 0 or row >= len(self._protocols):
            return
        try:
            new_recipe = yaml.safe_load(self.param_editor.toPlainText()) or {}
            if not isinstance(new_recipe, dict):
                raise ValueError(tr("batch.error.yaml_mapping"))
            self._protocols[row].recipe = new_recipe
            self._selected_proto_row = row
            self.protocol_list.item(row).setText(self._proto_label(self._protocols[row]))
            self.parent_app.show_status(tr("batch.status.recipe_updated"))
        except Exception as exc:
            self.parent_app.show_status(tr("batch.status.recipe_apply_failed", error=exc))

    def _reset_params(self) -> None:
        """Reset the selected protocol's params to registered defaults, keeping
        its identity (name/operation/source) unchanged."""
        row = self.protocol_list.currentRow()
        if row < 0 or row >= len(self._protocols):
            return
        proto = self._protocols[row]
        defaults = dict(_DEFAULT_PARAMS.get(proto.operation, {}))
        if not defaults:
            self.parent_app.show_status(
                tr("batch.status.defaults_missing", operation=proto.operation)
            )
            return
        proto.recipe = {"name": proto.name, "operation": proto.operation, "source": proto.source, **defaults}
        self._selected_proto_row = row
        self.param_editor.setPlainText(yaml.safe_dump(proto.recipe, sort_keys=False))
        self.parent_app.show_status(tr("batch.status.params_reset", name=proto.name))

    # ------------------------------------------------------------------
    # Recipe I/O
    # ------------------------------------------------------------------

    def _selected_formats(self) -> list[str]:
        # Formats are now per-protocol via save_results in params; this is kept for BatchJob compat.
        return []

    def _save_recipe(self) -> None:
        payload = {
            "protocols": [p.to_dict() for p in self._protocols],
            "output_formats": self._selected_formats(),
            "output_mode": self.output_mode_combo.currentData(),
            "plot_style": resolve_plot_style(self.parent_app).to_dict(),
        }
        path, _ = choose_path(
            self, tr("batch.dialog.save_recipe"), mode="save", default_name="batch_recipe.yaml",
            file_filter=tr("batch.filter.yaml_and_json_all"),
            key="batch_recipe_save",
        )
        if not path:
            return
        p = Path(path)
        with p.open("w", encoding="utf-8") as fh:
            yaml.safe_dump(payload, fh, sort_keys=False) if p.suffix.lower() != ".json" else __import__("json").dump(payload, fh, indent=2)
        self.parent_app.show_status(tr("batch.status.recipe_saved", filename=p.name))

    def _load_recipe(self) -> None:
        path, _ = choose_path(
            self, tr("batch.dialog.load_recipe"),
            file_filter=tr("batch.filter.yaml_json_all"),
            key="batch_recipe_load",
        )
        if not path:
            return
        try:
            raw = Path(path).read_text(encoding="utf-8")
            payload = yaml.safe_load(raw) if path.endswith((".yaml", ".yml")) else __import__("json").loads(raw)
            style = PlotStyle.from_dict(payload.get("plot_style"))
            self.parent_app.publish_shared_plot_style(style, source_tab=self)
            mode_index = self.output_mode_combo.findData(payload.get("output_mode", "scianalysis"))
            self.output_mode_combo.setCurrentIndex(max(0, mode_index))
            self._selected_proto_row = -1
            self.protocol_list.clear()
            self._protocols.clear()
            for d in payload.get("protocols", []):
                self._add_protocol(BatchProtocol.from_dict(d), select=False)
            if self._protocols:
                self.protocol_list.setCurrentRow(0)
                self._show_protocol_params(0)
            else:
                self.param_name_label.setText(tr("batch.protocol.none_selected"))
                self.param_editor.clear()
            self.parent_app.show_status(tr("batch.status.recipe_loaded", count=len(self._protocols)))
        except Exception as exc:
            self.parent_app.show_status(tr("batch.status.recipe_load_failed", error=exc))

    def get_session_state(self) -> dict:
        """Serialize the protocol queue for restart restore (same shape as _save_recipe)."""
        if not self._protocols:
            return {}
        return {
            "protocols": [p.to_dict() for p in self._protocols],
            "output_mode": self.output_mode_combo.currentData(),
            "plot_style": resolve_plot_style(self.parent_app).to_dict(),
        }

    def restore_session_state(self, state: dict) -> None:
        """Rebuild the protocol queue from the last saved session (same path as _load_recipe)."""
        protocols = state.get("protocols") or []
        if not protocols:
            return
        style = PlotStyle.from_dict(state.get("plot_style"))
        self.parent_app.publish_shared_plot_style(style, source_tab=self)
        mode_index = self.output_mode_combo.findData(state.get("output_mode", "scianalysis"))
        self.output_mode_combo.setCurrentIndex(max(0, mode_index))
        for d in protocols:
            self._add_protocol(BatchProtocol.from_dict(d), select=False)
        if self._protocols:
            self.protocol_list.setCurrentRow(0)
            self._show_protocol_params(0)
        self.parent_app.show_status(
            tr("batch.status.session_restored", count=len(self._protocols))
        )


    # ------------------------------------------------------------------
    # Run / Stop
    # ------------------------------------------------------------------

    def _start_batch(self) -> None:
        # Auto-apply any pending param edits for the currently selected protocol.
        self._apply_params()

        if self._runner is not None and self._runner.isRunning():
            return

        if not self._file_paths:
            self.parent_app.show_status(
                tr("batch.status.no_files")
            )
            return

        # Sync checkbox enabled state before building job.
        for i, proto in enumerate(self._protocols):
            item = self.protocol_list.item(i)
            if item is not None:
                proto.enabled = item.checkState() == Qt.CheckState.Checked

        active = [p for p in self._protocols if p.enabled]
        if not active:
            self.parent_app.show_status(tr("batch.status.no_enabled_protocols"))
            return

        output_mode = str(self.output_mode_combo.currentData())
        if output_mode == "preview" and any(p.operation == "thumbnails" for p in active):
            self.parent_app.show_status(
                tr("batch.status.thumbnails_preview_unavailable")
            )
            return

        output_dir, _ = choose_path(
            self, tr("batch.dialog.output_folder"), mode="directory", key="batch_output_folder"
        )
        if not output_dir:
            self.parent_app.show_status(tr("batch.status.output_folder_required"))
            return

        cal = getattr(self.parent_app, "calibration", None)
        if hasattr(self.parent_app, "get_shared_calibration"):
            shared_cal = self.parent_app.get_shared_calibration()
            if shared_cal is not None:
                cal = shared_cal

        mask = getattr(self.parent_app, "mask", None)
        if hasattr(self.parent_app, "get_shared_mask"):
            shared_mask = self.parent_app.get_shared_mask()
            if shared_mask is not None:
                mask = shared_mask

        self._clear_log()

        self._running_plot_style = resolve_plot_style(self.parent_app)
        self._running_output_mode = output_mode
        preview_theme = {
            key: value.name()
            for key, value in AppStyle.theme_colors().items()
        }
        job = BatchJob(
            file_paths=list(self._file_paths),
            protocols=active,
            output_dir=output_dir,
            output_formats=self._selected_formats(),
            calibration=cal,
            mask=mask,
            plot_style=self._running_plot_style.to_dict(),
            output_mode=self._running_output_mode,
            preview_theme=preview_theme,
        )
        self._running_job = job

        total = len(job.file_paths) * max(len(active), 1)
        self.progress_bar.setRange(0, max(total, 1))
        self.progress_bar.setValue(0)
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.status_label.setText(tr("batch.status.running"))

        self._runner = BatchRunner(job)
        self._runner.progress.connect(self._on_progress)
        self._runner.file_done.connect(self._on_file_done)
        self._runner.status_changed.connect(self.status_label.setText)
        self._runner.finished_batch.connect(self._on_finished)
        self._runner.start()

    def _stop_batch(self) -> None:
        if self._runner is not None:
            self._runner.request_stop()

    def _on_progress(self, done: int, total: int, label: str) -> None:
        self.progress_bar.setMaximum(max(total, 1))
        self.progress_bar.setValue(done)
        self.status_label.setText(label)

    def _on_file_done(self, result: BatchFileResult) -> None:
        self._results.append(result)
        row = self.results_table.rowCount()
        self.results_table.insertRow(row)
        self.results_table.setItem(row, 0, QTableWidgetItem(os.path.basename(result.file_path)))
        self.results_table.setItem(row, 1, QTableWidgetItem(result.protocol_name))
        self.results_table.setItem(row, 2, QTableWidgetItem(_STATUS_SYMBOL.get(result.status, result.status)))
        self.results_table.setItem(row, 3, QTableWidgetItem(f"{result.elapsed_s:.2f}"))
        self.results_table.setItem(row, 4, QTableWidgetItem(result.message or result.output_path))
        self.results_table.scrollToBottom()

    def _on_finished(self, ok: int, err: int) -> None:
        self.run_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.progress_bar.setValue(self.progress_bar.maximum())
        self.parent_app.show_status(
            tr("batch.status.finished", succeeded=ok, failed=err)
        )
        self._save_cookbook()

    def _save_cookbook(self) -> None:
        """Save a complete run record (cookbook) alongside the output for provenance."""
        job = self._running_job
        if job is None:
            return
        output_dir = job.output_dir
        import datetime
        from sciview.processing.batch import compute_q_bounds
        cal = job.calibration
        mask = job.mask
        bounds = compute_q_bounds(cal)  # calibration-derived bounds used for this run
        cookbook = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "sciview_version": getattr(self.parent_app, "_scianalysis_source_mode", "unknown"),
            "input_files": list(job.file_paths),
            "output_dir": output_dir,
            "calibration": {
                "type": type(cal).__name__ if cal is not None else "none",
                "wavelength_A": getattr(cal, "wavelength_A", None),
                "distance_m": getattr(cal, "distance_m", getattr(cal, "_distance_m", None)),
                "pixel_size_um": getattr(cal, "pixel_size_um", getattr(cal, "_pixel_size_um", None)),
                "beam_center_x": getattr(cal, "x0", None),
                "beam_center_y": getattr(cal, "y0", None),
            },
            "q_bounds": bounds,
            "output_mode": self._running_output_mode,
            "plot_style": (
                self._running_plot_style or resolve_plot_style(self.parent_app)
            ).to_dict(),
            "mask": {"type": type(mask).__name__ if mask is not None else "none"},
            "protocols": [dict(p.recipe) for p in job.protocols if p.enabled],
            "results": [
                {
                    "file": os.path.basename(r.file_path),
                    "protocol": r.protocol_name,
                    "status": r.status,
                    "elapsed_s": r.elapsed_s,
                    "output_path": r.output_path,
                    "message": r.message,
                }
                for r in self._results
            ],
        }
        try:
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            out = Path(output_dir) / f"batch_cookbook_{ts}.yaml"
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("w", encoding="utf-8") as fh:
                yaml.safe_dump(cookbook, fh, sort_keys=False, allow_unicode=True)
            self.parent_app.show_status(
                tr(
                    "batch.status.cookbook_saved",
                    count=len([r for r in self._results if r.status == "ok"]),
                    filename=out.name,
                )
            )
        except Exception as exc:
            self.parent_app.show_status(
                tr("batch.status.cookbook_save_failed", error=exc)
            )

    def _clear_log(self) -> None:
        self.results_table.setRowCount(0)
        self._results.clear()
