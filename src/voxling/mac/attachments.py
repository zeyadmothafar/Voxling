"""Local previews. Re-encode a single still, with no filename or EXIF data."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QFileDialog, QLabel, QPushButton, QVBoxLayout

from ..core.text import N_
from ..core.types import Frame
from ..ui.i18n import tr


def prepare_image(data: bytes) -> Frame:
    if len(data) > 16 * 1024 * 1024:
        raise ValueError(N_("Choose an image under 16 MB."))
    with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
        if image.width * image.height > 25_000_000 or getattr(image, "is_animated", False):
            raise ValueError(N_("Choose a single photo of up to 25 megapixels."))
        image.thumbnail((1600, 1600))
        clean = ImageOps.exif_transpose(image).convert("RGB")
        clean.info.clear()
        buf = BytesIO()
        clean.save(buf, format="JPEG", quality=87)
        return Frame(buf.getvalue(), clean.width, clean.height, (0, 0, *clean.size))


def choose_image(parent):
    name, _ = QFileDialog.getOpenFileName(parent, tr("Choose one photo"), "", tr("Images") + " (*.png *.jpg *.jpeg *.webp)")
    if not name:
        return None
    path = Path(name)
    if not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        return prepare_image(stream.read(16 * 1024 * 1024 + 1))


def take_photo(parent):
    """One in-memory still from the local camera preview, never recorded to disk."""
    from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QVideoSink

    device = QMediaDevices.defaultVideoInput()
    if device.isNull():
        raise OSError(N_("No camera available."))
    dialog = QDialog(parent)
    dialog.setWindowTitle(tr("Camera preview"))
    layout = QVBoxLayout(dialog)
    preview = QLabel(tr("Starting camera…"))
    preview.setAlignment(Qt.AlignCenter)
    preview.setFixedSize(480, 320)
    layout.addWidget(preview)
    layout.addWidget(QLabel(tr("Only the selected still can be attached to a typed question.")))
    capture = QPushButton(tr("Use this photo"))
    capture.setEnabled(False)
    layout.addWidget(capture)
    cancel = QPushButton(tr("Cancel"))
    layout.addWidget(cancel)
    cancel.clicked.connect(dialog.reject)
    camera = QCamera(device, dialog)
    session = QMediaCaptureSession(dialog)
    sink = QVideoSink(dialog)
    session.setCamera(camera)
    session.setVideoSink(sink)
    latest = None

    def on_frame(frame):
        nonlocal latest
        if not frame.isValid() or not dialog.isVisible():
            return
        image = frame.toImage()
        if not image.isNull():
            latest = image
            preview.setPixmap(QPixmap.fromImage(image).scaled(preview.size(), Qt.KeepAspectRatio))
            capture.setEnabled(True)

    sink.videoFrameChanged.connect(on_frame, Qt.QueuedConnection)
    camera.errorOccurred.connect(lambda *_: dialog.reject())
    capture.clicked.connect(dialog.accept)
    try:
        camera.start()
        if not dialog.exec() or latest is None:
            if camera.error() != QCamera.Error.NoError:
                raise OSError(N_("Camera unavailable."))
            return None
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        if not latest.save(buf, "JPEG", 95):
            raise ValueError
        return prepare_image(bytes(buf.data()))
    finally:
        camera.stop()
        session.setCamera(None)
        dialog.deleteLater()
