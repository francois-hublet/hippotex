"""Optional detection of AI-sounding paragraphs with Binoculars.

Paragraphs (blank-line separated) are stripped of LaTeX markup, then scored by
:mod:`hippotex.aidetect_worker` in a separate process.  Scores are cached per
model pair and per cleaned text in ``.hippotex/aidetect.json``, so only new or
edited paragraphs are ever scored, and marks follow the text through edits.
"""
import hashlib
import importlib.util
import json
import os
import re
import sys

from PySide6.QtCore import QObject, QProcess, Signal

# observer, performer, dtype, note
PRESETS = {
    "falcon-7b": ("tiiuae/falcon-7b", "tiiuae/falcon-7b-instruct", "bfloat16",
                  "the paper's pair, calibrated thresholds; ~28 GB, needs a big GPU"),
    "qwen2.5-1.5b": ("Qwen/Qwen2.5-1.5B", "Qwen/Qwen2.5-1.5B-Instruct", "auto",
                     "~6 GB download, fine on a recent CPU"),
    "qwen2.5-0.5b": ("Qwen/Qwen2.5-0.5B", "Qwen/Qwen2.5-0.5B-Instruct", "auto",
                     "~2 GB download, fast on CPU, coarser"),
}
# Thresholds from the Binoculars reference code (Falcon-7B pair, bfloat16):
THRESHOLDS = {"low-fpr": 0.8536432310785527, "accuracy": 0.9015310749276843}
MIN_WORDS = 40

RE_COMMENT = re.compile(r"(?<!\\)%.*")
RE_DISPLAY = re.compile(r"\\\[.*?\\\]|\$\$.*?\$\$|\\begin\{(equation|align|gather|multline|eqnarray|"
                        r"displaymath|tabular|tikzpicture|verbatim|lstlisting|figure|table)(\*?)\}"
                        r".*?\\end\{\1\2\}", re.S)
RE_LINEBREAK = re.compile(r"\\\\\*?(?:\[[^\]\n]*\])?")
RE_INLINE = re.compile(r"(?<!\\)\$(?:[^$\\]|\\.)+\$|\\\(.*?\\\)", re.S)
RE_DROP = re.compile(r"~?\\(?:[a-zA-Z]*cite[a-zA-Z]*|[a-zA-Z]*ref|label|eqref|includegraphics|"
                     r"input|include|bibliography\w*|addbibresource|vspace|hspace)\*?"
                     r"(?:\[[^\]]*\])*\{[^}]*\}")
RE_BEGIN_END = re.compile(r"\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?(?:\{[^}]*\})?")
RE_CMD = re.compile(r"\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?")


def detex(s):
    """LaTeX paragraph -> plain prose (what a reader would see, roughly)."""
    s = RE_COMMENT.sub("", s)
    s = RE_LINEBREAK.sub(" ", s)          # before math: "\\[1pt]" is not "\["
    s = RE_DISPLAY.sub(" ", s)
    s = RE_INLINE.sub("x", s)
    s = RE_DROP.sub("", s)
    s = RE_BEGIN_END.sub(" ", s)
    s = s.replace("\\item", " ")
    for a, b in (("``", "\u201c"), ("''", "\u201d"), ("---", "\u2014"), ("--", "\u2013"),
                 ("~", " "), ("\\%", "%"), ("\\&", "&"), ("\\_", "_"), ("\\#", "#"), ("\\$", "$")):
        s = s.replace(a, b)
    s = RE_CMD.sub("", s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"\s+([.,;:!?)])", r"\1", s)
    return " ".join(s.split())


def paragraphs(text, rel):
    """[(start, end, cleaned)] for the prose paragraphs of ``text`` (Python indices)."""
    if not rel.lower().endswith((".tex", ".ltx", ".md", ".txt")):
        return []
    body_start = 0
    m = re.search(r"\\begin\{document\}", text)
    if m:
        body_start = m.end()
    end_doc = text.find("\\end{document}")
    body_end = end_doc if end_doc >= 0 else len(text)
    out = []
    for p in re.finditer(r"(?:[^\n]|\n(?![ \t]*\n))+", text[body_start:body_end]):
        s, e = body_start + p.start(), body_start + p.end()
        while s < e and text[s] in " \t\n":
            s += 1
        clean = detex(text[s:e])
        if len(clean.split()) >= MIN_WORDS:
            out.append((s, e, clean))
    return out


def key_of(clean):
    return hashlib.sha1(clean.encode("utf-8")).hexdigest()[:16]


def available():
    return all(importlib.util.find_spec(m) is not None for m in ("torch", "transformers"))


class Detector(QObject):
    """Scores paragraphs in the background; owns the worker and the cache."""
    scored = Signal()             # some scores arrived
    status = Signal(str, str)     # state (off|loading|ready|busy|error), text
    idle = Signal()               # queue drained

    def __init__(self, root, cfg):
        super().__init__()
        self.root = root
        self.cfg = cfg
        self.proc = None
        self.ready = False
        self.queue = []           # [(key, text)] waiting to be sent
        self.pending = set()      # keys sent, not answered yet
        self.state = "off"
        self.cache_path = os.path.join(root, ".hippotex", "aidetect.json")
        try:
            with open(self.cache_path, encoding="utf-8") as f:
                self._all = json.load(f)
        except (OSError, ValueError):
            self._all = {}
        self._buf = b""
        self.version = 0

    # -- configuration --------------------------------------------------------
    def models(self):
        m = self.cfg.get("ai_detect_models", "qwen2.5-1.5b")
        if m in PRESETS:
            return PRESETS[m][:3]
        obs, _, perf = m.partition("|")
        return obs.strip(), (perf or obs).strip(), "auto"

    def model_id(self):
        o, p, _ = self.models()
        return f"{o}|{p}"

    @property
    def cache(self):
        return self._all.setdefault(self.model_id(), {})

    def threshold(self):
        t = self.cfg.get("ai_detect_threshold", "accuracy")
        return THRESHOLDS.get(t, None) or float(t)

    # -- results ----------------------------------------------------------------
    def score_of(self, clean):
        v = self.cache.get(key_of(clean))
        return None if v is None else v[0]

    def marks(self, text, rel):
        """[(start, end, score|None, flagged)] for the prose paragraphs of a text."""
        th = self.threshold()
        out = []
        for s, e, clean in paragraphs(text, rel):
            sc = self.score_of(clean)
            out.append((s, e, sc, sc is not None and sc < th))
        return out

    # -- requests ---------------------------------------------------------------
    def request(self, text, rel):
        """Queue the unscored paragraphs of ``text``; returns how many."""
        n = 0
        known = {k for k, _ in self.queue} | self.pending
        for _s, _e, clean in paragraphs(text, rel):
            k = key_of(clean)
            if k in self.cache or k in known:
                continue
            self.queue.append((k, clean))
            known.add(k)
            n += 1
        if n:
            self._ensure()
            self._pump()
        return n

    def busy(self):
        return bool(self.queue or self.pending)

    def remaining(self):
        return len(self.queue) + len(self.pending)

    # -- worker -------------------------------------------------------------------
    def _ensure(self):
        if self.proc is not None:
            return
        obs, perf, dtype = self.models()
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.SeparateChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.readyReadStandardError.connect(lambda: self.proc and
                                                 self.proc.readAllStandardError())
        self.proc.finished.connect(self._finished)
        self.ready = False
        self._set("loading", "starting Binoculars…")
        self.proc.start(sys.executable, ["-m", "hippotex.aidetect_worker", "--observer", obs,
                                         "--performer", perf, "--dtype", dtype])

    def _pump(self):
        if not self.ready or self.proc is None:
            return
        # keep two texts in flight so the worker never waits on us
        while self.queue and len(self.pending) < 2:
            k, t = self.queue.pop(0)
            self.pending.add(k)
            self.proc.write((json.dumps({"key": k, "text": t}) + "\n").encode("utf-8"))
        if self.busy():
            self._set("busy", f"scoring {self.remaining()} paragraph(s)…")

    def _read(self):
        self._buf += bytes(self.proc.readAllStandardOutput())
        changed = False
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            t = msg.get("type")
            if t == "status":
                self._set("loading", msg["text"])
            elif t == "ready":
                self.ready = True
                self._set("ready", f"Binoculars ready ({msg.get('device')}, {msg.get('dtype')})")
            elif t == "error":
                self.queue.clear()
                self.pending.clear()
                self._set("error", msg["text"])
            elif t == "score":
                k = msg["key"]
                self.pending.discard(k)
                if msg.get("score") is not None:
                    self.cache[k] = [round(msg["score"], 4), msg.get("tokens", 0)]
                    changed = True
        if changed:
            self.version += 1
            self._save()
            self.scored.emit()
        self._pump()
        if self.ready and not self.busy() and self.state == "busy":
            self._set("ready", "Binoculars ready")
            self.idle.emit()

    def _finished(self, *_):
        was = self.state
        self.proc = None
        self.ready = False
        self.pending.clear()
        if was != "error":
            self._set("off", "")

    def _set(self, state, text):
        self.state = state
        self.status.emit(state, text)

    def _save(self):
        try:
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(self._all, f)
        except OSError:
            pass

    def restart(self):
        """After a model change."""
        self.stop()
        self.queue.clear()

    def stop(self):
        p = self.proc
        if p is not None:
            self.proc = None
            p.finished.disconnect()
            p.write(b'{"cmd": "quit"}\n')
            p.closeWriteChannel()
            if not p.waitForFinished(1500):
                p.kill()
                p.waitForFinished(1000)
        self.ready = False
        self.pending.clear()
        self._set("off", "")
