<p align="center"><img src="hippotex/resources/logo.svg" width="110" alt="hippotex logo"></p>

# hippotex

A minimalist LaTeX editor (Python + Qt) with an LLM co-author. It also
remembers **who last wrote each character: you or an LLM.**

```
┌ SOURCE (Emacs) ─────────┬ PDF (auto-compiling) ──┬ AGENT (terminal) ──────┐
│ \section{Intro}         │                        │ $ claude               │
│▌Hippopotami cannot      │   1  Introduction      │ > tighten section 2    │
│▌truly swim; …           │   Hippopotami cannot…  │                        │
│ ── main.tex L13 ── you 62% · LLM 31% ── History ─┤                        │
└─────────────────────────┴────────────────────────┴────────────────────────┘
```

## Install (Ubuntu)

```bash
./install.sh            # then: hippotex path/to/main.tex, or launch it from the app menu
```

The script offers to `apt install` anything missing (`latexmk`, TeX Live, `libxcb-cursor0`,
`python3-venv`). It installs hippotex into its own virtualenv in `~/.local/share/hippotex`,
adds a `hippotex` command to `~/.local/bin`, and creates a desktop entry with the hippo icon.
Re-run it to update. `./install.sh --dev` makes an editable install that follows this checkout,
and `./install.sh --uninstall` removes hippotex.

## Run from the checkout

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e .
./hippotex.sh examples/demo/main.tex        # or: .venv/bin/hippotex <file|folder>
```

You need `latexmk` (or `pdflatex`/`xelatex`/`lualatex`) and `synctex` on the PATH.
The default LLM is the `claude` CLI (Claude Code). You can switch to another one in **Settings**.

## The three panels

- **Source**: an Emacs-style editor with LaTeX and BibTeX highlighting, a kill
  ring, incremental search, query-replace, `M-x`, the minibuffer and a mode line.
  A colour bar in the gutter and a tint on the text mark passages that an LLM wrote.
  Hover over text to see which change wrote it.
- **PDF**: recompiles whenever you stop typing, keeps your scroll position, and
  lists errors (click one to jump to the line). `C-c C-v` jumps from the source to
  the PDF. Double-click (or Ctrl+click) in the PDF jumps back to the source.
- **Agent**: a real terminal (pty) that runs `claude` (or `codex`, `bash`, …) in the
  project folder. Edits the agent makes to files are noticed within a second,
  merged into open buffers, and **logged as agent changes**.

## Provenance and history

Every change is a journal entry in `<project>/.hippotex/journal.jsonl`:

| kind      | what                                                          |
|-----------|---------------------------------------------------------------|
| original  | the file as it was when hippotex first saw it                 |
| you       | one human editing session (closed after 20 s idle or a jump)  |
| LLM       | one `C-c C-r` rewrite: the prompt, the command and the exact diff |
| agent     | a change the terminal agent (or anything else) wrote to disk  |
| rollback  | the inverse of an earlier entry                               |

Entries are invertible operational-transform operations that also record
authorship. As a result:

- **Per-character attribution.** Only the words an LLM actually changed count as
  LLM text. Unchanged words keep their author.
- **Roll back anything, at any time.** The inverse is rebased over all later edits.
  If you edited inside an LLM rewrite afterwards, rolling the rewrite back keeps
  your edits. You see a diff preview first. Rolling back a rollback re-applies the change.
- **Layering works in any order.** You can apply LLM edits on top of manual edits
  and the other way round, locally or to the whole file. While an LLM is working,
  you can keep typing: its result is merged into your concurrent edits.
- **Undo is provenance-aware.** `C-/` restores the text together with its original
  author. Undoing an LLM rewrite is logged as a rollback.
- **Re-run** an LLM entry with a new prompt. This rolls the entry back and rewrites the same passage again.

`.hippotex/state.json` caches the current attribution. It can always be rebuilt
from the journal. Build products go to `.hippotex/build/`.

## Completion

When you type `\cite{` or a variant (`\citep`, `\citet`, `\parencite`, `\textcite`, `\autocite`,
`\nocite`, …), a popup lists the entries of the project's `.bib` files, including files referenced
by `\bibliography{…}` or `\addbibresource{…}` outside the project. Each entry shows its authors,
year and title, and the list filters as you type. The same works after a comma for further keys.
`\ref{`, `\eqref{`, `\autoref{`, `\cref{`, … list your `\label`s with their section, equation or caption.
Use `↑`/`↓` or `C-n`/`C-p` to move, `RET` or `TAB` to insert, and `C-g` to close. `C-M-i` (`M-TAB`) opens the popup by hand.

## Overleaf sync

If the project is a git clone of an Overleaf project (`git clone https://git.overleaf.com/<id>`),
hippotex notices and asks once for an **Overleaf git token** (overleaf.com → Account settings →
Git integration). The token is stored in your system keyring, never in the repository. From then on,
hippotex syncs when the project opens, every 2 minutes and when you quit. Each sync saves, commits
your work and pulls from Overleaf, then pushes.

- **Commit messages:** they summarise what happened, e.g. "hippotex: 3 edits by you, 1 LLM rewrite",
  followed by the LLM instructions.
- **Incoming changes:** they appear in open buffers immediately and are logged in the history as
  **Overleaf** entries under the coauthor's name (counted as human-written).
- **Conflicts:** if both sides changed the same passage, an alert offers *Mark them, I'll resolve*,
  *Keep mine*, *Take Overleaf's* or *Later*. With *Mark them*, the usual `<<<<<<<` markers appear in the
  file; edit them away and the next sync completes the merge. Changes that don't overlap are always merged.
- **Header menu:** the **Overleaf** button shows the sync state. Its menu has *Sync now*,
  *Sync automatically*, *Set token* and *Open on overleaf.com*.

`.hippotex/` is kept out of the Overleaf repository through `.git/info/exclude`.
The sync interval is `overleaf_interval_s` in the config.

## AI-sounding text (optional)

hippotex can mark paragraphs that *read* as machine-generated, using
[Binoculars](https://github.com/ahans30/Binoculars) (Hans et al., ICML 2024). Binoculars compares
how surprising the text is to one language model with how surprising one model's predictions
are to another. Low scores mean machine-like text. This complements the history: the
history knows who *wrote* each passage, while Binoculars estimates how it *sounds*. For example,
a paragraph you wrote yourself can still sound AI-generated.

```bash
./install.sh --ai-detect     # adds torch (CPU build unless you have an NVIDIA GPU) + transformers
```

- `C-c C-a` scores the prose paragraphs of the current file. Code, math, citations and the
  preamble are removed first, and paragraphs under 40 words are skipped.
  Paragraphs that score below the threshold get a dotted pink bar in the gutter.
  Hover over it for the score and the share of LLM-written text from the journal.
- `C-c }` / `C-c {` jump to the next / previous AI-sounding paragraph. `M-x hippo-ai-toggle` hides the marks.
- The mode line shows `≈ AI-sounding 2/9¶`.
- In **Settings → AI detection**, you can turn on re-checking as you edit (only changed paragraphs are scored again).
  You can also choose the model pair and the threshold there.
- Everything runs locally in a background process. Scores are cached in `.hippotex/aidetect.json`.

| model pair     | download | notes |
|----------------|----------|-------|
| `qwen2.5-0.5b` (default) | ~2 GB  | fast on a CPU, coarser |
| `qwen2.5-1.5b` | ~6 GB  | better, still fine on a CPU |
| `falcon-7b`    | ~28 GB | the paper's pair; its thresholds were calibrated for it; needs a large GPU |
| `observer\|performer` | – | any two Hugging Face causal LMs with the same tokenizer |

The thresholds come from the reference implementation: `accuracy` = 0.90 and `low-fpr` = 0.85 (fewer false alarms).
You can also type a number. They were calibrated on the Falcon pair, so treat marks from the smaller models as hints.
Binoculars is most reliable on English paragraphs of 100+ words. Like any detector, it can be wrong both ways.
Famous memorised text (e.g. the opening of *Pride and Prejudice*) also scores low.

## Persistent LLM context

Every project has two Claude conversations. They survive restarts, and their
ids are stored in `.hippotex/session.json`:

- **Rewrite session.** Each `C-c C-r` is a new turn of the same conversation
  (`claude -p --resume <id>`), so the model remembers your earlier instructions
  and its own earlier rewrites. Each turn starts with the change-log entries
  since the previous turn, for example "the user ROLLED BACK #12 (“make it
  formal”)" or "the user edited main.tex:31 … this changed LLM-written text
  from #12". The model can then learn your preferences from your corrections.
  The minibuffer shows the turn number.
- **Agent session.** The terminal starts `claude --resume <id>`, so the conversation
  continues where you left it. It is told to read `.hippotex/CONTEXT.md`: a live
  change log listing every rewrite with its prompt, your rollbacks and edits, and
  the passages that are currently LLM-written.

The two sessions are kept separate on purpose, because two live processes cannot
safely append to one conversation. The journal connects them: rewrites
see the agent's edits, and the agent sees the rewrites. To start fresh, click
**◆ session** in the agent bar (agent only) or run `M-x hippo-new-session` (both).
You can turn all of this off in Settings. Commands other than claude run without a session but
still get the change-log context.

## Theme

hippotex follows the system's light or dark mode. To override it, set
`"theme": "light" | "dark"` in the config or in Settings.

## Keys

Standard Emacs keys work: `C-f/b/n/p`, `M-f/b`, `C-a/e`, `M-</>`, `C-v/M-v`,
`C-SPC`, `C-w`, `M-w`, `C-y`, `M-y`, `C-k`, `C-s/r`, `M-%`, `M-q`, `M-;`, `C-/`, `C-?`,
`C-x C-l` (downcase-word, which `M-l` used to be), `C-x C-s`, `C-x C-f`, `C-x b`, `C-x k`, `C-x o`, `M-g g`, `M-x`, `C-g` and `ESC` as Meta.

| key         | hippotex command                                        |
|-------------|---------------------------------------------------------|
| `M-l`       | LLM: rewrite the region; with no region, write new text at point |
| `M-L`       | LLM: rewrite the whole file (Alt+Shift+L)               |
| `C-c C-r`   | rewrite the region with the LLM (no region: whole file)  |
| `C-c C-d`   | rewrite the whole file                                  |
| `C-c C-u`   | roll back the last LLM change of this file              |
| `C-c C-h`   | show or hide the history (diff, go to, roll back, re-run) |
| `C-c C-p`   | provenance colouring: LLM only, everything, or off      |
| `C-c C-b`   | who wrote the text at point?                            |
| `C-c ]` / `C-c [` | next / previous LLM-written passage               |
| `C-c C-c`   | compile now (also `Ctrl+Return`)                        |
| `C-c C-v`   | show the current line in the PDF                        |
| `C-c C-e`   | LaTeX errors                                            |
| `C-c C-a`   | mark AI-sounding paragraphs (Binoculars, optional)      |
| `C-c }` / `C-c {` | next / previous AI-sounding paragraph             |
| `Ctrl+1/2/3`| focus the source, PDF or agent panel                    |

I-search works as in Emacs. `C-s`/`C-r` jump to the next or previous match, and wrap around after a failing search.
`DEL` steps back, `C-w` adds the next word, and `C-g` first drops the failed characters, then cancels.
`RET` exits, and `M-%` switches to query-replace. Any other key leaves the search at the match and then runs normally.
The mark is saved where the search started, so `C-u C-SPC` or `C-x C-x` takes you back.
Both Alt and Meta act as Meta. If a key combination still reports "undefined", start hippotex with
`HIPPOTEX_DEBUG_KEYS=1 hippotex …`: it prints what Qt receives for each key.

In the terminal: `Ctrl+Shift+C/V` copy and paste, `Shift+PgUp/PgDn` scroll back,
`Shift+Enter` inserts a newline in Claude Code.

## Configuration

`~/.config/hippotex/config.json` (or **Settings**):

- `rewrite_command`: any CLI that reads the prompt on stdin and prints the new
  text. The default is `claude -p --tools "" --output-format text`.
- `terminal_command`: what the Agent panel runs (default `claude`).
- `autocompile`, `autocompile_delay_ms`, `font_size`, `theme`, `llm_session`.
- `ai_detect`, `ai_detect_models`, `ai_detect_threshold`, `overleaf_interval_s`.

The engine is in `% !TEX program = xelatex|lualatex`. A sub-file can point to the main file with `% !TEX root = main.tex`.

## Tests

```bash
.venv/bin/python -m pytest tests
```

## License

MIT, see [LICENSE](LICENSE). The AI-text detector re-implements the score of
[Binoculars](https://github.com/ahans30/Binoculars) (BSD-3-Clause).
