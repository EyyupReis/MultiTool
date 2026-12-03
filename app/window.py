#!/usr/bin/env python3
"""MultiTool's own windows: no browser frame, own title bar, own icon.

Runs with a Python that has PySide6 (the system's), separate from the server's environment:

    python3 -I window.py <url> <width,height> <state folder>

One process shows all MultiTool windows; a second start hands its address over and ends.
Only pages of the local MultiTool server are shown here, anything else opens in the browser.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (QColor, QDesktopServices, QGuiApplication, QIcon, QKeySequence, QPainter, QPainterPath,
                           QPen, QShortcut)
from PySide6.QtNetwork import QLocalServer, QLocalSocket, QNetworkProxy
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget, QAbstractButton

ROOT = Path(__file__).resolve().parent.parent
BAR = 40
EDGE = 6
THEMES = {
    'dark': {'bar': '#0f1219', 'text': '#c9cfda', 'border': '#252b3a', 'hover': '#242a38', 'page': '#0c0e14'},
    'light': {'bar': '#ebedf6', 'text': '#2b3140', 'border': '#c8cddd', 'hover': '#dee1ec', 'page': '#f4f5fb'},
}
# The page tells its theme through the console (there is no other channel and none is needed).
THEME_SCRIPT = """(() => {
  const tell = () => console.debug('multitool-theme:' + (document.documentElement.dataset.theme || 'dark'));
  new MutationObserver(tell).observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme']});
  document.documentElement.dataset.window = 'own';
  tell();
})();"""


def origin(url: str) -> tuple:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


class BarButton(QAbstractButton):
    def __init__(self, kind: str, tip: str, bar: 'TitleBar'):
        super().__init__(bar)
        self.kind = kind
        self.bar = bar
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setFixedSize(QSize(44, BAR))
        self.setFocusPolicy(Qt.NoFocus)

    def paintEvent(self, _event) -> None:
        theme = self.bar.theme
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        colour = QColor(theme['text'])
        if self.underMouse():
            box = QRectF(self.rect()).adjusted(6, 6, -6, -6)
            path = QPainterPath()
            path.addRoundedRect(box, 8, 8)
            painter.fillPath(path, QColor('#e5484d' if self.kind == 'close' else theme['hover']))
            if self.kind == 'close':
                colour = QColor('#ffffff')
        painter.setPen(QPen(colour, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        x, y = self.width() / 2, self.height() / 2
        if self.kind == 'min':
            painter.drawLine(int(x - 5), int(y + 3), int(x + 5), int(y + 3))
        elif self.kind == 'max':
            painter.drawRoundedRect(QRectF(x - 5, y - 5, 10, 10), 2.5, 2.5)
        else:
            painter.drawLine(int(x - 5), int(y - 5), int(x + 5), int(y + 5))
            painter.drawLine(int(x + 5), int(y - 5), int(x - 5), int(y + 5))


class TitleBar(QWidget):
    def __init__(self, window: 'Window'):
        super().__init__(window)
        self.window_ = window
        self.theme = THEMES['dark']
        self.setFixedHeight(BAR)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 0, 0)
        row.setSpacing(9)
        logo = QLabel(self)
        logo.setPixmap(window.windowIcon().pixmap(QSize(20, 20), window.devicePixelRatio()))
        self.label = QLabel('MultiTool', self)
        row.addWidget(logo)
        row.addWidget(self.label, 1)
        for kind, tip, work in (('min', 'Küçült', window.showMinimized), ('max', 'Büyüt / eski haline getir', self.toggle),
                                ('close', 'Kapat', window.close)):
            button = BarButton(kind, tip, self)
            button.clicked.connect(work)
            row.addWidget(button)
        for child in (logo, self.label):
            child.setAttribute(Qt.WA_TransparentForMouseEvents)

    def toggle(self) -> None:
        self.window_.showNormal() if self.window_.isMaximized() else self.window_.showMaximized()

    def set_theme(self, theme: dict) -> None:
        self.theme = theme
        self.label.setStyleSheet(f"color:{theme['text']};font-weight:600;font-size:13px;")
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.theme['bar']))
        painter.fillRect(0, self.height() - 1, self.width(), 1, QColor(self.theme['border']))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.window_.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.toggle()

    def contextMenuEvent(self, event) -> None:
        event.accept()


class Page(QWebEnginePage):
    def __init__(self, profile, window: 'Window', base: tuple):
        super().__init__(profile, window)
        self.window_ = window
        self.base = base

    def acceptNavigationRequest(self, url, kind, main_frame):
        if not main_frame or origin(url.toString()) == self.base or url.scheme() in ('blob', 'about'):
            return True
        if url.scheme() in ('http', 'https'):
            QDesktopServices.openUrl(url)
        return False

    def createWindow(self, _kind):
        opener = QWebEnginePage(self.profile(), self)        # learns the address, shows nothing

        def go(url):
            if origin(url.toString()) == self.base:
                self.window_.app.open(url.toString(), '560,460')
            elif url.scheme() in ('http', 'https'):
                QDesktopServices.openUrl(url)
            opener.deleteLater()
        opener.urlChanged.connect(go)
        return opener

    def javaScriptConsoleMessage(self, _level, message, _line, _source):
        if message.startswith('multitool-theme:'):
            self.window_.set_theme(message.split(':', 1)[1])


class Window(QWidget):
    def __init__(self, app: 'Application', url: str, size: str):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.app = app
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowIcon(app.icon)
        self.setWindowTitle('MultiTool')
        self.setMouseTracking(True)
        width, height = (int(part) for part in size.split(','))
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(min(width, area.width()), min(height + BAR, area.height()))
        self.setMinimumSize(380, 260)
        self.bar = TitleBar(self)
        self.view = QWebEngineView(self)
        self.page = Page(app.profile, self, origin(url))
        self.view.setPage(self.page)
        self.view.setContextMenuPolicy(Qt.NoContextMenu)
        self.box = QVBoxLayout(self)
        self.box.setSpacing(0)
        self.box.addWidget(self.bar)
        self.box.addWidget(self.view, 1)
        self.set_theme(app.theme)
        self.page.titleChanged.connect(self._title)
        self.page.windowCloseRequested.connect(self.close)
        self.page.permissionRequested.connect(lambda request: request.grant())
        self.page.renderProcessTerminated.connect(lambda *_: QTimer.singleShot(800, self.view.reload))
        self.page.loadFinished.connect(self._loaded)
        for keys, work in (('F5', self.view.reload), ('Ctrl+R', self.view.reload), ('Ctrl+W', self.close),
                           ('Ctrl+Q', self.close), ('F11', self._fullscreen)):
            QShortcut(QKeySequence(keys), self, activated=work)
        self.url = url
        self.tries = 0
        self.view.load(QUrl(url))
        self._margins()

    # ------------------------------------------------------------------ page
    def _loaded(self, ok: bool) -> None:
        if not ok and self.tries < 20:          # the server is (re)starting
            self.tries += 1
            QTimer.singleShot(1000, lambda: self.view.load(QUrl(self.url)))

    def _title(self, title: str) -> None:
        text = title if title and not title.startswith('http') else 'MultiTool'
        self.setWindowTitle(text)
        self.bar.label.setText(text)

    def set_theme(self, name: str) -> None:
        theme = THEMES.get(name, THEMES['dark'])
        self.app.theme = name
        self.theme = theme
        self.bar.set_theme(theme)
        self.page.setBackgroundColor(QColor(theme['page']))
        self.update()

    # ------------------------------------------------------------------ frame
    def _fullscreen(self) -> None:
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def _margins(self) -> None:
        full = self.isMaximized() or self.isFullScreen()
        edge = 0 if full else 1
        self.bar.setVisible(not self.isFullScreen())
        # One pixel of border; the sides stay grabbable through a thin strip of the window itself.
        self.box.setContentsMargins(edge + (0 if full else 3), edge, edge + (0 if full else 3), edge + (0 if full else 3))

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.WindowStateChange:
            self._margins()
        super().changeEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.theme['bar']))
        if not (self.isMaximized() or self.isFullScreen()):
            painter.setPen(QColor(self.theme['border']))
            painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def _edges(self, point: QPoint):
        edges = Qt.Edges()
        if self.isMaximized() or self.isFullScreen():
            return edges
        if point.x() <= EDGE:
            edges |= Qt.LeftEdge
        if point.x() >= self.width() - EDGE:
            edges |= Qt.RightEdge
        if point.y() <= EDGE:
            edges |= Qt.TopEdge
        if point.y() >= self.height() - EDGE:
            edges |= Qt.BottomEdge
        return edges

    def mouseMoveEvent(self, event) -> None:
        edges = self._edges(event.position().toPoint())
        left, right = bool(edges & Qt.LeftEdge), bool(edges & Qt.RightEdge)
        top, bottom = bool(edges & Qt.TopEdge), bool(edges & Qt.BottomEdge)
        shape = Qt.SizeFDiagCursor if (left and top) or (right and bottom) else \
            Qt.SizeBDiagCursor if (right and top) or (left and bottom) else \
            Qt.SizeHorCursor if left or right else Qt.SizeVerCursor if top or bottom else Qt.ArrowCursor
        self.setCursor(shape)

    def mousePressEvent(self, event) -> None:
        edges = self._edges(event.position().toPoint())
        if event.button() == Qt.LeftButton and edges:
            self.windowHandle().startSystemResize(edges)

    def closeEvent(self, event) -> None:
        self.app.remember(self)
        self.app.windows.discard(self)
        super().closeEvent(event)


class Application:
    def __init__(self, state: Path):
        self.qt = QApplication(['multitool'])
        self.qt.setApplicationName('MultiTool')
        self.qt.setApplicationDisplayName('MultiTool')
        QGuiApplication.setDesktopFileName('multitool')      # icon and grouping on Wayland
        QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.NoProxy))     # only the local server
        self.icon = QIcon.fromTheme('multitool')
        if self.icon.isNull():
            self.icon = QIcon(str(ROOT / 'static' / 'icon.svg'))
        self.qt.setWindowIcon(self.icon)
        self.state = state
        self.windows: set[Window] = set()
        self.theme = 'dark'
        self.profile = QWebEngineProfile('multitool', self.qt)
        self.profile.setPersistentStoragePath(str(state / 'storage'))
        self.profile.setCachePath(str(state / 'cache'))
        self.profile.setHttpCacheType(QWebEngineProfile.MemoryHttpCache)
        self.profile.downloadRequested.connect(self._download)
        settings = self.profile.settings()
        settings.setAttribute(QWebEngineSettings.JavascriptCanAccessClipboard, True)
        settings.setAttribute(QWebEngineSettings.JavascriptCanPaste, True)
        settings.setAttribute(QWebEngineSettings.ScrollAnimatorEnabled, True)
        script = QWebEngineScript()
        script.setName('theme')
        script.setSourceCode(THEME_SCRIPT)
        script.setInjectionPoint(QWebEngineScript.DocumentReady)
        script.setWorldId(QWebEngineScript.MainWorld)
        self.profile.scripts().insert(script)
        self.server: QLocalServer | None = None

    def _download(self, request) -> None:
        name = request.suggestedFileName() or 'multitool.json'
        path, _ = QFileDialog.getSaveFileName(None, 'Kaydet', str(Path.home() / name))
        if not path:
            request.cancel()
            return
        request.setDownloadDirectory(os.path.dirname(path))
        request.setDownloadFileName(os.path.basename(path))
        request.accept()

    # ------------------------------------------------------------------ windows
    def remember(self, window: Window) -> None:
        if urlsplit(window.url).path != '/' or window.isMaximized():
            return
        try:
            (self.state / 'size.json').write_text(json.dumps([window.width(), window.height() - BAR]))
        except OSError:
            pass

    def open(self, url: str, size: str) -> None:
        parts = urlsplit(url)
        for window in self.windows:
            same = urlsplit(window.url).path == '/' if parts.path == '/' else window.url == url
            if same:
                if parts.path == '/' and parts.query:
                    window.view.load(QUrl(url))
                window.showNormal() if window.isMinimized() else window.show()
                window.raise_()
                window.activateWindow()
                return
        if parts.path == '/':
            try:
                width, height = json.loads((self.state / 'size.json').read_text())
                size = f'{max(700, int(width))},{max(480, int(height))}'
            except (OSError, ValueError, TypeError):
                pass
        window = Window(self, url, size)
        self.windows.add(window)
        window.show()
        window.raise_()
        window.activateWindow()

    def listen(self, name: str) -> None:
        QLocalServer.removeServer(name)
        self.server = QLocalServer(self.qt)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.listen(name)

        def connected() -> None:
            socket = self.server.nextPendingConnection()

            def read() -> None:
                if not socket.canReadLine():
                    return
                try:
                    url, size = json.loads(bytes(socket.readLine().data()).decode())
                except ValueError:
                    return
                socket.write(b'ok\n')
                socket.flush()
                if allowed(url):
                    self.open(url, size)
            socket.readyRead.connect(read)
            socket.disconnected.connect(socket.deleteLater)
            read()
        self.server.newConnection.connect(connected)


def allowed(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == 'http' and parts.hostname in ('127.0.0.1', 'localhost')


def hand_over(name: str, url: str, size: str) -> bool:
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(400):
        return False
    socket.write((json.dumps([url, size]) + '\n').encode())
    socket.flush()
    answered = socket.waitForReadyRead(2000)
    socket.disconnectFromServer()
    return answered


def main() -> int:
    if len(sys.argv) != 4 or not allowed(sys.argv[1]):
        print(__doc__, file=sys.stderr)
        return 2
    url, size, state = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = f'multitool-window-{os.getuid()}-{urlsplit(url).port}'
    if hand_over(name, url, size):
        return 0
    # Light on memory: these pages are small, local and trusted.
    os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS', '--renderer-process-limit=1 --process-per-site '
                          '--disable-features=Translate,SpareRendererForSitePerProcess')
    app = Application(state)
    app.listen(name)
    app.open(url, size)
    return app.qt.exec()


if __name__ == '__main__':
    sys.exit(main())
