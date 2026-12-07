"""Load parameterized model prompts from the prompts directory."""

import json
import re
from functools import lru_cache
from pathlib import Path


PROMPTS_PATH = Path(__file__).resolve().parent / "prompts"

# Matches only $name or ${name} placeholders. Unlike string.Template, a bare
# "$$" never matches here, so literal LaTeX delimiters such as $$...$$ and
# $$$$...$$$$ in prompt text pass through untouched instead of being
# collapsed by Template's "$$" -> "$" escape rule.
_PLACEHOLDER = re.compile(
    r"\$(?:\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|(?P<named>[A-Za-z_][A-Za-z0-9_]*))"
)


@lru_cache(maxsize=None)
def _load_prompt_file(name):
    path = PROMPTS_PATH / f"{name}.yaml"
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"Could not load prompt '{name}': {error}") from error
    try:
        # Every prompt file is JSON syntax, which is valid YAML 1.2. This avoids
        # adding a runtime dependency while keeping prompts portable YAML files.
        data = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise ValueError(f"Prompt '{name}' is not valid YAML/JSON.") from error
    if not isinstance(data, dict) or not isinstance(data.get("prompt"), str):
        raise ValueError(f"Prompt '{name}' must define a prompt string.")
    return data


def _substitute(template_text, context):
    def replace(match):
        key = match.group("braced") or match.group("named")
        if key not in context:
            raise KeyError(key)
        return str(context[key])

    return _PLACEHOLDER.sub(replace, template_text)


def render_prompt(name, **context):
    """Return the rendered prompt and optional system prompt for one YAML file."""
    data = _load_prompt_file(name)
    try:
        prompt = _substitute(data["prompt"], context)
        system = _substitute(data.get("system", ""), context)
    except KeyError as error:
        raise ValueError(f"Prompt '{name}' is missing context for {error}.") from error
    return prompt, system or None
