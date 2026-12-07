"""Running an LLM command-line tool to rewrite a passage."""
import re
import shlex

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

START, END = "<<<HIPPO_START>>>", "<<<HIPPO_END>>>"
INSERT = "<<<HIPPO_INSERT_HERE>>>"
CONTEXT_CHARS = 12000

INSTRUCTIONS = """You are a careful LaTeX co-author working inside the hippotex editor.
{task}
Return ONLY the new text{only}. No explanations, no markdown code fences, no markers.
Keep the LaTeX valid. Preserve commands, labels, citations, references and comments
unless the instruction asks you to change them. Match the surrounding style.

{context}Instruction: {instruction}

File: {file}
=====
{body}
====="""


SESSION_NOTE = ("This is a persistent conversation: earlier messages are previous rewrite "
                "requests for this same project. Keep the user's preferences consistent.\n")


def build_prompt(text, start, end, instruction, filename, context="", in_session=False,
                 insert=False):
    whole = start == 0 and end == len(text)
    if insert and text:
        task = (f"Write NEW text to insert at the position marked {INSERT}, following the "
                f"instruction; the rest of the file is context and stays unchanged.")
        only = " to insert (nothing before or after it)"
        a = max(0, start - CONTEXT_CHARS)
        b = min(len(text), start + CONTEXT_CHARS)
        body = ("[…]\n" if a else "") + text[a:start] + INSERT + text[start:b] + \
            ("\n[…]" if b < len(text) else "")
    elif whole:
        task = "Rewrite the whole file below according to the instruction."
        only = " of the complete file"
        body = text
    else:
        task = (f"Rewrite ONLY the passage between {START} and {END} according to the "
                f"instruction; the rest of the file is context.")
        only = " that replaces the marked passage"
        a = max(0, start - CONTEXT_CHARS)
        b = min(len(text), end + CONTEXT_CHARS)
        body = ("[…]\n" if a else "") + text[a:start] + START + text[start:end] + END + \
            text[end:b] + ("\n[…]" if b < len(text) else "")
    ctx = (SESSION_NOTE if in_session else "") + (context + "\n" if context else "")
    return INSTRUCTIONS.format(task=task, only=only, instruction=instruction.strip(),
                               file=filename, body=body, context=ctx)


def clean_output(out, original):
    s = out.strip("\n")
    m = re.match(r"^\s*```[a-zA-Z]*\n(.*?)\n```\s*$", s, re.S)
    if m:
        s = m.group(1)
    s = s.replace(START, "").replace(END, "")
    lead = re.match(r"\s*", original).group(0)
    trail = re.search(r"\s*$", original).group(0)
    return lead + s.strip() + trail


def fit_insertion(out, text, pos):
    """Clean an insertion and fit it to the surrounding whitespace."""
    s = clean_output(out, "").replace(INSERT, "")
    if not s:
        return s
    before = text[pos - 1] if pos > 0 else "\n"
    after = text[pos] if pos < len(text) else "\n"
    multiline = "\n" in s
    if before == "\n":
        if multiline and after != "\n":
            s += "\n"
    elif before not in " \t" and not multiline:
        s = " " + s
    elif multiline:
        s = "\n" + s
    if not multiline and after not in " \t\n.,;:)}]" :
        s += " "
    return s


class RewriteJob(QObject):
    done = Signal(object)

    def __init__(self, command, cwd, prompt, parent=None, extra_args=()):
        super().__init__(parent)
        self.command = command
        self.extra_args = list(extra_args)
        self.argv = None   # overrides command when set
        self.cwd = cwd
        self.prompt = prompt
        self.output = ""
        self.error = ""
        self.ok = False
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(cwd)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("NO_COLOR", "1")
        self.proc.setProcessEnvironment(env)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._error)
        self.data = {}   # caller bookkeeping

    @property
    def author(self):
        try:
            return shlex.split(self.command)[0].rsplit("/", 1)[-1]
        except (ValueError, IndexError):
            return "llm"

    def start(self):
        try:
            argv = list(self.argv) if self.argv else shlex.split(self.command) + self.extra_args
        except ValueError as e:
            self.error = f"bad command: {e}"
            self.done.emit(self)
            return
        if not argv:
            self.error = "no rewrite command configured"
            self.done.emit(self)
            return
        self.proc.start(argv[0], argv[1:])
        self.proc.write(self.prompt.encode("utf-8"))
        self.proc.closeWriteChannel()

    def cancel(self):
        if self.proc.state() != QProcess.NotRunning:
            self.error = "cancelled"
            self.proc.kill()

    def _error(self, err):
        if err == QProcess.FailedToStart:
            self.error = f"could not start “{self.command.split()[0]}”"
            self.done.emit(self)

    def _finished(self, code, status):
        self.output = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        err = bytes(self.proc.readAllStandardError()).decode("utf-8", "replace").strip()
        if not self.error:
            if code == 0 and self.output.strip():
                self.ok = True
            else:
                self.error = err or self.output.strip() or f"exit code {code}"
        self.done.emit(self)
