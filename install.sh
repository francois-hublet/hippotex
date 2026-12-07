#!/usr/bin/env bash
# Install hippotex for the current user on Ubuntu/Debian.
#
#   ./install.sh              install (or update) from this checkout
#   ./install.sh --dev        editable install: code changes in this checkout take effect directly
#   ./install.sh --ai-detect  also install torch + transformers for AI-text detection (Binoculars)
#   ./install.sh --no-apt     do not check for/offer system packages
#   ./install.sh --yes        answer yes to every question
#   ./install.sh --uninstall  remove hippotex (your projects and settings are kept)
#
# Installs into ~/.local/share/hippotex (its own virtualenv), puts a `hippotex`
# command in ~/.local/bin and adds a desktop entry with the hippo icon.
set -euo pipefail

SRC="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$PREFIX/hippotex"
VENV="$APP_DIR/venv"
BIN_DIR="$HOME/.local/bin"
DESKTOP_DIR="$PREFIX/applications"
ICON_DIR="$PREFIX/icons/hicolor/scalable/apps"

DEV=0; APT=1; YES=0; UNINSTALL=0; AI=0
for arg in "$@"; do
  case "$arg" in
    --dev) DEV=1 ;;
    --ai-detect) AI=1 ;;
    --no-apt) APT=0 ;;
    --yes|-y) YES=1 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

say()  { printf '\033[1;35m🦛 %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!  %s\033[0m\n' "$*" >&2; }
ask()  { [ "$YES" = 1 ] && return 0; read -r -p "$1 [Y/n] " a; [[ -z "$a" || "$a" =~ ^[Yy] ]]; }

if [ "$UNINSTALL" = 1 ]; then
  rm -rf "$APP_DIR" "$BIN_DIR/hippotex" "$DESKTOP_DIR/hippotex.desktop" "$ICON_DIR/hippotex.svg"
  command -v update-desktop-database >/dev/null && update-desktop-database -q "$DESKTOP_DIR" || true
  say "hippotex removed. Settings (~/.config/hippotex) and project .hippotex/ folders were kept."
  exit 0
fi

# --- system packages -----------------------------------------------------------
if [ "$APT" = 1 ] && command -v dpkg-query >/dev/null; then
  missing=()
  have() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed"; }
  # Qt 6 needs libxcb-cursor0 on X11; python3-venv for the virtualenv
  for p in libxcb-cursor0 python3-venv; do have "$p" || missing+=("$p"); done
  command -v latexmk >/dev/null || missing+=(latexmk)
  command -v synctex >/dev/null || command -v pdflatex >/dev/null || missing+=(texlive-latex-extra texlive-fonts-recommended)
  if [ "${#missing[@]}" -gt 0 ]; then
    say "Missing system packages: ${missing[*]}"
    if ask "Install them with sudo apt?"; then
      sudo apt-get update && sudo apt-get install -y "${missing[@]}"
    else
      warn "Skipping; hippotex may not start or compile without them."
    fi
  fi
fi

# --- python ------------------------------------------------------------------------
# PySide6 publishes wheels for CPython 3.10-3.13; avoid newer interpreters.
PY=""
for cand in python3.13 python3.12 python3.11 python3.10 python3; do
  for dir in /usr/bin /usr/local/bin ""; do
    exe="${dir:+$dir/}$cand"
    if command -v "$exe" >/dev/null 2>&1; then
      v=$("$exe" -c 'import sys; print("%d%02d" % sys.version_info[:2])' 2>/dev/null || echo 0)
      if [ "$v" -ge 310 ] && [ "$v" -le 313 ]; then PY="$(command -v "$exe")"; break 2; fi
    fi
  done
done
if [ -z "$PY" ] && ! command -v uv >/dev/null; then
  warn "No Python 3.10–3.13 found. Install one (sudo apt install python3) or uv, then re-run."
  exit 1
fi

say "Installing hippotex into $APP_DIR"
mkdir -p "$APP_DIR" "$BIN_DIR" "$DESKTOP_DIR" "$ICON_DIR"
# keep AI detection if the previous install had it
if [ "$AI" = 0 ] && [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c "import torch, transformers" 2>/dev/null; then
  AI=1
fi
rm -rf "$VENV"
if command -v uv >/dev/null; then
  uv venv -q --python "${PY:-3.12}" "$VENV"
  PIP=(uv pip install -q --python "$VENV/bin/python")
else
  "$PY" -m venv "$VENV"
  "$VENV/bin/python" -m pip install -q --upgrade pip
  PIP=("$VENV/bin/python" -m pip install -q)
fi
if [ "$DEV" = 1 ]; then
  "${PIP[@]}" -e "$SRC"
else
  "${PIP[@]}" "$SRC"
fi
"$VENV/bin/python" -c "import hippotex.app, PySide6.QtPdfWidgets, pyte" \
  || { warn "The installed package does not import; see the errors above."; exit 1; }

if [ "$AI" = 1 ]; then
  # CPU-only torch unless there is an NVIDIA GPU (the CUDA build is ~4 GB larger)
  if command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; then
    say "Installing torch (CUDA) + transformers for AI-text detection"
    "${PIP[@]}" torch "transformers>=4.44"
  else
    say "Installing torch (CPU) + transformers for AI-text detection"
    "${PIP[@]}" --index-url https://download.pytorch.org/whl/cpu torch
    "${PIP[@]}" "transformers>=4.44"
  fi
  "$VENV/bin/python" -c "import torch, transformers" \
    || warn "torch/transformers did not install; AI-text detection will be unavailable."
fi

# --- launcher, icon, desktop entry -----------------------------------------------
cat > "$BIN_DIR/hippotex" <<EOF
#!/usr/bin/env bash
exec "$VENV/bin/python" -m hippotex "\$@"
EOF
chmod +x "$BIN_DIR/hippotex"

cp "$SRC/hippotex/resources/logo.svg" "$ICON_DIR/hippotex.svg"
cat > "$DESKTOP_DIR/hippotex.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=hippotex
GenericName=LaTeX Editor
Comment=LaTeX with an LLM co-author, and a memory of who wrote what
Exec=$BIN_DIR/hippotex %f
Icon=hippotex
Terminal=false
Categories=Office;Publishing;TextEditor;Development;
MimeType=text/x-tex;text/x-bibtex;
Keywords=latex;tex;editor;llm;claude;
StartupWMClass=hippotex
EOF
command -v update-desktop-database >/dev/null && update-desktop-database -q "$DESKTOP_DIR" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$PREFIX/icons/hicolor" 2>/dev/null || true

# --- checks ------------------------------------------------------------------------------
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) warn "$BIN_DIR is not on your PATH. Add this to ~/.bashrc:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac
command -v claude >/dev/null || warn "The 'claude' CLI was not found: LLM rewrites and the agent panel need it (or set another command in Settings)."

say "Done. Start it with:  hippotex path/to/main.tex   (or from your applications menu)"
