from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QFont, QImage, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from remote_camera.config import ConfigError, ViewerSettings, configure_logging
from remote_camera.protocol import StreamInfo, is_valid_camera_id
from remote_camera.viewer.audio import AudioPlayer
from remote_camera.viewer.client import ConnectionState, fetch_cameras, run_viewer

logger = logging.getLogger(__name__)

SNAPSHOT_DIR = Path.home() / "Pictures" / "RemoteCamera"
STATE_COLORS = {
    ConnectionState.CONNECTING: "#f59e0b",
    ConnectionState.CONNECTED: "#22c55e",
    ConnectionState.DISCONNECTED: "#ef4444",
    ConnectionState.REJECTED: "#ef4444",
}

STYLE = """
QMainWindow, QWidget#root { background-color: #0b1120; }
QLabel { color: #e2e8f0; }
QLabel#video { background-color: #000000; color: #64748b; font-size: 18px; border-radius: 12px; }
QLabel#muted { color: #94a3b8; }
QComboBox {
    background: #1e293b; color: #f8fafc; border: 1px solid #334155;
    border-radius: 8px; padding: 6px 10px; min-width: 180px;
}
QPushButton {
    background: #1e293b; color: #f8fafc; border: 1px solid #334155;
    border-radius: 8px; padding: 7px 14px;
}
QPushButton:hover { background: #334155; }
QPushButton:checked { background: #b91c1c; border-color: #b91c1c; }
QPushButton#primary { background: #2563eb; border-color: #2563eb; }
QPushButton#primary:hover { background: #3b82f6; }
"""


class StreamWorker(QThread):
    frame_ready = pyqtSignal(QImage)
    connection_changed = pyqtSignal(str, str)
    camera_status_changed = pyqtSignal(bool)
    stream_info_received = pyqtSignal(object)

    def __init__(self, settings: ViewerSettings, camera_id: str, audio: AudioPlayer) -> None:
        super().__init__()
        self._settings = settings
        self._camera_id = camera_id
        self._audio = audio
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._stop_requested = False

    def run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        self._stop = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        if self._stop_requested:
            self._stop.set()
        await run_viewer(self._settings, self._camera_id, self, self._stop)

    def request_stop(self) -> None:
        self._stop_requested = True
        loop, stop = self._loop, self._stop
        if loop is not None and stop is not None:
            loop.call_soon_threadsafe(stop.set)

    def on_connection(self, state: ConnectionState, detail: str) -> None:
        self.connection_changed.emit(state.value, detail)

    def on_camera_status(self, online: bool) -> None:
        self.camera_status_changed.emit(online)

    def on_stream_info(self, info: StreamInfo) -> None:
        self._audio.configure(info.audio_rate, info.audio_channels)
        self.stream_info_received.emit(info)

    def on_video(self, jpeg: bytes, _timestamp_ms: int) -> None:
        image = QImage.fromData(jpeg, "JPG")
        if not image.isNull():
            self.frame_ready.emit(image)

    def on_audio(self, pcm: bytes, _timestamp_ms: int) -> None:
        self._audio.push(pcm)


class VideoLabel(QLabel):
    def __init__(self) -> None:
        super().__init__("No signal")
        self.setObjectName("video")
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(QSize(480, 270))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._image: QImage | None = None

    @property
    def image(self) -> QImage | None:
        return self._image

    def show_image(self, image: QImage) -> None:
        self._image = image
        self._render()

    def clear_image(self, text: str) -> None:
        self._image = None
        self.clear()
        self.setText(text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._render()

    def _render(self) -> None:
        if self._image is None:
            return
        pixmap = QPixmap.fromImage(self._image).scaled(
            self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        self.setPixmap(pixmap)


class ViewerWindow(QMainWindow):
    def __init__(self, settings: ViewerSettings) -> None:
        super().__init__()
        self._settings = settings
        self._audio = AudioPlayer()
        self._worker: StreamWorker | None = None
        self._frames = 0
        self._camera_online = False
        self._info: StreamInfo | None = None

        self.setWindowTitle("Remote Security Camera")
        self.resize(1000, 680)
        self.setStyleSheet(STYLE)

        self._camera_box = QComboBox()
        self._camera_box.setEditable(True)
        if settings.camera_id:
            self._camera_box.addItem(settings.camera_id)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_cameras)
        self._connect_button = QPushButton("Connect")
        self._connect_button.setObjectName("primary")
        self._connect_button.clicked.connect(self.connect_selected)
        self._mute_button = QPushButton("Mute")
        self._mute_button.setCheckable(True)
        self._mute_button.toggled.connect(self._toggle_mute)
        snapshot = QPushButton("Snapshot")
        snapshot.clicked.connect(self.save_snapshot)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Camera"))
        toolbar.addWidget(self._camera_box)
        toolbar.addWidget(refresh)
        toolbar.addWidget(self._connect_button)
        toolbar.addStretch()
        toolbar.addWidget(self._mute_button)
        toolbar.addWidget(snapshot)

        self._video = VideoLabel()

        self._state_dot = QLabel("●")
        self._state_text = QLabel()
        self._camera_text = QLabel()
        self._stats_text = QLabel()
        self._stats_text.setObjectName("muted")
        status = QHBoxLayout()
        status.addWidget(self._state_dot)
        status.addWidget(self._state_text)
        status.addSpacing(16)
        status.addWidget(self._camera_text)
        status.addStretch()
        status.addWidget(self._stats_text)

        root = QWidget()
        root.setObjectName("root")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        layout.addLayout(toolbar)
        layout.addWidget(self._video, stretch=1)
        layout.addLayout(status)
        self.setCentralWidget(root)

        self._set_state(ConnectionState.DISCONNECTED.value, "Not connected")
        self._fps_timer = QTimer(self)
        self._fps_timer.timeout.connect(self._update_stats)
        self._fps_timer.start(1000)

        if settings.camera_id:
            self.connect_selected()
        else:
            QTimer.singleShot(0, self.refresh_cameras)

    def refresh_cameras(self) -> None:
        try:
            cameras = fetch_cameras(self._settings)
        except Exception as exc:
            logger.warning("Could not list cameras: %s", exc)
            self._state_text.setText(f"Could not list cameras: {exc}")
            return
        current = self._camera_box.currentText()
        self._camera_box.clear()
        for camera in cameras:
            self._camera_box.addItem(camera.camera_id)
        if current:
            index = self._camera_box.findText(current)
            if index >= 0:
                self._camera_box.setCurrentIndex(index)
            else:
                self._camera_box.setEditText(current)
        online = sum(1 for c in cameras if c.online)
        self._camera_text.setText(f"{online} camera(s) online")

    def connect_selected(self) -> None:
        camera_id = self._camera_box.currentText().strip()
        if not is_valid_camera_id(camera_id):
            self._set_state(ConnectionState.REJECTED.value, "Enter a valid camera ID")
            return
        self._stop_worker()
        self._video.clear_image("Connecting...")
        self._worker = StreamWorker(self._settings, camera_id, self._audio)
        self._worker.frame_ready.connect(self._on_frame)
        self._worker.connection_changed.connect(self._set_state)
        self._worker.camera_status_changed.connect(self._on_camera_status)
        self._worker.stream_info_received.connect(self._on_stream_info)
        self._worker.start()

    def save_snapshot(self) -> None:
        image = self._video.image
        if image is None:
            self._state_text.setText("No frame to save")
            return
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        camera_id = self._camera_box.currentText().strip() or "camera"
        path = SNAPSHOT_DIR / f"{camera_id}-{datetime.now():%Y%m%d-%H%M%S}.png"
        if image.save(str(path)):
            self._state_text.setText(f"Saved {path}")
        else:
            self._state_text.setText("Snapshot could not be saved")

    def closeEvent(self, event) -> None:
        self._stop_worker()
        self._audio.close()
        super().closeEvent(event)

    def _stop_worker(self) -> None:
        if self._worker is None:
            return
        self._worker.request_stop()
        self._worker.wait(5000)
        self._worker = None
        self._camera_online = False

    def _toggle_mute(self, muted: bool) -> None:
        self._audio.set_muted(muted)
        self._mute_button.setText("Unmute" if muted else "Mute")

    def _on_frame(self, image: QImage) -> None:
        self._frames += 1
        self._video.show_image(image)

    def _on_camera_status(self, online: bool) -> None:
        self._camera_online = online
        self._camera_text.setText("Camera online" if online else "Camera offline")
        if not online:
            self._video.clear_image("Camera offline - waiting for it to reconnect")

    def _on_stream_info(self, info: StreamInfo) -> None:
        self._info = info

    def _set_state(self, state: str, detail: str) -> None:
        connection = ConnectionState(state)
        self._state_dot.setStyleSheet(f"color: {STATE_COLORS[connection]}; font-size: 16px;")
        self._state_text.setText(f"{connection.value.title()} - {detail}")

    def _update_stats(self) -> None:
        parts = [f"{self._frames} fps"]
        if self._info is not None:
            parts.append(f"{self._info.width}x{self._info.height}")
            if self._info.has_audio:
                audio = "audio on" if self._audio.available else "audio device missing"
                parts.append(audio)
            else:
                parts.append("no audio")
        self._stats_text.setText("  |  ".join(parts))
        self._frames = 0


def main() -> None:
    configure_logging()
    try:
        settings = ViewerSettings.from_env()
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setFont(QFont("Segoe UI", 10))
    window = ViewerWindow(settings)
    window.show()
    sys.exit(app.exec_())
