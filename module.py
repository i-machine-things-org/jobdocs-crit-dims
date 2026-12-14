"""Crit Dims — private JobDocs plugin.

Finds Critical Dimension checklist sheets for a drawing/part number and
links them into the matching OPEN job folder(s), using whichever link type
(hard/symbolic/copy) is already configured in JobDocs' own Settings >
Advanced Settings -- the same setting add_to_job/job/quote read, default
'hard'. Also does a best-effort annotation of the built-in Search tab's
Strict-Format results so a drawing that already has a checklist on file is
marked.

Not part of the public JobDocs repo (see that repo's .claude/CLAUDE.md Rule
3b for the retired Report Fixer precedent this follows: a private plugin
loaded from the `plugins/` directory next to the installed executable,
never merged into JobDocs itself).

Quick-and-dirty by design:
- Settings are this plugin's own small JSON file (crit_dims_logic.py),
  never the main settings.json -- the Crit Dim Checklists root is
  configured once, in the plugin's own tab, and is never hardcoded here.
- The Search-tab annotation only covers the indexed (Strict Format) path
  (SearchIndex.search_jobs()) via a monkeypatch of that one method.
  "Search All Folders" mode walks the filesystem directly and never calls
  it, so it is not annotated. Full search-pipeline integration (a real
  column, covering both modes) would mean carrying a change in the main
  JobDocs repo instead of a plugin -- out of scope for a private tool.
- The actual matching/linking logic lives in crit_dims_logic.py, which has
  no JobDocs/Qt imports and is unit tested on its own; this file is just
  the BaseModule/Qt wiring around it.
"""

import os
from typing import Dict, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.base_module import BaseModule
from core.search_index import SearchIndex
from shared.utils import reveal_in_file_manager
from shared import jobboss_db

from .crit_dims_logic import find_crit_dim_files, link_one, load_config, normalize_term, plan_links, save_config


class CritDimsWorker(QThread):
    """Background: fetch open job numbers from JobBOSS, find matching job
    folders in the search index, find matching Crit Dim checklist files, and
    link every match. Same "blocking I/O off the GUI thread, no mid-run
    cancel for the DB call" shape as the main JobDocs repo's
    ActiveJobsWorker/FolderNamingCheckWorker (modules/search/module.py).
    """

    progress_update = pyqtSignal(str)
    # (job_row, source_path, dest_path, status) list, was_cancelled
    finished_ok = pyqtSignal(list, bool)
    error = pyqtSignal(str)

    def __init__(self, term: str, crit_dims_root: str, app_context):
        super().__init__()
        self.term = term
        self.crit_dims_root = crit_dims_root
        self.app_context = app_context
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        settings = {
            'jobboss_db_host': self.app_context.get_setting('jobboss_db_host', ''),
            'jobboss_db_port': self.app_context.get_setting('jobboss_db_port', ''),
            'jobboss_db_name': self.app_context.get_setting('jobboss_db_name', ''),
            'jobboss_db_user': self.app_context.get_setting('jobboss_db_user', ''),
        }
        if not jobboss_db.is_configured(settings):
            self.error.emit(
                "JobBOSS DB is not configured -- set the connection in Settings > Advanced Settings."
            )
            return

        self.progress_update.emit("Checking open jobs…")
        try:
            active_job_numbers = jobboss_db.fetch_active_job_numbers(settings)
        except Exception as exc:
            # Only the exception type, never str(exc) -- mirrors
            # ActiveJobsWorker in the main repo: the TDS driver's error text
            # can echo back connection parameters.
            self.error.emit(f"Active jobs query failed ({type(exc).__name__})")
            return
        if self._is_cancelled:
            self.finished_ok.emit([], True)
            return

        search_index = self.app_context.get_search_index()
        if search_index is None or not search_index.is_populated():
            self.error.emit("Search index is not built yet -- open the Search tab once to build it.")
            return

        self.progress_update.emit(f"Searching open jobs for “{self.term}”…")
        try:
            job_rows = search_index.search_jobs(
                self.term,
                search_customer=False, search_desc=False,
                search_job=True, search_drawing=True,
                job_numbers=active_job_numbers,
            )
        except Exception as exc:
            self.error.emit(f"Job search failed ({type(exc).__name__})")
            return
        if self._is_cancelled:
            self.finished_ok.emit([], True)
            return

        self.progress_update.emit("Scanning Crit Dim checklists…")
        crit_dim_files = find_crit_dim_files(self.crit_dims_root, self.term)
        if self._is_cancelled:
            self.finished_ok.emit([], True)
            return

        # Same setting add_to_job/job/quote already read (Settings >
        # Advanced Settings), not a plugin-specific choice -- keeps this
        # consistent with however the rest of JobDocs links files on this
        # install, default 'hard' (no Developer Mode / admin requirement,
        # unlike 'symbolic').
        link_type = self.app_context.get_setting('link_type', 'hard')
        results = []
        for row, source, dest in plan_links(job_rows, crit_dim_files):
            if self._is_cancelled:
                break
            status = link_one(source, dest, link_type)
            results.append((row, source, dest, status))

        self.finished_ok.emit(results, self._is_cancelled)


class CritDimsReportDialog(QDialog):
    """Lists every (job, checklist, link result) row from a CritDimsWorker
    run. Same reveal-in-file-manager double-click/context-menu pattern as
    the main repo's FolderNamingReportDialog.
    """

    _STATUS_COLOR = {
        'linked': QColor('#1e7e34'),
        'already linked': QColor('#555555'),
        'exists (different file)': QColor('#c0392b'),
        'failed': QColor('#c0392b'),
    }

    def __init__(self, parent, results: list, app_context):
        super().__init__(parent)
        self.app_context = app_context
        self.setWindowTitle("Crit Dims — Link Results")
        self.resize(820, 420)

        layout = QVBoxLayout(self)
        linked = sum(1 for *_, status in results if status == 'linked')
        layout.addWidget(QLabel(
            f"{len(results)} match(es) -- {linked} newly linked. "
            "Double-click a row to open its job folder."
        ))

        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(["Job", "Customer", "Checklist File", "Status"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)

        for row, source, _dest, status in results:
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(row.get('job_number', '')))
            self.table.setItem(r, 1, QTableWidgetItem(row.get('customer', '')))
            self.table.setItem(r, 2, QTableWidgetItem(source.name))
            status_item = QTableWidgetItem(status)
            color = self._STATUS_COLOR.get(status)
            if color:
                status_item.setForeground(color)
            self.table.setItem(r, 3, status_item)
            self.table.item(r, 0).setData(Qt.ItemDataRole.UserRole, row.get('path', ''))

        self.table.resizeColumnsToContents()
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        layout.addWidget(self.table)

        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        button_box.rejected.connect(self.accept)
        button_box.accepted.connect(self.accept)
        layout.addWidget(button_box)

    def _row_job_path(self, row: int) -> Optional[str]:
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _reveal_row(self, row: int):
        path = self._row_job_path(row)
        if not path:
            return
        success, error = reveal_in_file_manager(path)
        if not success:
            QMessageBox.warning(self, "Not Found", error)

    def _on_row_double_clicked(self, index):
        self._reveal_row(index.row())

    def _show_context_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.selectRow(row)
        menu = QMenu(self)
        open_action = menu.addAction("Open Job Folder")
        open_action.triggered.connect(lambda: self._reveal_row(row))
        menu.exec(self.table.viewport().mapToGlobal(pos))


class CritDimsModule(BaseModule):
    """Tab: configure the Crit Dim Checklists root once, then search a
    drawing/part number to link matching checklists into that drawing's
    OPEN job folder(s).
    """

    def __init__(self):
        super().__init__()
        self._widget: Optional[QWidget] = None
        self._worker: Optional[CritDimsWorker] = None
        self._scan_id = 0
        self._config: Dict = {}

        self.root_edit: Optional[QLineEdit] = None
        self.term_edit: Optional[QLineEdit] = None
        self.search_btn: Optional[QPushButton] = None
        self.cancel_btn: Optional[QPushButton] = None
        self.status_label: Optional[QLabel] = None

    # ==================== BaseModule ====================

    def get_name(self) -> str:
        return "Crit Dims"

    def get_order(self) -> int:
        return 95  # after the built-in tabs (Reporting is 80)

    def initialize(self, app_context):
        super().initialize(app_context)
        self._config = load_config()
        self._patch_search_index_for_crit_dims()

    def get_widget(self) -> QWidget:
        if self._widget is not None:
            return self._widget

        widget = QWidget()
        layout = QVBoxLayout(widget)

        layout.addWidget(QLabel(
            "Crit Dim Checklists folder (configure once -- never shipped or hardcoded):"
        ))
        root_row = QHBoxLayout()
        self.root_edit = QLineEdit(self._config.get('crit_dims_root', ''))
        root_row.addWidget(self.root_edit)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._on_browse_root)
        root_row.addWidget(browse_btn)
        layout.addLayout(root_row)

        layout.addWidget(QLabel(
            "Search by drawing or part number (open jobs only):"
        ))
        search_row = QHBoxLayout()
        self.term_edit = QLineEdit()
        self.term_edit.returnPressed.connect(self._on_search)
        search_row.addWidget(self.term_edit)
        self.search_btn = QPushButton("Find && Link")
        self.search_btn.clicked.connect(self._on_search)
        search_row.addWidget(self.search_btn)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self._on_cancel)
        self.cancel_btn.hide()
        search_row.addWidget(self.cancel_btn)
        layout.addLayout(search_row)

        self.status_label = QLabel("")
        layout.addWidget(self.status_label)
        layout.addStretch()

        self._widget = widget
        return widget

    def cleanup(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(2000)

    # ==================== UI actions ====================

    def _on_browse_root(self):
        current = self.root_edit.text().strip()
        chosen = QFileDialog.getExistingDirectory(self._widget, "Crit Dim Checklists Folder", current)
        if not chosen:
            return
        self.root_edit.setText(chosen)
        self._config['crit_dims_root'] = chosen
        save_config(self._config)

    def _on_cancel(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.status_label.setText("Cancelling…")

    def _on_search(self):
        term = self.term_edit.text().strip()
        if len(term) < 2:
            self.show_error("Crit Dims", "Enter at least 2 characters.")
            return
        root = self.root_edit.text().strip()
        if not root or not os.path.isdir(root):
            self.show_error("Crit Dims", "Set the Crit Dim Checklists folder first (Browse…).")
            return
        if self._worker and self._worker.isRunning():
            return
        # Persist any manual edit to the field too, not just Browse's result.
        if root != self._config.get('crit_dims_root'):
            self._config['crit_dims_root'] = root
            save_config(self._config)

        self._scan_id += 1
        scan_id = self._scan_id
        self.search_btn.setEnabled(False)
        self.cancel_btn.show()
        self.status_label.setText("Starting…")

        self._worker = CritDimsWorker(term, root, self.app_context)
        self._worker.progress_update.connect(
            lambda text, sid=scan_id: self._on_progress(text, sid)
        )
        self._worker.finished_ok.connect(
            lambda results, cancelled, sid=scan_id: self._on_finished(results, cancelled, sid)
        )
        self._worker.error.connect(
            lambda message, sid=scan_id: self._on_error(message, sid)
        )
        self._worker.start()

    def _on_progress(self, text: str, scan_id: int):
        if scan_id != self._scan_id:
            return
        self.status_label.setText(text)

    def _on_finished(self, results: list, was_cancelled: bool, scan_id: int):
        if scan_id != self._scan_id:
            return
        self.search_btn.setEnabled(True)
        self.cancel_btn.hide()
        if was_cancelled:
            self.status_label.setText("Cancelled.")
            return
        self.status_label.setText(f"{len(results)} match(es).")
        if not results:
            self.show_info("Crit Dims", "No matching open job / checklist pairs found.")
            return
        dialog = CritDimsReportDialog(self._widget, results, self.app_context)
        dialog.exec()

    def _on_error(self, message: str, scan_id: int):
        if scan_id != self._scan_id:
            return
        self.search_btn.setEnabled(True)
        self.cancel_btn.hide()
        self.status_label.setText("")
        self.show_error("Crit Dims", message)

    # ==================== Search-tab annotation (best-effort, see module docstring) ====================

    def _patch_search_index_for_crit_dims(self):
        if getattr(SearchIndex, '_crit_dims_patched', False):
            return
        original_search_jobs = SearchIndex.search_jobs
        config = self._config

        def patched_search_jobs(index_self, *args, **kwargs):
            results = original_search_jobs(index_self, *args, **kwargs)
            try:
                root = config.get('crit_dims_root', '')
                if not root or not os.path.isdir(root):
                    return results
                all_names = [
                    name.lower()
                    for _dirpath, _dirnames, filenames in os.walk(root)
                    for name in filenames
                ]
                for result in results:
                    result['drawings'] = [
                        f"{d} [CD]" if d.strip() and any(normalize_term(d) in name for name in all_names) else d
                        for d in result.get('drawings', [])
                    ]
            except Exception:
                pass  # best-effort annotation only -- never break Search over this
            return results

        SearchIndex.search_jobs = patched_search_jobs
        SearchIndex._crit_dims_patched = True
