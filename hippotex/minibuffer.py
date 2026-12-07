"""Emacs-style echo area / minibuffer."""
from PySide6.QtCore import QStringListModel, Qt, QTimer, Signal
from PySide6.QtWidgets import QCompleter, QHBoxLayout, QLabel, QLineEdit, QWidget

from . import theme


class _Line(QLineEdit):
    key = Signal(str)  # special keys forwarded to the owner

    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def event(self, ev):
        if ev.type() == ev.Type.KeyPress and ev.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            self.owner._complete()
            return True
        return super().event(ev)

    def keyPressEvent(self, ev):
        mods = ev.modifiers()
        ctrl = bool(mods & Qt.ControlModifier)
        alt = bool(mods & (Qt.AltModifier | Qt.MetaModifier))
        k = ev.key()
        o = self.owner
        if o.isearch is not None:
            if ctrl and k == Qt.Key_S:
                return o.isearch("next")
            if ctrl and k == Qt.Key_R:
                return o.isearch("prev")
        if (ctrl and k == Qt.Key_G) or k == Qt.Key_Escape:
            return o.abort()
        if k in (Qt.Key_Return, Qt.Key_Enter):
            pop = o.popup()
            if pop is not None and pop.isVisible() and pop.currentIndex().isValid():
                self.setText(pop.currentIndex().data())
                pop.hide()
            return o.accept()
        popup_open = o.popup() is not None and o.popup().isVisible()
        if (alt and k == Qt.Key_P) or (k == Qt.Key_Up and not popup_open):
            return o.history_step(-1)
        if (alt and k == Qt.Key_N) or (k == Qt.Key_Down and not popup_open):
            return o.history_step(1)
        if ctrl:
            moves = {Qt.Key_A: self.home, Qt.Key_E: self.end}
            if k in moves:
                return moves[k](False)
            if k == Qt.Key_F:
                return self.cursorForward(False)
            if k == Qt.Key_B:
                return self.cursorBackward(False)
            if k == Qt.Key_D:
                return self.del_()
            if k == Qt.Key_K:
                self.end(True)
                return self.cut()
            if k == Qt.Key_Y:
                return self.paste()
        if alt and k == Qt.Key_F:
            return self.cursorWordForward(False)
        if alt and k == Qt.Key_B:
            return self.cursorWordBackward(False)
        if alt and k == Qt.Key_Backspace:
            self.cursorWordBackward(True)
            return self.del_()
        super().keyPressEvent(ev)


class Minibuffer(QWidget):
    """``read(prompt, callback)`` asks for a line; ``message(text)`` echoes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("minibuffer")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(4)
        self.prompt = QLabel()
        self.prompt.setObjectName("miniprompt")
        self.line = _Line(self)
        self.line.setObjectName("minibuffer")
        self.line.setFont(theme.mono_font(10))
        self.echo = QLabel()
        self.echo.setObjectName("modedim")
        self.echo.setFont(theme.mono_font(10))
        self.echo.setContentsMargins(8, 0, 0, 0)
        lay.addWidget(self.prompt)
        lay.addWidget(self.line, 1)
        lay.addWidget(self.echo, 1)
        self.setFixedHeight(26)
        self.model = QStringListModel()
        self.completer = QCompleter(self.model, self)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchContains)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.line.setCompleter(self.completer)
        self.callback = None
        self.on_abort = None
        self.on_change = None
        self.isearch = None      # callable(action) while incremental search runs
        self.return_focus = None
        self.histories: dict[str, list[str]] = {}
        self._hist_key = None
        self._hist_pos = 0
        self._timer = QTimer(self, singleShot=True, timeout=lambda: self.echo.setText(""))
        self.line.textChanged.connect(self._changed)
        self._idle()

    def _idle(self):
        self.prompt.hide()
        self.line.hide()
        self.echo.show()

    def popup(self):
        return self.completer.popup() if self.line.completer() is not None else None

    def active(self):
        return self.line.isVisible()

    def status(self, prompt, text=""):
        """Persistent echo-area display (isearch); status(None) clears it."""
        if self.active():
            return
        if prompt is None:
            self.prompt.hide()
            self.echo.setText("")
            return
        self._timer.stop()
        self.prompt.setText(prompt)
        self.prompt.show()
        self.echo.setContentsMargins(0, 0, 0, 0)
        self.echo.setText(text)
        self.echo.show()

    def message(self, text, timeout=4000):
        self.prompt.hide() if not self.active() else None
        self.echo.setContentsMargins(8, 0, 0, 0)
        self.echo.setText(text)
        if timeout:
            self._timer.start(timeout)
        else:
            self._timer.stop()

    def read(self, prompt, callback, completions=None, initial="", history=None,
             on_abort=None, on_change=None, isearch=None):
        self.return_focus = self.window().focusWidget()
        self.callback = callback
        self.on_abort = on_abort
        self.on_change = None
        self.isearch = isearch
        self.prompt.setText(prompt)
        self.model.setStringList(list(completions or []))
        self.completer.setCompletionMode(QCompleter.PopupCompletion if completions
                                         else QCompleter.InlineCompletion)
        self.line.setCompleter(self.completer if completions else None)
        self._hist_key = history
        self._hist_pos = len(self.histories.get(history, []))
        self.line.setText(initial)
        self.on_change = on_change
        self.echo.hide()
        self.prompt.show()
        self.line.show()
        self.line.setFocus()

    def _changed(self, text):
        if self.on_change:
            self.on_change(text)

    def _complete(self):
        if self.line.completer():
            self.completer.setCompletionPrefix(self.line.text())
            if self.completer.completionCount() == 1:
                self.line.setText(self.completer.currentCompletion())
            else:
                self.completer.complete()

    def history_step(self, d):
        h = self.histories.get(self._hist_key, [])
        if not h:
            return
        self._hist_pos = max(0, min(len(h), self._hist_pos + d))
        self.line.setText(h[self._hist_pos] if self._hist_pos < len(h) else "")

    def _finish(self):
        cb = self.callback
        self.callback = self.on_abort = self.on_change = self.isearch = None
        if self.popup() is not None:
            self.popup().hide()
        self._idle()
        if self.return_focus is not None:
            self.return_focus.setFocus()
        return cb

    def accept(self):
        text = self.line.text()
        if self.isearch is not None:
            self.isearch("accept")
        if self._hist_key and text:
            h = self.histories.setdefault(self._hist_key, [])
            if not h or h[-1] != text:
                h.append(text)
        cb = self._finish()
        if cb:
            cb(text)

    def abort(self):
        ab = self.on_abort
        if self.isearch is not None:
            self.isearch("abort")
        self._finish()
        if ab:
            ab()
        self.message("Quit")
