"""Paint just the visible rows and keep a small in-memory thumbnail cache."""

from collections import OrderedDict
from urllib.parse import urlsplit

from PyQt6.QtCore import QBuffer, QIODevice, QRect, QSize, Qt, QUrl
from PyQt6.QtGui import QColor, QFont, QImageReader, QPainter, QPen, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import QStyle, QStyledItemDelegate

from .models import Playlist

PLAYLIST = Qt.ItemDataRole.UserRole + 1
IMAGE_LIMIT = 512 * 1024


def allowed_image(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.netloc in {
            "i.scdn.co",
            "image-cdn-ak.spotifycdn.com",
            "image-cdn-fa.spotifycdn.com",
            "mosaic.scdn.co",
        }
    except ValueError:
        return False


class Covers:
    """Only request Spotify thumbnails currently on screen. Never pass an OAuth token."""

    def __init__(self, view):
        self.view = view
        self.manager = QNetworkAccessManager(view)
        self.manager.finished.connect(self.finished)
        self.pending = {}
        self.cache = OrderedDict()

    def get(self, url):
        if not url:
            return None
        if url in self.cache:
            self.cache.move_to_end(url)
            return self.cache[url]
        if len(self.pending) < 4 and url not in self.pending and allowed_image(url):
            request = QNetworkRequest(QUrl(url))
            request.setTransferTimeout(5000)
            request.setAttribute(
                QNetworkRequest.Attribute.RedirectPolicyAttribute,
                QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
            )
            reply = self.manager.get(request)
            self.pending[url] = reply
            reply.setReadBufferSize(IMAGE_LIMIT + 1)
            reply.readyRead.connect(lambda: self.check_size(reply))
        return None

    @staticmethod
    def check_size(reply):
        if reply.bytesAvailable() > IMAGE_LIMIT:
            reply.abort()

    def finished(self, reply):
        url = next((key for key, value in self.pending.items() if value is reply), None)
        reply.deleteLater()
        if url is None:
            return
        del self.pending[url]
        pixmap = None
        if (
            reply.error() == QNetworkReply.NetworkError.NoError
            and reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == 200
            and 0 < reply.bytesAvailable() <= IMAGE_LIMIT
        ):
            buffer = QBuffer()
            buffer.setData(reply.readAll())
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            reader = QImageReader(buffer)
            size = reader.size()
            if (
                reader.format().data() in (b"jpeg", b"png", b"webp")
                and 0 < size.width() <= 1024
                and 0 < size.height() <= 1024
            ):
                reader.setScaledSize(size.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio))
                image = reader.read()
                if not image.isNull():
                    pixmap = QPixmap.fromImage(image)
        self.cache[url] = pixmap
        if len(self.cache) > 160:
            self.cache.popitem(last=False)
        self.view.viewport().update()


class PlaylistDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.covers = Covers(view)

    def sizeHint(self, option, index):
        return QSize(240, 68)

    def paint(self, painter, option, index):
        playlist: Playlist = index.data(PLAYLIST)
        if playlist is None:
            return
        painter.save()
        painter.setClipRect(option.rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(option.rect.topLeft())
        width = option.rect.width()
        selected = option.state & QStyle.StateFlag.State_Selected
        hover = option.state & QStyle.StateFlag.State_MouseOver
        focus = option.state & QStyle.StateFlag.State_HasFocus
        painter.setPen(QPen(QColor("#78e9a1"), 1) if focus else Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#193628" if selected else "#232625" if hover else "#141615"))
        painter.drawRoundedRect(1, 2, width - 2, 64, 8, 8)
        cover = self.covers.get(playlist.cover_url)
        if cover:
            rect = QRect(
                0,
                0,
                *[
                    int(n / max(cover.width(), cover.height()) * 44)
                    for n in (cover.width(), cover.height())
                ],
            )
            rect.moveCenter(QRect(12, 12, 44, 44).center())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(rect, cover)
        else:
            # Offline sleeves use one of a small number of deterministic label inks.
            ink = ("#d5af82", "#9dbece", "#c5b5e3", "#9ed6ba", "#e59680")[
                sum(map(ord, playlist.id)) % 5
            ]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(ink))
            painter.drawRoundedRect(12, 12, 44, 44, 4, 4)
            painter.setBrush(QColor("#171919"))
            painter.drawEllipse(16, 16, 36, 36)
            painter.setBrush(QColor(ink))
            painter.drawEllipse(28, 28, 12, 12)
            painter.setBrush(QColor("#171919"))
            painter.drawEllipse(32, 32, 4, 4)
        align = Qt.AlignmentFlag.AlignVCenter
        title = QFont(option.font)
        title.setPixelSize(15)
        title.setWeight(QFont.Weight.Medium)
        painter.setFont(title)
        painter.setPen(QColor("#f5f7f6"))
        room = max(width - 196, 24)
        painter.drawText(
            QRect(68, 11, room, 24),
            align,
            painter.fontMetrics().elidedText(playlist.name, Qt.TextElideMode.ElideRight, room),
        )
        meta = QFont(option.font)
        meta.setPixelSize(13)
        painter.setFont(meta)
        painter.setPen(QColor("#afbbb5"))
        painter.drawText(
            QRect(68, 34, room, 20),
            align,
            painter.fontMetrics().elidedText(playlist.owner, Qt.TextElideMode.ElideRight, room),
        )
        count = f"{playlist.track_count:,} item" + ("" if playlist.track_count == 1 else "s")
        painter.drawText(QRect(width - 132, 0, 84, 68), align | Qt.AlignmentFlag.AlignRight, count)
        painter.setPen(QPen(QColor("#63dd91" if selected else "#64716a"), 1))
        painter.setBrush(QColor("#63dd91") if selected else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(width - 32, 25, 18, 18, 5, 5)
        if selected:
            painter.setPen(QPen(QColor("#102318"), 2))
            painter.drawLine(width - 28, 34, width - 24, 38)
            painter.drawLine(width - 24, 38, width - 18, 30)
        painter.restore()
