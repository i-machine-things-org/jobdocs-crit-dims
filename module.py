"""Crit Dims — private JobDocs plugin.

Scans every OPEN job against a configured Crit Dim Checklists folder and
suggests matches (by job number or drawing, substring match against the
checklist's filename) in a panel at the bottom of its tab. Checked rows get
linked on demand, using whichever link type (hard/symbolic/copy) is already
configured in JobDocs' own Settings > Advanced Settings -- the same setting
add_to_job/job/quote read, default 'hard'. Also does a best-effort
annotation of the built-in Search tab's Strict-Format results so a drawing
that already has a checklist on file is marked.

Not part of the public JobDocs repo (see that repo's .claude/CLAUDE.md Rule
3b for the retired Report Fixer precedent this follows: a private plugin
loaded from the `plugins/` directory next to the installed executable,
never merged into JobDocs itself).

Quick-and-dirty by design:
- Settings are this plugin's own small JSON file (crit_dims_logic.py),
  never the main settings.json -- the Crit Dim Checklists root is
  configured once, in the plugin's own tab, and is never hardcoded here.
- Scanning is on-demand (a button), not automatic on tab-open or on a
  timer -- same on-demand shape as JobDocs' own Check Folder Naming.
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
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.base_module import BaseModule
from core.search_index import SearchIndex
from shared.utils import reveal_in_file_manager
from shared import jobboss_db

from .crit_dims_logic import (
    link_one, link_status, list_crit_dim_files, load_config, normalize_term, save_config, suggest_links,
)

_STATUS_COLOR = {
    'linked': QColor('#1e7e34'),
    'already linked': QColor('#555555'),
    'exists (different file)': QColor('#c0392b'),
    'failed': QColor('#c0392b'),
    'not linked': QColor('#b8860b'),
}


class CritDimsScanWorker(QThread):
    """Background: fetch open job numbers from JobBOSS, pull every open
    job's row from the search index, list every Crit Dim checklist file,
    and suggest matches -- nothing is linked yet (see link_status()).  Same
    "blocking I/O off the GUI thread, no mid-run cancel for the DB call"
    shape as the main JobDocs repo's
    ActiveJobsWorker/FolderNamingCheckWorker (modules/search/module.py).
    """

    progress_update = pyqtSignal(str)
    # (job_row, source_path, status) list, was_cancelled
    finished_ok = pyqtSignal(list, bool)
    error = pyqtSignal(str)

    def __init__(self, crit_dims_root: str, link_type: str, app_context, job_number: str = ''):
        super().__init__()
        self.crit_dims_root = crit_dims_root
        self.link_type = link_type
        self.app_context = app_context
        # Scopes the scan to one job number (substring match against the
        # job_number column only -- not drawings/customer/description, so
        # it behaves like an actual job-number lookup, not a general
        # search). Blank means every open job, same as before.
        self.job_number = job_number.strip()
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

        if self.job_number:
            self.progress_update.emit(f"Looking up job {self.job_number}…")
        else:
            self.progress_update.emit(f"Looking up {len(active_job_numbers)} open job(s)…")
        try:
            # An empty term matches every row (SQLite LIKE '%%'); job_numbers
            # still scopes it to open jobs. This is the whole point of a
            # full scan -- every open job, not one typed term at a time.
            # A job number narrows it to job_number only (not drawings --
            # a job number substring showing up inside someone else's
            # drawing text would be a false match for "look up this job").
            job_rows = search_index.search_jobs(
                self.job_number, search_customer=False, search_desc=False,
                search_job=True, search_drawing=not self.job_number,
                job_numbers=active_job_numbers,
            )
        except Exception as exc:
            self.error.emit(f"Job lookup failed ({type(exc).__name__})")
            return
        if self._is_cancelled:
            self.finished_ok.emit([], True)
            return

        self.progress_update.emit("Scanning Crit Dim checklists…")
        crit_dim_files = list_crit_dim_files(self.crit_dims_root)
        if self._is_cancelled:
            self.finished_ok.emit([], True)
            return

        self.progress_update.emit("Matching…")
        results = []
        for row, source in suggest_links(job_rows, crit_dim_files):
            if self._is_cancelled:
                break
            dest = Path(row['path']) / source.name
            status = link_status(source, dest, self.link_type)
            results.append((row, source, status))

        self.finished_ok.emit(results, self._is_cancelled)


class CritDimsModule(BaseModule):
    """Tab: configure the Crit Dim Checklists root once, then scan every
    open job for suggested checklist matches, shown in a panel at the
    bottom of the tab. Check the ones to act on and click Link Checked.
    """

    _JOB_ROLE = Qt.ItemDataRole.UserRole
    _SOURCE_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self):
        super().__init__()
        self._widget: Optional[QWidget] = None
        self._worker: Optional[CritDimsScanWorker] = None
        self._scan_id = 0
        self._config: Dict = {}
        # The full, unfiltered suggestion set from the last scan -- the
        # table can hide rows (filter box) without losing track of them.
        self._suggestions: List[Tuple[Dict, object, str]] = []

        self.root_edit: Optional[QLineEdit] = None
        self.job_number_edit: Optional[QLineEdit] = None
        self.filter_edit: Optional[QLineEdit] = None
        self.scan_btn: Optional[QPushButton] = None
        self.cancel_btn: Optional[QPushButton] = None
        self.link_btn: Optional[QPushButton] = None
        self.status_label: Optional[QLabel] = None
        self.table: Optional[QTableWidget] = None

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
        # Persist on every edit (Enter or focus-loss), not just via Browse or
        # a successful Scan -- a path typed/pasted in and never acted on
        # otherwise silently failed to survive a restart.
        self.root_edit.editingFinished.connect(self._on_root_edited)
        root_row.addWidget(self.root_edit)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._on_browse_root)
        root_row.addWidget(browse_btn)
        layout.addLayout(root_row)

        scan_row = QHBoxLayout()
        scan_row.addWidget(QLabel("Job #:"))
        self.job_number_edit = QLineEdit()
        self.job_number_edit.setPlaceholderText("leave blank for all active jobs")
        self.job_number_edit.returnPressed.connect(self._on_scan)
        scan_row.addWidget(self.job_number_edit)
        self.scan_btn = QPushButton("Scan")
        self.scan_btn.clicked.connect(self._on_scan)
        scan_row.addWidget(self.scan_btn)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self._on_cancel)
        self.cancel_btn.hide()
        scan_row.addWidget(self.cancel_btn)
        layout.addLayout(scan_row)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Filter suggestions:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("narrows the table below, after a scan")
        self.filter_edit.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self.filter_edit)
        layout.addLayout(filter_row)

        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        # ==================== Suggestions panel ====================
        layout.addWidget(QLabel("Suggested Crit Dim links (open jobs):"))
        self.table = QTableWidget(0, 4, widget)
        self.table.setHorizontalHeaderLabels(["Job (check to link)", "Customer", "Checklist File", "Status"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        layout.addWidget(self.table, stretch=1)

        link_row = QHBoxLayout()
        link_row.addStretch()
        self.link_btn = QPushButton("Link Checked")
        self.link_btn.clicked.connect(self._on_link_checked)
        link_row.addWidget(self.link_btn)
        layout.addLayout(link_row)

        self._widget = widget
        return widget

    def cleanup(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(2000)

    # ==================== Scan ====================

    def _persist_root(self, value: str):
        """Save value as crit_dims_root if it's actually a change -- called
        from every path that can set the field (typing, Browse, Scan) so
        the folder survives a restart regardless of which one was used.
        """
        if value != self._config.get('crit_dims_root'):
            self._config['crit_dims_root'] = value
            save_config(self._config)

    def _on_root_edited(self):
        self._persist_root(self.root_edit.text().strip())

    def _on_browse_root(self):
        current = self.root_edit.text().strip()
        chosen = QFileDialog.getExistingDirectory(self._widget, "Crit Dim Checklists Folder", current)
        if not chosen:
            return
        self.root_edit.setText(chosen)  # setText() doesn't fire editingFinished
        self._persist_root(chosen)

    def _on_cancel(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.status_label.setText("Cancelling…")

    def _on_scan(self):
        root = self.root_edit.text().strip()
        if not root or not os.path.isdir(root):
            self.show_error("Crit Dims", "Set the Crit Dim Checklists folder first (Browse…).")
            return
        if self._worker and self._worker.isRunning():
            return
        self._persist_root(root)

        self._scan_id += 1
        scan_id = self._scan_id
        self.scan_btn.setEnabled(False)
        self.cancel_btn.show()
        self.status_label.setText("Starting…")

        # Same setting add_to_job/job/quote already read (Settings >
        # Advanced Settings), not a plugin-specific choice -- keeps this
        # consistent with however the rest of JobDocs links files on this
        # install, default 'hard' (no Developer Mode / admin requirement,
        # unlike 'symbolic').
        link_type = self.app_context.get_setting('link_type', 'hard')
        job_number = self.job_number_edit.text().strip()
        self._worker = CritDimsScanWorker(root, link_type, self.app_context, job_number)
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
        self.scan_btn.setEnabled(True)
        self.cancel_btn.hide()
        if was_cancelled:
            self.status_label.setText("Cancelled.")
            return
        self._suggestions = results
        self.status_label.setText(f"{len(results)} suggestion(s).")
        self._populate_table(results)

    def _on_error(self, message: str, scan_id: int):
        if scan_id != self._scan_id:
            return
        self.scan_btn.setEnabled(True)
        self.cancel_btn.hide()
        self.status_label.setText("")
        self.show_error("Crit Dims", message)

    # ==================== Suggestions panel ====================

    def _populate_table(self, results: list):
        self.table.setRowCount(0)
        for row, source, status in results:
            r = self.table.rowCount()
            self.table.insertRow(r)

            job_item = QTableWidgetItem(row.get('job_number', ''))
            job_item.setFlags(job_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            # Pre-check anything actionable; leave already-resolved/conflicted
            # rows unchecked so a scan's default action is "link what's new".
            job_item.setCheckState(
                Qt.CheckState.Checked if status == 'not linked' else Qt.CheckState.Unchecked
            )
            job_item.setData(self._JOB_ROLE, row.get('path', ''))
            job_item.setData(self._SOURCE_ROLE, str(source))
            self.table.setItem(r, 0, job_item)

            self.table.setItem(r, 1, QTableWidgetItem(row.get('customer', '')))
            self.table.setItem(r, 2, QTableWidgetItem(source.name))

            status_item = QTableWidgetItem(status)
            color = _STATUS_COLOR.get(status)
            if color:
                status_item.setForeground(color)
            self.table.setItem(r, 3, status_item)

        self.table.resizeColumnsToContents()
        self._apply_filter(self.filter_edit.text())

    def _apply_filter(self, text: str):
        if self.table is None:
            return
        term = normalize_term(text)
        for r in range(self.table.rowCount()):
            if not term:
                self.table.setRowHidden(r, False)
                continue
            haystack = ' '.join(
                (self.table.item(r, c).text() if self.table.item(r, c) else '') for c in range(3)
            ).lower()
            self.table.setRowHidden(r, term not in haystack)

    def _on_link_checked(self):
        if self.table is None or self.table.rowCount() == 0:
            return
        link_type = self.app_context.get_setting('link_type', 'hard')
        linked = 0
        for r in range(self.table.rowCount()):
            job_item = self.table.item(r, 0)
            if job_item.checkState() != Qt.CheckState.Checked:
                continue
            job_path = job_item.data(self._JOB_ROLE)
            source = Path(job_item.data(self._SOURCE_ROLE))
            dest = Path(job_path) / source.name
            status = link_one(source, dest, link_type)
            if status == 'linked':
                linked += 1
            status_item = self.table.item(r, 3)
            status_item.setText(status)
            color = _STATUS_COLOR.get(status)
            status_item.setForeground(color if color else QColor())
            job_item.setCheckState(Qt.CheckState.Unchecked)
        self.status_label.setText(f"Linked {linked} checklist(s).")

    def _row_job_path(self, row: int) -> Optional[str]:
        item = self.table.item(row, 0)
        return item.data(self._JOB_ROLE) if item is not None else None

    def _reveal_row(self, row: int):
        path = self._row_job_path(row)
        if not path:
            return
        success, error = reveal_in_file_manager(path)
        if not success:
            QMessageBox.warning(self._widget, "Not Found", error)

    def _on_row_double_clicked(self, index):
        self._reveal_row(index.row())

    def _show_context_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.selectRow(row)
        menu = QMenu(self._widget)
        open_action = menu.addAction("Open Job Folder")
        open_action.triggered.connect(lambda: self._reveal_row(row))
        menu.exec(self.table.viewport().mapToGlobal(pos))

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
