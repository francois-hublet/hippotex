"""A small but real terminal emulator (pty + pyte) to run Claude Code & co."""
import fcntl
import os
import shlex
import signal
import struct
import termios
import time
from collections import deque

import pyte
from PySide6.QtCore import QSocketNotifier, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from . import theme

ANSI = {
    "black": "#2a2833", "red": "#e06c75", "green": "#98c379", "brown": "#e5c07b",
    "yellow": "#e5c07b", "blue": "#61afef", "magenta": "#c678dd", "cyan": "#56b6c2",
    "white": "#d7d4de",
    "brightblack": "#6b6778", "brightred": "#ff7a85", "brightgreen": "#b5e890",
    "brightbrown": "#ffd68a", "brightyellow": "#ffd68a", "brightblue": "#82c4ff",
    "brightmagenta": "#de9bf0", "brightcyan": "#7fd6e0", "brightwhite": "#ffffff",
}


class Screen(pyte.Screen):
    """pyte screen that keeps a scrollback and answers terminal queries."""

    def __init__(self, cols, rows, writer):
        super().__init__(cols, rows)
        self.scrollback = deque(maxlen=5000)
        self._writer = writer

    def index(self):
        top, bottom = self.margins or pyte.screens.Margins(0, self.lines - 1)
        if self.cursor.y == bottom and top == 0:
            self.scrollback.append(dict(self.buffer[0]))
        super().index()

    def write_process_input(self, data):
        self._writer(data.encode("utf-8") if isinstance(data, str) else data)

    def erase_in_display(self, how=0, *args, **kwargs):
        if how == 3:
            self.scrollback.clear()
            return
        super().erase_in_display(how, *args, **kwargs)


class TermView(QWidget):
    exited = Signal(int)
    title = Signal(str)

    def __init__(self):
        super().__init__()
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_InputMethodEnabled, True)
        self.setAutoFillBackground(False)
        self.font_ = theme.mono_font(10)
        self.bold = QFont(self.font_)
        self.bold.setBold(True)
        fm = QFontMetrics(self.font_)
        self.cw = fm.horizontalAdvance("M")
        self.ch = fm.height()
        self.ascent = fm.ascent()
        self.cols, self.rows = 80, 24
        self.fd = None
        self.pid = None
        self.notifier = None
        self.scroll = 0   # lines scrolled back into history
        self.sel = None   # ((row, col), (row, col)) in absolute coordinates
        self.screen = Screen(self.cols, self.rows, self.write)
        self.stream = pyte.ByteStream(self.screen)
        self._dirty = QTimer(self, singleShot=True, interval=12, timeout=self.update)
        self.blink_on = True
        self.setMinimumSize(200, 100)

    # -- process ----------------------------------------------------------
    def start(self, argv, cwd):
        self.kill()
        argv = list(argv) or [os.environ.get("SHELL", "/bin/bash")]
        env = dict(os.environ)
        env.update(TERM="xterm-256color", COLORTERM="truecolor", HIPPOTEX="1")
        env.pop("NO_COLOR", None)
        self.screen.reset()
        self.screen.scrollback.clear()
        self.scroll = 0
        pid, fd = os.forkpty()
        if pid == 0:  # child
            try:
                os.chdir(cwd)
                os.execvpe(argv[0], argv, env)
            except Exception as e:  # noqa: BLE001
                os.write(2, f"hippotex: cannot run {argv[0]}: {e}\r\n".encode())
            os._exit(127)
        self.pid, self.fd = pid, fd
        fl = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)
        self._set_winsize()
        self.notifier = QSocketNotifier(fd, QSocketNotifier.Read, self)
        self.notifier.activated.connect(self._read)

    def kill(self):
        if self.notifier is not None:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
            self.notifier = None
        if self.pid:
            try:
                os.kill(self.pid, signal.SIGHUP)
                os.waitpid(self.pid, os.WNOHANG)
            except (ProcessLookupError, ChildProcessError):
                pass
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.pid = self.fd = None

    def _read(self):
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self.notifier.setEnabled(False)
            code = 0
            try:
                _, status = os.waitpid(self.pid, 0)
                code = os.waitstatus_to_exitcode(status)
            except ChildProcessError:
                pass
            self.pid = None
            self.exited.emit(code)
            return
        self.stream.feed(data)
        if self.screen.title:
            self.title.emit(self.screen.title)
        self.scroll = 0
        if not self._dirty.isActive():
            self._dirty.start()

    def write(self, data: bytes):
        if self.fd is not None:
            try:
                os.write(self.fd, data)
            except OSError:
                pass

    def _set_winsize(self):
        if self.fd is not None:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.cols, 0, 0))

    def resizeEvent(self, ev):
        cols = max(10, (self.width() - 12) // self.cw)
        rows = max(4, (self.height() - 8) // self.ch)
        if (cols, rows) != (self.cols, self.rows):
            self.cols, self.rows = cols, rows
            self.screen.resize(rows, cols)
            self._set_winsize()
        super().resizeEvent(ev)

    # -- painting -----------------------------------------------------------
    def _color(self, name, default):
        if name == "default":
            return QColor(default)
        if name in ANSI:
            return QColor(ANSI[name])
        if len(name) == 6:
            try:
                return QColor("#" + name)
            except ValueError:
                pass
        return QColor(default)

    def _line(self, r):
        """Line (dict col->Char) for visible row r, taking scrollback into account."""
        hist = self.screen.scrollback
        idx = len(hist) - self.scroll + r
        if idx < len(hist):
            return hist[idx] if idx >= 0 else {}
        return self.screen.buffer[idx - len(hist)]

    def paintEvent(self, ev):
        p = QPainter(self)
        bg0 = QColor(theme.TERM_BG)
        p.fillRect(self.rect(), bg0)
        ox, oy = 6, 4
        default_char = self.screen.default_char
        sel = self._norm_sel()
        hist_len = len(self.screen.scrollback)
        for r in range(self.rows):
            line = self._line(r)
            y = oy + r * self.ch
            absr = hist_len - self.scroll + r
            c = 0
            while c < self.cols:
                ch = line.get(c, default_char) if isinstance(line, dict) else line[c]
                fg = self._color(ch.fg, theme.TERM_FG)
                bg = self._color(ch.bg, theme.TERM_BG) if ch.bg != "default" else None
                if ch.reverse:
                    fg, bg = (bg or QColor(theme.TERM_BG)), fg
                if sel and self._in_sel(sel, absr, c):
                    bg = QColor(theme.TERM_SEL)
                # gather a run of plain ASCII characters with the same style
                run = ch.data or " "
                c2 = c + 1
                if run.isascii():
                    while c2 < self.cols:
                        n = line.get(c2, default_char) if isinstance(line, dict) else line[c2]
                        if (n.fg, n.bg, n.bold, n.reverse, n.underscore, n.italics) != \
                                (ch.fg, ch.bg, ch.bold, ch.reverse, ch.underscore, ch.italics) \
                                or not (n.data or " ").isascii() or \
                                (sel and self._in_sel(sel, absr, c2) != self._in_sel(sel, absr, c)):
                            break
                        run += n.data or " "
                        c2 += 1
                x = ox + c * self.cw
                width = (c2 - c) * self.cw
                if not run.isascii() and c2 < self.cols:
                    nxt = line.get(c2, default_char) if isinstance(line, dict) else line[c2]
                    if nxt.data == "":
                        width += self.cw
                if bg is not None:
                    p.fillRect(x, y, width, self.ch, bg)
                if run.strip():
                    f = self.bold if ch.bold else self.font_
                    if ch.italics or ch.underscore:
                        f = QFont(f)
                        f.setItalic(ch.italics)
                        f.setUnderline(ch.underscore)
                    p.setFont(f)
                    p.setPen(fg)
                    if run.isascii():
                        p.drawText(x, y + self.ascent, run)
                    else:
                        p.drawText(x, y, width, self.ch, Qt.AlignLeft | Qt.AlignVCenter, run)
                c = c2
        # cursor
        cur = self.screen.cursor
        if self.scroll == 0 and not cur.hidden:
            x, y = ox + cur.x * self.cw, oy + cur.y * self.ch
            col = QColor(theme.ACCENT)
            if self.hasFocus():
                col.setAlpha(200)
                p.fillRect(x, y, self.cw, self.ch, col)
                ch = self.screen.buffer[cur.y][cur.x]
                if ch.data.strip():
                    p.setPen(QColor(theme.TERM_BG))
                    p.setFont(self.font_)
                    p.drawText(x, y + self.ascent, ch.data)
            else:
                p.setPen(col)
                p.drawRect(x, y, self.cw - 1, self.ch - 1)
        if self.scroll:
            p.setPen(QColor(theme.MUTED))
            p.setFont(self.font_)
            p.drawText(self.rect().adjusted(0, 4, -10, 0), Qt.AlignRight | Qt.AlignTop,
                       f"↑ {self.scroll} lines")

    # -- selection & scrolling ------------------------------------------------
    def _cell(self, pos):
        c = max(0, min(self.cols - 1, int((pos.x() - 6) // self.cw)))
        r = max(0, min(self.rows - 1, int((pos.y() - 4) // self.ch)))
        return len(self.screen.scrollback) - self.scroll + r, c

    def _norm_sel(self):
        if not self.sel or self.sel[0] == self.sel[1]:
            return None
        a, b = sorted(self.sel)
        return a, b

    @staticmethod
    def _in_sel(sel, r, c):
        (r1, c1), (r2, c2) = sel
        return (r1, c1) <= (r, c) < (r2, c2)

    def selected_text(self):
        sel = self._norm_sel()
        if not sel:
            return ""
        (r1, c1), (r2, c2) = sel
        hist = self.screen.scrollback
        out = []
        for r in range(r1, r2 + 1):
            line = hist[r] if r < len(hist) else self.screen.buffer[r - len(hist)]
            a = c1 if r == r1 else 0
            b = c2 if r == r2 else self.cols
            s = "".join((line.get(c, self.screen.default_char) if isinstance(line, dict)
                         else line[c]).data for c in range(a, b))
            out.append(s.rstrip())
        return "\n".join(out)

    def mousePressEvent(self, ev):
        self.setFocus()
        if ev.button() == Qt.LeftButton:
            cell = self._cell(ev.position())
            self.sel = (cell, cell)
            self.update()
        elif ev.button() == Qt.MiddleButton:
            self.paste(QGuiApplication.clipboard().text(QGuiApplication.clipboard().Mode.Selection))

    def mouseMoveEvent(self, ev):
        if self.sel and ev.buttons() & Qt.LeftButton:
            self.sel = (self.sel[0], self._cell(ev.position()))
            self.update()

    def mouseReleaseEvent(self, ev):
        t = self.selected_text()
        if t:
            QGuiApplication.clipboard().setText(t, QGuiApplication.clipboard().Mode.Selection)

    def wheelEvent(self, ev):
        steps = ev.angleDelta().y() // 40
        self.scroll = max(0, min(len(self.screen.scrollback), self.scroll + steps))
        self.update()

    # -- keyboard ----------------------------------------------------------------
    def paste(self, text):
        if not text:
            return
        data = text.replace("\r\n", "\n").replace("\n", "\r").encode("utf-8")
        if (2004 << 5) in self.screen.mode:
            data = b"\x1b[200~" + data + b"\x1b[201~"
        self.write(data)

    def event(self, ev):
        if ev.type() == ev.Type.KeyPress and ev.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            self.keyPressEvent(ev)
            return True
        if ev.type() == ev.Type.ShortcutOverride:
            mods = ev.modifiers()
            if not (mods & Qt.ControlModifier and Qt.Key_1 <= ev.key() <= Qt.Key_9):
                ev.accept()
                return True
        return super().event(ev)

    def keyPressEvent(self, ev):
        k = ev.key()
        mods = ev.modifiers()
        ctrl = bool(mods & Qt.ControlModifier)
        alt = bool(mods & (Qt.AltModifier | Qt.MetaModifier))
        shift = bool(mods & Qt.ShiftModifier)
        if ctrl and shift and k == Qt.Key_C:
            QGuiApplication.clipboard().setText(self.selected_text())
            return
        if ctrl and shift and k == Qt.Key_V:
            self.paste(QGuiApplication.clipboard().text())
            return
        if shift and k in (Qt.Key_PageUp, Qt.Key_PageDown):
            d = self.rows - 2
            self.scroll = max(0, min(len(self.screen.scrollback),
                                     self.scroll + (d if k == Qt.Key_PageUp else -d)))
            self.update()
            return
        app_cursor = (1 << 5) in self.screen.mode   # DECCKM
        arrows = {Qt.Key_Up: "A", Qt.Key_Down: "B", Qt.Key_Right: "C", Qt.Key_Left: "D"}
        seq = None
        if k in arrows:
            mod = 1 + (1 if shift else 0) + (2 if alt else 0) + (4 if ctrl else 0)
            if mod > 1:
                seq = f"\x1b[1;{mod}{arrows[k]}"
            else:
                seq = ("\x1bO" if app_cursor else "\x1b[") + arrows[k]
        else:
            seq = {
                Qt.Key_Return: "\r", Qt.Key_Enter: "\r", Qt.Key_Backspace: "\x7f",
                Qt.Key_Tab: "\t", Qt.Key_Backtab: "\x1b[Z", Qt.Key_Escape: "\x1b",
                Qt.Key_Home: "\x1b[H", Qt.Key_End: "\x1b[F", Qt.Key_PageUp: "\x1b[5~",
                Qt.Key_PageDown: "\x1b[6~", Qt.Key_Delete: "\x1b[3~", Qt.Key_Insert: "\x1b[2~",
                Qt.Key_F1: "\x1bOP", Qt.Key_F2: "\x1bOQ", Qt.Key_F3: "\x1bOR", Qt.Key_F4: "\x1bOS",
                Qt.Key_F5: "\x1b[15~", Qt.Key_F6: "\x1b[17~", Qt.Key_F7: "\x1b[18~",
                Qt.Key_F8: "\x1b[19~", Qt.Key_F9: "\x1b[20~", Qt.Key_F10: "\x1b[21~",
                Qt.Key_F11: "\x1b[23~", Qt.Key_F12: "\x1b[24~",
            }.get(k)
            if k in (Qt.Key_Return, Qt.Key_Enter) and (shift or alt):
                seq = "\x1b\r"   # newline in Claude Code's prompt
            if k == Qt.Key_Backtab:
                seq = "\x1b[Z"
            if seq is None:
                t = ev.text()
                if ctrl and Qt.Key_A <= k <= Qt.Key_Z:
                    t = chr(k - Qt.Key_A + 1)
                elif ctrl and k == Qt.Key_Space:
                    t = "\x00"
                elif ctrl and k in (Qt.Key_BracketLeft,):
                    t = "\x1b"
                elif ctrl and k == Qt.Key_Underscore:
                    t = "\x1f"
                if not t:
                    return
                seq = ("\x1b" + t) if alt else t
            elif alt and len(seq) == 1:
                seq = "\x1b" + seq
        self.scroll = 0
        self.sel = None
        self.write(seq.encode("utf-8"))

    def inputMethodEvent(self, ev):
        if ev.commitString():
            self.write(ev.commitString().encode("utf-8"))

    def focusInEvent(self, ev):
        self.update()
        super().focusInEvent(ev)

    def focusOutEvent(self, ev):
        self.update()
        super().focusOutEvent(ev)


class TerminalPanel(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.cwd = os.getcwd()
        self.session = None
        self._resumed = False
        self._t0 = 0.0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("panelbar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 4, 6, 4)
        t = QLabel("AGENT")
        t.setObjectName("paneltitle")
        bl.addWidget(t)
        bl.addSpacing(8)
        self.cmd = QComboBox()
        self.cmd.setEditable(True)
        self.cmd.setMinimumWidth(120)
        self.cmd.lineEdit().returnPressed.connect(self.restart)
        bl.addWidget(self.cmd, 1)
        self.state = QLabel()
        self.state.setObjectName("modedim")
        bl.addWidget(self.state)
        self.session_label = QToolButton(text="◆ session")
        self.session_label.setToolTip(
            "The agent's conversation is persistent: it resumes when hippotex restarts, and the "
            "agent can read hippotex's change log (.hippotex/CONTEXT.md). Click for a new session.")
        self.session_label.clicked.connect(self.new_session)
        self.session_label.hide()
        bl.addWidget(self.session_label)
        b = QToolButton(text="↻")
        b.setToolTip("Restart")
        b.clicked.connect(self.restart)
        bl.addWidget(b)
        lay.addWidget(bar)
        wrap = QWidget()
        wrap.setStyleSheet(f"background:{theme.TERM_BG}")
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 0, 0, 0)
        self.view = TermView()
        wl.addWidget(self.view)
        lay.addWidget(wrap, 1)
        self.view.exited.connect(self._exited)

    def set_commands(self, cmds, current):
        self.cmd.clear()
        self.cmd.addItems(cmds)
        self.cmd.setCurrentText(current)

    @property
    def command(self):
        return self.cmd.currentText().strip() or os.environ.get("SHELL", "bash")

    @property
    def agent_name(self):
        try:
            return os.path.basename(shlex.split(self.command)[0])
        except (ValueError, IndexError):
            return "agent"

    def start(self, cwd, session=None):
        self.cwd = cwd
        self.session = session
        self.restart()

    def restart(self):
        self.state.setText("")
        self._resumed = False
        if self.session is not None and self.app.cfg.get("llm_session", True):
            argv, self._resumed = self.session.agent_argv(self.command)
        else:
            try:
                argv = shlex.split(self.command)
            except ValueError:
                argv = []
        self._t0 = time.time()
        self.view.start(argv, self.cwd)
        self.session_label.setVisible(bool(self.session is not None and argv
                                           and os.path.basename(argv[0]) == "claude"
                                           and self.app.cfg.get("llm_session", True)))
        self.view.setFocus()

    def new_session(self):
        if self.session is not None:
            self.session.new_agent_session()
        self.restart()

    def _exited(self, code):
        if self._resumed and code != 0 and time.time() - self._t0 < 8 and self.session:
            # the saved conversation could not be resumed: start a fresh one
            self.session.new_agent_session()
            self.restart()
            return
        self.state.setText(f"exited ({code})")
        self.view.stream.feed(b"\r\n\x1b[2m[process exited \xe2\x80\x94 press \xe2\x86\xbb to restart]\x1b[0m")
        self.view.update()

    def shutdown(self):
        self.view.kill()
