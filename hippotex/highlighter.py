"""Syntax highlighting for LaTeX / BibTeX, merged with the provenance tint."""
import re

from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

from . import theme


def _fmt(color=None, bold=False, italic=False):
    f = QTextCharFormat()
    if color:
        f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Bold)
    if italic:
        f.setFontItalic(True)
    return f


NAMES = ["plain", "command", "section", "env", "math", "ref", "comment", "punct",
         "bibtype", "bibkey", "bibfield", "string"]
STYLES = {}


def build_styles():
    """(Re)build the formats from the current theme."""
    t = theme
    STYLES.update({
        "plain": _fmt(),
        "command": _fmt(t.SYN_COMMAND),
        "section": _fmt(t.TEXT, bold=True),
        "env": _fmt(t.SYN_ENV),
        "math": _fmt(t.SYN_MATH),
        "ref": _fmt(t.SYN_REF),
        "comment": _fmt(t.SYN_COMMENT, italic=True),
        "punct": _fmt(t.SYN_PUNCT),
        "bibtype": _fmt(t.SYN_ENV, bold=True),
        "bibkey": _fmt(t.SYN_REF),
        "bibfield": _fmt(t.SYN_COMMAND),
        "string": _fmt(t.SYN_MATH),
    })

IDX = {n: i for i, n in enumerate(NAMES)}

MATH_ENVS = r"(?:equation|align|gather|multline|eqnarray|displaymath|math|flalign|alignat)\*?"
RE_COMMENT = re.compile(r"(?<!\\)(?:\\\\)*%.*$")
RE_COMMAND = re.compile(r"\\(?:[A-Za-z@]+\*?|.)")
RE_SECTION = re.compile(r"\\(?:part|chapter|section|subsection|subsubsection|paragraph|title)\*?"
                        r"(?:\[[^\]]*\])?\{[^}]*\}?")
RE_ENV = re.compile(r"\\(?:begin|end)\{([^}]*)\}")
RE_REF = re.compile(r"\\(?:[a-zA-Z]*cite[a-zA-Z]*|[a-zA-Z]*ref|label|eqref|input|include"
                    r"|includegraphics|bibliography|addbibresource|usepackage|documentclass)\*?"
                    r"(?:\[[^\]]*\])*\{([^}]*)\}")
RE_PUNCT = re.compile(r"[{}\[\]&~^_]")
# A delimiter only counts when preceded by an even number of backslashes:
# in "\\[1pt]" the "\\" is a line break, not the start of "\[".  Group 1 is the delimiter.
_UNESC = r"(?<!\\)(?:\\\\)*"
RE_INLINE_MATH = re.compile(_UNESC + r"(\$(?:[^$\\]|\\.)+\$|\\\((?:.)*?\\\))")
RE_DISPLAY_OPEN = re.compile(_UNESC + r"(\\\[|\$\$|\\begin\{" + MATH_ENVS + r"\})")
RE_DISPLAY_CLOSE = re.compile(_UNESC + r"(\\\]|\$\$|\\end\{" + MATH_ENVS + r"\})")

RE_BIB_TYPE = re.compile(r"@\w+")
RE_BIB_KEY = re.compile(r"(?<=\{)[^,\s{}=]+(?=\s*,)")
RE_BIB_FIELD = re.compile(r"\b\w+(?=\s*=)")
RE_BIB_STRING = re.compile(r"\"[^\"]*\"")
RE_BIB_COMMENT = re.compile(r"^\s*%.*$")

IN_MATH = 1


class Highlighter(QSyntaxHighlighter):
    """``buffer`` provides ``doc`` (DocState), ``block_py_range`` and the
    provenance view mode (0 off, 1 LLM only, 2 everything)."""

    def __init__(self, buffer):
        super().__init__(buffer.qdoc)
        self.buffer = buffer
        ext = buffer.doc.rel.rsplit(".", 1)[-1].lower()
        self.lang = "bib" if ext == "bib" else ("tex" if ext in ("tex", "sty", "cls", "ltx") else "plain")
        self._cache = {}
        if not STYLES:
            build_styles()

    def _paint(self, ids, rx, text, style, group=0):
        k = IDX[style]
        for m in rx.finditer(text):
            s, e = m.span(group)
            if s < 0:
                continue
            for i in range(s, e):
                ids[i] = k

    def highlightBlock(self, text):
        n = len(text)
        ids = [0] * n
        state = 0
        if self.lang == "tex":
            state = self._tex(text, ids)
        elif self.lang == "bib":
            self._paint(ids, RE_BIB_FIELD, text, "bibfield")
            self._paint(ids, RE_BIB_STRING, text, "string")
            self._paint(ids, RE_BIB_TYPE, text, "bibtype")
            self._paint(ids, RE_BIB_KEY, text, "bibkey")
            self._paint(ids, RE_BIB_COMMENT, text, "comment")
        self.setCurrentBlockState(state)

        # provenance tint
        fams = [None] * n
        mode = self.buffer.prov_mode
        if mode:
            start, end = self.buffer.block_py_range(self.currentBlock())
            attrs = self.buffer.doc.attrs[start:end]
            fam_of = self.buffer.doc.project.family
            cache = {}
            if len(attrs) == n:
                for i, a in enumerate(attrs):
                    f = cache.get(a)
                    if f is None:
                        f = cache[a] = fam_of(a)
                    if f == "llm" or (mode == 2 and f == "human"):
                        fams[i] = f

        # utf-16 offsets if the block contains astral characters
        u16 = None
        if any(ord(c) > 0xFFFF for c in text):
            u16 = [0]
            for c in text:
                u16.append(u16[-1] + (2 if ord(c) > 0xFFFF else 1))

        i = 0
        while i < n:
            j = i + 1
            while j < n and ids[j] == ids[i] and fams[j] == fams[i]:
                j += 1
            if ids[i] or fams[i]:
                fmt = self._format(ids[i], fams[i])
                if u16:
                    self.setFormat(u16[i], u16[j] - u16[i], fmt)
                else:
                    self.setFormat(i, j - i, fmt)
            i = j

    def _format(self, sid, fam):
        key = (sid, fam)
        f = self._cache.get(key)
        if f is None:
            f = QTextCharFormat(STYLES[NAMES[sid]])
            if fam:
                f.setBackground(theme.PROV_BG[fam])
            self._cache[key] = f
        return f

    def _tex(self, text, ids):
        n = len(text)
        self._paint(ids, RE_PUNCT, text, "punct")
        self._paint(ids, RE_COMMAND, text, "command")
        self._paint(ids, RE_REF, text, "ref", 1)
        self._paint(ids, RE_ENV, text, "env")
        self._paint(ids, RE_SECTION, text, "section")
        # math (inline + multi-line display)
        k = IDX["math"]
        cm = RE_COMMENT.search(text)
        code_end = cm.start() if cm else n
        pos = 0
        in_math = self.previousBlockState() == IN_MATH
        while pos < code_end:
            if in_math:
                m = RE_DISPLAY_CLOSE.search(text, pos, code_end)
                e = m.end() if m else code_end
                for i in range(pos, e):
                    ids[i] = k
                pos = e
                if m:
                    in_math = False
                else:
                    break
            else:
                m = RE_DISPLAY_OPEN.search(text, pos, code_end)
                lim = m.start(1) if m else code_end
                for im in RE_INLINE_MATH.finditer(text, pos, lim):
                    for i in range(im.start(1), im.end(1)):
                        ids[i] = k
                if not m:
                    break
                for i in range(m.start(1), m.end()):
                    ids[i] = k
                pos = m.end()
                in_math = True
        if cm:
            c = IDX["comment"]
            for i in range(cm.start(), n):
                ids[i] = c
        return IN_MATH if in_math else 0
