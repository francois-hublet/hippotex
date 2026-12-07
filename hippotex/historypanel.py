"""The change log drawer and diff views."""
import html
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QTextBrowser, QToolButton,
                               QVBoxLayout, QWidget)

from . import ot, theme
from .history import KINDS


def text_before(project, eid):
    e = project.by_id[eid]
    t, a = "", []
    for x in project.entries:
        if x.id == eid:
            return t
        if x.file == e.file:
            t, a = ot.apply(x.op, t, a)
    return t


def _esc(s):
    return html.escape(s).replace("\n", "<br>")


def diff_html(old, op, ins_color=None, context=2):
    ins_color = ins_color or theme.DIFF_INS_LLM
    segs = []
    i = 0
    for c in op.comps:
        if c[0] == "r":
            segs.append(("eq", old[i:i + c[1]]))
            i += c[1]
        elif c[0] == "i":
            segs.append(("ins", c[1]))
        else:
            segs.append(("del", c[1]))
            i += len(c[1])
    for k in range(len(segs) - 1):   # show deletions before insertions
        if segs[k][0] == "ins" and segs[k + 1][0] == "del":
            segs[k], segs[k + 1] = segs[k + 1], segs[k]
    out = []
    mid = f'<span style="color:{theme.MUTED}">⋯</span><br>'
    for k, (kind, s) in enumerate(segs):
        if kind == "eq":
            first, last = k == 0, k == len(segs) - 1
            lines = s.split("\n")
            keep = context + 1
            if first and len(lines) > keep:
                out.append(mid + _esc("\n".join(lines[-keep:])))
            elif last and len(lines) > keep:
                out.append(_esc("\n".join(lines[:keep])) + "<br>" + mid)
            elif not first and not last and len(lines) > 2 * keep:
                out.append(_esc("\n".join(lines[:keep])) + "<br>" + mid
                           + _esc("\n".join(lines[-keep:])))
            else:
                out.append(_esc(s))
        elif kind == "ins":
            out.append(f'<span style="background:{ins_color}">{_esc(s)}</span>')
        else:
            out.append(f'<span style="background:{theme.DIFF_DEL_BG};color:{theme.DIFF_DEL_FG};'
                       f'text-decoration:line-through">'
                       f"{_esc(s)}</span>")
    body = "".join(out) or "<i>(no change)</i>"
    return (f'<div style="font-family:{theme.mono_font().family()};font-size:10pt;'
            f'white-space:pre-wrap;line-height:140%">{body}</div>')


class DiffDialog(QDialog):
    def __init__(self, parent, title, html_body, note="", ok_label=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        t = QLabel(title)
        t.setStyleSheet("font-size:14px;font-weight:600")
        lay.addWidget(t)
        if note:
            n = QLabel(note)
            n.setWordWrap(True)
            n.setStyleSheet(f"color:{theme.MUTED}")
            lay.addWidget(n)
        view = QTextBrowser()
        view.setHtml(html_body)
        lay.addWidget(view, 1)
        if ok_label:
            bb = QDialogButtonBox(QDialogButtonBox.Cancel)
            ok = bb.addButton(ok_label, QDialogButtonBox.AcceptRole)
            ok.setDefault(True)
        else:
            bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class EntryRow(QWidget):
    def __init__(self, project, e, reverted):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(1)
        label = KINDS.get(e.kind, KINDS["unknown"])[0]
        who = f" · {e.author}" if e.author and e.kind in ("llm", "agent") else ""
        when = time.strftime("%H:%M" if time.time() - e.time < 86400 else "%d %b %H:%M",
                             time.localtime(e.time))
        color = theme.KIND_COLOR.get(e.kind, theme.MUTED)
        top = QLabel(f'<span style="color:{color}">●</span>&nbsp; <b>{html.escape(label)}</b>'
                     f'<span style="color:{theme.MUTED}">{html.escape(who)}</span>'
                     f'<span style="color:{theme.MUTED}"> &nbsp;#{e.id} · {when}</span>')
        lay.addWidget(top)
        text = e.meta.get("prompt") and f"“{e.meta['prompt']}”" or e.meta.get("summary", "")
        if len(text) > 38:
            text = text[:37] + "…"
        mid = QLabel(html.escape(text))
        mid.setToolTip(e.meta.get("prompt") or e.meta.get("summary", ""))
        mid.setStyleSheet(f"color:{theme.TEXT}" + (";text-decoration:line-through" if reverted else ""))
        lay.addWidget(mid)
        ins, dele = e.op.stats()
        status = " · rolled back" if reverted else ""
        bot = QLabel(f'{html.escape(e.file)}:{e.meta.get("line", 1)} &nbsp;'
                     f'<span style="color:{theme.OK}">+{ins}</span> '
                     f'<span style="color:{theme.ERR}">−{dele}</span>'
                     f'<span style="color:{theme.ERR}">{status}</span>')
        bot.setStyleSheet(f"color:{theme.MUTED};font-size:11px")
        lay.addWidget(bot)
        if reverted:
            self.setStyleSheet(f"QLabel{{color:{theme.MUTED}}}")


class HistoryPanel(QWidget):
    closed = Signal()

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setMinimumWidth(290)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("panelbar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 4, 4, 4)
        t = QLabel("HISTORY")
        t.setObjectName("paneltitle")
        bl.addWidget(t)
        bl.addStretch()
        self.scope = QComboBox()
        self.scope.addItems(["this file", "all files"])
        self.scope.currentIndexChanged.connect(self.refresh)
        bl.addWidget(self.scope)
        x = QToolButton(text="✕")
        x.clicked.connect(self.closed.emit)
        bl.addWidget(x)
        lay.addWidget(bar)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _i: self.show_diff())
        self.list.currentItemChanged.connect(self._sel)
        lay.addWidget(self.list, 1)
        acts = QWidget()
        acts.setObjectName("panelbar")
        al = QHBoxLayout(acts)
        al.setContentsMargins(4, 4, 4, 4)
        al.setSpacing(0)
        self.b_diff = QToolButton(text="Diff")
        self.b_goto = QToolButton(text="Go to")
        self.b_revert = QToolButton(text="Roll back")
        self.b_rerun = QToolButton(text="Re-run…")
        for b, fn in ((self.b_diff, self.show_diff), (self.b_goto, self.goto),
                      (self.b_revert, self.revert), (self.b_rerun, self.rerun)):
            b.clicked.connect(fn)
            al.addWidget(b)
        al.addStretch()
        lay.addWidget(acts)
        self._sel()

    def current_entry(self):
        it = self.list.currentItem()
        if it is None:
            return None
        return self.app.project.by_id.get(it.data(Qt.UserRole))

    def _sel(self, *_):
        e = self.current_entry()
        on = e is not None
        for b in (self.b_diff, self.b_goto, self.b_revert):
            b.setEnabled(on)
        self.b_rerun.setEnabled(bool(on and e.kind == "llm"))
        if on:
            rev = self.app.project.is_reverted(e.id)
            self.b_revert.setText("Re-apply" if rev else "Roll back")

    def refresh(self, *_):
        if not self.isVisible():
            return
        p = self.app.project
        if p is None:
            return
        keep = self.current_entry()
        self.list.clear()
        cur = self.app.current_buffer()
        only = cur.rel if (cur is not None and self.scope.currentIndex() == 0) else None
        entries = [e for e in p.entries if (only is None or e.file == only)][-400:]
        for e in reversed(entries):
            it = QListWidgetItem()
            it.setData(Qt.UserRole, e.id)
            row = EntryRow(p, e, p.is_reverted(e.id))
            it.setSizeHint(row.sizeHint())
            self.list.addItem(it)
            self.list.setItemWidget(it, row)
            if keep is not None and keep.id == e.id:
                self.list.setCurrentItem(it)
        self._sel()

    def show_diff(self):
        e = self.current_entry()
        if e is None:
            return
        p = self.app.project
        before = text_before(p, e.id)
        color = theme.DIFF_INS_LLM if e.family == "llm" else theme.DIFF_INS_HUMAN
        note = p.describe(e.id).replace("\n", " — ")
        DiffDialog(self, f"Change #{e.id} in {e.file}", diff_html(before, e.op, color), note).exec()

    def goto(self):
        e = self.current_entry()
        if e is not None:
            self.app.goto_entry(e)

    def revert(self):
        e = self.current_entry()
        if e is not None:
            self.app.rollback(e.id)

    def rerun(self):
        e = self.current_entry()
        if e is not None:
            self.app.rerun(e.id)
