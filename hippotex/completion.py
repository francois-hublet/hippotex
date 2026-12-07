"""In-editor completion for citation keys (\\cite{…}) and labels (\\ref{…})."""
import os
import re

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics
from PySide6.QtWidgets import QFrame, QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate

from . import theme
from .history import read_text

# \cite, \citep, \citet*, \parencite, \textcite, \autocite, \footcite, \nocite,
# \citeauthor, \citeyear, \Cite, \smartcite, \supercite, \fullcite … with optional [..][..]
RE_CITE_CTX = re.compile(r"\\(?:[a-zA-Z]*cite[a-zA-Z]*|nocite|Cite[a-zA-Z]*)\*?"
                         r"(?:\[[^\]\n]*\]){0,2}\{([^{}\n]*)$")
RE_REF_CTX = re.compile(r"\\(?:[a-zA-Z]*ref|eqref|autoref|[cC]ref|[cC]pageref|vref|nameref|"
                        r"labelcref|subref)\*?\{([^{}\n]*)$")

RE_ENTRY = re.compile(r"@\s*(\w+)\s*[{(]\s*([^,\s{}()]+)\s*,")
RE_FIELD = re.compile(r"(\w+)\s*=\s*")
RE_LABEL = re.compile(r"\\label\{([^}]+)\}")
RE_BIBITEM = re.compile(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}([^\n]*)")
RE_BIBFILES = re.compile(r"\\(?:bibliography|addbibresource)(?:\[[^\]]*\])?\{([^}]+)\}")
RE_SECTION = re.compile(r"\\(part|chapter|section|subsection|subsubsection|paragraph)\*?\{([^}]*)\}")
RE_CAPTION = re.compile(r"\\caption(?:\[[^\]]*\])?\{([^}]*)")


def _match_brace(s, i):
    """s[i] == '{' -> index after the matching '}'."""
    depth = 0
    for j in range(i, len(s)):
        c = s[j]
        if c == "\\":
            continue
        if c == "{" and (j == 0 or s[j - 1] != "\\"):
            depth += 1
        elif c == "}" and (j == 0 or s[j - 1] != "\\"):
            depth -= 1
            if depth == 0:
                return j + 1
    return len(s)


def _clean(v):
    v = re.sub(r"\\[a-zA-Z]+\*?\s*", "", v)
    v = v.replace("{", "").replace("}", "").replace("~", " ").replace("\\", "")
    return " ".join(v.split())


def parse_bib(text):
    """[(key, type, fields)] from BibTeX source."""
    out = []
    for m in RE_ENTRY.finditer(text):
        typ = m.group(1).lower()
        if typ in ("comment", "string", "preamble"):
            continue
        key = m.group(2)
        start = text.find("{", m.start()) if text[m.start():m.end()].find("{") >= 0 else \
            text.find("(", m.start())
        end = _match_brace(text, start) if text[start] == "{" else text.find("\n)", m.end()) + 2
        body = text[m.end():end - 1]
        fields = {}
        pos = 0
        while True:
            f = RE_FIELD.search(body, pos)
            if not f:
                break
            name = f.group(1).lower()
            i = f.end()
            if i < len(body) and body[i] == "{":
                j = _match_brace(body, i)
                val = body[i + 1:j - 1]
            elif i < len(body) and body[i] == '"':
                j = body.find('"', i + 1)
                j = len(body) if j < 0 else j + 1
                val = body[i + 1:j - 1]
            else:
                j = body.find(",", i)
                j = len(body) if j < 0 else j
                val = body[i:j]
            fields[name] = _clean(val)
            pos = j
        out.append((key, typ, fields))
    return out


def short_authors(a):
    if not a:
        return ""
    names = [n.strip() for n in re.split(r"\s+and\s+", a) if n.strip()]

    def last(n):
        return n.split(",")[0].strip() if "," in n else n.split()[-1]
    if len(names) == 1:
        return last(names[0])
    if len(names) == 2:
        return f"{last(names[0])} & {last(names[1])}"
    return f"{last(names[0])} et al."


class Source:
    """Collects bib keys and labels from the project (live buffer texts)."""

    def __init__(self, project):
        self.project = project
        self._cache = {}

    def _texts(self):
        p = self.project
        texts = {rel: d.text for rel, d in p.docs.items()}
        # bibliography files referenced from .tex files but living elsewhere
        for rel, t in list(texts.items()):
            if not rel.endswith(".tex"):
                continue
            for m in RE_BIBFILES.finditer(t):
                for name in m.group(1).split(","):
                    name = name.strip()
                    if not name:
                        continue
                    if not name.endswith(".bib"):
                        name += ".bib"
                    for base in (os.path.dirname(os.path.join(p.root, rel)), p.root):
                        path = os.path.normpath(os.path.join(base, name))
                        r = os.path.relpath(path, p.root)
                        if r in texts:
                            break
                        if os.path.exists(path):
                            try:
                                texts[r] = read_text(path)
                            except OSError:
                                pass
                            break
        return texts

    def citations(self):
        items = []
        seen = set()
        for rel, t in sorted(self._texts().items()):
            if rel.endswith(".bib"):
                key = ("bib", rel, hash(t))
                parsed = self._cache.get(key)
                if parsed is None:
                    parsed = parse_bib(t)
                    self._cache = {k: v for k, v in self._cache.items() if k[1] != rel}
                    self._cache[key] = parsed
                for k, typ, f in parsed:
                    if k in seen:
                        continue
                    seen.add(k)
                    who = short_authors(f.get("author") or f.get("editor", ""))
                    year = f.get("year") or f.get("date", "")[:4]
                    head = " ".join(x for x in (who, f"({year})" if year else "") if x)
                    detail = f"{head} · {f.get('title', typ)}" if head else f.get("title", typ)
                    items.append((k, detail, f"{who} {year} {f.get('title', '')} {typ}".lower()))
            elif rel.endswith(".tex"):
                for m in RE_BIBITEM.finditer(t):
                    k = m.group(1)
                    if k not in seen:
                        seen.add(k)
                        items.append((k, _clean(m.group(2))[:80] or "\\bibitem", ""))
        return items

    def labels(self):
        items = []
        for rel, t in sorted(self._texts().items()):
            if not rel.endswith(".tex"):
                continue
            for m in RE_LABEL.finditer(t):
                k = m.group(1)
                before = t[max(0, m.start() - 600):m.start()]
                line_no = t.count("\n", 0, m.start()) + 1
                ctx = ""
                sec = list(RE_SECTION.finditer(t[max(0, m.start() - 200):m.start() + 1]))
                cap = RE_CAPTION.search(t[max(0, m.start() - 300):m.end() + 300])
                env = re.findall(r"\\begin\{(\w+\*?)\}", before)
                if sec:
                    ctx = f"{sec[-1].group(1)}: {_clean(sec[-1].group(2))}"
                elif cap:
                    ctx = f"{env[-1] if env else 'caption'}: {_clean(cap.group(1))}"
                elif env:
                    ctx = env[-1]
                detail = f"{ctx} · {rel}:{line_no}" if ctx else f"{rel}:{line_no}"
                items.append((k, detail, ctx.lower()))
        return items


def context(text_before):
    """('cite'|'ref', token, token_start_offset_from_end) or None."""
    tail = text_before[-400:]
    for kind, rx in (("cite", RE_CITE_CTX), ("ref", RE_REF_CTX)):
        m = rx.search(tail)
        if m:
            inside = m.group(1)
            token = inside.split(",")[-1].lstrip()
            return kind, token
    return None


def rank(items, token):
    t = token.lower()
    if not t:
        return items
    pref, sub, other = [], [], []
    for it in items:
        k = it[0].lower()
        if k.startswith(t):
            pref.append(it)
        elif t in k:
            sub.append(it)
        elif all(w in (k + " " + it[2]) for w in t.split()):
            other.append(it)
    return pref + sub + other


class _Delegate(QStyledItemDelegate):
    def __init__(self, popup):
        super().__init__(popup)
        self.popup = popup

    def sizeHint(self, option, index):
        return QSize(100, QFontMetrics(self.popup.font()).height() + 8)

    def paint(self, p, option, index):
        r = option.rect
        sel = option.state & QStyle.State_Selected
        p.fillRect(r, theme.qc(theme.ACCENT_SOFT if sel else theme.INPUT))
        key = index.data(Qt.UserRole)
        detail = index.data(Qt.UserRole + 1) or ""
        f = QFont(self.popup.font())
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.ACCENT if sel else theme.TEXT))
        fm = p.fontMetrics()
        kw = min(fm.horizontalAdvance(key) + 6, int(r.width() * 0.5))
        p.drawText(QRect(r.x() + 8, r.y(), kw, r.height()), Qt.AlignVCenter,
                   fm.elidedText(key, Qt.ElideRight, kw))
        p.setFont(self.popup.font())
        p.setPen(QColor(theme.MUTED))
        fm2 = p.fontMetrics()
        x = r.x() + 8 + kw + 14
        p.drawText(QRect(x, r.y(), r.right() - x - 6, r.height()), Qt.AlignVCenter,
                   fm2.elidedText(detail, Qt.ElideRight, r.right() - x - 6))


class CompletionPopup(QListWidget):
    """A non-focus-stealing list shown under the cursor; the editor drives it."""

    def __init__(self, editor):
        super().__init__(editor.viewport())
        self.editor = editor
        self.kind = None
        self.setFocusPolicy(Qt.NoFocus)
        self.setFrameShape(QFrame.NoFrame)
        self.setFont(theme.ui_font(10))
        self.setItemDelegate(_Delegate(self))
        self.setUniformItemSizes(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet(f"QListWidget {{ background: {theme.INPUT}; border: 1px solid {theme.BORDER};"
                           f" border-radius: 6px; }} QListWidget::item {{ border: none; }}")
        self.itemClicked.connect(lambda _it: self.editor.complete_accept())
        self.hide()

    def show_items(self, kind, items, cursor_rect):
        self.kind = kind
        self.clear()
        for key, detail, _ in items[:300]:
            it = QListWidgetItem()
            it.setData(Qt.UserRole, key)
            it.setData(Qt.UserRole + 1, detail)
            it.setToolTip(f"{key}\n{detail}")
            self.addItem(it)
        self.setCurrentRow(0)
        vp = self.editor.viewport()
        row_h = QFontMetrics(self.font()).height() + 8
        h = min(10, len(items)) * row_h + 4
        w = min(620, max(320, vp.width() - 40))
        x = min(max(4, cursor_rect.left() - 8), max(4, vp.width() - w - 4))
        y = cursor_rect.bottom() + 4
        if y + h > vp.height() and cursor_rect.top() - h - 4 > 0:
            y = cursor_rect.top() - h - 4
        self.setGeometry(x, y, w, h)
        self.show()
        self.raise_()

    def move_sel(self, d):
        n = self.count()
        if n:
            self.setCurrentRow((self.currentRow() + d) % n if abs(d) == 1 else
                               max(0, min(n - 1, self.currentRow() + d)))

    def current_key(self):
        it = self.currentItem()
        return it.data(Qt.UserRole) if it else None
