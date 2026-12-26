from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QBuffer, QIODevice
from PyQt6.QtGui import QImage
from PyQt6.QtNetwork import QNetworkReply

from exporter.library import IMAGE_LIMIT, Covers, allowed_image
from exporter.models import Playlist, playlist_from_api
from spotify_exporter import MainWindow


def test_thumbnail_hosts_and_sizes():
    assert not allowed_image("http://i.scdn.co/1")
    assert not allowed_image("https://i.scdn.co.example.com/1")
    assert not allowed_image("https://i.scdn.co@localhost/1")
    assert not allowed_image("https://[bad")
    thumb = "https://i.scdn.co/2"
    assert allowed_image(thumb)
    assert (
        playlist_from_api({"id": "a", "images": [{"url": "full"}, {"url": thumb}]}).cover_url
        == thumb
    )
    assert playlist_from_api({"id": "a", "images": None}).cover_url == ""


@pytest.mark.parametrize("size", [32, 1025])
def test_decode_bounded_thumbnail(app, size):
    with patch.object(MainWindow, "load_playlists"):
        view = MainWindow(Mock())
    covers = Covers(view.playlist_list)
    image = QImage(size, size, QImage.Format.Format_RGB32)
    image.fill(0)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    reply = Mock()
    reply.error.return_value = QNetworkReply.NetworkError.NoError
    reply.attribute.return_value = 200
    reply.bytesAvailable.return_value = buffer.size()
    reply.readAll.return_value = buffer.data()
    covers.pending["cover"] = reply
    covers.finished(reply)
    assert not covers.pending
    assert (covers.get("cover") is None) == (size > 1024)
    reply.bytesAvailable.return_value = IMAGE_LIMIT + 1
    covers.check_size(reply)
    reply.abort.assert_called_once()
    view.close()


def test_filter_selection_and_compact_layout(app):
    with patch.object(MainWindow, "load_playlists"):
        view = MainWindow(Mock())
    view.resize(720, 440)
    view.show()
    rows = [Playlist("a", "Café", 7, "Straße"), Playlist("b", "Day", 5, "Max")]
    view.playlists_loaded(rows)
    view.select_all_playlists()
    view.search_input.setText("STRASSE")
    assert view.selected_label.text() == "1 selected"
    assert view.track_label.text().startswith("7 items")
    view.sort_combo.setCurrentIndex(1)
    view.playlists_loaded(rows)
    view.search_input.clear()
    assert view.selected_ids() == {"a", "b"}
    view.search_input.setText("day")
    view.deselect_all_playlists()
    view.select_all_playlists()
    assert view.selected_ids() == {"b"}
    app.processEvents()
    assert view.export_panel.horizontalScrollBar().maximum() == 0
    assert view.playlist_list.viewport().width() > 200
    view.close()
