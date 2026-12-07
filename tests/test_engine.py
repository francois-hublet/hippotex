import random
import tempfile
import os

from hippotex import ot
from hippotex.ot import Op
from hippotex.history import Project


def rand_op(text, rng, attr=9):
    op = Op()
    i = 0
    while i < len(text):
        r = rng.random()
        n = rng.randint(1, max(1, min(5, len(text) - i)))
        if r < 0.6:
            op.retain(n)
        else:
            op.delete(text[i:i + n], [0] * n)
        i += n
        if rng.random() < 0.3:
            s = "".join(rng.choice("abc xyz\n") for _ in range(rng.randint(1, 4)))
            op.insert(s, [attr] * len(s))
    if rng.random() < 0.5:
        op.insert("END", [attr] * 3)
    return op


def test_ot_properties():
    rng = random.Random(1)
    for _ in range(500):
        s = "".join(rng.choice("hello world\n") for _ in range(rng.randint(0, 30)))
        at = [1] * len(s)
        a, b = rand_op(s, rng, 2), rand_op(s, rng, 3)
        a1, b1, _ = ot.transform(a, b)
        x = ot.apply(b1, *ot.apply(a, s, at))
        y = ot.apply(a1, *ot.apply(b, s, at))
        assert x == y
        ab = ot.compose(a, b1)
        assert ot.apply(ab, s, at) == x
        ta, aa = ot.apply(a, s, at)
        assert ot.apply(ot.invert(a), ta, aa) == (s, at)
        # serialization round trip
        assert ot.apply(Op.from_json(a.to_json()), s, at) == (ta, aa)


def test_diff_op():
    rng = random.Random(2)
    words = "the quick brown fox jumps over lazy dog \\section{x} $a+b$ \n".split(" ")
    for _ in range(300):
        old = " ".join(rng.choice(words) for _ in range(rng.randint(0, 20)))
        new = " ".join(rng.choice(words) for _ in range(rng.randint(0, 20)))
        op = ot.diff_op(old, [1] * len(old), new, 7)
        t, a = ot.apply(op, old, [1] * len(old))
        assert t == new and len(a) == len(new)


def test_project_flow():
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "main.tex"), "w") as f:
            f.write("Hello world. This is a test.\n")
        p = Project(d)
        doc = p.docs["main.tex"]
        base = doc.attrs[0]
        assert p.kind(base) == "baseline"
        # human types
        doc.human_edit(5, "", ",", "self-insert")
        doc.human_edit(6, "", " dear", "self-insert")
        assert doc.text.startswith("Hello, dear world.")
        p.flush(doc)
        h = [e for e in p.entries if e.kind == "human"][0]
        # LLM rewrites the second sentence while the human edits the first
        v, snap = doc.version, doc.text
        s = snap.index("This")
        e = snap.index("\n")
        doc.human_edit(0, "Hello", "Hi", "other")
        eid = p.alloc_id()
        op, conflict = p.rewrite_op(doc, v, snap, s, e, "This is a fine experiment.", eid)
        assert not conflict
        p.apply_change(doc, op, "llm", "claude", {"prompt": "improve"}, eid=eid)
        assert doc.text == "Hi, dear world. This is a fine experiment.\n"
        assert doc.family_at(doc.text.index("fine")) == "llm"
        assert doc.family_at(doc.text.index("This")) == "neutral"
        # human edits inside the LLM text
        i = doc.text.index("fine")
        doc.human_edit(i, "fine", "great", "other")
        # roll back the LLM op underneath the human edit
        rid = p.revert(eid)
        assert rid is not None
        assert "test" in doc.text and "great" in doc.text, doc.text
        assert p.is_reverted(eid)
        # roll back the rollback
        p.revert(rid)
        assert "experiment" in doc.text
        # roll back the very first human edit (", dear")
        p.revert(h.id)
        assert doc.text.startswith("Hi world."), doc.text
        # reload from disk state
        p.flush_all()
        txt, attrs = doc.text, doc.attrs
        p2 = Project(d, scan=False)
        assert p2.docs["main.tex"].text == txt and p2.docs["main.tex"].attrs == attrs
        # replay from journal only
        os.remove(p.state_path)
        p3 = Project(d, scan=False)
        assert p3.docs["main.tex"].text == txt and p3.docs["main.tex"].attrs == attrs


def test_undo_restores_attribution():
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "a.tex"), "w") as f:
            f.write("one two three\n")
        p = Project(d)
        doc = p.docs["a.tex"]
        eid = p.alloc_id()
        op, _ = p.rewrite_op(doc, doc.version, doc.text, 4, 7, "TWO", eid)
        p.apply_change(doc, op, "llm", "claude", {}, eid=eid)
        before = (doc.text, list(doc.attrs))
        doc.human_edit(4, "TWO", "", "other")
        doc.undo()
        assert (doc.text, doc.attrs) == before
        doc.undo()  # undoes the LLM change -> logged rollback
        assert doc.text == "one two three\n"
        assert p.is_reverted(eid)
        doc.redo()
        assert doc.text == "one TWO three\n" and not p.is_reverted(eid)


def test_external_merge():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "a.tex")
        with open(path, "w") as f:
            f.write("alpha beta gamma\n")
        p = Project(d)
        doc = p.docs["a.tex"]
        doc.human_edit(0, "alpha", "ALPHA", "other")  # unsaved local edit
        p.sync_disk("a.tex", "alpha beta delta\n")
        assert doc.text == "ALPHA beta delta\n"
        assert doc.family_at(doc.text.index("delta")) == "llm"


def test_session_context():
    from hippotex.session import Session
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "a.tex"), "w") as f:
            f.write("one two three\n")
        p = Project(d)
        s = Session(p)
        argv, in_s, resumed = s.rewrite_argv("claude -p --no-session-persistence")
        assert in_s and not resumed and "--session-id" in argv
        assert "--no-session-persistence" not in argv
        assert s.rewrite_argv("llm -m x")[1] is False
        doc = p.docs["a.tex"]
        eid = p.alloc_id()
        op, _ = p.rewrite_op(doc, doc.version, doc.text, 4, 7, "TWO", eid)
        p.apply_change(doc, op, "llm", "claude", {"prompt": "shout"}, eid=eid)
        s.rewrite_succeeded(len(p.entries))
        assert s.rewrite_argv("claude -p")[2] is True        # resumes now
        doc.human_edit(4, "TWO", "2", "other")
        p.flush(doc)
        p.revert(eid)
        ctx = s.rewrite_context()
        assert "changed LLM-written text from #%d" % eid in ctx
        assert "ROLLED BACK #%d" % eid in ctx and "shout" in ctx
        s.write_context_file()
        assert os.path.exists(os.path.join(d, ".hippotex", "CONTEXT.md"))
        # persisted
        assert Session(p).data["rewrite_id"] == s.data["rewrite_id"]


def test_overleaf_sync_roundtrip():
    import shutil
    import subprocess
    from hippotex import overleaf

    def g(cwd, *a):
        return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True,
                              check=True).stdout
    with tempfile.TemporaryDirectory() as d:
        bare = os.path.join(d, "git.overleaf.com", "p1")
        os.makedirs(bare)
        g(bare, "init", "-q", "--bare", "-b", "master")
        a, b = os.path.join(d, "a"), os.path.join(d, "b")
        os.makedirs(a)
        with open(os.path.join(a, "main.tex"), "w") as f:
            f.write("one\ntwo\nthree\n")
        g(a, "init", "-q", "-b", "master")
        g(a, "-c", "user.name=A", "-c", "user.email=a@x", "commit", "-q", "--allow-empty", "-m", "0")
        g(a, "remote", "add", "origin", bare)
        info = overleaf.detect(a)
        assert info and info["project_id"] == "p1"
        os.makedirs(os.path.join(a, ".hippotex"))
        r = overleaf.run_sync(info, a, "tok", "first")
        assert r["ok"] and r["pushed"] and r["committed"]
        assert ".hippotex" not in g(a, "status", "--porcelain")
        g(d, "clone", "-q", bare, b)
        with open(os.path.join(b, "main.tex"), "w") as f:
            f.write("one\nTWO\nthree\n")
        g(b, "-c", "user.name=Bea", "-c", "user.email=b@x", "commit", "-qam", "b")
        g(b, "push", "-q")
        r = overleaf.run_sync(info, a, "tok", "second")
        assert r["ok"] and r["pulled"] == ["main.tex"] and r["authors"] == ["Bea"]
        # conflicting edits
        with open(os.path.join(a, "main.tex"), "w") as f:
            f.write("one\nmine\nthree\n")
        g(b, "pull", "-q")
        with open(os.path.join(b, "main.tex"), "w") as f:
            f.write("one\ntheirs\nthree\n")
        g(b, "-c", "user.name=Bea", "-c", "user.email=b@x", "commit", "-qam", "b2")
        g(b, "push", "-q")
        r = overleaf.run_sync(info, a, "tok", "third")
        assert not r["ok"] and r["conflicts"] == ["main.tex"]
        r = overleaf.run_sync(info, a, "tok", "third", strategy="ours")
        assert r["ok"] and r["pushed"]
        assert open(os.path.join(a, "main.tex")).read() == "one\nmine\nthree\n"
        shutil.rmtree(b)


def test_aidetect_paragraphs():
    from hippotex.aidetect import detex, paragraphs, MIN_WORDS
    assert detex(r"As shown in~\cite{knuth84}, the \emph{hippo} swims $x^2$ fast % note") == \
        "As shown in, the hippo swims x fast"
    assert detex("a \\begin{equation}E=mc^2\\end{equation} b \\\\[1pt] 50\\% ``q''") == \
        "a b 50% \u201cq\u201d"
    words = " ".join(["word"] * MIN_WORDS)
    t = "\\documentclass{article}\n" + words + "\n\\begin{document}\n\n" + words + \
        "\n\nshort one\n\n\\section{X}\n" + words + "\n\\end{document}\n" + words
    ps = paragraphs(t, "main.tex")
    assert len(ps) == 2                    # preamble, short paragraph, after \end{document} skipped
    assert t[ps[0][0]:].startswith("word") and t[ps[1][0]:].startswith("\\section")
    assert paragraphs(words, "refs.bib") == []
