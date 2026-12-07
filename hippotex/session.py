"""Persistent LLM context for a project.

Two Claude conversations live per project and survive restarts
(ids in ``.hippotex/session.json``):

* the **rewrite session**: every ``C-c C-r`` request is a new turn of the same
  conversation (``claude -p --resume <id>``), so the model remembers earlier
  instructions and its own earlier rewrites;
* the **agent session**: the interactive ``claude`` in the terminal is started
  with ``--resume <id>``, so the conversation picks up where it stopped.

Two live processes cannot safely append to one transcript, so the sessions are
bridged through the journal: each rewrite prompt starts with what happened since
the previous turn (your edits to its text, rollbacks, agent changes), and the
agent is pointed at ``.hippotex/CONTEXT.md``, a running change log that
includes every rewrite prompt and every rollback.
"""
import json
import os
import shlex
import time
import uuid

from .history import KINDS

AGENT_NOTE = (
    "You are running inside hippotex, a LaTeX editor. hippotex logs every change to the "
    "project and who made it: the user, the editor's rewrite LLM, or you (the terminal "
    "agent). The file .hippotex/CONTEXT.md is the always up-to-date change log: LLM "
    "rewrites with their prompts, rollbacks the user made, edits the user made to "
    "LLM-written text, and which passages are currently LLM-written. Read it whenever you "
    "need to know what changed recently or what the user likes and dislikes. Never edit "
    "files inside .hippotex/. Your own file edits are detected, logged as agent changes "
    "and can be rolled back by the user."
)


def _snip(s, n=90):
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def describe_change(op, max_items=4):
    """Readable summary of an op: “old” → “new”; +“added”; −“removed”."""
    parts = []
    reps = op.replacements()
    for _pos, dele, ins, _a in reps[:max_items]:
        d, i = _snip(dele, 70), _snip(ins, 70)
        if d and i:
            parts.append(f"“{d}” → “{i}”")
        elif i:
            parts.append(f"+“{i}”")
        elif d:
            parts.append(f"−“{d}”")
        else:
            parts.append("whitespace")
    if len(reps) > max_items:
        parts.append(f"… ({len(reps) - max_items} more)")
    return "; ".join(parts)


def _is_claude(argv):
    return bool(argv) and os.path.basename(argv[0]) == "claude"


class Session:
    def __init__(self, project):
        self.project = project
        self.path = os.path.join(project.meta_dir, "session.json")
        self.context_path = os.path.join(project.meta_dir, "CONTEXT.md")
        self.data = {"rewrite_id": None, "rewrite_started": False, "rewrite_cursor": 0,
                     "rewrite_turns": 0, "agent_id": None, "agent_started": False}
        try:
            with open(self.path, encoding="utf-8") as f:
                self.data.update(json.load(f))
        except (OSError, ValueError):
            pass
        if not self.data["rewrite_id"]:
            self.new_rewrite_session(save=False)
        if not self.data["agent_id"]:
            self.new_agent_session(save=False)
        self.save()

    def save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)

    # -- session ids ------------------------------------------------------------
    def new_rewrite_session(self, save=True):
        self.data.update(rewrite_id=str(uuid.uuid4()), rewrite_started=False, rewrite_turns=0,
                         rewrite_cursor=max(0, len(self.project.entries) - 30))
        if save:
            self.save()

    def new_agent_session(self, save=True):
        self.data.update(agent_id=str(uuid.uuid4()), agent_started=False)
        if save:
            self.save()

    @property
    def turns(self):
        return self.data["rewrite_turns"]

    def rewrite_argv(self, command):
        """(argv, in_session, resumed) for a rewrite turn of the persistent session.

        For non-claude commands (or a claude command that picks its own session)
        the command is used unchanged and runs statelessly."""
        try:
            argv = shlex.split(command)
        except ValueError:
            return None, False, False
        if not _is_claude(argv) or any(a in argv for a in ("--resume", "-r", "--session-id",
                                                           "--continue", "-c")):
            return argv, False, False
        # the conversation must be saved to be resumable
        argv = [a for a in argv if a != "--no-session-persistence"]
        if self.data["rewrite_started"]:
            return argv + ["--resume", self.data["rewrite_id"]], True, True
        return argv + ["--session-id", self.data["rewrite_id"]], True, False

    def rewrite_succeeded(self, cursor):
        self.data["rewrite_started"] = True
        self.data["rewrite_turns"] += 1
        self.data["rewrite_cursor"] = cursor
        self.save()

    def agent_argv(self, command):
        """(argv, resumed) for the terminal."""
        try:
            argv = shlex.split(command)
        except ValueError:
            argv = []
        if not argv:
            return [os.environ.get("SHELL", "/bin/bash")], False
        if not _is_claude(argv):
            return argv, False
        if "--append-system-prompt" not in argv:
            argv += ["--append-system-prompt", AGENT_NOTE]
        if any(a in argv for a in ("--resume", "-r", "--continue", "-c", "--session-id",
                                   "-p", "--print")):
            return argv, False   # the user chose the session themselves
        resumed = self.data["agent_started"]
        argv += ["--resume" if resumed else "--session-id", self.data["agent_id"]]
        self.data["agent_started"] = True
        self.save()
        return argv, resumed

    # -- the change log, as text for an LLM ---------------------------------------
    def describe_entry(self, e):
        p = self.project
        where = f"{e.file}:{e.meta.get('line', 1)}"
        change = describe_change(e.op)
        rolled = " [later rolled back]" if p.is_reverted(e.id) else ""
        if e.kind == "llm":
            return (f"#{e.id} rewrite LLM ({e.author}) at {where}, instruction "
                    f"“{_snip(e.meta.get('prompt', ''), 160)}”: {change}{rolled}")
        if e.kind == "revert":
            t = p.by_id.get(e.meta.get("target"))
            what = ""
            if t is not None:
                label = {"llm": "the rewrite LLM's change", "agent": "the terminal agent's change",
                         "human": "their own edit", "revert": "a rollback"}.get(t.kind, "a change")
                what = f" ({label}"
                if t.meta.get("prompt"):
                    what += f" for “{_snip(t.meta['prompt'], 120)}”"
                what += ")"
            return f"#{e.id} the user ROLLED BACK #{e.meta.get('target')}{what}{rolled}"
        if e.kind == "human":
            touched = sorted({a for c in e.op.comps if c[0] == "d" for a in c[2]
                              if p.family(a) == "llm"})
            extra = ""
            if touched:
                extra = " — this changed LLM-written text from " + ", ".join(f"#{t}" for t in touched)
            return f"#{e.id} the user edited {where}: {change}{extra}{rolled}"
        if e.kind == "agent":
            return f"#{e.id} the terminal agent ({e.author}) edited {where}: {change}{rolled}"
        if e.kind == "overleaf":
            return f"#{e.id} a coauthor on Overleaf ({e.author}) edited {where}: {change}{rolled}"
        if e.kind == "external":
            return f"#{e.id} {where} changed outside hippotex: {change}"
        return None

    def digest(self, start=0, limit=40):
        lines = [self.describe_entry(e) for e in self.project.entries[start:]]
        lines = [x for x in lines if x]
        if len(lines) > limit:
            lines = [f"(… {len(lines) - limit} earlier changes omitted)"] + lines[-limit:]
        return "\n".join("- " + x if not x.startswith("(") else x for x in lines)

    def rewrite_context(self):
        """Text prepended to a rewrite prompt (empty if nothing new)."""
        d = self.digest(self.data["rewrite_cursor"], limit=30)
        if not d:
            return ""
        head = ("Changes in the project since your previous rewrite in this conversation "
                "(from hippotex's change log; learn from rollbacks and from how the user "
                "edited your text):") if self.data["rewrite_started"] else \
            "Recent change log of this project (from hippotex):"
        return head + "\n" + d + "\n"

    # -- CONTEXT.md for the terminal agent --------------------------------------------
    def llm_passages(self, doc):
        """{entry id: [(first line, last line)]} of LLM-written text in ``doc``."""
        fam = self.project.family
        out = {}
        line = 1
        cur = None   # (id, start line)
        text = doc.text
        for i, a in enumerate(doc.attrs):
            is_llm = fam(a) == "llm"
            if cur and (not is_llm or a != cur[0]):
                out.setdefault(cur[0], []).append((cur[1], line))
                cur = None
            if is_llm and cur is None:
                cur = (a, line)
            if text[i] == "\n":
                line += 1
        if cur:
            out.setdefault(cur[0], []).append((cur[1], line))
        # merge ranges per id
        for k, rs in out.items():
            merged = []
            for s, e in rs:
                if merged and s <= merged[-1][1] + 1:
                    merged[-1] = (merged[-1][0], max(e, merged[-1][1]))
                else:
                    merged.append((s, e))
            out[k] = merged
        return out

    def write_context_file(self):
        p = self.project
        out = ["# hippotex change log", "",
               "_Auto-generated by hippotex; do not edit. Newest changes last._", "",
               AGENT_NOTE, "", "## Files", ""]
        for rel, doc in sorted(p.docs.items()):
            s = doc.shares()
            line = (f"- `{rel}`: {s.get('human', 0):.0%} written by the user, "
                    f"{s.get('llm', 0):.0%} by an LLM, {s.get('neutral', 0):.0%} original")
            pas = self.llm_passages(doc)
            if pas:
                bits = []
                for eid, rs in sorted(pas.items()):
                    k = KINDS.get(p.kind(eid), KINDS["unknown"])[0]
                    bits.append(f"#{eid} ({k}) lines " + ", ".join(
                        f"{a}" if a == b else f"{a}–{b}" for a, b in rs))
                line += "; LLM-written now: " + "; ".join(bits)
            out.append(line)
        out += ["", "## Changes", "", self.digest(0, limit=80) or "(none yet)", ""]
        out.append(f"_Updated {time.strftime('%Y-%m-%d %H:%M:%S')}_")
        tmp = self.context_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(out))
        os.replace(tmp, self.context_path)
