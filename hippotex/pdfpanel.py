"""Auto-compiling PDF preview with SyncTeX in both directions."""
import os
import re
import shutil
import subprocess
import time

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QIODevice, QPointF, QProcess, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QSplitter,
                               QToolButton, QVBoxLayout, QWidget)

from . import theme

BUILD = os.path.join(".hippotex", "build")
RE_ERR = re.compile(r"^(?:\./)?([^\s:][^:]*\.(?:tex|sty|cls|bib|ltx)):(\d+): (.*)$")


def detect_engine(text):
    m = re.search(r"%\s*!T[eE]X\s+(?:TS-)?program\s*=\s*(\w+)", text[:2000])
    if m:
        p = m.group(1).lower()
        if "xe" in p:
            return "xelatex"
        if "lua" in p:
            return "lualatex"
    if re.search(r"\\usepackage(\[[^\]]*\])?\{(fontspec|unicode-math)\}", text):
        return "xelatex"
    return "pdflatex"


class Marker(QWidget):
    """A fading dot showing where SyncTeX landed."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.alpha = 0
        self.timer = QTimer(self, interval=40, timeout=self._tick)
        self.hide()

    def show_at(self, x, y, w):
        self.setGeometry(int(x) - 4, int(y) - 2, int(w) + 8, 22)
        self.alpha = 160
        self.show()
        self.raise_()
        self.timer.start()

    def _tick(self):
        self.alpha -= 6
        if self.alpha <= 0:
            self.timer.stop()
            self.hide()
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        c = QColor(theme.ACCENT)
        c.setAlpha(max(0, min(255, self.alpha // 2)))
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(self.rect(), 5, 5)


class PdfPanel(QWidget):
    jump_to_source = Signal(str, int)   # absolute path, line
    status = Signal(str)

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.root = None
        self.main = None
        self.proc = None
        self.queued = False
        self.t0 = 0.0
        self.pdf_mtime = 0
        self._buf = None
        self.errors = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        bar = QWidget()
        bar.setObjectName("panelbar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 4, 6, 4)
        bl.setSpacing(2)
        t = QLabel("PDF")
        t.setObjectName("paneltitle")
        bl.addWidget(t)
        bl.addSpacing(8)
        self.state = QToolButton()
        self.state.clicked.connect(lambda: self.toggle_log())
        bl.addWidget(self.state)
        bl.addStretch()
        self.page_label = QLabel()
        self.page_label.setObjectName("modedim")
        bl.addWidget(self.page_label)
        bl.addSpacing(6)
        for txt, tip, fn in (("−", "Zoom out", lambda: self.zoom(1 / 1.15)),
                             ("+", "Zoom in", lambda: self.zoom(1.15)),
                             ("↔", "Fit width", self.fit_width)):
            b = QToolButton(text=txt)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            bl.addWidget(b)
        self.auto = QToolButton(text="Auto")
        self.auto.setCheckable(True)
        self.auto.setChecked(True)
        self.auto.setToolTip("Recompile automatically while you type")
        bl.addWidget(self.auto)
        self.recompile = QToolButton(text="▶ Compile")
        self.recompile.setObjectName("primary")
        self.recompile.setToolTip("Compile now (C-c C-c, Ctrl+Return)")
        self.recompile.clicked.connect(lambda: self.compile(force=True))
        bl.addWidget(self.recompile)
        lay.addWidget(bar)

        split = QSplitter(Qt.Vertical)
        self.doc = QPdfDocument(self)
        self.view = QPdfView()
        self.view.setDocument(self.doc)
        self.view.setPageMode(QPdfView.PageMode.MultiPage)
        self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.view.setPageSpacing(12)
        self.view.viewport().installEventFilter(self)
        self.view.verticalScrollBar().valueChanged.connect(self._update_page_label)
        self.placeholder = QLabel("No PDF yet — compile with C-c C-c")
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.placeholder.setStyleSheet(f"color:{theme.MUTED}")
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(self.view)
        hl.addWidget(self.placeholder)
        self.view.hide()
        split.addWidget(holder)
        self.log = QListWidget()
        self.log.setObjectName("log")
        self.log.itemActivated.connect(self._log_click)
        self.log.itemClicked.connect(self._log_click)
        self.log.hide()
        split.addWidget(self.log)
        split.setSizes([800, 160])
        lay.addWidget(split, 1)
        self.marker = Marker(self.view.viewport())
        self._set_state("idle")

    # -- state ------------------------------------------------------------
    def _set_state(self, s, detail=""):
        styles = {
            "idle": ("○ idle", theme.MUTED),
            "running": ("◌ compiling…", theme.ACCENT),
            "ok": (f"✓ {detail}", theme.OK),
            "error": (f"✕ {detail}", theme.ERR),
        }
        txt, col = styles[s]
        self.state.setText(txt)
        self.state.setStyleSheet(f"color:{col}")

    def set_project(self, root, main_rel):
        self.root = root
        self.main = main_rel
        self.load_pdf(initial=True)

    @property
    def pdf_path(self):
        if not self.root or not self.main:
            return None
        return os.path.join(self.root, BUILD, os.path.splitext(os.path.basename(self.main))[0] + ".pdf")

    # -- compiling ---------------------------------------------------------
    def compile(self, force=False):
        if not self.root or not self.main:
            return
        if not force and not self.auto.isChecked():
            return
        if self.proc is not None:
            self.queued = True
            return
        main_abs = os.path.join(self.root, self.main)
        try:
            with open(main_abs, encoding="utf-8", errors="replace") as f:
                engine = detect_engine(f.read())
        except OSError:
            return
        flag = {"pdflatex": "-pdf", "xelatex": "-pdfxe", "lualatex": "-pdflua"}[engine]
        os.makedirs(os.path.join(self.root, BUILD), exist_ok=True)
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(os.path.join(self.root, os.path.dirname(self.main)))
        if shutil.which("latexmk"):
            args = [flag, "-interaction=nonstopmode", "-synctex=1", "-file-line-error",
                    "-outdir=" + os.path.relpath(os.path.join(self.root, BUILD),
                                                 os.path.join(self.root, os.path.dirname(self.main))),
                    os.path.basename(self.main)]
            prog = "latexmk"
        else:
            prog = engine
            args = ["-interaction=nonstopmode", "-synctex=1", "-file-line-error",
                    "-output-directory=" + os.path.join(self.root, BUILD), os.path.basename(self.main)]
        self.proc.finished.connect(self._done)
        self.proc.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and self._done(-1, None))
        self.t0 = time.time()
        self._set_state("running")
        self.proc.start(prog, args)

    def _done(self, code, _status):
        if self.proc is None:
            return
        self.proc.deleteLater()
        self.proc = None
        dt = time.time() - self.t0
        self.parse_log()
        n_err = sum(1 for e in self.errors if e[0] == "error")
        if n_err:
            self._set_state("error", f"{n_err} error{'s' if n_err > 1 else ''}")
        elif code != 0 and code != -1 and not os.path.exists(self.pdf_path or ""):
            self._set_state("error", "failed")
        elif code == -1:
            self._set_state("error", "latexmk not found")
        else:
            self._set_state("ok", f"{dt:.1f}s")
        self.load_pdf()
        if self.queued:
            self.queued = False
            QTimer.singleShot(50, lambda: self.compile(force=True))

    def parse_log(self):
        self.errors = []
        if not self.pdf_path:
            return
        logf = os.path.splitext(self.pdf_path)[0] + ".log"
        try:
            with open(logf, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            return
        for i, line in enumerate(lines):
            m = RE_ERR.match(line)
            if m:
                path = m.group(1)
                if not os.path.isabs(path):
                    path = os.path.normpath(os.path.join(self.root, os.path.dirname(self.main), path))
                self.errors.append(("error", path, int(m.group(2)), m.group(3)))
            elif line.startswith("LaTeX Warning:") and ("undefined" in line or "Citation" in line):
                lm = re.search(r"on input line (\d+)", line)
                self.errors.append(("warning", os.path.join(self.root, self.main),
                                    int(lm.group(1)) if lm else 0, line[15:].strip()))
        self.log.clear()
        for kind, path, ln, msg in self.errors[:200]:
            it = QListWidgetItem(f"{'✕' if kind == 'error' else '△'}  "
                                 f"{os.path.relpath(path, self.root)}:{ln}  {msg}")
            it.setForeground(QColor(theme.ERR if kind == "error" else theme.WARN))
            it.setData(Qt.UserRole, (path, ln))
            self.log.addItem(it)
        if not self.errors:
            self.log.hide()

    def toggle_log(self, show=None):
        show = (not self.log.isVisible()) if show is None else show
        if show and not self.errors:
            self.status.emit("No errors or warnings")
            show = False
        self.log.setVisible(show)

    def _log_click(self, it):
        path, ln = it.data(Qt.UserRole)
        if ln:
            self.jump_to_source.emit(path, ln)

    # -- viewing -------------------------------------------------------------
    def load_pdf(self, initial=False):
        path = self.pdf_path
        if not path or not os.path.exists(path):
            return
        mtime = os.path.getmtime(path)
        if mtime == self.pdf_mtime:
            return
        self.pdf_mtime = mtime
        with open(path, "rb") as f:
            data = f.read()
        vs = self.view.verticalScrollBar().value()
        hs = self.view.horizontalScrollBar().value()
        buf = QBuffer(self)
        buf.setData(QByteArray(data))
        buf.open(QIODevice.ReadOnly)
        self.doc.close()
        self.doc.load(buf)
        if self._buf is not None:
            self._buf.deleteLater()
        self._buf = buf
        self.placeholder.hide()
        self.view.show()

        def restore():
            self.view.verticalScrollBar().setValue(vs)
            self.view.horizontalScrollBar().setValue(hs)
            self._update_page_label()
        QTimer.singleShot(0, restore)

    def zoom(self, f):
        if self.view.zoomMode() != QPdfView.ZoomMode.Custom:
            self.view.setZoomFactor(self._scale() / self._dpr())
            self.view.setZoomMode(QPdfView.ZoomMode.Custom)
        self.view.setZoomFactor(max(0.2, min(6.0, self.view.zoomFactor() * f)))

    def fit_width(self):
        self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)

    def _dpr(self):
        return self.view.logicalDpiX() / 72.0

    def _scale(self):
        """Pixels per PDF point, mirroring QPdfView's layout computation."""
        if self.doc.pageCount() == 0:
            return 1.0
        if self.view.zoomMode() == QPdfView.ZoomMode.FitToWidth:
            m = self.view.documentMargins()
            w = int(self.doc.pagePointSize(0).width() * self._dpr())
            return (self.view.viewport().width() - m.left() - m.right()) / max(1, w) * self._dpr()
        return self.view.zoomFactor() * self._dpr()

    def _page_rects(self):
        """[(x, y, w, h)] of every page in document (scroll) coordinates."""
        rects = []
        m = self.view.documentMargins()
        sizes = []
        for i in range(self.doc.pageCount()):
            ps = self.doc.pagePointSize(i)
            if self.view.zoomMode() == QPdfView.ZoomMode.FitToWidth:
                w0, h0 = int(ps.width() * self._dpr()), int(ps.height() * self._dpr())
                f = (self.view.viewport().width() - m.left() - m.right()) / max(1, w0)
                sizes.append((int(w0 * f), int(h0 * f)))
            else:
                s = self.view.zoomFactor() * self._dpr()
                sizes.append((int(ps.width() * s), int(ps.height() * s)))
        total_w = max([w for w, _ in sizes], default=0) + m.left() + m.right()
        y = m.top()
        for w, h in sizes:
            x = (max(total_w, self.view.viewport().width()) - w) // 2
            rects.append((x, y, w, h))
            y += h + self.view.pageSpacing()
        return rects

    def _update_page_label(self, *_):
        n = self.doc.pageCount()
        if not n:
            self.page_label.setText("")
            return
        y = self.view.verticalScrollBar().value() + self.view.viewport().height() // 3
        page = 0
        for i, (_x, py, _w, h) in enumerate(self._page_rects()):
            if py <= y:
                page = i
        self.page_label.setText(f"{page + 1} / {n}")

    # -- synctex ---------------------------------------------------------------
    def forward_search(self, abs_path, line, col=0):
        pdf = self.pdf_path
        if not pdf or not os.path.exists(pdf) or not shutil.which("synctex"):
            return False
        try:
            out = subprocess.run(["synctex", "view", "-i", f"{line}:{col}:{abs_path}", "-o", pdf],
                                 capture_output=True, text=True, timeout=5,
                                 cwd=os.path.dirname(pdf)).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        vals = dict(re.findall(r"^(Page|x|y|h|v|W|H):(.*)$", out, re.M))
        if "Page" not in vals:
            return False
        page = int(vals["Page"]) - 1
        x, y = float(vals.get("h", vals.get("x", 0))), float(vals.get("v", vals.get("y", 0)))
        w = float(vals.get("W", 50))
        rects = self._page_rects()
        if page >= len(rects):
            return False
        px, py, pw, _ph = rects[page]
        scale = pw / self.doc.pagePointSize(page).width()
        ty = py + y * scale
        vh = self.view.viewport().height()
        self.view.verticalScrollBar().setValue(int(ty - vh / 3))
        sx = self.view.horizontalScrollBar().value()
        sy = self.view.verticalScrollBar().value()
        self.marker.show_at(px + x * scale - sx, ty - sy - 14, max(30, w * scale))
        return True

    def eventFilter(self, obj, ev):
        if obj is self.view.viewport() and ev.type() == QEvent.MouseButtonDblClick:
            self.inverse_search(ev.position())
            return True
        if obj is self.view.viewport() and ev.type() == QEvent.MouseButtonPress \
                and ev.modifiers() & Qt.ControlModifier:
            self.inverse_search(ev.position())
            return True
        return super().eventFilter(obj, ev)

    def inverse_search(self, pos: QPointF):
        pdf = self.pdf_path
        if not pdf or not shutil.which("synctex"):
            return
        X = pos.x() + self.view.horizontalScrollBar().value()
        Y = pos.y() + self.view.verticalScrollBar().value()
        for i, (px, py, pw, ph) in enumerate(self._page_rects()):
            if py <= Y <= py + ph:
                scale = pw / self.doc.pagePointSize(i).width()
                x, y = (X - px) / scale, (Y - py) / scale
                try:
                    out = subprocess.run(["synctex", "edit", "-o", f"{i + 1}:{x:.1f}:{y:.1f}:{pdf}"],
                                         capture_output=True, text=True, timeout=5,
                                         cwd=os.path.dirname(pdf)).stdout
                except (OSError, subprocess.SubprocessError):
                    return
                m_in = re.search(r"^Input:(.*)$", out, re.M)
                m_ln = re.search(r"^Line:(\d+)$", out, re.M)
                if m_in and m_ln:
                    path = m_in.group(1).strip()
                    if not os.path.isabs(path):
                        path = os.path.normpath(os.path.join(os.path.dirname(pdf), path))
                    path = os.path.normpath(path.replace("/./", "/"))
                    self.jump_to_source.emit(path, int(m_ln.group(1)))
                return
