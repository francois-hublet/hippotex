"""Editor panel: file switcher, editor, history drawer, mode line, minibuffer."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QSplitter, QToolButton,
                               QVBoxLayout, QWidget)

from . import theme
from .editor import EmacsEditor
from .historypanel import HistoryPanel
from .minibuffer import Minibuffer

PROV_MODES = ["off", "LLM", "all"]


class EditorPanel(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        bar = QWidget()
        bar.setObjectName("panelbar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 4, 6, 4)
        bl.setSpacing(2)
        t = QLabel("SOURCE")
        t.setObjectName("paneltitle")
        bl.addWidget(t)
        bl.addSpacing(8)
        self.files = QComboBox()
        self.files.setMinimumWidth(140)
        self.files.activated.connect(lambda _i: self.app.open_file(self.files.currentData()))
        bl.addWidget(self.files)
        bl.addStretch()
        self.b_rewrite = QToolButton(text="✦ Rewrite")
        self.b_rewrite.setToolTip("Ask the LLM to rewrite the selection — or the whole file (C-c C-r)")
        self.b_rewrite.clicked.connect(lambda: self.app.rewrite_prompt(self.editor, whole=False))
        bl.addWidget(self.b_rewrite)
        self.b_prov = QToolButton()
        self.b_prov.setToolTip("Provenance colouring: LLM-written text / everything / off (C-c C-p)")
        self.b_prov.clicked.connect(self.cycle_prov_mode)
        bl.addWidget(self.b_prov)
        self.b_hist = QToolButton(text="History")
        self.b_hist.setCheckable(True)
        self.b_hist.setToolTip("Every change, by you or an LLM — diff, roll back, re-run (C-c C-h)")
        self.b_hist.toggled.connect(self.set_history_visible)
        bl.addWidget(self.b_hist)
        lay.addWidget(bar)

        self.split = QSplitter(Qt.Horizontal)
        self.editor = EmacsEditor(self)
        self.split.addWidget(self.editor)
        self.history = HistoryPanel(app)
        self.history.closed.connect(lambda: self.b_hist.setChecked(False))
        self.history.hide()
        self.split.addWidget(self.history)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 1)
        lay.addWidget(self.split, 1)

        ml = QWidget()
        ml.setObjectName("modeline")
        mll = QHBoxLayout(ml)
        mll.setContentsMargins(10, 3, 10, 3)
        self.mode_left = QLabel()
        self.mode_left.setObjectName("modeline")
        self.mode_left.setFont(theme.mono_font(9))
        self.mode_right = QLabel()
        self.mode_right.setObjectName("modedim")
        self.mode_right.setFont(theme.mono_font(9))
        self.mode_ai = QLabel()
        self.mode_ai.setObjectName("modedim")
        self.mode_ai.setFont(theme.mono_font(9))
        self.mode_ai.setToolTip("Paragraphs that Binoculars finds AI-sounding (C-c C-a checks, "
                                "C-c } jumps)")
        mll.addWidget(self.mode_left)
        mll.addStretch()
        mll.addWidget(self.mode_ai)
        mll.addSpacing(14)
        mll.addWidget(self.mode_right)
        lay.addWidget(ml)
        self.minibuffer = Minibuffer(self)
        lay.addWidget(self.minibuffer)

        self.prov_mode = 1
        self._stats_timer = QTimer(self, singleShot=True, interval=400, timeout=self._update_stats)
        self._update_prov_button()

    # -- used by the editor --------------------------------------------------
    def message(self, text, timeout=4000):
        self.minibuffer.message(text, timeout)

    def focused(self):
        pass

    def save_buffer(self):
        b = self.app.current_buffer()
        if b is None:
            return
        self.app.project.flush(b.doc)
        if b.save(self.app.terminal.agent_name):
            self.message(f"Wrote {b.doc.path}")
        else:
            self.message("(No changes need to be saved)")
        self.app.compile()

    def save_all(self):
        n = self.app.save_all()
        self.message(f"Saved {n} buffer{'s' if n != 1 else ''}" if n else "(No files need saving)")

    def find_file(self):
        p = self.app.project
        files = sorted(p.docs) if p else []
        self.minibuffer.read("Find file: ", lambda s: s and self.app.open_file(s.strip(), create=True),
                             completions=files, history="files")

    def switch_buffer(self):
        names = [b.rel for b in self.app.buffer_order()]
        others = [r for r in sorted(self.app.project.docs) if r not in names]
        default = names[1] if len(names) > 1 else (names[0] if names else "")
        self.minibuffer.read(f"Switch to buffer (default {default}): ",
                             lambda s: self.app.open_file(s.strip() or default, create=True),
                             completions=names + others, history="buffers")

    def kill_buffer(self):
        b = self.app.current_buffer()
        if b is not None:
            self.app.close_buffer(b)

    def toggle_history(self):
        self.b_hist.setChecked(not self.b_hist.isChecked())

    def set_history_visible(self, on):
        self.history.setVisible(on)
        if on:
            w = self.split.width()
            self.split.setSizes([int(w * 0.62), int(w * 0.38)])
            self.history.refresh()

    def cycle_prov_mode(self):
        self.set_prov_mode((self.prov_mode + 1) % 3 if self.prov_mode != 2 else 0)

    def set_prov_mode(self, m):
        self.prov_mode = m
        for b in self.app.buffers.values():
            b.set_prov_mode(m)
        self.editor.gutter.update()
        self._update_prov_button()
        self.message(f"Provenance view: {['off', 'LLM-written text', 'LLM + human edits'][m]}")

    def _update_prov_button(self):
        self.b_prov.setText(f"◐ {PROV_MODES[self.prov_mode]}")

    # -- buffers list & mode line --------------------------------------------
    def refresh_files(self):
        p = self.app.project
        cur = self.app.current_buffer()
        self.files.blockSignals(True)
        self.files.clear()
        if p:
            for rel in sorted(p.docs):
                self.files.addItem(rel, rel)
            if cur is not None:
                self.files.setCurrentIndex(self.files.findData(cur.rel))
        self.files.blockSignals(False)

    def update_modeline(self):
        b = self.app.current_buffer()
        if b is None:
            self.mode_left.setText("")
            return
        c = self.editor.textCursor()
        dirty = "●" if b.is_dirty() else "–"
        jobs = self.app.jobs_for(b)
        busy = f"   ✦ rewriting ({jobs})" if jobs else ""
        self.mode_left.setText(f"{dirty} {b.rel}   L{c.blockNumber() + 1}:{c.positionInBlock()}"
                               f"   ({b.lang}){busy}")
        self._stats_timer.start()
        self.update_ai()

    def update_ai(self):
        app = self.app
        b = app.current_buffer()
        d = app.detector
        if b is None or d is None or not app.ai_on:
            self.mode_ai.setText("")
            return
        col = theme.AI
        if d.state == "error":
            self.mode_ai.setText(f'<span style="color:{theme.ERR}">≈ Binoculars ✕</span>')
            return
        if d.state == "loading":
            self.mode_ai.setText(f'<span style="color:{col}">≈</span> loading model…')
            return
        marks = app.ai_marks(b)
        flagged = sum(1 for m in marks if m[3])
        scored = sum(1 for m in marks if m[2] is not None)
        busy = f" · scoring {d.remaining()}…" if d.busy() else ""
        if not scored and not busy:
            self.mode_ai.setText(f'<span style="color:{col}">≈</span> not checked')
        else:
            self.mode_ai.setText(f'<span style="color:{col}">≈</span> AI-sounding '
                                 f'{flagged}/{scored}¶{busy}')

    def _update_stats(self):
        b = self.app.current_buffer()
        if b is None:
            return
        s = b.doc.shares()

        def pct(x):
            return "<1%" if 0 < x < 0.01 else f"{x:.0%}"

        human = s.get("human", 0)
        llm = s.get("llm", 0)
        orig = s.get("neutral", 0)
        self.mode_right.setText(
            f'<span style="color:{theme.PROV["human"].name()}">■</span> you {pct(human)}  '
            f'<span style="color:{theme.PROV["llm"].name()}">■</span> LLM {pct(llm)}  '
            f'<span style="color:{theme.NEUTRAL}">■</span> original {pct(orig)}')
