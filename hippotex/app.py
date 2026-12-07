"""hippotex main window."""
import os
import re
import sys
import time

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtSvgWidgets import QSvgWidget
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QMenu,
                               QMainWindow, QMessageBox, QPushButton, QSpinBox, QSplitter,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import config, theme
from .buffer import Buffer
from .editorpanel import EditorPanel
from .history import META_DIR, Project, read_text
from .historypanel import DiffDialog, diff_html
from .llm import RewriteJob, build_prompt, clean_output, fit_insertion
from .pdfpanel import PdfPanel
from .session import Session
from . import aidetect, overleaf
from .terminal import TerminalPanel

TEMPLATE = r"""\documentclass[11pt]{article}
\usepackage[T1]{fontenc}
\usepackage{amsmath}

\title{A Hippo's Guide to Writing}
\author{You}

\begin{document}
\maketitle

\section{Introduction}
Write here. Select a passage and press \texttt{C-c C-r} to have an LLM rewrite it;
every change is logged and can be rolled back from the History panel.

\end{document}
"""


def find_root(path):
    """Project root: nearest ancestor with a .hippotex dir, else the file's dir."""
    d = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
    probe = d
    for _ in range(4):
        if os.path.isdir(os.path.join(probe, META_DIR)):
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return d


class SettingsDialog(QDialog):
    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.setWindowTitle("hippotex settings")
        self.cfg = cfg
        lay = QFormLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        self.rewrite = QComboBox()
        self.rewrite.setEditable(True)
        self.rewrite.addItems(cfg["rewrite_presets"])
        self.rewrite.setCurrentText(cfg["rewrite_command"])
        self.rewrite.setMinimumWidth(460)
        lay.addRow("Rewrite command", self.rewrite)
        hint = QLabel("Receives the prompt on stdin and must print the new text on stdout.")
        hint.setStyleSheet(f"color:{theme.MUTED};font-size:11px")
        lay.addRow("", hint)
        self.term = QComboBox()
        self.term.setEditable(True)
        self.term.addItems(cfg["terminal_presets"])
        self.term.setCurrentText(cfg["terminal_command"])
        lay.addRow("Agent terminal", self.term)
        self.auto = QCheckBox("Compile automatically while typing")
        self.auto.setChecked(cfg["autocompile"])
        lay.addRow("", self.auto)
        self.delay = QSpinBox()
        self.delay.setRange(300, 10000)
        self.delay.setSingleStep(100)
        self.delay.setSuffix(" ms")
        self.delay.setValue(cfg["autocompile_delay_ms"])
        lay.addRow("Idle delay", self.delay)
        self.theme = QComboBox()
        self.theme.addItems(["auto", "light", "dark"])
        self.theme.setCurrentText(cfg.get("theme", "auto"))
        lay.addRow("Theme (restart)", self.theme)
        self.sess = QCheckBox("Keep persistent Claude sessions with the change log as context")
        self.sess.setChecked(cfg.get("llm_session", True))
        lay.addRow("", self.sess)
        self.font = QSpinBox()
        self.font.setRange(7, 24)
        self.font.setValue(cfg["font_size"])
        lay.addRow("Editor font size", self.font)
        self.ai = QCheckBox("Mark AI-sounding paragraphs (Binoculars), re-checking as you edit")
        self.ai.setChecked(cfg.get("ai_detect", False))
        lay.addRow("AI detection", self.ai)
        self.ai_models = QComboBox()
        self.ai_models.setEditable(True)
        for k, (_o, _p, _d, note) in aidetect.PRESETS.items():
            self.ai_models.addItem(k)
            self.ai_models.setItemData(self.ai_models.count() - 1, note, Qt.ToolTipRole)
        self.ai_models.setCurrentText(cfg.get("ai_detect_models", "qwen2.5-0.5b"))
        self.ai_models.setToolTip("A preset, or 'observer|performer' Hugging Face ids sharing a "
                                  "tokenizer")
        lay.addRow("Model pair", self.ai_models)
        self.ai_th = QComboBox()
        self.ai_th.setEditable(True)
        self.ai_th.addItems(["accuracy", "low-fpr"])
        self.ai_th.setCurrentText(str(cfg.get("ai_detect_threshold", "accuracy")))
        self.ai_th.setToolTip("accuracy = 0.90, low-fpr = 0.85 (fewer false alarms), "
                              "or a number. Scores below it are marked.")
        lay.addRow("Threshold", self.ai_th)
        ok = aidetect.available()
        hint = QLabel("Runs locally in a background process. " + (
            "torch + transformers found." if ok else
            "Needs torch + transformers: run ./install.sh --ai-detect."))
        hint.setStyleSheet(f"color:{theme.OK if ok else theme.WARN};font-size:11px")
        lay.addRow("", hint)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def apply(self):
        c = self.cfg
        c["rewrite_command"] = self.rewrite.currentText().strip()
        c["terminal_command"] = self.term.currentText().strip()
        c["autocompile"] = self.auto.isChecked()
        c["autocompile_delay_ms"] = self.delay.value()
        c["font_size"] = self.font.value()
        c["theme"] = self.theme.currentText()
        c["llm_session"] = self.sess.isChecked()
        c["ai_detect"] = self.ai.isChecked()
        c["ai_detect_models"] = self.ai_models.currentText().strip() or "qwen2.5-0.5b"
        th = self.ai_th.currentText().strip()
        try:
            th = th if th in aidetect.THRESHOLDS else str(float(th))
        except ValueError:
            th = "accuracy"
        c["ai_detect_threshold"] = th


class Welcome(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        lay.addStretch(2)
        logo = QSvgWidget(theme.LOGO)
        logo.setFixedSize(QSize(132, 132))
        lay.addWidget(logo, 0, Qt.AlignHCenter)
        name = QLabel("hippotex")
        name.setStyleSheet("font-size:30px;font-weight:600;letter-spacing:1px")
        lay.addWidget(name, 0, Qt.AlignHCenter)
        tag = QLabel("LaTeX with an LLM, and a memory of who wrote what.")
        tag.setStyleSheet(f"color:{theme.MUTED};font-size:13px")
        lay.addWidget(tag, 0, Qt.AlignHCenter)
        lay.addSpacing(22)
        row = QHBoxLayout()
        row.addStretch()
        for label, fn in (("Open file…", win.choose_file), ("Open folder…", win.choose_folder),
                          ("New project…", win.new_project)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        lay.addSpacing(16)
        self.recent = QListWidget()
        self.recent.setFixedWidth(460)
        self.recent.setMaximumHeight(160)
        self.recent.itemActivated.connect(lambda it: win.open_path(it.text()))
        self.recent.itemClicked.connect(lambda it: win.open_path(it.text()))
        lay.addWidget(self.recent, 0, Qt.AlignHCenter)
        lay.addStretch(3)

    def set_recent(self, paths):
        self.recent.clear()
        self.recent.addItems([p for p in paths if os.path.exists(p)][:8])
        self.recent.setVisible(self.recent.count() > 0)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = config.load()
        self.project = None
        self.buffers: dict[str, Buffer] = {}
        self.order: list[str] = []     # most recently used first
        self.jobs = []
        self._mtimes = {}
        self.setWindowTitle("hippotex")
        self.setWindowIcon(theme.logo_icon())
        self.resize(1600, 960)

        root = QWidget()
        root.setObjectName("root")
        rl = QVBoxLayout(root)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self._header())
        self.stack = QStackedWidget()
        self.welcome = Welcome(self)
        self.stack.addWidget(self.welcome)
        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.editor_panel = EditorPanel(self)
        self.pdf = PdfPanel(self)
        self.terminal = TerminalPanel(self)
        for w in (self.editor_panel, self.pdf, self.terminal):
            self.split.addWidget(w)
        self.split.setSizes([640, 520, 440])
        self.stack.addWidget(self.split)
        rl.addWidget(self.stack, 1)
        self.setCentralWidget(root)
        self.terminal.set_commands(self.cfg["terminal_presets"], self.cfg["terminal_command"])
        self.pdf.auto.setChecked(self.cfg["autocompile"])
        self.pdf.jump_to_source.connect(self.jump_to_source)
        self.pdf.status.connect(self.message)

        self.compile_timer = QTimer(self, singleShot=True, timeout=self._idle_save_compile)
        self.poll_timer = QTimer(self, interval=1000, timeout=self._poll_disk)
        self.flush_timer = QTimer(self, interval=4000, timeout=self._flush_idle)
        self.context_timer = QTimer(self, singleShot=True, interval=800, timeout=self._write_context)
        self.session = None
        self.overleaf = None
        self.detector = None
        self.ai_on = False          # show Binoculars marks
        self._ai_marks = {}         # rel -> (revision, version, marks)
        self._ai_report = None      # rel of a manual check waiting for its summary
        self.ai_timer = QTimer(self, singleShot=True, interval=5000, timeout=self._ai_auto)
        self.syncing = False
        self.ol_timer = QTimer(self, timeout=self._overleaf_tick)
        self.ol_label_timer = QTimer(self, interval=30000, timeout=self._overleaf_label)
        self._ol_state = ("idle", "")
        self.hist_timer = QTimer(self, singleShot=True, interval=150,
                                 timeout=lambda: self.editor_panel.history.refresh())

        for key, fn in (("Ctrl+1", lambda: self.editor.setFocus()),
                        ("Ctrl+2", lambda: self.pdf.view.setFocus()),
                        ("Ctrl+3", lambda: self.terminal.view.setFocus()),
                        ("Ctrl+Return", lambda: self.compile(force=True))):
            QShortcut(QKeySequence(key), self, activated=fn, context=Qt.ApplicationShortcut)
        self.welcome.set_recent(self.cfg.get("recent", []))

    @property
    def editor(self):
        return self.editor_panel.editor

    def _header(self):
        h = QWidget()
        h.setObjectName("header")
        lay = QHBoxLayout(h)
        lay.setContentsMargins(12, 6, 10, 6)
        lay.setSpacing(8)
        logo = QSvgWidget(theme.LOGO)
        logo.setFixedSize(26, 26)
        lay.addWidget(logo)
        brand = QLabel("hippotex")
        brand.setObjectName("brand")
        lay.addWidget(brand)
        self.project_label = QLabel("")
        self.project_label.setObjectName("project")
        lay.addSpacing(6)
        lay.addWidget(self.project_label)
        lay.addStretch()
        self.legend = QLabel(
            f'<span style="color:{theme.PROV["human"].name()}">■</span> you &nbsp; '
            f'<span style="color:{theme.PROV["llm"].name()}">■</span> LLM / agent')
        self.legend.setObjectName("project")
        lay.addWidget(self.legend)
        lay.addSpacing(10)
        self.ol_button = QToolButton(text="Overleaf")
        self.ol_button.setPopupMode(QToolButton.InstantPopup)
        self.ol_button.setToolTip("This project is an Overleaf git clone: hippotex syncs it")
        self.ol_button.hide()
        lay.addWidget(self.ol_button)
        for label, fn, tip in (("Open", self.choose_file, "Open a .tex file"),
                               ("Settings", self.settings, "LLM command, agent, compilation")):
            b = QToolButton(text=label)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            lay.addWidget(b)
        return h

    def message(self, text, timeout=4000):
        self.editor_panel.message(text, timeout)

    # -- opening -----------------------------------------------------------------
    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open", os.getcwd(),
                                              "TeX files (*.tex *.bib *.sty *.cls);;All files (*)")
        if path:
            self.open_path(path)

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Open project folder", os.getcwd())
        if path:
            self.open_path(path)

    def new_project(self):
        path = QFileDialog.getExistingDirectory(self, "Choose an (empty) folder for the new project",
                                                os.getcwd())
        if not path:
            return
        main = os.path.join(path, "main.tex")
        if not os.path.exists(main):
            with open(main, "w", encoding="utf-8") as f:
                f.write(TEMPLATE)
        self.open_path(main)

    def open_path(self, path):
        path = os.path.abspath(path)
        if not os.path.exists(path):
            return
        if self.project is not None:
            if os.path.isfile(path) and path.startswith(self.project.root + os.sep):
                return self.open_file(os.path.relpath(path, self.project.root))
            QMessageBox.information(self, "hippotex",
                                    "Another project is open; start a new hippotex window for it.")
            return
        root = find_root(path)
        self.project = Project(root)
        self.project.listeners.append(self._project_event)
        self.detector = aidetect.Detector(root, self.cfg)
        self.detector.scored.connect(self._ai_scored)
        self.detector.status.connect(self._ai_status)
        self.detector.idle.connect(self._ai_idle)
        self.ai_on = bool(self.cfg.get("ai_detect"))
        self.project_label.setText(root.replace(os.path.expanduser("~"), "~"))
        main = self._find_main(path)
        recent = [path] + [p for p in self.cfg.get("recent", []) if p != path]
        self.cfg["recent"] = recent[:10]
        config.save(self.cfg)
        self.stack.setCurrentWidget(self.split)
        self.pdf.set_project(root, main)
        first = os.path.relpath(path, root) if os.path.isfile(path) else main
        if first:
            self.open_file(first)
        self.editor_panel.refresh_files()
        self.session = Session(self.project)
        self._write_context()
        self.terminal.start(root, self.session)
        self.editor.setFocus()
        for rel, d in self.project.docs.items():
            self._mtimes[rel] = self._mtime(rel)
        self.poll_timer.start()
        self.flush_timer.start()
        if main:
            QTimer.singleShot(300, lambda: self.compile(force=True))
        QTimer.singleShot(200, self._overleaf_detect)
        self.message("Welcome to hippotex — C-c C-r rewrites the region, C-c C-h shows history, "
                     "M-x lists every command.", 10000)

    def _find_main(self, path):
        p = self.project
        cand = []
        if os.path.isfile(path) and path.endswith(".tex"):
            text = read_text(path)
            m = re.search(r"%\s*!T[eE]X\s+root\s*=\s*(\S+)", text[:2000])
            if m:
                tgt = os.path.normpath(os.path.join(os.path.dirname(path), m.group(1)))
                return os.path.relpath(tgt, p.root)
            if "\\documentclass" in text:
                return os.path.relpath(path, p.root)
        for rel, d in sorted(p.docs.items()):
            if rel.endswith(".tex") and "\\documentclass" in d.text:
                cand.append(rel)
        cand.sort(key=lambda r: (os.path.basename(r) != "main.tex", r.count(os.sep), r))
        return cand[0] if cand else None

    def open_file(self, rel, create=False):
        if not rel or self.project is None:
            return None
        if os.path.isabs(rel):
            rel = os.path.relpath(rel, self.project.root)
        rel = os.path.normpath(rel)
        path = os.path.join(self.project.root, rel)
        if rel not in self.buffers:
            if rel not in self.project.docs:
                if not os.path.exists(path):
                    if not create:
                        return None
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    open(path, "w").close()
                if not self.project.is_tracked(rel):
                    self.message(f"{rel}: hippotex only tracks text files ({', '.join(sorted(['.tex', '.bib', '.sty', '.cls', '.txt', '.md']))})")
                    return None
            doc = self.project.ensure_doc(rel)
            buf = Buffer(self.project, doc, self.cfg["font_size"])
            buf.set_prov_mode(self.editor_panel.prov_mode)
            buf.changed.connect(lambda b=buf: self._buffer_changed(b))
            self.buffers[rel] = buf
            self.editor_panel.refresh_files()
        buf = self.buffers[rel]
        if rel in self.order:
            self.order.remove(rel)
        self.order.insert(0, rel)
        if self.editor.buffer is not buf:
            self.editor.set_buffer(buf)
            self.editor_panel.refresh_files()
            self.editor_panel.update_modeline()
            self.hist_timer.start()
            if self.ai_on and self.cfg.get("ai_detect"):
                self.ai_timer.start(800)
        return buf

    def close_buffer(self, buf):
        self.project.flush(buf.doc)
        buf.save(self.terminal.agent_name)
        if len(self.buffers) == 1:
            self.message("Not killing the last buffer")
            return
        del self.buffers[buf.rel]
        self.order.remove(buf.rel)
        buf.close()
        self.open_file(self.order[0])

    def current_buffer(self):
        return self.editor.buffer

    def buffer_order(self):
        return [self.buffers[r] for r in self.order if r in self.buffers]

    # -- saving / compiling ---------------------------------------------------
    def _buffer_changed(self, buf):
        if buf is self.current_buffer():
            self.editor_panel.update_modeline()
        self.compile_timer.start(self.cfg["autocompile_delay_ms"])

    def save_all(self, force=False):
        if self.syncing and not force:
            return 0      # git is rewriting files right now
        n = 0
        for b in self.buffers.values():
            if b.save(self.terminal.agent_name):
                n += 1
            self._mtimes[b.rel] = self._mtime(b.rel)
        self.editor_panel.update_modeline()
        return n

    def _idle_save_compile(self):
        self.save_all()
        self.compile()

    def compile(self, force=False):
        if self.project is None:
            return
        self.save_all()
        self.pdf.compile(force=force)

    def forward_search(self):
        b = self.current_buffer()
        if b is None:
            return
        self.save_all()
        c = self.editor.textCursor()
        if not self.pdf.forward_search(b.doc.path, c.blockNumber() + 1, c.positionInBlock()):
            self.message("SyncTeX: no PDF location for this line (compile first?)")

    def jump_to_source(self, path, line):
        if self.project is None:
            return
        path = os.path.normpath(path)
        if not path.startswith(self.project.root):
            return
        buf = self.open_file(os.path.relpath(path, self.project.root))
        if buf is None:
            return
        block = buf.qdoc.findBlockByNumber(max(0, line - 1))
        c = self.editor.textCursor()
        c.setPosition(block.position())
        self.editor.setTextCursor(c)
        self.editor.centerCursor()
        self.editor.flash_range(block.position(), block.position() + max(0, block.length() - 1))
        self.editor.setFocus()

    # -- watching the disk (changes by the agent in the terminal) --------------
    def _mtime(self, rel):
        try:
            return os.stat(os.path.join(self.project.root, rel)).st_mtime_ns
        except OSError:
            return None

    def _poll_disk(self):
        p = self.project
        if p is None or self.syncing:
            return
        for rel in list(p.docs):
            m = self._mtime(rel)
            if m is None or m == self._mtimes.get(rel):
                continue
            self._mtimes[rel] = m
            doc = p.docs[rel]
            try:
                disk = read_text(doc.path)
            except OSError:
                continue
            if doc.disk_text is not None and disk != doc.disk_text:
                e = p.sync_disk(rel, disk, kind="agent", author=self.terminal.agent_name)
                if e is not None:
                    self.message(f"✦ {self.terminal.agent_name} changed {rel} (#{e.id}) — logged; "
                                 f"roll back from History", 8000)
                    buf = self.buffers.get(rel)
                    if buf is not None and buf is self.current_buffer():
                        rng = e.op.changed_range()
                        if rng:
                            self.editor.flash_range(buf.py_to_qt(rng[0]), buf.py_to_qt(rng[1]))
                    self.compile()
        # new files created by the agent
        if not hasattr(self, "_scan_tick"):
            self._scan_tick = 0
        self._scan_tick += 1
        if self._scan_tick % 3 == 0:
            new = [r for r in p.scan_files() if r not in p.docs]
            for rel in new:
                p.ensure_doc(rel, new_kind="agent", author=self.terminal.agent_name)
                self._mtimes[rel] = self._mtime(rel)
            if new:
                self.editor_panel.refresh_files()
                self.message(f"✦ New file{'s' if len(new) > 1 else ''}: {', '.join(new)}", 6000)

    def _flush_idle(self):
        if self.project is not None:
            self.project.flush_idle()

    def _project_event(self, ev, payload):
        if ev == "entry":
            self.hist_timer.start()
            if self.ai_on and self.cfg.get("ai_detect"):
                self.ai_timer.start()
            self.context_timer.start()
            self.editor_panel.update_modeline()

    def _write_context(self):
        if self.session is not None:
            try:
                self.session.write_context_file()
            except OSError:
                pass

    def new_sessions(self):
        if self.session is None:
            return
        self.session.new_rewrite_session()
        self.terminal.new_session()
        self.message("Started fresh LLM sessions (rewrite + agent); the change log is kept")

    # -- LLM rewriting -----------------------------------------------------------
    def jobs_for(self, buf):
        return sum(1 for j in self.jobs if j.data.get("buffer") is buf)

    def rewrite_prompt(self, editor, whole=False, initial="", replaces=None, region=None,
                       insert=False):
        """whole: rewrite the file; otherwise rewrite the region, and without a
        region either insert at point (insert=True) or rewrite the file."""
        buf = editor.buffer
        if buf is None:
            return
        if region is None:
            region = None if whole else editor.region()
        if not whole and insert and (region is None or region[0] == region[1]):
            p = editor.point()
            region = (p, p)
            line = buf.doc.text.count("\n", 0, p) + 1
            prompt = f"✦ Insert at line {line}: "
        elif region is None or region[0] == region[1]:
            region = (0, len(buf.doc.text))
            prompt = f"✦ Rewrite WHOLE {buf.name}: "
        else:
            n = buf.doc.text.count("\n", region[0], region[1]) + 1
            prompt = f"✦ Rewrite region ({n} line{'s' if n > 1 else ''}): "
        if self._session_on() and self.session.rewrite_argv(self.cfg["rewrite_command"])[1]:
            prompt = prompt[:-2] + f" · turn {self.session.turns + 1}: "
        self.editor_panel.minibuffer.read(
            prompt, lambda instr: instr.strip() and self.start_rewrite(buf, region, instr, replaces),
            initial=initial, history="rewrite")

    def start_rewrite(self, buf, region, instruction, replaces=None):
        doc = buf.doc
        self.project.flush(doc)
        s, e = region
        text = doc.text
        cur = self.editor.textCursor()
        cur.setPosition(buf.py_to_qt(s))
        cur.setPosition(buf.py_to_qt(e), cur.MoveMode.KeepAnchor)
        data = {"buffer": buf, "version": doc.version, "text": text, "start": s, "end": e,
                "instruction": instruction, "cursor": cur, "replaces": replaces,
                "scope": "insert" if s == e and text else
                         ("document" if (s == 0 and e == len(text)) else "selection")}
        self.editor.job_cursors.append(cur)
        self.editor.deactivate()
        self.editor.refresh_extra()
        self.jobs.append(self._make_job(data))
        self._pump_jobs()
        self.editor_panel.update_modeline()

    def _make_job(self, data):
        job = RewriteJob(self.cfg["rewrite_command"], self.project.root, "", self)
        job.data = data
        job.done.connect(self._rewrite_done)
        return job

    def _session_on(self):
        return self.session is not None and self.cfg.get("llm_session", True)

    def _pump_jobs(self):
        """Start queued rewrites.  Turns of the persistent session run one at a
        time (one conversation = one writer); stateless commands run in parallel."""
        for job in self.jobs:
            if job.data.get("started"):
                if job.data.get("in_session"):
                    return
                continue
            d = job.data
            in_session = resumed = False
            if self._session_on():
                argv, in_session, resumed = self.session.rewrite_argv(job.command)
                job.argv = argv
            d["in_session"] = in_session
            d["resumed"] = resumed
            context = self.session.rewrite_context() if self._session_on() else ""
            d["cursor_at"] = len(self.project.entries)
            job.prompt = build_prompt(d["text"], d["start"], d["end"], d["instruction"],
                                      d["buffer"].doc.rel, context=context, in_session=resumed,
                                      insert=d["scope"] == "insert")
            d["started"] = True
            job.start()
            turn = f" (session turn {self.session.turns + 1})" if in_session else ""
            self.message(f"✦ {job.author} is rewriting{turn}… you can keep editing", 0)
            if in_session:
                return

    def _rewrite_done(self, job):
        d = job.data
        buf = d["buffer"]
        if job in self.jobs:
            self.jobs.remove(job)
        if not job.ok and d.get("resumed") and not d.get("retried") and job.error != "cancelled":
            # the saved conversation is gone (deleted, other machine…): start a new one
            self.session.new_rewrite_session()
            d.update(retried=True, started=False)
            self.jobs.insert(0, self._make_job(d))
            self._pump_jobs()
            return
        if d["cursor"] in self.editor.job_cursors:
            self.editor.job_cursors.remove(d["cursor"])
        self.editor.refresh_extra()
        self.editor_panel.update_modeline()
        QTimer.singleShot(0, self._pump_jobs)
        if not job.ok:
            self.message(f"✦ Rewrite failed: {job.error[:300]}", 12000)
            return
        if d.get("in_session"):
            self.session.rewrite_succeeded(d["cursor_at"])
        if buf.rel not in self.buffers:
            return
        old = d["text"][d["start"]:d["end"]]
        new = clean_output(job.output, old)
        if d["scope"] == "insert":
            new = fit_insertion(job.output, d["text"], d["start"])
        if new == old:
            self.message("✦ The LLM left the passage unchanged")
            return
        doc = buf.doc
        self.project.flush(doc)
        eid = self.project.alloc_id()
        op, conflict = self.project.rewrite_op(doc, d["version"], d["text"], d["start"], d["end"],
                                               new, eid)
        if conflict:
            r = QMessageBox.question(
                self, "hippotex",
                "The passage was edited while the LLM was working.\n"
                "Merge the LLM's rewrite with your edits anyway?")
            if r != QMessageBox.Yes:
                self.message("✦ Rewrite discarded")
                return
        meta = {"prompt": d["instruction"], "scope": d["scope"], "command": job.command}
        if d.get("in_session"):
            meta["session"] = self.session.data["rewrite_id"]
            meta["turn"] = self.session.turns
        if d["replaces"]:
            meta["replaces"] = d["replaces"]
        entry = self.project.apply_change(doc, op, "llm", job.author, meta, eid=eid)
        if d.get("in_session"):
            # the model has seen its own result; do not report it back next turn
            self.session.data["rewrite_cursor"] = len(self.project.entries)
            self.session.save()
        rng = op.changed_range()
        if rng and buf is self.current_buffer():
            self.editor.flash_range(buf.py_to_qt(rng[0]), buf.py_to_qt(rng[1]))
        ins, dele = op.stats()
        self.message(f"✦ Applied rewrite #{entry.id} (+{ins} −{dele}) — C-c C-u or History to roll back",
                     10000)
        self.compile_timer.start(self.cfg["autocompile_delay_ms"])

    # -- rollbacks ---------------------------------------------------------------
    def rollback(self, eid):
        p = self.project
        e = p.by_id.get(eid)
        if e is None:
            return
        if p.is_reverted(eid):
            # re-apply = roll back the active rollback
            for r in reversed(p.entries):
                if r.kind == "revert" and r.meta.get("target") == eid and not p.is_reverted(r.id):
                    return self.rollback(r.id)
            return
        op, overlap, doc = p.revert_preview(eid)
        if op.is_noop():
            self.message(f"#{eid} has no effect any more (its text is gone)")
            return
        note = "Text in lavender comes back; struck-through text goes away."
        if overlap:
            note = (f"⚠ {overlap} character(s) of this change were modified later; those later "
                    f"edits are kept. ") + note
        dlg = DiffDialog(self, f"Roll back #{eid} in {e.file}?", diff_html(doc.text, op), note,
                         ok_label="Roll back")
        if dlg.exec() != QDialog.Accepted:
            return
        buf = self.open_file(e.file)
        rid = p.revert(eid, op=op)
        if rid is not None:
            rng = p.by_id[rid].op.changed_range()
            if rng and buf is not None:
                self.editor.flash_range(buf.py_to_qt(rng[0]), buf.py_to_qt(rng[1]))
            self.message(f"Rolled back #{eid} (as #{rid})")
        self.compile_timer.start(self.cfg["autocompile_delay_ms"])

    def rollback_last_llm(self, buf):
        p = self.project
        for e in reversed(p.entries):
            if e.file == buf.rel and e.kind == "llm" and not p.is_reverted(e.id):
                return self.rollback(e.id)
        self.message("No active LLM change in this file")

    def rerun(self, eid):
        p = self.project
        e = p.by_id.get(eid)
        if e is None or e.kind != "llm":
            return
        if p.is_reverted(eid):
            self.message("This rewrite was rolled back; re-apply it first, or select text and C-c C-r")
            return
        buf = self.open_file(e.file)

        def go(instr):
            if not instr.strip():
                return
            rid = p.revert(eid)
            if rid is None:
                return
            if e.meta.get("scope") == "document":
                region = (0, len(buf.doc.text))
            else:
                rng = p.by_id[rid].op.changed_range()
                region = self._expand_to_lines(buf.doc.text, rng) if rng else (0, len(buf.doc.text))
            self.start_rewrite(buf, region, instr, replaces=eid)

        self.editor_panel.minibuffer.read(f"✦ Re-run #{eid} with: ", go,
                                          initial=e.meta.get("prompt", ""), history="rewrite")

    @staticmethod
    def _expand_to_lines(text, rng):
        s, e = rng
        s = text.rfind("\n", 0, s) + 1
        j = text.find("\n", max(s, e - 1 if e > s else e))
        return s, (len(text) if j < 0 else j)

    def goto_entry(self, e):
        buf = self.open_file(e.file)
        if buf is None:
            return
        spans = buf.doc.spans_of(e.id)
        if not spans:
            line = e.meta.get("line", 1)
            self.jump_to_source(buf.doc.path, line)
            self.message(f"#{e.id}: none of its text survives; showing where it happened")
            return
        s = spans[0][0]
        c = self.editor.textCursor()
        c.setPosition(buf.py_to_qt(s))
        self.editor.setTextCursor(c)
        self.editor.centerCursor()
        for a, b in spans:
            self.editor.flash_range(buf.py_to_qt(a), buf.py_to_qt(b))
        self.editor.setFocus()

    # -- misc --------------------------------------------------------------------
    def cycle_focus(self):
        order = [self.editor, self.pdf.view, self.terminal.view]
        fw = QApplication.focusWidget()
        i = next((k for k, w in enumerate(order) if w is fw or (fw and w.isAncestorOf(fw))), -1)
        order[(i + 1) % len(order)].setFocus()

    def settings(self):
        dlg = SettingsDialog(self, self.cfg)
        if dlg.exec() == QDialog.Accepted:
            old_term = self.cfg["terminal_command"]
            old_ai = (self.cfg.get("ai_detect"), self.cfg.get("ai_detect_models"),
                      self.cfg.get("ai_detect_threshold"))
            dlg.apply()
            config.save(self.cfg)
            new_ai = (self.cfg.get("ai_detect"), self.cfg.get("ai_detect_models"),
                      self.cfg.get("ai_detect_threshold"))
            if self.detector is not None and new_ai != old_ai:
                if new_ai[1] != old_ai[1] or not new_ai[0]:
                    self.detector.restart()
                self.ai_on = bool(new_ai[0])
                self._ai_marks.clear()
                if self.ai_on:
                    self.ai_check(self.current_buffer(), manual=False)
                self._ai_refresh()
            self.pdf.auto.setChecked(self.cfg["autocompile"])
            for b in self.buffers.values():
                b.qdoc.setDefaultFont(theme.mono_font(self.cfg["font_size"]))
            self.editor.setFont(theme.mono_font(self.cfg["font_size"]))
            if self.cfg["terminal_command"] != old_term and self.project is not None:
                self.terminal.set_commands(self.cfg["terminal_presets"], self.cfg["terminal_command"])

    # -- Overleaf ----------------------------------------------------------------
    def _overleaf_detect(self):
        info = overleaf.detect(self.project.root)
        if info is None:
            return
        self.overleaf = overleaf.OverleafSync(info, self.project.root)
        self.overleaf.done.connect(self._overleaf_done)
        self.overleaf.state.connect(self._overleaf_state)
        menu = QMenu(self)
        menu.addAction("Sync now", lambda: self.overleaf_sync(manual=True))
        self.ol_auto = QAction("Sync automatically", self, checkable=True)
        self.ol_auto.setChecked(self.overleaf.auto)
        self.ol_auto.toggled.connect(self._overleaf_set_auto)
        menu.addAction(self.ol_auto)
        menu.addSeparator()
        menu.addAction("Set Overleaf git token…", self.overleaf_token_dialog)
        menu.addAction("Open project on overleaf.com",
                       lambda: QDesktopServices.openUrl(QUrl(info["web"])))
        self.ol_button.setMenu(menu)
        self.ol_button.show()
        self.ol_timer.start(int(self.cfg.get("overleaf_interval_s", 120)) * 1000)
        self.ol_label_timer.start()
        self._overleaf_state("idle", "")
        if not self.overleaf.has_auth():
            self.message("Overleaf project detected — add your Overleaf git token to sync", 8000)
            if not self.overleaf_token_dialog():
                self._overleaf_state("auth", "no token")
                return
        if self.overleaf.auto:
            self.overleaf_sync()

    def overleaf_token_dialog(self):
        if self.overleaf is None:
            self.message("This project is not an Overleaf git clone")
            return False
        tok, ok = QInputDialog.getText(
            self, "Overleaf git token",
            "This folder is a clone of an Overleaf project. Paste an Overleaf git token\n"
            "(overleaf.com → Account settings → Git integration → Generate token).\n"
            "hippotex will then commit, pull and push automatically.\n\n"
            "The token is kept in your system keyring, never in the repository.",
            QLineEdit.Password)
        if not ok or not tok.strip():
            return False
        where = overleaf.set_token(tok)
        self.message("Overleaf token saved" + (" in the keyring" if where == "keyring"
                                               else " in ~/.config/hippotex (mode 600)"))
        self.overleaf_sync(manual=True)
        return True

    def _overleaf_set_auto(self, on):
        self.overleaf.settings["auto"] = on
        self.overleaf.save_settings()
        if on:
            self.overleaf.paused = False
            self.overleaf_sync()

    def _overleaf_tick(self):
        o = self.overleaf
        if o is not None and o.auto and not o.paused and o.has_auth():
            self.overleaf_sync()

    def _overleaf_commit_message(self):
        p = self.project
        cur = self.overleaf.settings.get("journal_cursor", 0)
        counts, prompts = {}, []
        for e in p.entries[cur:]:
            if e.kind in ("baseline", "overleaf"):
                continue
            counts[e.kind] = counts.get(e.kind, 0) + 1
            if e.kind == "llm" and e.meta.get("prompt"):
                prompts.append(e.meta["prompt"])
        names = {"human": ("edit", "by you"), "llm": ("LLM rewrite", ""),
                 "agent": ("agent change", ""), "revert": ("rollback", ""),
                 "external": ("external change", "")}
        parts = []
        for k, n in counts.items():
            noun, suffix = names.get(k, (k, ""))
            parts.append(f"{n} {noun}{'s' if n > 1 else ''}{' ' + suffix if suffix else ''}")
        msg = "hippotex: " + (", ".join(parts) if parts else "update")
        if prompts:
            msg += "\n\nLLM instructions:\n" + "\n".join(f"- {x}" for x in prompts[-10:])
        return msg

    def overleaf_sync(self, manual=False, strategy=None):
        o = self.overleaf
        if o is None or self.project is None:
            return
        if not o.has_auth():
            if manual:
                self.overleaf_token_dialog()
            return
        if o.running:
            return
        self.project.flush_all()
        self.save_all(force=True)
        self._ol_cursor = len(self.project.entries)
        self.syncing = True
        if not o.start(self._overleaf_commit_message(), strategy):
            self.syncing = False

    def _overleaf_done(self, res):
        o = self.overleaf
        self.syncing = False
        o.finished(res)
        if res.get("committed"):
            o.settings["journal_cursor"] = self._ol_cursor
            o.save_settings()
        changed = self._overleaf_apply_pulled(res)
        authors = ", ".join(res["authors"]) or "Overleaf"
        if changed:
            self.message(f"⤓ Pulled from Overleaf ({authors}): {', '.join(changed)}", 8000)
            self.compile()
        if res["markers"]:
            QMessageBox.warning(
                self, "Overleaf: resolve the conflicts",
                "The Overleaf changes are merged, but some passages were changed on both sides.\n"
                "They are marked in " + ", ".join(res["conflicts"]) + " with\n\n"
                "<<<<<<< HEAD   (yours)\n=======\n>>>>>>> (Overleaf)\n\n"
                "Edit them (C-s <<<<<<< finds them); the next sync completes the merge.")
        elif res["conflicts"]:
            self._overleaf_conflict(res)
        elif res["auth"]:
            self.message("Overleaf rejected the git token — set a new one from the Overleaf menu",
                         10000)
        elif res["error"] and not res["offline"]:
            self.message(f"Overleaf sync failed: {res['error'][:200]}", 10000)
        elif res["ok"] and (res["pushed"] or changed):
            if res["pushed"] and not changed:
                self.message("⤒ Pushed to Overleaf", 3000)

    def _overleaf_apply_pulled(self, res):
        """Log files that came from Overleaf as Overleaf entries; returns their names."""
        o = self.overleaf
        authors = ", ".join(res.get("authors") or []) or "Overleaf"
        changed = []
        top = o.info["top"]
        for f in res["pulled"]:
            path = os.path.normpath(os.path.join(top, f))
            if not path.startswith(self.project.root + os.sep):
                continue
            rel = os.path.relpath(path, self.project.root)
            if not self.project.is_tracked(rel) or not os.path.exists(path):
                continue
            if rel in self.project.docs:
                e = self.project.sync_disk(rel, read_text(path), kind="overleaf", author=authors)
            else:
                self.project.ensure_doc(rel, new_kind="overleaf", author=authors)
                e = True
                self.editor_panel.refresh_files()
            self._mtimes[rel] = self._mtime(rel)
            if e:
                changed.append(rel)
        return changed

    def _overleaf_conflict(self, res):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Overleaf: merge needed")
        who = ", ".join(res["authors"]) or "someone on Overleaf"
        box.setText(f"You and {who} changed the same passages in:\n  "
                    + "\n  ".join(res["conflicts"]))
        box.setInformativeText("Changes that do not overlap are merged in any case. "
                               "How should the overlapping passages be handled?")
        b_mark = box.addButton("Mark them, I'll resolve", QMessageBox.AcceptRole)
        b_ours = box.addButton("Keep mine", QMessageBox.AcceptRole)
        b_theirs = box.addButton("Take Overleaf's", QMessageBox.AcceptRole)
        box.addButton("Later", QMessageBox.RejectRole)
        box.setDefaultButton(b_mark)
        box.exec()
        choice = {b_mark: "markers", b_ours: "ours", b_theirs: "theirs"}.get(box.clickedButton())
        if choice:
            self.overleaf_sync(manual=True, strategy=choice)
        else:
            self.message("Overleaf sync paused until you sync manually (Overleaf ▸ Sync now)", 8000)

    def _overleaf_state(self, state, text):
        self._ol_state = (state, text)
        self._overleaf_label()

    def _overleaf_label(self):
        if self.overleaf is None:
            return
        state, text = self._ol_state
        icon = {"idle": "○", "syncing": "◌", "ok": "✓", "conflict": "⚠", "error": "✕",
                "offline": "⦸", "auth": "🔑"}.get(state, "○")
        col = {"ok": theme.OK, "conflict": theme.WARN, "error": theme.ERR, "auth": theme.WARN,
               "syncing": theme.ACCENT}.get(state, theme.MUTED)
        if state == "ok" and self.overleaf.last_ok:
            mins = int((time.time() - self.overleaf.last_ok) // 60)
            text = "synced just now" if mins < 1 else f"synced {mins} min ago"
        if self.overleaf.paused and state != "conflict":
            text += " (paused)"
        self.ol_button.setText(f"Overleaf {icon} {text}".strip())
        self.ol_button.setStyleSheet(f"color:{col}")

    def _overleaf_final_sync(self):
        o = self.overleaf
        if o is None or not o.has_auth() or o.running or o.paused:
            return
        import threading
        res = {}
        t = threading.Thread(target=lambda: res.update(overleaf.run_sync(
            o.info, self.project.root, overleaf.get_token(), self._overleaf_commit_message())),
            daemon=True)
        self.message("Syncing with Overleaf…", 0)
        QApplication.processEvents()
        t.start()
        t.join(25)
        if res.get("pulled"):
            self._overleaf_apply_pulled(res)
            self.project.save_state()

    # -- AI-sounding text (Binoculars) --------------------------------------------
    def ai_marks(self, buf):
        """[(start, end, score|None, flagged)] for ``buf``, cached per revision."""
        if self.detector is None or buf is None:
            return []
        key = (buf.qdoc.revision(), len(buf.doc.text), self.detector.version,
               self.detector.threshold())
        hit = self._ai_marks.get(buf.rel)
        if hit and hit[0] == key:
            return hit[1]
        marks = self.detector.marks(buf.doc.text, buf.rel)
        self._ai_marks[buf.rel] = (key, marks)
        return marks

    def ai_check(self, buf, manual=True):
        if self.detector is None or buf is None:
            return
        if not aidetect.available():
            self.message("AI-text detection needs torch and transformers: "
                         "run ./install.sh --ai-detect (see README)", 12000)
            return
        if not aidetect.paragraphs(buf.doc.text, buf.rel):
            if manual:
                self.message(f"No prose paragraphs of {aidetect.MIN_WORDS}+ words in {buf.rel}")
            return
        self.ai_on = True
        n = self.detector.request(buf.doc.text, buf.rel)
        if manual:
            self._ai_report = buf.rel
            if n == 0 and not self.detector.busy():
                self._ai_idle()
            else:
                obs = self.detector.models()[0]
                self.message(f"Binoculars: scoring {n} paragraph(s) of {buf.rel} with {obs}…", 0)
        self._ai_refresh()

    def ai_toggle(self):
        self.ai_on = not self.ai_on
        if not self.ai_on and self.detector is not None:
            self.detector.stop()
        self._ai_refresh()
        self.message("AI-sounding marks " + ("shown" if self.ai_on else "hidden"))

    def _ai_auto(self):
        if self.ai_on and self.cfg.get("ai_detect"):
            self.ai_check(self.current_buffer(), manual=False)

    def _ai_scored(self):
        self._ai_refresh()

    def _ai_refresh(self):
        self.editor.gutter.update()
        self.editor_panel.update_ai()

    def _ai_status(self, state, text):
        if state == "error":
            self._ai_report = None
            self.message(f"Binoculars: {text}", 15000)
        elif state == "loading" and self._ai_report:
            self.message(f"Binoculars: {text}", 0)
        self.editor_panel.update_ai()

    def _ai_idle(self):
        rel = self._ai_report
        self._ai_report = None
        buf = self.buffers.get(rel) if rel else None
        if buf is None:
            return
        marks = self.ai_marks(buf)
        scored = [m for m in marks if m[2] is not None]
        flagged = [m for m in scored if m[3]]
        if not scored:
            self.message("Binoculars: nothing could be scored")
            return
        fam = self.project.family
        by_llm = 0
        for s, e, _sc, _f in flagged:
            a = buf.doc.attrs[s:e]
            if a and sum(1 for x in a if fam(x) == "llm") * 2 >= len(a):
                by_llm += 1
        lo = min(scored, key=lambda m: m[2])
        line = buf.doc.text.count("\n", 0, lo[0]) + 1
        if flagged:
            who = f" ({by_llm} of them LLM-written according to the history)"
            self.message(f"Binoculars: {len(flagged)} of {len(scored)} paragraphs sound "
                         f"AI-generated{who}. Lowest score {lo[2]:.2f} at L{line}. "
                         f"C-c }} jumps to the next one.", 15000)
        else:
            self.message(f"Binoculars: none of {len(scored)} paragraphs sounds AI-generated "
                         f"(lowest {lo[2]:.2f} at L{line}, threshold {self.detector.threshold():.2f})",
                         12000)

    def closeEvent(self, ev):
        if self.detector is not None:
            self.detector.stop()
        for j in list(self.jobs):
            j.cancel()
        if self.project is not None:
            self.project.flush_all()
            self.save_all(force=True)
            self.project.save_state()
            self._overleaf_final_sync()
        self.terminal.shutdown()
        self.cfg["autocompile"] = self.pdf.auto.isChecked()
        config.save(self.cfg)
        super().closeEvent(ev)


def main(argv=None):
    argv = sys.argv if argv is None else argv
    QApplication.setApplicationName("hippotex")
    QApplication.setDesktopFileName("hippotex")
    app = QApplication(argv)
    app.setFont(theme.ui_font(10))
    theme.init(config.load().get("theme", "auto"))
    theme.apply(app)
    app.setWindowIcon(theme.logo_icon())
    win = MainWindow()
    win.show()
    args = [a for a in argv[1:] if not a.startswith("-")]
    if args:
        QTimer.singleShot(0, lambda: win.open_path(args[0]))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
