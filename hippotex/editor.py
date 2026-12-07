"""The Emacs-flavoured editor widget with a provenance gutter."""
import os
import re
import sys
import textwrap

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QPainter, QTextCursor, QTextFormat
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit, QToolTip, QWidget

from . import completion, theme

KILL_RING: list[str] = []
ISEARCH_HISTORY: list[str] = []
# Alt is Meta; so is the key Qt calls "Meta" (Super / an Alt key mapped to Meta)
META_MODS = Qt.AltModifier | Qt.MetaModifier
DEBUG_KEYS = bool(os.environ.get("HIPPOTEX_DEBUG_KEYS"))
FILL_COLUMN = 80

SPECIAL = {
    Qt.Key_Return: "RET", Qt.Key_Enter: "RET", Qt.Key_Backspace: "DEL", Qt.Key_Delete: "<delete>",
    Qt.Key_Tab: "TAB", Qt.Key_Backtab: "TAB", Qt.Key_Escape: "ESC", Qt.Key_Left: "<left>",
    Qt.Key_Right: "<right>", Qt.Key_Up: "<up>", Qt.Key_Down: "<down>", Qt.Key_Home: "<home>",
    Qt.Key_End: "<end>", Qt.Key_PageUp: "<prior>", Qt.Key_PageDown: "<next>", Qt.Key_Space: "SPC",
    Qt.Key_Insert: "<insert>",
}
MODIFIER_KEYS = {Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_AltGr,
                 Qt.Key_CapsLock, Qt.Key_Super_L, Qt.Key_Super_R}


def key_name(ev):
    k = ev.key()
    if k in MODIFIER_KEYS:
        return None
    mods = ev.modifiers()
    ctrl = bool(mods & Qt.ControlModifier)
    alt = bool(mods & META_MODS)
    shift = bool(mods & Qt.ShiftModifier)
    text = ev.text()
    if k in SPECIAL:
        base = SPECIAL[k]
        if shift and base.startswith("<"):
            base = "S-" + base
    elif Qt.Key_A <= k <= Qt.Key_Z:
        # letters: trust the key code, not the (platform dependent) text
        base = chr(k)
        base = base.upper() if (shift and alt and not ctrl) else base.lower()
    elif 0x20 < k < 0x110000:
        if alt and not ctrl and text and text.isprintable() and not text.isalpha():
            base = text            # M-<, M-%, M-{ … as typed on this layout
        else:
            c = chr(k)
            base = c.lower() if c.isalpha() else c
    else:
        return None
    name = ("C-" if ctrl else "") + ("M-" if alt else "") + base
    if DEBUG_KEYS:
        print(f"key=0x{k:x} mods={int(mods.value) if hasattr(mods, 'value') else mods} "
              f"text={text!r} -> {name}", file=sys.stderr)
    return name


BINDINGS = {
    # motion
    "C-f": "forward-char", "<right>": "forward-char", "C-b": "backward-char", "<left>": "backward-char",
    "C-n": "next-line", "<down>": "next-line", "C-p": "previous-line", "<up>": "previous-line",
    "C-a": "move-beginning-of-line", "<home>": "move-beginning-of-line",
    "C-e": "move-end-of-line", "<end>": "move-end-of-line",
    "M-f": "forward-word", "C-<right>": "forward-word", "M-b": "backward-word", "C-<left>": "backward-word",
    "M-<": "beginning-of-buffer", "M->": "end-of-buffer", "C-<home>": "beginning-of-buffer",
    "C-<end>": "end-of-buffer", "C-v": "scroll-up-command", "<next>": "scroll-up-command",
    "M-v": "scroll-down-command", "<prior>": "scroll-down-command", "M-}": "forward-paragraph",
    "M-{": "backward-paragraph", "C-l": "recenter", "M-g g": "goto-line", "M-g M-g": "goto-line",
    "M-m": "back-to-indentation",
    # mark & region
    "C-SPC": "set-mark-command", "C-@": "set-mark-command", "C-x C-x": "exchange-point-and-mark",
    "C-x h": "mark-whole-buffer", "C-g": "keyboard-quit", "C-u C-SPC": "pop-to-mark",
    # editing
    "RET": "newline", "TAB": "indent-for-tab-command", "DEL": "delete-backward-char",
    "C-d": "delete-char", "<delete>": "delete-char", "M-d": "kill-word", "M-DEL": "backward-kill-word",
    "C-DEL": "backward-kill-word", "C-k": "kill-line", "C-w": "kill-region", "M-w": "kill-ring-save",
    "C-y": "yank", "M-y": "yank-pop", "C-o": "open-line", "C-t": "transpose-chars",
    "M-u": "upcase-word", "C-x C-l": "downcase-word", "M-c": "capitalize-word", "M-q": "fill-paragraph",
    "M-;": "comment-dwim", "C-M-i": "complete-at-point", "M-TAB": "complete-at-point", "M-\\": "delete-horizontal-space", "M-SPC": "just-one-space",
    "C-/": "undo", "C-_": "undo", "C-x u": "undo", "C-?": "undo-redo", "M-_": "undo-redo",
    "C-z": "undo",
    # search
    "C-s": "isearch-forward", "C-r": "isearch-backward", "M-%": "query-replace",
    # files & buffers
    "C-x C-s": "save-buffer", "C-x s": "save-some-buffers", "C-x C-f": "find-file",
    "C-x b": "switch-to-buffer", "C-x k": "kill-buffer", "C-x C-c": "save-buffers-kill-terminal",
    "C-x o": "other-window", "M-x": "execute-extended-command",
    # hippotex
    "M-l": "hippo-llm", "M-L": "hippo-rewrite-document", "C-c C-r": "hippo-rewrite", "C-c C-d": "hippo-rewrite-document", "C-c C-c": "hippo-compile",
    "C-c C-v": "hippo-sync-pdf", "C-c C-h": "hippo-history", "C-c C-p": "hippo-provenance-view",
    "C-c C-b": "hippo-who-wrote-this", "C-c ]": "hippo-next-llm-span", "C-c [": "hippo-previous-llm-span",
    "C-c C-u": "hippo-rollback-last-llm", "C-c C-e": "hippo-errors",
    "C-c C-a": "hippo-ai-check", "C-c }": "hippo-next-ai-sounding", "C-c {": "hippo-previous-ai-sounding",
}
PREFIXES = set()
for _seq in BINDINGS:
    parts = _seq.split(" ")
    for _i in range(1, len(parts)):
        PREFIXES.add(" ".join(parts[:_i]))

WORD_FWD = re.compile(r"\W*\w+")
WORD_BWD = re.compile(r"\w+\W*$")


class Gutter(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.gutter_width(), 0)

    def paintEvent(self, ev):
        self.editor.paint_gutter(ev)

    def event(self, ev):
        if ev.type() == ev.Type.ToolTip:
            tip = self.editor.gutter_tooltip(ev.pos().y())
            if tip:
                QToolTip.showText(ev.globalPos(), tip, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(ev)


class EmacsEditor(QPlainTextEdit):
    def __init__(self, host):
        super().__init__()
        self.host = host            # EditorPanel
        self.buffer = None
        self.setObjectName("editor")
        self.setFont(theme.mono_font(11))
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.setWordWrapMode(self.wordWrapMode())
        self.setCursorWidth(2)
        self.setFrameShape(QPlainTextEdit.NoFrame)
        self.setMouseTracking(True)
        self.mark_active = False
        self.prefix = ""
        self.esc_prefix = False
        self.last_command = ""
        self.this_command = ""
        self.qr = None               # query-replace state
        self._isearch = None
        self._yank_range = None
        self.job_cursors = []        # regions being rewritten
        self.search_hl = []          # isearch matches (qt ranges)
        self.search_cur = None
        self._saved_mark = None
        self.popup = completion.CompletionPopup(self)
        self._source = None
        self._auto_close = None      # qt position of a "}" we inserted ourselves
        self.flash = None
        self.gutter = Gutter(self)
        self.blockCountChanged.connect(self._update_gutter_width)
        self.updateRequest.connect(self._update_gutter)
        self.cursorPositionChanged.connect(self._cursor_moved)
        self.selectionChanged.connect(self._sel_changed)
        self._update_gutter_width()

    # -- buffer management ----------------------------------------------
    def set_buffer(self, buf):
        if self.buffer is not None:
            self.buffer.saved_cursor = self.textCursor().position()
        self.buffer = buf
        self.popup.hide()
        self.setDocument(buf.qdoc)
        self.setFont(buf.qdoc.defaultFont())
        c = self.textCursor()
        c.setPosition(min(buf.saved_cursor, buf.qdoc.characterCount() - 1))
        self.setTextCursor(c)
        self.mark_active = False
        self._update_gutter_width()
        self.refresh_extra()
        self.centerCursor()

    # -- gutter -------------------------------------------------------------
    def gutter_width(self):
        digits = len(str(max(1, self.blockCount())))
        return 18 + self.fontMetrics().horizontalAdvance("9") * max(3, digits)

    def _update_gutter_width(self, *_):
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)

    def _update_gutter(self, rect, dy):
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        cr = self.contentsRect()
        self.gutter.setGeometry(QRect(cr.left(), cr.top(), self.gutter_width(), cr.height()))

    def block_family(self, block):
        buf = self.buffer
        s, e = buf.block_py_range(block)
        attrs = buf.doc.attrs[s:e]
        fam_of = buf.project.family
        human = False
        for a in set(attrs):
            f = fam_of(a)
            if f == "llm":
                return "llm"
            if f == "human":
                human = True
        return "human" if human else None

    def paint_gutter(self, ev):
        p = QPainter(self.gutter)
        p.fillRect(ev.rect(), QColor(theme.BG))
        if self.buffer is None:
            return
        block = self.firstVisibleBlock()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())
        cur_block = self.textCursor().blockNumber()
        w = self.gutter.width()
        fm = self.fontMetrics()
        mode = self.buffer.prov_mode
        app = self.host.app
        ai = [m for m in app.ai_marks(self.buffer) if m[3]] if app.ai_on else []
        ai_brush = QBrush(theme.qc(theme.AI), Qt.Dense3Pattern)
        p.setFont(self.font())
        while block.isValid() and top <= ev.rect().bottom():
            if block.isVisible() and bottom >= ev.rect().top():
                n = block.blockNumber()
                p.setPen(QColor(theme.TEXT if n == cur_block else theme.FAINT))
                p.drawText(0, top, w - 10, fm.height(), Qt.AlignRight, str(n + 1))
                if mode:
                    fam = self.block_family(block)
                    if fam == "llm" or (fam == "human" and mode == 2):
                        p.fillRect(w - 5, top + 1, 3, bottom - top - 2, theme.PROV[fam])
                if ai:
                    bs = self.buffer.qt_to_py(block.position())
                    if any(s <= bs < e or (bs <= s < bs + len(block.text()) + 1) for s, e, *_ in ai):
                        p.fillRect(1, top, 4, bottom - top, ai_brush)
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())

    def gutter_tooltip(self, y):
        """Binoculars score of the paragraph at gutter height ``y``."""
        app = self.host.app
        if self.buffer is None or not app.ai_on:
            return None
        cur = self.cursorForPosition(QPoint(0, y))
        i = self.buffer.qt_to_py(cur.block().position())
        for s, e, sc, flagged in app.ai_marks(self.buffer):
            if s <= i <= e:
                if sc is None:
                    return "Binoculars: not scored yet (C-c C-a)"
                th = app.detector.threshold()
                a = self.buffer.doc.attrs[s:e]
                fam = self.buffer.project.family
                llm = sum(1 for x in a if fam(x) == "llm") / max(1, len(a))
                verdict = "sounds AI-generated" if flagged else "sounds human-written"
                return (f"Binoculars score {sc:.3f}: {verdict}\n"
                        f"(threshold {th:.3f}; lower = more machine-like)\n"
                        f"Provenance: {llm:.0%} LLM-written according to the journal")
        return None

    # -- decorations -------------------------------------------------------
    def refresh_extra(self):
        sels = []
        line = QTextEdit.ExtraSelection()
        line.format.setBackground(theme.qc(theme.CURLINE))
        line.format.setProperty(QTextFormat.FullWidthSelection, True)
        line.cursor = self.textCursor()
        line.cursor.clearSelection()
        sels.append(line)
        for i, (qs, qe) in enumerate(self.search_hl):
            s = QTextEdit.ExtraSelection()
            cur = (qs, qe) == self.search_cur
            s.format.setBackground(theme.qc(theme.ACCENT) if cur else theme.qc(theme.ACCENT_SOFT))
            if cur:
                s.format.setForeground(theme.qc(theme.BG))
            s.cursor = QTextCursor(self.document())
            s.cursor.setPosition(qs)
            s.cursor.setPosition(qe, QTextCursor.KeepAnchor)
            sels.append(s)
        for c in self.job_cursors:
            s = QTextEdit.ExtraSelection()
            s.format.setBackground(QColor(theme.ACCENT_SOFT))
            s.format.setUnderlineStyle(s.format.UnderlineStyle.DotLine)
            s.format.setUnderlineColor(QColor(theme.ACCENT))
            s.cursor = c
            sels.append(s)
        if self.flash is not None:
            cur, alpha = self.flash
            s = QTextEdit.ExtraSelection()
            col = QColor(theme.ACCENT)
            col.setAlpha(alpha)
            s.format.setBackground(col)
            s.cursor = cur
            sels.append(s)
        self.setExtraSelections(sels)

    def flash_range(self, qs, qe):
        cur = QTextCursor(self.document())
        cur.setPosition(qs)
        cur.setPosition(qe, QTextCursor.KeepAnchor)
        steps = [90, 75, 60, 45, 30, 18, 8, 0]

        def step(i=0):
            if i >= len(steps) or self.flash is None or self.flash[0] is not cur:
                if self.flash is not None and self.flash[0] is cur:
                    self.flash = None
                    self.refresh_extra()
                return
            self.flash = (cur, steps[i])
            self.refresh_extra()
            QTimer.singleShot(120 if i else 600, lambda: step(i + 1))

        self.flash = (cur, steps[0])
        step()

    def _cursor_moved(self):
        self.refresh_extra()
        self.gutter.update()
        self.host.update_modeline()

    def _sel_changed(self):
        if self.textCursor().hasSelection():
            self.mark_active = True

    def mousePressEvent(self, ev):
        self.popup.hide()
        if self._isearch is not None:
            self.isearch_exit()
        self.mark_active = False
        super().mousePressEvent(ev)

    def viewportEvent(self, ev):
        if ev.type() == ev.Type.ToolTip and self.buffer is not None and self.buffer.prov_mode:
            cur = self.cursorForPosition(ev.pos())
            i = self.buffer.qt_to_py(cur.position())
            attrs = self.buffer.doc.attrs
            if 0 <= i < len(attrs):
                rect = self.cursorRect(cur)
                if abs(rect.center().x() - ev.pos().x()) < 2 * self.fontMetrics().horizontalAdvance("m"):
                    QToolTip.showText(ev.globalPos(), self.buffer.project.describe(attrs[i]), self)
                    return True
            QToolTip.hideText()
            return True
        return super().viewportEvent(ev)

    def focusOutEvent(self, ev):
        self.popup.hide()
        if self._isearch is not None and not self.host.minibuffer.active():
            self.isearch_exit(message=False)
        super().focusOutEvent(ev)

    def focusInEvent(self, ev):
        super().focusInEvent(ev)
        self.host.focused()

    # -- key dispatch -------------------------------------------------------
    def event(self, ev):
        # keep Tab for ourselves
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
        if self.buffer is None:
            return
        name = key_name(ev)
        if name is None:
            return
        if self.popup.isVisible() and not self.prefix and not self.esc_prefix:
            nav = {"<down>": 1, "C-n": 1, "<up>": -1, "C-p": -1, "<next>": 8, "<prior>": -8}
            if name in nav:
                return self.popup.move_sel(nav[name])
            if name in ("RET", "TAB"):
                return self.complete_accept()
            if name in ("C-g", "ESC"):
                return self.popup.hide()
        self.this_command = ""
        self._dispatch(ev, name)
        if self.buffer is not None:
            if self.this_command in ("self-insert", "delete-backward-char", "complete-at-point",
                                     "backward-kill-word") and self._isearch is None:
                self.complete_update(force=self.this_command == "complete-at-point")
            else:
                self.popup.hide()

    def _dispatch(self, ev, name):
        if self.qr is not None:
            return self._qr_key(name)
        if self._isearch is not None and not self.esc_prefix:
            if name == "ESC":
                self.isearch_exit()
                return
            if self._isearch_key(name, ev):
                return
        if self.esc_prefix:
            self.esc_prefix = False
            if not name.startswith("M-"):
                name = name.replace("C-", "C-M-", 1) if name.startswith("C-") else "M-" + name
        elif name == "ESC" and not self.prefix:
            if self.mark_active:
                return self.run("keyboard-quit")
            self.esc_prefix = True
            self.host.message("ESC-", 1500)
            return
        seq = (self.prefix + " " + name).strip()
        if seq in BINDINGS:
            self.prefix = ""
            self.run(BINDINGS[seq])
        elif seq in PREFIXES:
            self.prefix = seq
            self.host.message(seq + "-", 0)
        elif self.prefix:
            self.prefix = ""
            self.host.message(f"{seq} is undefined")
        elif not (ev.modifiers() & (Qt.ControlModifier | META_MODS)) and ev.text() \
                and ev.text().isprintable():
            self.this_command = "self-insert"
            self.self_insert(ev.text())
            self.last_command = "self-insert"
        elif name.startswith("S-<") or name.startswith("C-S-<"):
            self.mark_active = True
            super().keyPressEvent(ev)
        else:
            self.host.message(f"{name} is undefined")

    # -- completion of \cite{…} keys and \ref{…} labels ------------------------
    def complete_update(self, force=False):
        if self.buffer is None or self.buffer.highlighter.lang != "tex":
            return self.popup.hide()
        p = self.point()
        ctx = completion.context(self.text()[max(0, p - 400):p])
        if ctx is None:
            if force:
                self.host.message("Nothing to complete here (try inside \\cite{…} or \\ref{…})")
            return self.popup.hide()
        kind, token = ctx
        if self._source is None or self._source.project is not self.buffer.project:
            self._source = completion.Source(self.buffer.project)
        items = self._source.citations() if kind == "cite" else self._source.labels()
        items = completion.rank(items, token)
        if not items:
            if force:
                self.host.message("No bibliography entries found" if kind == "cite"
                                  else "No \\label{…} found")
            return self.popup.hide()
        self.popup.show_items(kind, items, self.cursorRect())

    def complete_accept(self):
        key = self.popup.current_key()
        self.popup.hide()
        if not key:
            return
        p = self.point()
        ctx = completion.context(self.text()[max(0, p - 400):p])
        token = ctx[1] if ctx else ""
        t = self.text()
        self.buffer.current_command = "complete"
        c = self.textCursor()
        c.beginEditBlock()
        c.setPosition(self.buffer.py_to_qt(p - len(token)))
        c.setPosition(self.buffer.py_to_qt(p), QTextCursor.KeepAnchor)
        c.insertText(key)
        if not t[p:p + 1] or t[p:p + 1] not in "},":
            pos = c.position()
            c.insertText("}")
            c.setPosition(pos)
            self._auto_close = pos
        elif t[p:p + 1] == "}":
            self._auto_close = c.position()   # typing "}" will step over it
        c.endEditBlock()
        self.setTextCursor(c)
        self.buffer.current_command = "other"
        self.this_command = "complete"

    def run(self, command):
        fn = COMMANDS.get(command)
        if fn is None:
            self.host.message(f"Unknown command {command}")
            return
        self.this_command = command
        if self.buffer is not None:
            self.buffer.current_command = command
        if self.prefix == "" and not self.host.minibuffer.active() and command not in ("keyboard-quit",):
            if self.host.minibuffer.echo.text().endswith("-"):
                self.host.message("")
        try:
            fn(self)
        finally:
            if self.buffer is not None:
                self.buffer.current_command = "other"
            self.last_command = command

    # -- helpers ----------------------------------------------------------
    def text(self):
        return self.buffer.doc.text

    def point(self):
        return self.buffer.qt_to_py(self.textCursor().position())

    def goto(self, i, keep=None):
        keep = self.mark_active if keep is None else keep
        c = self.textCursor()
        c.setPosition(self.buffer.py_to_qt(max(0, min(i, len(self.text())))),
                      QTextCursor.KeepAnchor if keep else QTextCursor.MoveAnchor)
        self.setTextCursor(c)

    def move(self, op, n=1):
        c = self.textCursor()
        c.movePosition(op, QTextCursor.KeepAnchor if self.mark_active else QTextCursor.MoveAnchor, n)
        self.setTextCursor(c)

    def region(self):
        """(start, end) python indices of the active region, or None."""
        c = self.textCursor()
        if not c.hasSelection():
            return None
        return (self.buffer.qt_to_py(c.selectionStart()), self.buffer.qt_to_py(c.selectionEnd()))

    def deactivate(self):
        self.mark_active = False
        c = self.textCursor()
        if c.hasSelection():
            c.clearSelection()
            self.setTextCursor(c)

    def replace_range(self, s, e, text):
        c = self.textCursor()
        c.setPosition(self.buffer.py_to_qt(s))
        c.setPosition(self.buffer.py_to_qt(e), QTextCursor.KeepAnchor)
        c.insertText(text)
        return c

    def self_insert(self, text):
        self.buffer.current_command = "self-insert"
        if self.mark_active:
            self.deactivate()
        pos = self.textCursor().position()
        if text == "}" and self._auto_close == pos and self.text()[self.point():self.point() + 1] == "}":
            self._auto_close = None
            c = self.textCursor()
            c.setPosition(pos + 1)
            self.setTextCursor(c)
            self.buffer.current_command = "other"
            return
        if text != ",":
            self._auto_close = None
        elif self._auto_close == pos:
            self._auto_close = pos + 1
        self.textCursor().insertText(text)
        self.buffer.current_command = "other"

    def kill(self, s, e, prepend=False):
        if s == e:
            return
        txt = self.text()[s:e]
        if self.last_command in ("kill-line", "kill-word", "backward-kill-word", "kill-region") \
                and KILL_RING:
            KILL_RING[-1] = txt + KILL_RING[-1] if prepend else KILL_RING[-1] + txt
        else:
            KILL_RING.append(txt)
            del KILL_RING[:-60]
        QApplication.clipboard().setText(KILL_RING[-1])
        self.replace_range(s, e, "")
        self.deactivate()

    def line_bounds(self, i):
        t = self.text()
        s = t.rfind("\n", 0, i) + 1
        e = t.find("\n", i)
        return s, (len(t) if e < 0 else e)

    # -- incremental search (an Emacs-style minor mode of the editor) ---------
    def isearch_start(self, backward=False):
        p = self.point()
        self.deactivate()
        self._isearch = {"start": p, "backward": backward, "string": "", "match": None,
                         "failing": False, "wrapped": False, "stack": []}
        self._isearch_display()

    def _isearch_find(self, needle, pos, backward, limit_end=None):
        hay = self.text()
        if needle == needle.lower():          # case-fold unless the string has capitals
            low = hay.lower()
            if len(low) == len(hay):
                hay, needle = low, needle.lower()
        if backward:
            i = hay.rfind(needle, 0, pos if limit_end is None else limit_end)
        else:
            i = hay.find(needle, pos)
        return None if i < 0 else (i, i + len(needle))

    def _isearch_push(self):
        st = self._isearch
        st["stack"].append((st["string"], st["match"], st["failing"], st["wrapped"], st["backward"]))

    def _isearch_search(self, mode):
        """mode: 'grow' (string changed), 'next' (C-s / C-r)."""
        st = self._isearch
        s = st["string"]
        if not s:
            st["match"], st["failing"] = None, False
            self.goto(st["start"], keep=False)
            return self._isearch_display()
        m = st["match"]
        here = self.point()
        if mode == "grow":
            if st["backward"]:
                base = m[0] if m else here
                r = self._isearch_find(s, 0, True, limit_end=base + len(s))
            else:
                r = self._isearch_find(s, m[0] if m else here, False)
        else:
            if st["failing"]:                 # wrap around
                st["wrapped"] = True
                r = self._isearch_find(s, len(self.text()) if st["backward"] else 0, st["backward"],
                                       limit_end=len(self.text()) if st["backward"] else None)
            elif st["backward"]:
                r = self._isearch_find(s, 0, True, limit_end=(m[1] - 1) if m else here)
            else:
                r = self._isearch_find(s, m[1] if m and m[1] > m[0] else here, False)
        if r is None:
            st["failing"] = True
        else:
            st["failing"] = False
            st["match"] = r
            self.goto(r[0] if st["backward"] else r[1], keep=False)
            self.ensureCursorVisible()
        self._isearch_display()

    def _isearch_display(self):
        st = self._isearch
        if st is None:
            self.search_hl = []
            self.search_cur = None
            self.refresh_extra()
            return
        prompt = ("Failing " if st["failing"] else "") + ("Wrapped " if st["wrapped"] else "") + \
            "I-search" + (" backward" if st["backward"] else "") + ": "
        self.host.minibuffer.status(prompt, st["string"])
        b = self.buffer
        self.search_hl = []
        if st["string"]:
            hay = self.text()
            needle = st["string"]
            if needle == needle.lower() and len(hay.lower()) == len(hay):
                hay, needle = hay.lower(), needle.lower()
            i = hay.find(needle)
            while i >= 0 and len(self.search_hl) < 2000:
                self.search_hl.append((b.py_to_qt(i), b.py_to_qt(i + len(needle))))
                i = hay.find(needle, i + max(1, len(needle)))
        m = st["match"]
        self.search_cur = (b.py_to_qt(m[0]), b.py_to_qt(m[1])) if m and not st["failing"] else None
        self.refresh_extra()

    def isearch_exit(self, message=True):
        st = self._isearch
        if st is None:
            return
        self._isearch = None
        if st["string"]:
            ISEARCH_HISTORY.append(st["string"])
        if self.point() != st["start"]:
            self._saved_mark = self.buffer.py_to_qt(st["start"])
            if message:
                self.host.message("Mark saved where search started")
        else:
            self.host.minibuffer.status(None)
        self._isearch_display()

    def _isearch_key(self, name, ev):
        """Handle a key during isearch; returns False if the key ends the
        search and must then run as a normal command."""
        st = self._isearch
        text = ev.text()
        if name in ("C-s", "C-r"):
            backward = name == "C-r"
            self._isearch_push()
            if not st["string"]:
                if ISEARCH_HISTORY:
                    st["string"] = ISEARCH_HISTORY[-1]
                    st["backward"] = backward
                    self._isearch_search("grow")
                else:
                    st["backward"] = backward
                    self._isearch_display()
                return True
            if backward != st["backward"]:
                st["backward"] = backward      # reversing direction: next match that way
                st["failing"] = False
            self._isearch_search("next")
            return True
        if name == "DEL":
            if st["stack"]:
                (st["string"], st["match"], st["failing"], st["wrapped"],
                 st["backward"]) = st["stack"].pop()
                if st["match"]:
                    m = st["match"]
                    self.goto(m[0] if st["backward"] else m[1], keep=False)
                else:
                    self.goto(st["start"], keep=False)
                self._isearch_display()
            return True
        if name == "C-g":
            if st["failing"] and st["string"]:
                while st["stack"] and st["failing"]:
                    (st["string"], st["match"], st["failing"], st["wrapped"],
                     st["backward"]) = st["stack"].pop()
                if st["match"]:
                    self.goto(st["match"][0] if st["backward"] else st["match"][1], keep=False)
                self._isearch_display()
            else:
                self.goto(st["start"], keep=False)
                self._isearch = None
                self._isearch_display()
                self.host.message("Quit")
            return True
        if name == "RET":
            self.isearch_exit()
            return True
        if name in ("C-w", "C-y", "M-y"):
            if name == "C-w":
                p = st["match"][1] if st["match"] else self.point()
                m = WORD_FWD.match(self.text(), p)
                add = self.text()[p:m.end()] if m else ""
            else:
                add = QApplication.clipboard().text()
            if add:
                self._isearch_push()
                st["string"] += add
                self._isearch_search("grow")
            return True
        if name == "M-%":
            frm = st["string"]
            self.isearch_exit(message=False)
            if frm:
                self.goto(st["match"][0] if st["match"] else self.point(), keep=False)
                self.host.minibuffer.read(f"Query replace {frm} with: ",
                                          lambda to: self._start_qr(frm, to), history="replace-to")
            return True
        if text and text.isprintable() and not (ev.modifiers() & (Qt.ControlModifier | META_MODS)):
            self._isearch_push()
            st["string"] += text
            self._isearch_search("grow")
            return True
        # any other key: leave the search where it is, then run the key
        self.isearch_exit()
        return False

    def _start_qr(self, frm, to):
        self.qr = {"from": frm, "to": to, "pos": self.point(), "count": 0}
        self.setFocus()
        self._qr_next()

    # -- query replace ---------------------------------------------------
    def _qr_next(self):
        q = self.qr
        t = self.text()
        i = t.find(q["from"], q["pos"])
        if i < 0:
            self.host.message(f"Replaced {q['count']} occurrence{'s' if q['count'] != 1 else ''}")
            self.qr = None
            self.deactivate()
            return
        q["pos"] = i
        c = self.textCursor()
        c.setPosition(self.buffer.py_to_qt(i))
        c.setPosition(self.buffer.py_to_qt(i + len(q["from"])), QTextCursor.KeepAnchor)
        self.setTextCursor(c)
        self.ensureCursorVisible()
        self.host.message(f"Query replacing {q['from']} with {q['to']}: (y, n, !, q)", 0)

    def _qr_key(self, name):
        q = self.qr
        if name in ("y", "SPC"):
            self.replace_range(q["pos"], q["pos"] + len(q["from"]), q["to"])
            q["pos"] += len(q["to"])
            q["count"] += 1
            self._qr_next()
        elif name in ("n", "DEL"):
            q["pos"] += len(q["from"])
            self._qr_next()
        elif name == "!":
            while self.qr is not None:
                self.replace_range(q["pos"], q["pos"] + len(q["from"]), q["to"])
                q["pos"] += len(q["to"])
                q["count"] += 1
                self._qr_next()
        else:
            self.host.message(f"Replaced {q['count']} occurrences")
            self.qr = None
            self.deactivate()


# -- commands -------------------------------------------------------------------
COMMANDS = {}
DOCS = {}


def command(name, doc=""):
    def deco(fn):
        COMMANDS[name] = fn
        DOCS[name] = doc or (fn.__doc__ or "")
        return fn
    return deco


M = QTextCursor.MoveOperation


@command("forward-char")
def _(ed): ed.move(M.Right)


@command("backward-char")
def _(ed): ed.move(M.Left)


@command("next-line")
def _(ed): ed.move(M.Down)


@command("previous-line")
def _(ed): ed.move(M.Up)


@command("move-beginning-of-line")
def _(ed): ed.move(M.StartOfBlock)


@command("move-end-of-line")
def _(ed): ed.move(M.EndOfBlock)


@command("back-to-indentation")
def _(ed):
    s, e = ed.line_bounds(ed.point())
    t = ed.text()
    i = s
    while i < e and t[i] in " \t":
        i += 1
    ed.goto(i)


@command("forward-word")
def _(ed):
    m = WORD_FWD.match(ed.text(), ed.point())
    ed.goto(m.end() if m else len(ed.text()))


@command("backward-word")
def _(ed):
    p = ed.point()
    m = WORD_BWD.search(ed.text(), max(0, p - 400), p)
    ed.goto(m.start() if m else 0)


@command("beginning-of-buffer")
def _(ed):
    if not ed.mark_active:
        ed._push_mark()
    ed.goto(0)


@command("end-of-buffer")
def _(ed):
    if not ed.mark_active:
        ed._push_mark()
    ed.goto(len(ed.text()))


def _push_mark(self):
    self._saved_mark = self.textCursor().position()


EmacsEditor._push_mark = _push_mark


@command("scroll-up-command")
def _(ed):
    lines = max(1, ed.viewport().height() // ed.fontMetrics().height() - 2)
    ed.move(M.Down, lines)
    ed.centerCursor()


@command("scroll-down-command")
def _(ed):
    lines = max(1, ed.viewport().height() // ed.fontMetrics().height() - 2)
    ed.move(M.Up, lines)
    ed.centerCursor()


@command("forward-paragraph")
def _(ed):
    t = ed.text()
    m = re.compile(r"\n[ \t]*\n").search(t, ed.point() + 1)
    ed.goto(m.start() + 1 if m else len(t))


@command("backward-paragraph")
def _(ed):
    t = ed.text()
    p = ed.point()
    idx = [m.start() + 1 for m in re.finditer(r"\n[ \t]*\n", t[:max(0, p - 1)])]
    ed.goto(idx[-1] if idx else 0)


@command("recenter")
def _(ed): ed.centerCursor()


@command("goto-line")
def _(ed):
    def go(s):
        try:
            n = int(s)
        except ValueError:
            return
        b = ed.document().findBlockByNumber(max(0, n - 1))
        c = ed.textCursor()
        c.setPosition(b.position())
        ed.setTextCursor(c)
        ed.centerCursor()
    ed.host.minibuffer.read("Goto line: ", go)


@command("set-mark-command")
def _(ed):
    c = ed.textCursor()
    if ed.last_command == "set-mark-command" and ed.mark_active and not c.hasSelection():
        ed.mark_active = False
        ed.host.message("Mark deactivated")
        return
    c.setPosition(c.position())
    ed.setTextCursor(c)
    ed._saved_mark = c.position()
    ed.mark_active = True
    ed.host.message("Mark set")


@command("pop-to-mark", "Jump back to the saved mark (e.g. where a search started).")
def _(ed):
    if ed._saved_mark is None:
        return ed.host.message("No mark set in this buffer")
    here = ed.textCursor().position()
    c = ed.textCursor()
    c.setPosition(min(ed._saved_mark, ed.document().characterCount() - 1))
    ed.setTextCursor(c)
    ed._saved_mark = here
    ed.mark_active = False


@command("exchange-point-and-mark")
def _(ed):
    c = ed.textCursor()
    if c.hasSelection():
        a, p = c.anchor(), c.position()
    elif ed._saved_mark is not None:
        a, p = min(ed._saved_mark, ed.document().characterCount() - 1), c.position()
    else:
        return ed.host.message("No mark set in this buffer")
    c.setPosition(p)
    c.setPosition(a, QTextCursor.KeepAnchor)
    ed.setTextCursor(c)
    ed._saved_mark = p
    ed.mark_active = True


@command("mark-whole-buffer")
def _(ed):
    c = ed.textCursor()
    c.movePosition(M.End)
    c.movePosition(M.Start, QTextCursor.KeepAnchor)
    ed.setTextCursor(c)
    ed.mark_active = True


@command("keyboard-quit")
def _(ed):
    ed.deactivate()
    ed.prefix = ""
    ed.host.message("Quit")


@command("newline")
def _(ed):
    s, _e = ed.line_bounds(ed.point())
    t = ed.text()
    i = s
    while i < len(t) and t[i] in " \t":
        i += 1
    ed.deactivate()
    ed.textCursor().insertText("\n" + t[s:min(i, ed.point())])


@command("open-line")
def _(ed):
    c = ed.textCursor()
    p = c.position()
    c.insertText("\n")
    c.setPosition(p)
    ed.setTextCursor(c)


@command("indent-for-tab-command")
def _(ed):
    """Indent the line like the previous non-blank one (environment aware)."""
    t = ed.text()
    p = ed.point()
    s, e = ed.line_bounds(p)
    prev_e = s - 1
    target = 0
    while prev_e > 0:
        ps, pe = ed.line_bounds(prev_e)
        line = t[ps:pe]
        if line.strip():
            target = len(line) - len(line.lstrip())
            if re.search(r"\\begin\{(?!document)", line) and not re.search(r"\\end\{", line):
                target += 2
            break
        prev_e = ps - 1
    cur = t[s:e]
    if re.match(r"\s*\\end\{(?!document)", cur):
        target = max(0, target - 2)
    indent = len(cur) - len(cur.lstrip())
    if indent != target:
        ed.replace_range(s, s + indent, " " * target)
        p = p + target - indent
    ed.goto(max(p, s + target), keep=False)


@command("delete-backward-char")
def _(ed):
    if ed.mark_active and ed.textCursor().hasSelection():
        r = ed.region()
        ed.replace_range(r[0], r[1], "")
        ed.deactivate()
        return
    ed.buffer.current_command = "backward-delete-char"
    ed.textCursor().deletePreviousChar()


@command("delete-char")
def _(ed):
    ed.buffer.current_command = "delete-char"
    ed.deactivate()
    ed.textCursor().deleteChar()


@command("kill-line")
def _(ed):
    p = ed.point()
    t = ed.text()
    _s, e = ed.line_bounds(p)
    if t[p:e].strip() == "" and e < len(t):
        e += 1
    ed.kill(p, e)


@command("kill-word")
def _(ed):
    p = ed.point()
    m = WORD_FWD.match(ed.text(), p)
    ed.kill(p, m.end() if m else len(ed.text()))


@command("backward-kill-word")
def _(ed):
    p = ed.point()
    m = WORD_BWD.search(ed.text(), max(0, p - 400), p)
    ed.kill(m.start() if m else 0, p, prepend=True)


@command("kill-region")
def _(ed):
    r = ed.region()
    if r is None:
        return ed.host.message("The mark is not set now, so there is no region")
    ed.kill(*r)


@command("kill-ring-save")
def _(ed):
    r = ed.region()
    if r is None:
        return ed.host.message("The mark is not set now, so there is no region")
    KILL_RING.append(ed.text()[r[0]:r[1]])
    QApplication.clipboard().setText(KILL_RING[-1])
    ed.deactivate()
    ed.host.message("Copied region")


@command("yank")
def _(ed):
    clip = QApplication.clipboard().text()
    if clip and (not KILL_RING or KILL_RING[-1] != clip):
        KILL_RING.append(clip)
    if not KILL_RING:
        return ed.host.message("Kill ring is empty")
    ed.deactivate()
    s = ed.point()
    ed.textCursor().insertText(KILL_RING[-1])
    ed._yank_range = (s, s + len(KILL_RING[-1]), len(KILL_RING) - 1)


@command("yank-pop")
def _(ed):
    if ed.last_command not in ("yank", "yank-pop") or not ed._yank_range:
        return ed.host.message("Previous command was not a yank")
    s, e, k = ed._yank_range
    k = (k - 1) % len(KILL_RING)
    ed.replace_range(s, e, KILL_RING[k])
    ed._yank_range = (s, s + len(KILL_RING[k]), k)


@command("transpose-chars")
def _(ed):
    p = ed.point()
    t = ed.text()
    if p == 0 or len(t) < 2:
        return
    if p >= len(t) or t[p] == "\n":
        p -= 1
    if p <= 0:
        return
    ed.replace_range(p - 1, p + 1, t[p] + t[p - 1])
    ed.goto(p + 1, keep=False)


def _case_word(ed, fn):
    p = ed.point()
    m = WORD_FWD.match(ed.text(), p)
    if not m:
        return
    ed.replace_range(p, m.end(), fn(ed.text()[p:m.end()]))
    ed.goto(m.end(), keep=False)


@command("upcase-word")
def _(ed): _case_word(ed, str.upper)


@command("downcase-word")
def _(ed): _case_word(ed, str.lower)


@command("capitalize-word")
def _(ed):
    _case_word(ed, lambda s: re.sub(r"\w+", lambda m: m.group(0).capitalize(), s, count=1))


@command("delete-horizontal-space")
def _(ed):
    t = ed.text()
    p = ed.point()
    s, e = p, p
    while s > 0 and t[s - 1] in " \t":
        s -= 1
    while e < len(t) and t[e] in " \t":
        e += 1
    ed.replace_range(s, e, "")


@command("just-one-space")
def _(ed):
    t = ed.text()
    p = ed.point()
    s, e = p, p
    while s > 0 and t[s - 1] in " \t":
        s -= 1
    while e < len(t) and t[e] in " \t":
        e += 1
    ed.replace_range(s, e, " ")


@command("fill-paragraph", "Re-wrap the paragraph at point to 80 columns.")
def _(ed):
    t = ed.text()
    p = ed.point()
    starts = [m.end() for m in re.finditer(r"\n[ \t]*\n", t[:p])]
    s = starts[-1] if starts else 0
    m = re.compile(r"\n[ \t]*\n").search(t, p)
    e = m.start() + 1 if m else len(t)
    para = t[s:e]
    if re.search(r"(?<!\\)%", para) or re.search(r"\\begin|\\end|\\item|\\\\", para):
        return ed.host.message("Paragraph contains comments or structure; not filling")
    indent = para[:len(para) - len(para.lstrip(" \t"))]
    body = " ".join(para.split())
    filled = textwrap.fill(body, FILL_COLUMN, initial_indent=indent, subsequent_indent=indent,
                           break_long_words=False, break_on_hyphens=False)
    trail = "\n" if para.endswith("\n") else ""
    if filled + trail != para:
        ed.replace_range(s, e, filled + trail)


@command("comment-dwim", "Comment or uncomment the region (or line) with %.")
def _(ed):
    r = ed.region()
    p = ed.point()
    t = ed.text()
    s, _ = ed.line_bounds(r[0] if r else p)
    _, e = ed.line_bounds(r[1] if r and r[1] > r[0] and t[r[1] - 1] != "\n" else
                          ((r[1] - 1) if r else p))
    lines = t[s:e].split("\n")
    if all(re.match(r"\s*%", ln) or not ln.strip() for ln in lines):
        new = [re.sub(r"^(\s*)% ?", r"\1", ln) for ln in lines]
    else:
        new = [("% " + ln) if ln.strip() else ln for ln in lines]
    ed.replace_range(s, e, "\n".join(new))
    ed.deactivate()


@command("complete-at-point", "Complete a citation key or label (\\cite{…}, \\ref{…}).")
def _(ed):
    pass   # the popup is (re)computed after every command; this just forces it


@command("undo")
def _(ed):
    ed.deactivate()
    if not ed.buffer.doc.undo():
        ed.host.message("No further undo information")
    else:
        ed.host.message("Undo")


@command("undo-redo")
def _(ed):
    ed.deactivate()
    if not ed.buffer.doc.redo():
        ed.host.message("No further redo information")
    else:
        ed.host.message("Redo")


@command("isearch-forward")
def _(ed): ed.isearch_start(False)


@command("isearch-backward")
def _(ed): ed.isearch_start(True)


@command("query-replace")
def _(ed):
    def got_from(frm):
        if not frm:
            return
        ed.host.minibuffer.read(f"Query replace {frm} with: ", lambda to: start(frm, to),
                                history="replace-to")

    def start(frm, to):
        ed.qr = {"from": frm, "to": to, "pos": ed.point(), "count": 0}
        ed.setFocus()
        ed._qr_next()

    ed.host.minibuffer.read("Query replace: ", got_from, history="replace-from")


@command("save-buffer")
def _(ed): ed.host.save_buffer()


@command("save-some-buffers")
def _(ed): ed.host.save_all()


@command("find-file")
def _(ed): ed.host.find_file()


@command("switch-to-buffer")
def _(ed): ed.host.switch_buffer()


@command("kill-buffer")
def _(ed): ed.host.kill_buffer()


@command("save-buffers-kill-terminal")
def _(ed): ed.window().close()


@command("other-window")
def _(ed): ed.host.app.cycle_focus()


@command("execute-extended-command")
def _(ed):
    names = sorted(COMMANDS)
    ed.host.minibuffer.read("M-x ", lambda n: n and ed.run(n.strip()), completions=names,
                            history="M-x")


@command("hippo-rewrite", "Ask the LLM to rewrite the region (or the whole file).")
def _(ed): ed.host.app.rewrite_prompt(ed, whole=False)


@command("hippo-llm", "LLM: rewrite the region, or insert new text at point if there is none.")
def _(ed): ed.host.app.rewrite_prompt(ed, insert=True)


@command("hippo-rewrite-document", "Ask the LLM to rewrite the whole file.")
def _(ed): ed.host.app.rewrite_prompt(ed, whole=True)


@command("hippo-compile", "Compile the project now.")
def _(ed): ed.host.app.compile(force=True)


@command("hippo-sync-pdf", "Show the PDF location of point (SyncTeX).")
def _(ed): ed.host.app.forward_search()


@command("hippo-history", "Show or hide the change log.")
def _(ed): ed.host.toggle_history()


@command("hippo-errors", "Show LaTeX errors.")
def _(ed): ed.host.app.pdf.toggle_log(True)


@command("hippo-provenance-view", "Cycle provenance colouring: LLM only / everything / off.")
def _(ed): ed.host.cycle_prov_mode()


@command("hippo-who-wrote-this", "Who last modified the text at point?")
def _(ed):
    i = ed.point()
    attrs = ed.buffer.doc.attrs
    if not attrs:
        return
    i = min(i, len(attrs) - 1)
    ed.host.message(ed.buffer.project.describe(attrs[i]).replace("\n", "  "), 8000)


def _llm_spans(ed):
    fam = ed.buffer.project.family
    attrs = ed.buffer.doc.attrs
    out = []
    start = None
    for i, a in enumerate(attrs):
        if fam(a) == "llm":
            if start is None:
                start = i
        elif start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(attrs)))
    return out


@command("hippo-next-llm-span", "Jump to the next LLM-written passage.")
def _(ed):
    p = ed.point()
    for s, e in _llm_spans(ed):
        if s > p:
            ed.goto(s, keep=False)
            ed.flash_range(ed.buffer.py_to_qt(s), ed.buffer.py_to_qt(e))
            return
    ed.host.message("No further LLM-written text")


@command("hippo-previous-llm-span", "Jump to the previous LLM-written passage.")
def _(ed):
    p = ed.point()
    for s, e in reversed(_llm_spans(ed)):
        if e < p:
            ed.goto(s, keep=False)
            ed.flash_range(ed.buffer.py_to_qt(s), ed.buffer.py_to_qt(e))
            return
    ed.host.message("No previous LLM-written text")


@command("hippo-ai-check", "Score the paragraphs of this file with Binoculars (AI-sounding text).")
def _(ed): ed.host.app.ai_check(ed.buffer)


@command("hippo-ai-toggle", "Show or hide the AI-sounding paragraph marks.")
def _(ed): ed.host.app.ai_toggle()


def _ai_jump(ed, forward):
    app = ed.host.app
    marks = [m for m in app.ai_marks(ed.buffer) if m[3]] if app.ai_on else []
    p = ed.point()
    seq = marks if forward else list(reversed(marks))
    for s, e, sc, _f in seq:
        if (s > p) if forward else (e < p):
            ed.goto(s, keep=False)
            ed.flash_range(ed.buffer.py_to_qt(s), ed.buffer.py_to_qt(e))
            ed.host.message(f"Binoculars score {sc:.3f} (threshold {app.detector.threshold():.3f})")
            return
    ed.host.message("No further AI-sounding paragraph" if marks else
                    "No AI-sounding paragraphs marked (C-c C-a checks this file)")


@command("hippo-next-ai-sounding", "Jump to the next paragraph that sounds AI-generated.")
def _(ed): _ai_jump(ed, True)


@command("hippo-previous-ai-sounding", "Jump to the previous paragraph that sounds AI-generated.")
def _(ed): _ai_jump(ed, False)


@command("hippo-new-session", "Start fresh LLM conversations (rewrite + terminal agent).")
def _(ed): ed.host.app.new_sessions()


@command("hippo-rollback-last-llm", "Roll back the most recent active LLM change of this file.")
def _(ed): ed.host.app.rollback_last_llm(ed.buffer)
