"""
An advanced application for exporting Spotify playlists
"""

import argparse
import configparser
import logging
import re
import sys
from enum import Enum
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional

import spotipy
from PyQt6.QtCore import QSettings, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from exporter import __version__
from exporter.api import SpotifyReader
from exporter.auth import REDIRECT_URI, SCOPE
from exporter.library import PLAYLIST, PlaylistDelegate
from exporter.logging_utils import protect_transport_logs
from exporter.models import Playlist
from exporter.workers import ExportWorker, LoginWorker, TaskWorker


# ==================== Constants ====================
class Constants:
    """Application constants"""

    APP_NAME = "Spotify Exporter"
    APP_VERSION = __version__
    CONFIG_FILE = "config.ini"
    REDIRECT_URI = REDIRECT_URI
    SPOTIFY_SCOPE = SCOPE


class ExportFormat(Enum):
    """Export format enumeration"""

    DISCORD = ("discord", "Discord", "#29b6f6")
    CSV = ("csv", "CSV", "#1DB954")
    JSON = ("json", "JSON", "#ffa726")
    TXT = ("txt", "TXT", "#b3b3b3")
    MARKDOWN = ("md", "Markdown", "#1DB954")

    def __init__(self, value, display_name, color):
        self._value_ = value
        self.display_name = display_name
        self.color = color


# ==================== Configuration Manager ====================
class ConfigManager:
    """Manages application configuration"""

    def __init__(self):
        self.config = configparser.ConfigParser()
        self.settings = QSettings("SpotifyExporter", "Settings")

    def load_credentials(self) -> Optional[Dict[str, str]]:
        client_id = self.get_setting("client_id", "")
        if not client_id and Path(Constants.CONFIG_FILE).is_file():
            # Read only the public ID from old installs; never reuse the secret.
            try:
                legacy = configparser.ConfigParser(interpolation=None)
                legacy.read(Constants.CONFIG_FILE, encoding="utf-8")
                client_id = legacy.get("SPOTIFY", "client_id", fallback="")
            except (configparser.Error, OSError):
                pass
        return {"client_id": client_id} if client_id else None

    def save_credentials(self, client_id: str) -> None:
        self.set_setting("client_id", client_id)

    def get_setting(self, key: str, default: Any = None) -> Any:
        return self.settings.value(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        self.settings.setValue(key, value)


# Libraries never write logs or credentials as an import side effect.
logger = logging.getLogger(__name__)


STYLE = """
QMainWindow, QDialog, QWidget#library { background: #141615; }
QFrame#export { background: #1d201f; border-left: 1px solid #303633; }
QLabel { color: #f0f3f1; font-size: 14px; }
QLabel#title { font-size: 26px; font-weight: 600; }
QLabel#heading { font-size: 18px; font-weight: 600; }
QLabel#muted, QStatusBar { color: #acb6b0; font-size: 13px; }
QLabel#selection { color: #68e59b; font-size: 22px; font-weight: 500; }
QLabel#code { color: #d7e5dc; background: #232925; padding: 12px; border-radius: 6px; }
QStatusBar { padding: 4px 16px; background: #111312; border-top: 1px solid #2b302d; }
QListWidget { background: transparent; border: 0; outline: none; }
QScrollArea { background: #1d201f; border: none; }
QPushButton, QLineEdit, QComboBox {
  color: #f0f3f1; background: #292e2b; border: 1px solid #39403c;
  border-radius: 7px; padding: 8px 12px; font-size: 14px;
}
QLineEdit { background: #121513; selection-background-color: #22653d; }
QPushButton:hover, QComboBox:hover { background: #363e39; }
QPushButton:pressed { background: #434d47; }
QPushButton#primary { background: #64e297; color: #102719; border-color: #64e297; font-weight: 600; }
QPushButton#primary:hover { background: #87efb1; }
QPushButton#primary:pressed { background: #4fc581; }
QPushButton:disabled { background: #212522; color: #8e9892; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QPushButton#primary:focus { border-color: #a7f6c6; }
QComboBox QAbstractItemView { background: #272d29; color: white; selection-background-color: #265337; }
QScrollBar:vertical { width: 10px; background: transparent; }
QScrollBar::handle:vertical { background: #56625b; min-height: 28px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QProgressBar { background: #344039; border: 0; border-radius: 3px; }
QProgressBar::chunk { background: #64e297; border-radius: 3px; }
"""


def label(text, role="body"):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    return widget


def button(text, callback, primary=False):
    widget = QPushButton(text)
    widget.clicked.connect(callback)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        widget.setObjectName("primary")
    return widget


class LoginWindow(QDialog):
    login_successful = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.config_manager = ConfigManager()
        self.login_worker = None
        self.connected_client = None
        self.close_after_cancel = False
        self.setWindowTitle(Constants.APP_NAME)
        self.setStyleSheet(STYLE)
        self.resize(480, 480)
        self.setModal(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 32, 32, 32)
        layout.setSpacing(12)
        layout.addWidget(label("Connect to Spotify", "title"))
        intro = label(
            "Sign in through your browser. You only need the public Client ID. Access tokens stay in memory.",
            "muted",
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        layout.addSpacing(8)
        layout.addWidget(label("1. Add this redirect URI to your Spotify app"))
        uri = label(REDIRECT_URI, "code")
        uri.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        layout.addWidget(uri)
        link = QLabel(
            '<a style="color:#68e59b" href="https://developer.spotify.com/dashboard">Open Spotify Developer Dashboard</a>'
        )
        link.setOpenExternalLinks(True)
        layout.addWidget(link)
        layout.addSpacing(8)
        layout.addWidget(label("2. Enter the Client ID"))
        self.id_input = QLineEdit()
        self.id_input.setAccessibleName("Spotify Client ID")
        self.id_input.setPlaceholderText("32-character Client ID")
        self.id_input.setClearButtonEnabled(True)
        saved = self.config_manager.load_credentials()
        if saved:
            self.id_input.setText(saved["client_id"])
        layout.addWidget(self.id_input)
        notice = label(
            "Upgrading? Remove old secrets from config.ini and .cache. The app no longer uses them.",
            "muted",
        )
        notice.setWordWrap(True)
        layout.addWidget(notice)
        layout.addStretch()
        actions = QHBoxLayout()
        self.cancel_btn = button("Cancel", self.reject)
        self.login_btn = button("Connect", self.attempt_login, True)
        self.login_btn.setDefault(True)
        actions.addWidget(self.cancel_btn)
        actions.addWidget(self.login_btn, 1)
        layout.addLayout(actions)

    def attempt_login(self):
        if self.login_worker and self.login_worker.isRunning():
            return
        client_id = self.id_input.text().strip()
        if not re.fullmatch(r"[A-Za-z0-9]{32}", client_id):
            QMessageBox.warning(
                self,
                "Client ID",
                "Enter the 32-character Client ID from Spotify Developer Dashboard.",
            )
            return
        self.login_btn.setEnabled(False)
        self.login_btn.setText("Waiting for browser...")
        self.id_input.setEnabled(False)
        self.connected_client = None
        self.close_after_cancel = False
        self.login_worker = LoginWorker(client_id, self)
        self.login_worker.succeeded.connect(self.on_connected)
        self.login_worker.failed.connect(self.login_failed)
        self.login_worker.finished.connect(self.login_stopped)
        self.login_worker.start()

    def login_failed(self, message):
        if not self.close_after_cancel:
            QMessageBox.critical(self, "Connection failed", message)

    def on_connected(self, client):
        if self.close_after_cancel:
            return
        self.connected_client = client
        self.config_manager.save_credentials(self.id_input.text().strip())

    def login_stopped(self):
        if self.login_worker is not None:
            self.login_worker.deleteLater()
            self.login_worker = None
        self.login_btn.setEnabled(True)
        self.login_btn.setText("Connect")
        self.id_input.setEnabled(True)
        if self.close_after_cancel:
            super().reject()
        elif self.connected_client is not None:
            self.login_successful.emit(self.connected_client)
            self.accept()

    def reject(self):
        self.close_after_cancel = True
        if self.login_worker and self.login_worker.isRunning():
            self.login_worker.cancel()
            self.login_btn.setText("Cancelling...")
            return
        super().reject()

    def closeEvent(self, event):
        if self.login_worker and self.login_worker.isRunning():
            self.reject()
            event.ignore()
        else:
            self.reject()
            event.accept()


# ==================== Settings Dialog ====================
class SettingsDialog(QDialog):
    """Settings dialog"""

    def __init__(self, config_manager: ConfigManager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.init_ui()

    def init_ui(self):
        self.setWindowTitle("Export settings")
        self.setStyleSheet(STYLE)
        self.resize(480, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(label("Settings", "title"))
        layout.addWidget(label("Default export folder"))
        folder = QHBoxLayout()
        self.location_input = QLineEdit(
            self.config_manager.get_setting("export_location", str(Path.home() / "Downloads"))
        )
        self.location_input.setAccessibleName("Default export folder")
        folder.addWidget(self.location_input, 1)
        folder.addWidget(button("Browse", self.browse_export_location))
        layout.addLayout(folder)
        layout.addWidget(label("Spotify API mode"))
        self.api_mode = QComboBox()
        self.api_mode.setAccessibleName("Spotify API mode")
        self.api_mode.addItems(
            ["Current API (default)", "Legacy /tracks (extended-quota apps only)"]
        )
        self.api_mode.setCurrentIndex(
            int(self.config_manager.get_setting("api_mode", "current") == "legacy")
        )
        layout.addWidget(self.api_mode)
        layout.addStretch()
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button("Cancel", self.reject))
        actions.addWidget(button("Save settings", self.save_settings, True))
        layout.addLayout(actions)

    def browse_export_location(self):
        directory = QFileDialog.getExistingDirectory(
            self, "Select export folder", self.location_input.text()
        )
        if directory:
            self.location_input.setText(directory)

    def save_settings(self):
        self.config_manager.set_setting("export_location", self.location_input.text())
        self.config_manager.set_setting(
            "api_mode", "legacy" if self.api_mode.currentIndex() else "current"
        )
        self.accept()


class MainWindow(QMainWindow):
    """Native window with a scrollable library and independent export controls."""

    def __init__(self, sp: spotipy.Spotify):
        super().__init__()
        self.sp = sp
        self.config_manager = ConfigManager()
        self.playlists: List[Playlist] = []
        self.worker: Optional[ExportWorker] = None
        self.load_worker = None
        self.setWindowTitle(Constants.APP_NAME)
        self.setStyleSheet(STYLE)
        self.resize(1080, 680)
        self.setMinimumSize(720, 440)
        container = QWidget()
        self.setCentralWidget(container)
        split = QHBoxLayout(container)
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(0)
        split.addWidget(self.create_library(), 1)
        self.export_panel = QScrollArea()
        self.export_panel.setWidgetResizable(True)
        self.export_panel.setFixedWidth(320)
        self.export_panel.setWidget(self.create_export_section())
        split.addWidget(self.export_panel)
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready")
        self.load_playlists()

    def create_library(self):
        library = QWidget()
        library.setObjectName("library")
        layout = QVBoxLayout(library)
        layout.setContentsMargins(24, 24, 24, 16)
        layout.setSpacing(16)
        top = QHBoxLayout()
        top.addWidget(label("Playlists", "title"))
        top.addStretch()
        self.refresh_btn = button("Refresh", self.load_playlists)
        self.refresh_btn.setShortcut(QKeySequence.StandardKey.Refresh)
        top.addWidget(self.refresh_btn)
        top.addWidget(button("Settings", self.show_settings))
        layout.addLayout(top)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search playlists or owners")
        self.search_input.setAccessibleName("Search playlists, owners and descriptions")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self.filter_playlists)
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self.search_input.setFocus)
        self.sort_combo = QComboBox()
        self.sort_combo.setAccessibleName("Sort playlists")
        self.sort_combo.addItems(["Name A–Z", "Name Z–A", "Most items", "Fewest items"])
        self.sort_combo.currentIndexChanged.connect(self.sort_playlists)
        controls.addWidget(self.search_input, 1)
        controls.addWidget(self.sort_combo)
        layout.addLayout(controls)
        header = QHBoxLayout()
        self.playlist_count_label = label("0 playlists", "muted")
        header.addWidget(self.playlist_count_label, 1)
        header.addWidget(button("Select visible", self.select_all_playlists))
        header.addWidget(button("Clear", self.deselect_all_playlists))
        layout.addLayout(header)
        self.playlist_list = QListWidget()
        self.playlist_list.setAccessibleName("Playlists")
        self.playlist_list.setUniformItemSizes(True)
        self.playlist_list.setMouseTracking(True)
        self.playlist_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.playlist_list.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        self.playlist_list.setItemDelegate(PlaylistDelegate(self.playlist_list))
        self.playlist_list.itemSelectionChanged.connect(self.update_selection_count)
        self.empty = label("Loading playlists…", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        layout.addWidget(self.playlist_list, 1)
        self.playlist_list.hide()
        return library

    def create_export_section(self):
        panel = QFrame()
        panel.setObjectName("export")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 28, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(label("Export", "heading"))
        self.selected_label = label("0 selected", "selection")
        layout.addWidget(self.selected_label)
        self.track_label = label("Select playlists from the library", "muted")
        self.track_label.setWordWrap(True)
        layout.addWidget(self.track_label)
        layout.addSpacing(8)
        layout.addWidget(label("Save to"))
        folder = QHBoxLayout()
        self.location_input = QLineEdit(
            self.config_manager.get_setting("export_location", str(Path.home() / "Downloads"))
        )
        self.location_input.setAccessibleName("Export folder")
        folder.addWidget(self.location_input, 1)
        folder.addWidget(button("Browse", self.browse_export_location))
        layout.addLayout(folder)
        layout.addSpacing(8)
        layout.addWidget(label("Export as"))
        formats = QGridLayout()
        formats.setSpacing(8)
        self.csv_btn, self.json_btn, self.txt_btn, self.md_btn = [
            button(kind.display_name, lambda checked=False, kind=kind: self.start_export(kind))
            for kind in (
                ExportFormat.CSV,
                ExportFormat.JSON,
                ExportFormat.TXT,
                ExportFormat.MARKDOWN,
            )
        ]
        for n, control in enumerate([self.csv_btn, self.json_btn, self.txt_btn, self.md_btn]):
            formats.addWidget(control, *divmod(n, 2))
        layout.addLayout(formats)
        layout.addSpacing(8)
        layout.addWidget(label("Discord webhook", "body"))
        self.webhook_input = QLineEdit()
        self.webhook_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.webhook_input.setAccessibleName("Discord webhook URL")
        self.webhook_input.setPlaceholderText("Optional webhook URL")
        layout.addWidget(self.webhook_input)
        self.discord_btn = button(
            "Send to Discord", lambda: self.start_export(ExportFormat.DISCORD)
        )
        layout.addWidget(self.discord_btn)
        layout.addStretch()
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_label = label("", "muted")
        self.progress_label.setWordWrap(True)
        self.cancel_btn = button("Cancel export", self.cancel_export)
        for widget in (self.progress_bar, self.progress_label, self.cancel_btn):
            widget.hide()
            layout.addWidget(widget)
        return panel

    def load_playlists(self):
        if (self.load_worker and self.load_worker.isRunning()) or (
            self.worker and self.worker.isRunning()
        ):
            return
        self.status_bar.showMessage("Loading playlists...")
        self.disable_export_buttons()
        self.load_worker = TaskWorker(
            lambda cancel: SpotifyReader(self.sp, cancel).playlists(), self
        )
        self.load_worker.succeeded.connect(self.playlists_loaded)
        self.load_worker.failed.connect(self.playlists_failed)
        self.load_worker.finished.connect(self.load_stopped)
        self.load_worker.start()

    def load_stopped(self):
        if self.load_worker is not None:
            self.load_worker.deleteLater()
            self.load_worker = None
        self.enable_export_buttons()

    def playlists_loaded(self, playlists):
        selected = self.selected_ids()
        self.playlists = playlists
        self.sort_playlists(selected_ids=selected)
        self.status_bar.showMessage(f"Loaded {len(playlists):,} playlists", 3000)

    def playlists_failed(self, message):
        if not self.playlists:
            self.empty.setText("Could not load playlists. Choose Refresh to retry.")
        QMessageBox.critical(self, "Unable to load playlists", message)
        self.status_bar.showMessage("Load failed. Use Refresh to retry")

    def selected_ids(self):
        return {
            index.data(Qt.ItemDataRole.UserRole)
            for index in self.playlist_list.selectionModel().selectedIndexes()
        }

    def render_playlists(self, selected_ids):
        view = self.playlist_list
        view.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(view):
                view.clear()
                self.search_terms = []
                for playlist in self.playlists:
                    item = QListWidgetItem(
                        f"{playlist.name} · {playlist.owner} · {playlist.track_count:,} items"
                    )
                    item.setData(Qt.ItemDataRole.UserRole, playlist.id)
                    item.setData(PLAYLIST, playlist)
                    item.setToolTip(escape(f"{playlist.owner} — {playlist.description}"))
                    view.addItem(item)
                    if playlist.id in selected_ids:
                        item.setSelected(True)
                    self.search_terms.append(
                        "\n".join((playlist.name, playlist.owner, playlist.description)).casefold()
                    )
            self.filter_playlists()
        finally:
            view.setUpdatesEnabled(True)

    def filter_playlists(self):
        query = self.search_input.text().casefold().strip()
        view = self.playlist_list
        visible = 0
        with QSignalBlocker(view):
            for row, terms in enumerate(getattr(self, "search_terms", ())):
                hide = query not in terms
                if view.isRowHidden(row) != hide:
                    view.setRowHidden(row, hide)
                visible += not hide
        total = len(self.playlists)
        self.playlist_count_label.setText(
            f"{visible:,} of {total:,}"
            if query
            else f"{total:,} playlist{'s' if total != 1 else ''}"
        )
        self.empty.setText("No matching playlists" if query else "No playlists in this account")
        self.empty.setVisible(not visible)
        view.setVisible(bool(visible))
        self.update_selection_count()

    def sort_playlists(self, _index=None, *, selected_ids=None):
        if selected_ids is None:
            selected_ids = self.selected_ids()
        sort_type = self.sort_combo.currentIndex()
        key = (lambda p: p.name.casefold()) if sort_type < 2 else (lambda p: p.track_count)
        self.playlists.sort(key=key, reverse=sort_type in (1, 2))
        self.render_playlists(selected_ids)

    def select_all_playlists(self):
        self.playlist_list.selectAll()
        self.update_selection_count()

    def deselect_all_playlists(self):
        self.playlist_list.clearSelection()

    def update_selection_count(self):
        selected = [item for item in self.playlist_list.selectedItems() if not item.isHidden()]
        total = sum(item.data(PLAYLIST).track_count for item in selected)
        self.selected_label.setText(f"{len(selected):,} selected")
        self.track_label.setText(
            f"{total:,} item{'s' if total != 1 else ''} in visible selections"
            if selected
            else "Select playlists from the library"
        )

    def browse_export_location(self):
        directory = QFileDialog.getExistingDirectory(
            self, "Select Export Location", self.location_input.text()
        )
        if directory:
            self.location_input.setText(directory)
            self.config_manager.set_setting("export_location", directory)

    def start_export(self, export_format: ExportFormat):
        if (self.worker and self.worker.isRunning()) or (
            self.load_worker and self.load_worker.isRunning()
        ):
            return
        selected_items = [
            item for item in self.playlist_list.selectedItems() if not item.isHidden()
        ]
        if not selected_items:
            QMessageBox.warning(
                self, "No Selection", "Please select at least one playlist to export."
            )
            return

        export_location = self.location_input.text()
        if export_format != ExportFormat.DISCORD and (
            not export_location or not Path(export_location).is_dir()
        ):
            QMessageBox.warning(self, "Invalid Location", "Please select a valid export location.")
            return

        if export_format == ExportFormat.DISCORD:
            webhook_url = self.webhook_input.text().strip()
            if not webhook_url:
                QMessageBox.warning(self, "Missing Webhook", "Please enter a Discord webhook URL.")
                return
        else:
            webhook_url = ""

        selected_playlists = []
        for item in selected_items:
            index = self.playlist_list.row(item)
            selected_playlists.append(self.playlists[index])

        total_tracks = sum(p.track_count for p in selected_playlists)
        response = QMessageBox.question(
            self,
            "Confirm Export",
            f"Export {len(selected_playlists)} playlist{'s' if len(selected_playlists) != 1 else ''} "
            f"({total_tracks} total items) to {export_format.display_name}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if response != QMessageBox.StandardButton.Yes:
            return

        self.show_progress(True)
        self.disable_export_buttons()

        self.worker = ExportWorker(
            export_format=export_format,
            playlists=selected_playlists,
            sp=self.sp,
            output_dir=export_location,
            webhook_url=webhook_url,
            legacy=self.config_manager.get_setting("api_mode", "current") == "legacy",
        )

        self.worker.progress.connect(self.update_progress)
        self.worker.completed.connect(self.export_finished)
        self.worker.cancelled.connect(self.export_cancelled)
        self.worker.finished.connect(self.export_stopped)
        self.worker.error.connect(self.export_error)
        self.worker.start()

        logger.info(f"Started export: {len(selected_playlists)} playlists to {export_format.value}")

    def show_progress(self, show: bool):
        self.progress_bar.setVisible(show)
        self.progress_label.setVisible(show)
        self.cancel_btn.setVisible(show)
        if show:
            self.export_panel.ensureWidgetVisible(self.cancel_btn)
        else:
            self.progress_bar.setValue(0)
            self.progress_label.setText("")

    def disable_export_buttons(self):
        self.refresh_btn.setEnabled(False)
        for btn in [self.csv_btn, self.json_btn, self.txt_btn, self.md_btn, self.discord_btn]:
            btn.setEnabled(False)

    def enable_export_buttons(self):
        self.refresh_btn.setEnabled(True)
        for btn in [self.csv_btn, self.json_btn, self.txt_btn, self.md_btn, self.discord_btn]:
            btn.setEnabled(True)

    def update_progress(self, value: int, message: str):
        self.progress_bar.setValue(value)
        self.progress_label.setText(message)
        self.export_panel.ensureWidgetVisible(self.cancel_btn)
        self.status_bar.showMessage(message)

    def export_finished(self, exported_files: List[str]):
        self.show_progress(False)

        if exported_files:
            file_list = "\n".join([f"• {Path(f).name}" for f in exported_files[:10]])
            if len(exported_files) > 10:
                file_list += f"\n... and {len(exported_files) - 10} more"

            QMessageBox.information(
                self,
                "Export Complete",
                f"Successfully exported {len(exported_files)} file{'s' if len(exported_files) != 1 else ''}:\n\n{file_list}",
            )
        else:
            QMessageBox.information(self, "Export Complete", "Export complete")

        self.status_bar.showMessage("Export completed", 5000)
        logger.info(f"Export completed: {len(exported_files)} files")

    def export_error(self, error_message: str):
        self.show_progress(False)

        QMessageBox.critical(
            self, "Export Failed", f"An error occurred during export:\n\n{error_message}"
        )

        self.status_bar.showMessage("Export failed")
        logger.error(f"Export failed: {error_message}")

    def cancel_export(self):
        if self.worker and self.worker.isRunning():
            response = QMessageBox.question(
                self,
                "Cancel Export",
                "Are you sure you want to cancel the export?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )

            if response == QMessageBox.StandardButton.Yes:
                self.worker.cancel()
                self.cancel_btn.setEnabled(False)
                self.status_bar.showMessage("Cancelling after the current request...")
                logger.info("Export cancelled by user")

    def export_cancelled(self, files):
        self.status_bar.showMessage(
            f"Cancelled. {len(files)} completed files kept. Discord messages already sent cannot be recalled."
        )

    def export_stopped(self):
        if self.worker is not None:
            self.worker.deleteLater()
            self.worker = None
        self.show_progress(False)
        self.cancel_btn.setEnabled(True)
        self.enable_export_buttons()

    def closeEvent(self, event):
        active = [
            worker for worker in (self.worker, self.load_worker) if worker and worker.isRunning()
        ]
        if active:
            for worker in active:
                worker.cancel()
            self.status_bar.showMessage(
                "Stopping background requests. Close again once they finish."
            )
            event.ignore()
        else:
            event.accept()

    def show_settings(self):
        dialog = SettingsDialog(self.config_manager, self)
        if dialog.exec():
            self.location_input.setText(
                self.config_manager.get_setting("export_location", str(Path.home() / "Downloads"))
            )


# ==================== Main Application ====================
def main(argv=None):
    """Main application entry point, with a credential-free package smoke mode."""
    parser = argparse.ArgumentParser(
        description="Export Spotify playlist metadata from the desktop."
    )
    parser.add_argument("--version", action="version", version=Constants.APP_VERSION)
    parser.add_argument(
        "--smoke-test", action="store_true", help="Run offline UI/export checks without login"
    )
    parser.add_argument("--smoke-report", help="Write the offline smoke result to this JSON file")
    args = parser.parse_args(argv)
    if args.smoke_test and not args.smoke_report:
        parser.error("--smoke-test requires --smoke-report PATH")
    if args.smoke_report and not args.smoke_test:
        parser.error("--smoke-report requires --smoke-test")
    protect_transport_logs()
    app = QApplication([sys.argv[0]])
    app.setApplicationName(Constants.APP_NAME)
    app.setApplicationVersion(Constants.APP_VERSION)
    app.setStyle("Fusion")

    if args.smoke_test:
        from exporter.smoke import run_smoke_test

        sys.exit(run_smoke_test(app, args.smoke_report))

    # Keep references for the entire application lifetime.
    windows = {}

    def show_main_window(sp):
        windows["main"] = MainWindow(sp)
        windows["main"].show()

    windows["login"] = LoginWindow()
    windows["login"].login_successful.connect(show_main_window)
    windows["login"].show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
