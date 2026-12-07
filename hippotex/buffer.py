"""A Buffer binds a tracked document (DocState) to a QTextDocument.

User edits made in the widget are diffed and recorded as human edits;
programmatic changes from the engine (LLM rewrites, rollbacks, undo, agent
changes) are pushed into the QTextDocument without being re-recorded.
"""
import bisect
import os
import re

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QTextCursor, QTextDocument
from PySide6.QtWidgets import QPlainTextDocumentLayout

from . import ot, theme
from .history import read_text
from .highlighter import Highlighter

_ASTRAL = re.compile("[\U00010000-\U0010FFFF]")


class Buffer(QObject):
    changed = Signal()          # text changed (any origin)
    external = Signal(object)   # programmatic change applied: payload op

    def __init__(self, project, doc, font_size=11):
        super().__init__()
        self.project = project
        self.doc = doc
        self.prov_mode = 1
        self.current_command = "other"
        self._programmatic = False
        self.qdoc = QTextDocument(self)
        self.qdoc.setDocumentLayout(QPlainTextDocumentLayout(self.qdoc))
        self.qdoc.setDefaultFont(theme.mono_font(font_size))
        self.qdoc.setPlainText(doc.text)
        self.qdoc.setUndoRedoEnabled(False)
        self._astral = []
        self._refresh_astral()
        self.saved_cursor = 0
        # order matters: we must update attributions before the highlighter runs
        self.qdoc.contentsChange.connect(self._on_contents_change)
        self.highlighter = Highlighter(self)
        doc.listeners.append(self._on_engine_change)

    # -- naming ----------------------------------------------------------
    @property
    def rel(self):
        return self.doc.rel

    @property
    def name(self):
        return os.path.basename(self.doc.rel)

    @property
    def lang(self):
        return {"tex": "LaTeX", "bib": "BibTeX"}.get(self.highlighter.lang, "Text")

    def close(self):
        if self._on_engine_change in self.doc.listeners:
            self.doc.listeners.remove(self._on_engine_change)

    # -- utf-16 <-> python index mapping ---------------------------------
    def _refresh_astral(self):
        t = self.doc.text
        self._astral = [m.start() for m in _ASTRAL.finditer(t)] if _ASTRAL.search(t) else []
        # qt positions of the astral chars
        self._astral_qt = [p + k for k, p in enumerate(self._astral)]

    def py_to_qt(self, i):
        if not self._astral:
            return i
        return i + bisect.bisect_left(self._astral, i)

    def qt_to_py(self, q):
        if not self._astral:
            return q
        return q - bisect.bisect_left(self._astral_qt, q)

    def block_py_range(self, block):
        s = self.qt_to_py(block.position())
        e = self.qt_to_py(block.position() + block.length() - 1)
        return s, e

    def raw_text(self):
        return self.qdoc.toRawText().replace(" ", "\n").replace(" ", "\n")

    # -- change tracking --------------------------------------------------
    def _on_contents_change(self, pos, removed, added):
        if self._programmatic:
            return
        new = self.raw_text()
        old = self.doc.text
        if new == old:
            return
        p, rem, ins = ot.simple_change(old, new)
        self.doc.human_edit(p, rem, ins, self.current_command)
        self._refresh_astral()
        self.changed.emit()

    def _on_engine_change(self, doc, op):
        """Engine applied ``op`` (undo, LLM, rollback, agent): mirror it."""
        reps = op.replacements()
        old_text = self.raw_text()
        self._programmatic = True
        try:
            cur = QTextCursor(self.qdoc)
            cur.beginEditBlock()
            # positions are in old coordinates: apply right-to-left
            astral_old = [m.start() for m in _ASTRAL.finditer(old_text)] if _ASTRAL.search(old_text) else []

            def q(i):
                return i + bisect.bisect_left(astral_old, i) if astral_old else i

            for pos, removed, inserted, _ in reversed(reps):
                cur.setPosition(q(pos))
                cur.setPosition(q(pos + len(removed)), QTextCursor.KeepAnchor)
                cur.insertText(inserted)
            cur.endEditBlock()
        finally:
            self._programmatic = False
        if self.raw_text() != self.doc.text:
            # should never happen; resynchronise brutally rather than diverge
            self._programmatic = True
            self.qdoc.setPlainText(self.doc.text)
            self._programmatic = False
        self._refresh_astral()
        self.rehighlight_range(op.changed_range())
        self.changed.emit()
        self.external.emit(op)

    def rehighlight_range(self, rng=None):
        if rng is None:
            return
        s = self.qdoc.findBlock(self.py_to_qt(rng[0]))
        e = self.qdoc.findBlock(self.py_to_qt(rng[1]))
        if not s.isValid():
            return
        last = e.blockNumber() if e.isValid() else self.qdoc.blockCount() - 1
        b = s
        while b.isValid() and b.blockNumber() <= last:
            self.highlighter.rehighlightBlock(b)
            b = b.next()

    def set_prov_mode(self, mode):
        self.prov_mode = mode
        self.highlighter.rehighlight()

    # -- disk ------------------------------------------------------------
    def is_dirty(self):
        return self.doc.disk_text != self.doc.text

    def save(self, agent_name="terminal"):
        path = self.doc.path
        if os.path.exists(path) and self.doc.disk_text is not None:
            disk = read_text(path)
            if disk != self.doc.disk_text:
                # somebody (the agent in the terminal?) wrote the file meanwhile: merge first
                self.project.sync_disk(self.rel, disk, kind="agent", author=agent_name)
        if not self.is_dirty():
            return False
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".hippotex-tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(self.doc.text)
        os.replace(tmp, path)
        self.doc.mark_saved()
        self.project.save_state()
        return True
