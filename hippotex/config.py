"""User settings (~/.config/hippotex/config.json)."""
import json
import os

PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                    "hippotex", "config.json")

DEFAULTS = {
    "rewrite_command": "claude -p --tools \"\" --output-format text",
    "rewrite_presets": [
        "claude -p --tools \"\" --output-format text",
        "claude -p --model haiku --tools \"\" --output-format text",
        "codex exec --skip-git-repo-check -",
        "llm",
    ],
    "terminal_command": "claude",
    "terminal_presets": ["claude", "codex", "bash"],
    "autocompile": True,
    "autocompile_delay_ms": 1200,
    "font_size": 11,
    "provenance_mode": 1,
    "theme": "auto",
    "llm_session": True,
    "overleaf_interval_s": 120,
    "ai_detect": False,
    "ai_detect_models": "qwen2.5-0.5b",
    "ai_detect_threshold": "accuracy",
    "recent": [],
}


def load():
    cfg = dict(DEFAULTS)
    try:
        with open(PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save(cfg):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
