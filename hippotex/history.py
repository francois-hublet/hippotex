"""Provenance engine: the journal of every change and who made it.

Everything lives in ``<project>/.hippotex/``:

* ``journal.jsonl`` – append-only log; one line per change (human editing
  session, LLM rewrite, agent/external change, rollback).  Each line stores
  an invertible OT operation, so any change can be rolled back later, even
  underneath subsequent edits.
* ``state.json``    – cache of the current text and per-character
  attribution of every tracked file (can be rebuilt from the journal).

This module is Qt-free so that it can be tested and reused headlessly.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from . import ot
from .ot import Op

META_DIR = ".hippotex"
TRACKED_EXT = {".tex", ".bib", ".sty", ".cls", ".ltx", ".bbx", ".cbx", ".txt", ".md"}
SKIP_DIRS = {".git", ".hippotex", "node_modules", "__pycache__", ".venv", "venv", "build", "_minted"}

# kind -> (label, family).  family is what the colours and stats care about.
KINDS = {
    "baseline": ("original", "neutral"),
    "human": ("you", "human"),
    "llm": ("LLM rewrite", "llm"),
    "agent": ("agent", "llm"),
    "external": ("external", "neutral"),
    "revert": ("rollback", "human"),
    "overleaf": ("Overleaf", "human"),
    "unknown": ("unknown", "neutral"),
}

HUMAN_IDLE_FLUSH = 20.0   # seconds of inactivity that close a human editing session
HUMAN_JUMP_FLUSH = 600    # an edit this many chars away starts a new session


@dataclass
class Entry:
    id: int
    file: str
    kind: str
    author: str
    time: float
    op: Op
    meta: dict = field(default_factory=dict)

    def to_json(self):
        return {"id": self.id, "file": self.file, "kind": self.kind, "author": self.author,
                "time": self.time, "meta": self.meta, "op": self.op.to_json()}

    @classmethod
    def from_json(cls, d):
        return cls(d["id"], d["file"], d["kind"], d.get("author", ""), d.get("time", 0.0),
                   Op.from_json(d["op"]), d.get("meta", {}))

    @property
    def family(self):
        return KINDS.get(self.kind, KINDS["unknown"])[1]


def _snippet(s: str, n=48):
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def describe_op(op: Op) -> str:
    ins = [c[1] for c in op.comps if c[0] == "i"]
    dels = [c[1] for c in op.comps if c[0] == "d"]
    if ins and not dels:
        return "+ " + _snippet(" ".join(ins))
    if dels and not ins:
        return "− " + _snippet(" ".join(dels))
    if ins:
        return "~ " + _snippet(" ".join(ins))
    return "(no change)"


class DocState:
    """Text + attribution of one file, plus session-local editing history."""

    def __init__(self, project: "Project", rel: str, text: str = "", attrs=None):
        self.project = project
        self.rel = rel
        self.text = text
        self.attrs = list(attrs) if attrs is not None else [0] * len(text)
        self.history: list[Op] = []          # every op applied this session
        self.pending: Op | None = None        # open human editing session
        self.pending_id: int | None = None
        self.pending_last = 0.0
        self.pending_pos = 0
        self._snap = None                     # (text, attrs) when pending opened
        self.disk_text: str | None = None
        self.disk_version: int | None = None
        self.undo_stack: list[dict] = []
        self.redo_stack: list[dict] = []
        self.listeners = []                   # fn(doc, op) after programmatic changes

    @property
    def version(self):
        return len(self.history)

    @property
    def path(self):
        return os.path.join(self.project.root, self.rel)

    # -- low level ----------------------------------------------------------
    def _commit(self, op: Op):
        self.text, self.attrs = ot.apply(op, self.text, self.attrs)
        self.history.append(op)

    def _notify(self, op: Op):
        for fn in list(self.listeners):
            fn(self, op)

    def _open_pending(self, pos: int):
        now = time.time()
        if self.pending is not None and (
                now - self.pending_last > HUMAN_IDLE_FLUSH
                or abs(pos - self.pending_pos) > HUMAN_JUMP_FLUSH):
            self.project.flush(self)
        if self.pending is None:
            self.pending_id = self.project.alloc_id()
            self.pending = Op().retain(len(self.text))
            self._snap = (self.text, list(self.attrs))
        self.pending_last = now
        self.pending_pos = pos

    def _push_undo(self, entry: dict, amalgamate=False):
        top = self.undo_stack[-1] if self.undo_stack else None
        if (amalgamate and top and top.get("jid") is None and top.get("cmd") == entry.get("cmd")
                and top.get("n", 1) < 20):
            top["op"] = ot.compose(top["op"], entry["op"])
            top["n"] = top.get("n", 1) + 1
        else:
            self.undo_stack.append(entry)
            if len(self.undo_stack) > 2000:
                del self.undo_stack[:500]

    # -- human edits --------------------------------------------------------
    def human_edit(self, pos: int, removed: str, inserted: str, cmd: str = "other"):
        """The user changed ``removed`` at ``pos`` into ``inserted`` (already
        visible in the editor; this records it)."""
        self._open_pending(pos)
        pid = self.pending_id
        op = Op().retain(pos)
        op.insert(inserted, [pid] * len(inserted))
        op.delete(removed, self.attrs[pos:pos + len(removed)])
        op.retain(len(self.text) - pos - len(removed))
        self._commit(op)
        self.pending = ot.compose(self.pending, op)
        self._push_undo({"op": op, "jid": None, "cmd": cmd, "n": 1},
                        amalgamate=cmd in ("self-insert", "delete-char", "backward-delete-char"))
        self.redo_stack.clear()
        return op

    def _apply_human_op(self, op: Op):
        rng = op.changed_range()
        self._open_pending(rng[0] if rng else 0)
        self._commit(op)
        self.pending = ot.compose(self.pending, op)
        self._notify(op)

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        e = self.undo_stack.pop()
        if e.get("jid") is not None:
            rid = self.project.revert(e["jid"], push_undo=False)
            if rid is not None:
                self.redo_stack.append({"op": None, "jid": rid})
        else:
            inv = ot.invert(e["op"])
            self._apply_human_op(inv)
            self.redo_stack.append({"op": inv, "jid": None})
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        e = self.redo_stack.pop()
        if e.get("jid") is not None:
            rid = self.project.revert(e["jid"], push_undo=False)
            if rid is not None:
                self.undo_stack.append({"op": None, "jid": rid})
        else:
            inv = ot.invert(e["op"])
            self._apply_human_op(inv)
            self.undo_stack.append({"op": inv, "jid": None, "cmd": "redo"})
        return True

    # -- disk ------------------------------------------------------------------
    def mark_saved(self):
        self.disk_text = self.text
        self.disk_version = self.version

    def local_changes(self) -> Op:
        """Op from the on-disk text to the current text."""
        if self.disk_text is None or self.disk_text == self.text:
            return Op().retain(len(self.text))
        if self.disk_version is not None:
            return ot.compose_all(self.history[self.disk_version:], len(self.disk_text))
        return ot.diff_op(self.disk_text, [0] * len(self.disk_text), self.text, 0)

    # -- queries -------------------------------------------------------------
    def family_at(self, i: int) -> str:
        if 0 <= i < len(self.attrs):
            return self.project.family(self.attrs[i])
        return "neutral"

    def shares(self):
        """Fraction of characters per family."""
        counts: dict[int, int] = {}
        for a in self.attrs:
            counts[a] = counts.get(a, 0) + 1
        fam: dict[str, int] = {}
        for a, n in counts.items():
            f = self.project.family(a)
            fam[f] = fam.get(f, 0) + n
        total = max(1, len(self.attrs))
        return {k: v / total for k, v in fam.items()}

    def spans_of(self, eid: int):
        """Current [start, end) spans attributed to entry ``eid``."""
        out = []
        start = None
        for i, a in enumerate(self.attrs):
            if a == eid:
                if start is None:
                    start = i
            elif start is not None:
                out.append((start, i))
                start = None
        if start is not None:
            out.append((start, len(self.attrs)))
        return out


class Project:
    def __init__(self, root: str, scan=True):
        self.root = os.path.abspath(root)
        self.meta_dir = os.path.join(self.root, META_DIR)
        os.makedirs(self.meta_dir, exist_ok=True)
        self.journal_path = os.path.join(self.meta_dir, "journal.jsonl")
        self.state_path = os.path.join(self.meta_dir, "state.json")
        self.entries: list[Entry] = []
        self.by_id: dict[int, Entry] = {}
        self.docs: dict[str, DocState] = {}
        self.next_id = 1
        self.listeners = []   # fn(event: str, payload)
        self._write_gitignore()
        self._load()
        if scan:
            for rel in self.scan_files():
                self.ensure_doc(rel)

    # -- setup -------------------------------------------------------------
    def _write_gitignore(self):
        gi = os.path.join(self.meta_dir, ".gitignore")
        if not os.path.exists(gi):
            with open(gi, "w") as f:
                f.write("build/\n")

    def scan_files(self):
        out = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            depth = os.path.relpath(dirpath, self.root).count(os.sep)
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                           and depth < 4]
            for fn in filenames:
                if os.path.splitext(fn)[1].lower() in TRACKED_EXT:
                    out.append(os.path.relpath(os.path.join(dirpath, fn), self.root))
            if len(out) > 400:
                break
        return sorted(out)

    def is_tracked(self, rel: str) -> bool:
        return (os.path.splitext(rel)[1].lower() in TRACKED_EXT
                and not rel.startswith(META_DIR) and not rel.startswith(".."))

    def _load(self):
        if os.path.exists(self.journal_path):
            with open(self.journal_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = Entry.from_json(json.loads(line))
                    except (ValueError, KeyError):
                        continue
                    self.entries.append(e)
                    self.by_id[e.id] = e
        self.next_id = max([e.id for e in self.entries], default=0) + 1
        state = None
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as f:
                    state = json.load(f)
            except ValueError:
                state = None
        if state and state.get("journal_len") == len(self.entries):
            self.next_id = max(self.next_id, state.get("next_id", 1))
            for rel, d in state.get("docs", {}).items():
                doc = DocState(self, rel, d["text"], ot.rle_decode(d["attrs"]))
                self.docs[rel] = doc
                if d.get("pending"):
                    doc.pending = Op.from_json(d["pending"])
                    doc.pending_id = d["pending_id"]
                    doc.pending_last = time.time()
                    self.flush(doc)
        else:
            self._replay()

    def _replay(self):
        texts: dict[str, tuple[str, list]] = {}
        for e in self.entries:
            t, a = texts.get(e.file, ("", []))
            try:
                texts[e.file] = ot.apply(e.op, t, a)
            except ot.OTError:
                # corrupt history for this file: restart it from this point
                texts[e.file] = ("", [])
        for rel, (t, a) in texts.items():
            self.docs[rel] = DocState(self, rel, t, a)

    # -- ids & lookup ----------------------------------------------------
    def alloc_id(self) -> int:
        i = self.next_id
        self.next_id += 1
        return i

    def kind(self, eid) -> str:
        e = self.by_id.get(eid)
        if e is not None:
            return e.kind
        for d in self.docs.values():
            if d.pending_id == eid:
                return "human"
        return "unknown"

    def family(self, eid) -> str:
        return KINDS.get(self.kind(eid), KINDS["unknown"])[1]

    def describe(self, eid) -> str:
        e = self.by_id.get(eid)
        if e is None:
            if self.kind(eid) == "human":
                return "you · editing now"
            return "unknown origin"
        when = time.strftime("%d %b %H:%M", time.localtime(e.time))
        label = KINDS.get(e.kind, KINDS["unknown"])[0]
        s = f"#{e.id} · {label}"
        if e.author and e.kind not in ("human", "baseline"):
            s += f" ({e.author})"
        s += f" · {when}"
        if e.meta.get("prompt"):
            s += f"\n“{_snippet(e.meta['prompt'], 80)}”"
        return s

    def is_reverted(self, eid, _seen=None) -> bool:
        _seen = _seen or set()
        if eid in _seen:
            return False
        _seen.add(eid)
        for e in self.entries:
            if e.kind == "revert" and e.meta.get("target") == eid:
                if not self.is_reverted(e.id, _seen):
                    return True
        return False

    # -- documents -----------------------------------------------------------
    def ensure_doc(self, rel: str, new_kind="baseline", author="") -> DocState:
        """Make sure ``rel`` is tracked and in sync with the disk.

        A file seen for the first time is logged as ``new_kind`` ("baseline"
        for files that predate hippotex, "agent" for files the agent creates)."""
        path = os.path.join(self.root, rel)
        disk = None
        if os.path.exists(path):
            disk = read_text(path)
        doc = self.docs.get(rel)
        if doc is None:
            doc = DocState(self, rel)
            self.docs[rel] = doc
            if disk:
                eid = self.alloc_id()
                op = Op().insert(disk, [eid] * len(disk))
                summary = "file imported" if new_kind == "baseline" else "file created"
                self._append(doc, Entry(eid, rel, new_kind, author, time.time(), op,
                                        {"summary": summary}), op, push_undo=False)
        elif disk is not None and disk != doc.text:
            doc.disk_text = doc.text
            doc.disk_version = doc.version
            self.sync_disk(rel, disk, kind="external", author="outside hippotex")
        if disk is not None:
            doc.disk_text = disk
            doc.disk_version = doc.version if disk == doc.text else None
        return doc

    # -- journal -------------------------------------------------------------
    def _append(self, doc: DocState, entry: Entry, op: Op, push_undo=True, notify=True):
        doc._commit(op)
        self.entries.append(entry)
        self.by_id[entry.id] = entry
        with open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry.to_json(), ensure_ascii=False) + "\n")
        if push_undo:
            doc.undo_stack.append({"op": op, "jid": entry.id})
            doc.redo_stack.clear()
        if notify:
            doc._notify(op)
        self.save_state()
        self._emit("entry", entry)
        return entry

    def _emit(self, ev, payload):
        for fn in list(self.listeners):
            fn(ev, payload)

    def flush(self, doc: DocState, save=True):
        """Close the open human editing session of ``doc`` into the journal."""
        if doc.pending is None:
            return None
        op, eid = doc.pending, doc.pending_id
        snap = doc._snap
        doc.pending = None
        doc.pending_id = None
        doc._snap = None
        if op.is_noop() or (snap is not None and snap[0] == doc.text and snap[1] == doc.attrs):
            return None
        if snap is not None:
            # keystroke-level composition can leave delete/re-insert noise
            # (e.g. kill + undo): log the minimal equivalent op if it is exact
            try:
                mini = ot.diff_op(snap[0], snap[1], doc.text, None, new_attrs=doc.attrs)
                t2, a2 = ot.apply(mini.copy(), snap[0], list(snap[1]))
                if t2 == doc.text and a2 == doc.attrs:
                    ot.apply(mini, snap[0], list(snap[1]))
                    op = mini
            except ot.OTError:
                pass
        rng = op.changed_range()
        line = doc.text.count("\n", 0, rng[0]) + 1 if rng else 1
        entry = Entry(eid, doc.rel, "human", os.environ.get("USER", "you"), doc.pending_last, op,
                      {"summary": describe_op(op), "line": line})
        self.entries.append(entry)
        self.by_id[eid] = entry
        with open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry.to_json(), ensure_ascii=False) + "\n")
        if save:
            self.save_state()
        self._emit("entry", entry)
        return entry

    def flush_all(self):
        for d in self.docs.values():
            self.flush(d, save=False)
        self.save_state()

    def flush_idle(self):
        now = time.time()
        for d in self.docs.values():
            if d.pending is not None and now - d.pending_last > HUMAN_IDLE_FLUSH:
                self.flush(d)

    def save_state(self):
        docs = {}
        for rel, d in self.docs.items():
            docs[rel] = {"text": d.text, "attrs": ot.rle_encode(d.attrs),
                         "pending": d.pending.to_json() if d.pending is not None else None,
                         "pending_id": d.pending_id}
        data = {"journal_len": len(self.entries), "next_id": self.next_id, "docs": docs}
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, self.state_path)

    # -- programmatic changes ------------------------------------------------
    def apply_change(self, doc: DocState, op: Op, kind: str, author: str, meta: dict,
                     eid: int | None = None, push_undo=True) -> Entry:
        self.flush(doc, save=False)
        eid = eid if eid is not None else self.alloc_id()
        rng = op.changed_range()
        meta = dict(meta)
        meta.setdefault("summary", describe_op(op))
        meta.setdefault("line", (doc.text.count("\n", 0, rng[0]) + 1) if rng else 1)
        entry = Entry(eid, doc.rel, kind, author, time.time(), op, meta)
        return self._append(doc, entry, op, push_undo=push_undo)

    def sync_disk(self, rel: str, disk_text: str, kind="agent", author="terminal"):
        """The file changed on disk behind our back: merge it in and log it."""
        doc = self.docs.get(rel)
        if doc is None:
            return self.ensure_doc(rel) and None
        if doc.disk_text is None:
            doc.disk_text, doc.disk_version = doc.text, doc.version
        if disk_text == doc.disk_text:
            return None
        base = doc.disk_text
        eid = self.alloc_id()
        dop = ot.diff_op(base, [0] * len(base), disk_text, eid)
        local = doc.local_changes()
        dop2, _, overlap = ot.transform(dop, local)
        entry = None
        if not dop2.is_noop():
            entry = self.apply_change(doc, dop2, kind, author, {"overlap": overlap}, eid=eid)
        doc.disk_text = disk_text
        doc.disk_version = doc.version if doc.text == disk_text else None
        return entry

    # -- rollbacks -------------------------------------------------------------
    def revert_preview(self, eid: int):
        """(op, overlap, doc) that would roll back entry ``eid`` now."""
        e = self.by_id[eid]
        if self.is_reverted(eid):
            raise ValueError(f"#{eid} is already rolled back; roll back its rollback instead")
        doc = self.docs[e.file]
        self.flush(doc)
        inv = ot.invert(e.op)
        overlap = 0
        seen = False
        for x in self.entries:
            if x.id == eid:
                seen = True
                continue
            if seen and x.file == e.file:
                inv, _, ov = ot.transform(inv, x.op)
                overlap += ov
        return inv, overlap, doc

    def revert(self, eid: int, push_undo=True, author="you", op=None):
        e = self.by_id.get(eid)
        if e is None:
            return None
        if op is None:
            op, overlap, doc = self.revert_preview(eid)
        else:
            doc, overlap = self.docs[e.file], 0
        if op.is_noop():
            return None
        label = KINDS.get(e.kind, KINDS["unknown"])[0]
        meta = {"target": eid, "overlap": overlap,
                "summary": f"rolled back #{eid} ({label})"}
        entry = self.apply_change(doc, op, "revert", author, meta, push_undo=push_undo)
        return entry.id

    # -- LLM rewrites ----------------------------------------------------------
    def rewrite_op(self, doc: DocState, base_version: int, base_text: str, start: int, end: int,
                   new_region: str, eid: int):
        """Op replacing base_text[start:end] by new_region, rebased onto the
        current document.  Returns (op, conflict)."""
        old_region = base_text[start:end]
        rop = Op().retain(start)
        rop.extend(ot.diff_op(old_region, [0] * len(old_region), new_region, eid))
        rop.retain(len(base_text) - end)
        local = ot.compose_all(doc.history[base_version:], len(base_text))
        rop2, _, _ = ot.transform(rop, local)
        s2 = ot.transform_pos(local, start)
        e2 = ot.transform_pos(local, end)
        conflict = doc.text[s2:e2] != old_region
        return rop2, conflict


def read_text(path: str) -> str:
    with open(path, "rb") as f:
        data = f.read()
    try:
        s = data.decode("utf-8")
    except UnicodeDecodeError:
        s = data.decode("latin-1")
    return s.replace("\r\n", "\n")
