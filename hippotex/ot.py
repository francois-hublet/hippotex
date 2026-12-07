"""Operational transformation on plain text, with per-character provenance.

An :class:`Op` turns a base string into a target string.  It is a list of
components:

* ``['r', n]``            keep ``n`` characters,
* ``['i', text, attrs]``  insert ``text``; ``attrs[k]`` is the id of the
                          journal entry that wrote ``text[k]``,
* ``['d', text, attrs]``  delete ``text`` (kept so the op can be inverted;
                          ``attrs`` remembers who had written it).

Because deletions remember both text and authorship, inverting an op restores
the original attribution, which is what makes rollbacks provenance-exact.
"""
from __future__ import annotations

import difflib
import re


class OTError(ValueError):
    pass


def _clen(c):
    return c[1] if c[0] == "r" else len(c[1])


def _split(c, n):
    if c[0] == "r":
        return ["r", n], ["r", c[1] - n]
    return [c[0], c[1][:n], c[2][:n]], [c[0], c[1][n:], c[2][n:]]


class Op:
    __slots__ = ("comps", "base_len", "target_len")

    def __init__(self):
        self.comps: list[list] = []
        self.base_len = 0
        self.target_len = 0

    # -- builders -----------------------------------------------------------
    def retain(self, n: int) -> "Op":
        if n <= 0:
            return self
        self.base_len += n
        self.target_len += n
        if self.comps and self.comps[-1][0] == "r":
            self.comps[-1][1] += n
        else:
            self.comps.append(["r", n])
        return self

    def insert(self, text: str, attrs) -> "Op":
        if not text:
            return self
        if len(attrs) != len(text):
            raise OTError("insert: attrs/text length mismatch")
        self.target_len += len(text)
        c = self.comps
        if c and c[-1][0] == "i":
            c[-1][1] += text
            c[-1][2].extend(attrs)
        elif c and c[-1][0] == "d":
            # canonical order: insert before delete
            if len(c) >= 2 and c[-2][0] == "i":
                c[-2][1] += text
                c[-2][2].extend(attrs)
            else:
                c.insert(len(c) - 1, ["i", text, list(attrs)])
        else:
            c.append(["i", text, list(attrs)])
        return self

    def delete(self, text: str, attrs) -> "Op":
        if not text:
            return self
        if len(attrs) != len(text):
            raise OTError("delete: attrs/text length mismatch")
        self.base_len += len(text)
        c = self.comps
        if c and c[-1][0] == "d":
            c[-1][1] += text
            c[-1][2].extend(attrs)
        else:
            c.append(["d", text, list(attrs)])
        return self

    def extend(self, other: "Op") -> "Op":
        for c in other.comps:
            if c[0] == "r":
                self.retain(c[1])
            elif c[0] == "i":
                self.insert(c[1], c[2])
            else:
                self.delete(c[1], c[2])
        return self

    # -- queries ------------------------------------------------------------
    def is_noop(self) -> bool:
        return all(c[0] == "r" for c in self.comps)

    def stats(self) -> tuple[int, int]:
        """(chars inserted, chars deleted)"""
        ins = sum(len(c[1]) for c in self.comps if c[0] == "i")
        dele = sum(len(c[1]) for c in self.comps if c[0] == "d")
        return ins, dele

    def replacements(self):
        """List of (old_pos, deleted_text, inserted_text, inserted_attrs)."""
        out = []
        pos = 0
        cur = None
        for c in self.comps:
            if c[0] == "r":
                if cur:
                    out.append(tuple(cur))
                    cur = None
                pos += c[1]
            else:
                if cur is None:
                    cur = [pos, "", "", []]
                if c[0] == "i":
                    cur[2] += c[1]
                    cur[3] = cur[3] + c[2]
                else:
                    cur[1] += c[1]
                    pos += len(c[1])
        if cur:
            out.append(tuple(cur))
        return out

    def changed_range(self):
        """(start, end) of the touched region in *target* coordinates."""
        pos = 0
        start = end = None
        for c in self.comps:
            if c[0] == "r":
                pos += c[1]
            elif c[0] == "i":
                if start is None:
                    start = pos
                pos += len(c[1])
                end = pos
            else:
                if start is None:
                    start = pos
                end = pos if end is None else max(end, pos)
        if start is None:
            return None
        return start, end

    # -- (de)serialisation --------------------------------------------------
    def to_json(self):
        out = []
        for c in self.comps:
            if c[0] == "r":
                out.append(["r", c[1]])
            else:
                out.append([c[0], c[1], rle_encode(c[2])])
        return out

    @classmethod
    def from_json(cls, data) -> "Op":
        op = cls()
        for c in data:
            if c[0] == "r":
                op.retain(c[1])
            elif c[0] == "i":
                op.insert(c[1], rle_decode(c[2]))
            else:
                op.delete(c[1], rle_decode(c[2]))
        return op

    def copy(self) -> "Op":
        return Op.from_json(self.to_json())

    def __repr__(self):
        parts = []
        for c in self.comps:
            parts.append(f"r{c[1]}" if c[0] == "r" else f"{c[0]}{c[1]!r}")
        return "Op(" + " ".join(parts) + ")"


# -- run-length encoding of attribution arrays -----------------------------
def rle_encode(attrs):
    out = []
    for a in attrs:
        if out and out[-1][0] == a:
            out[-1][1] += 1
        else:
            out.append([a, 1])
    return out


def rle_decode(runs):
    out = []
    for a, n in runs:
        out.extend([a] * n)
    return out


# -- core algorithms --------------------------------------------------------
def apply(op: Op, text: str, attrs: list):
    """Apply ``op``; returns (new_text, new_attrs).

    Delete components are checked against the document and their attrs are
    refreshed from it (so they record who actually wrote what was deleted).
    """
    if len(text) != op.base_len:
        raise OTError(f"apply: base length {op.base_len} != text length {len(text)}")
    out_t = []
    out_a = []
    i = 0
    for c in op.comps:
        if c[0] == "r":
            n = c[1]
            out_t.append(text[i:i + n])
            out_a.extend(attrs[i:i + n])
            i += n
        elif c[0] == "i":
            out_t.append(c[1])
            out_a.extend(c[2])
        else:
            n = len(c[1])
            if text[i:i + n] != c[1]:
                raise OTError("apply: deleted text does not match document")
            c[2] = list(attrs[i:i + n])
            i += n
    return "".join(out_t), out_a


def invert(op: Op) -> Op:
    r = Op()
    for c in op.comps:
        if c[0] == "r":
            r.retain(c[1])
        elif c[0] == "i":
            r.delete(c[1], c[2])
        else:
            r.insert(c[1], c[2])
    return r


def compose(a: Op, b: Op) -> Op:
    """Op equivalent to applying ``a`` then ``b``."""
    if a.target_len != b.base_len:
        raise OTError("compose: length mismatch")
    res = Op()
    ia, ib = iter(a.comps), iter(b.comps)
    ca, cb = next(ia, None), next(ib, None)
    while ca is not None or cb is not None:
        if ca is not None and ca[0] == "d":
            res.delete(ca[1], ca[2])
            ca = next(ia, None)
            continue
        if cb is not None and cb[0] == "i":
            res.insert(cb[1], cb[2])
            cb = next(ib, None)
            continue
        if ca is None or cb is None:
            raise OTError("compose: ops do not line up")
        la, lb = _clen(ca), _clen(cb)
        n = min(la, lb)
        ha, ta = _split(ca, n)
        hb, tb = _split(cb, n)
        if ha[0] == "r" and hb[0] == "r":
            res.retain(n)
        elif ha[0] == "i" and hb[0] == "r":
            res.insert(ha[1], ha[2])
        elif ha[0] == "r" and hb[0] == "d":
            res.delete(hb[1], hb[2])
        # insert followed by delete: cancels out
        ca = ta if la > n else next(ia, None)
        cb = tb if lb > n else next(ib, None)
    return res


def compose_all(ops, base_len=None):
    res = None
    for op in ops:
        res = op if res is None else compose(res, op)
    if res is None:
        res = Op().retain(base_len or 0)
    return res


def transform(a: Op, b: Op):
    """Concurrent ops on the same base -> (a', b', overlap).

    ``apply(b', apply(a, s)) == apply(a', apply(b, s))``.  ``overlap`` counts
    characters both ops wanted to delete (a cheap conflict signal).  When both
    insert at the same spot, ``a``'s insertion goes first.
    """
    if a.base_len != b.base_len:
        raise OTError("transform: base length mismatch")
    a1, b1 = Op(), Op()
    overlap = 0
    ia, ib = iter(a.comps), iter(b.comps)
    ca, cb = next(ia, None), next(ib, None)
    while ca is not None or cb is not None:
        if ca is not None and ca[0] == "i":
            a1.insert(ca[1], ca[2])
            b1.retain(len(ca[1]))
            ca = next(ia, None)
            continue
        if cb is not None and cb[0] == "i":
            a1.retain(len(cb[1]))
            b1.insert(cb[1], cb[2])
            cb = next(ib, None)
            continue
        if ca is None or cb is None:
            raise OTError("transform: ops do not line up")
        la, lb = _clen(ca), _clen(cb)
        n = min(la, lb)
        ha, ta = _split(ca, n)
        hb, tb = _split(cb, n)
        if ha[0] == "r" and hb[0] == "r":
            a1.retain(n)
            b1.retain(n)
        elif ha[0] == "d" and hb[0] == "d":
            overlap += n
        elif ha[0] == "d":
            a1.delete(ha[1], ha[2])
        else:
            b1.delete(hb[1], hb[2])
        ca = ta if la > n else next(ia, None)
        cb = tb if lb > n else next(ib, None)
    return a1, b1, overlap


def transform_pos(op: Op, pos: int, stick_right: bool = False) -> int:
    """Map a position in the base string to the target string."""
    i = 0  # base index
    j = 0  # target index
    for c in op.comps:
        if c[0] == "r":
            if pos < i + c[1]:
                return j + (pos - i)
            i += c[1]
            j += c[1]
        elif c[0] == "i":
            if pos == i and not stick_right:
                return j
            j += len(c[1])
        else:
            n = len(c[1])
            if pos < i + n:
                return j
            i += n
    return j + (pos - i)


# -- diffing ------------------------------------------------------------------
_TOKEN = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)


def _prefix_len(a: str, b: str) -> int:
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _suffix_len(a: str, b: str) -> int:
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[len(a) - mid:] == b[len(b) - mid:]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def simple_change(old: str, new: str):
    """(pos, removed, inserted) for the single contiguous change old -> new."""
    p = _prefix_len(old, new)
    s = _suffix_len(old[p:], new[p:])
    return p, old[p:len(old) - s], new[p:len(new) - s]


def _token_blocks(old, new):
    """Opcodes on character offsets, computed on word tokens."""
    ta = _TOKEN.findall(old)
    tb = _TOKEN.findall(new)
    sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
    offa = [0]
    for t in ta:
        offa.append(offa[-1] + len(t))
    offb = [0]
    for t in tb:
        offb.append(offb[-1] + len(t))
    blocks = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        blocks.append([tag, offa[i1], offa[i2], offb[j1], offb[j2]])
    # semantic cleanup: swallow tiny equal islands between two changes
    cleaned = []
    for k, b in enumerate(blocks):
        if (b[0] == "equal" and 0 < k < len(blocks) - 1 and (b[2] - b[1]) <= 2
                and blocks[k - 1][0] != "equal" and blocks[k + 1][0] != "equal"):
            b = ["replace", *b[1:]]
        if cleaned and cleaned[-1][0] != "equal" and b[0] != "equal":
            prev = cleaned[-1]
            cleaned[-1] = ["replace", prev[1], b[2], prev[3], b[4]]
        else:
            cleaned.append(b)
    return cleaned


def _line_blocks(old, new):
    la = old.splitlines(keepends=True)
    lb = new.splitlines(keepends=True)
    sm = difflib.SequenceMatcher(None, la, lb, autojunk=False)
    offa = [0]
    for t in la:
        offa.append(offa[-1] + len(t))
    offb = [0]
    for t in lb:
        offb.append(offb[-1] + len(t))
    return [[tag, offa[i1], offa[i2], offb[j1], offb[j2]]
            for tag, i1, i2, j1, j2 in sm.get_opcodes()]


def diff_op(old: str, old_attrs: list, new: str, attr, new_attrs=None) -> Op:
    """Build an op turning ``old`` into ``new``; new characters get ``attr``
    (or, if ``new_attrs`` is given, their attribution from it).

    The diff is word-based so that only genuinely changed words change hands.
    """
    op = Op()
    p = _prefix_len(old, new)
    # back off to a token boundary so that we do not split words needlessly
    def word_at(t, i):
        return 0 <= i < len(t) and t[i].isalnum()

    while p > 0 and word_at(old, p - 1) and (word_at(old, p) or word_at(new, p)):
        p -= 1
    s = _suffix_len(old[p:], new[p:])
    while s > 0 and word_at(old, len(old) - s) and (
            word_at(old, len(old) - s - 1) and len(old) - s - 1 >= p
            or word_at(new, len(new) - s - 1) and len(new) - s - 1 >= p):
        s -= 1
    op.retain(p)
    mo, mn = old[p:len(old) - s], new[p:len(new) - s]
    ma = old_attrs[p:len(old) - s]

    def emit(blocks, base_o, base_n, refine):
        for tag, i1, i2, j1, j2 in blocks:
            if tag == "equal":
                op.retain(i2 - i1)
            elif refine and tag == "replace" and (i2 - i1) + (j2 - j1) < 20000:
                emit(_token_blocks(mo[base_o + i1:base_o + i2], mn[base_n + j1:base_n + j2]),
                     base_o + i1, base_n + j1, False)
            else:
                txt = mn[base_n + j1:base_n + j2]
                if new_attrs is not None:
                    a0 = p + base_n + j1
                    op.insert(txt, new_attrs[a0:a0 + len(txt)])
                else:
                    op.insert(txt, [attr] * len(txt))
                op.delete(mo[base_o + i1:base_o + i2], ma[base_o + i1:base_o + i2])

    if mo or mn:
        if len(mo) + len(mn) < 20000:
            emit(_token_blocks(mo, mn), 0, 0, False)
        else:
            emit(_line_blocks(mo, mn), 0, 0, True)
    op.retain(s)
    return op
