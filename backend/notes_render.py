"""Turn notes Markdown into printable HTML: math, diagrams and images included.

Everything here runs locally; nothing calls the language model. Heavy libraries
(markdown-it, matplotlib, Pygments) are imported lazily so the app still starts
when the optional PDF dependencies are missing.
"""

import base64
import functools
import html
import io
import re
import shutil
import subprocess
from pathlib import Path


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
GRAPHVIZ_LANGUAGES = {"dot", "graphviz", "gv"}
MATH_LANGUAGES = {"math", "latex", "tex"}
_GRAPHVIZ_FALLBACK_PATHS = ("/opt/homebrew/bin/dot", "/usr/local/bin/dot", "/usr/bin/dot")


# ---------------------------------------------------------------------------
# Markdown parser
# ---------------------------------------------------------------------------

def create_markdown_parser():
    from markdown_it import MarkdownIt
    from mdit_py_plugins.dollarmath import dollarmath_plugin

    parser = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    # Notes use both $...$ and inline $$...$$. Digits/spaces next to the dollar
    # signs are not treated as math so prices such as "$5 and $10" stay text.
    dollarmath_plugin(parser, allow_space=False, allow_digits=False, double_inline=True)
    return parser


_TABLE_ROW = re.compile(r"^\s*\|")
_INLINE_MATH = re.compile(r"\$\$(.+?)\$\$|\$(.+?)\$")


def protect_table_math(notes):
    """Replace pipes inside math on table rows so they do not split table cells."""

    def fix(match):
        double = match.group(1) is not None
        tex = match.group(1) if double else match.group(2)
        tex = tex.replace(r"\|", r"\Vert ").replace("|", r"\vert ")
        return f"$${tex}$$" if double else f"${tex}$"

    lines = notes.split("\n")
    in_fence = False
    for index, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        elif not in_fence and _TABLE_ROW.match(line) and "$" in line:
            lines[index] = _INLINE_MATH.sub(fix, line)
    return "\n".join(lines)


def fence_language(token):
    info = (token.info or "").strip()
    return info.split()[0].lower() if info else ""


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def is_remote_url(source):
    return source.lower().startswith(("http://", "https://"))


def resolve_local_image(folder, source, allowed_root):
    """Return an image path inside ``allowed_root`` for a relative ``source``."""
    if not source or is_remote_url(source) or source.lower().startswith("data:"):
        return None
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", source):
        return None
    candidate = (Path(folder) / source.split("#", 1)[0].split("?", 1)[0]).resolve()
    root = Path(allowed_root).resolve()
    if root not in candidate.parents or candidate.suffix.lower() not in IMAGE_SUFFIXES:
        return None
    return candidate if candidate.is_file() else None


def _svg_data_uri(svg_text):
    encoded = base64.b64encode(svg_text.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


# ---------------------------------------------------------------------------
# Graphviz diagrams
# ---------------------------------------------------------------------------

def graphviz_executable():
    found = shutil.which("dot")
    if found:
        return found
    return next((path for path in _GRAPHVIZ_FALLBACK_PATHS if Path(path).is_file()), None)


@functools.lru_cache(maxsize=256)
def render_graphviz_svg(source):
    """Render Graphviz source to SVG text, raising ``ValueError`` on failure."""
    executable = graphviz_executable()
    if executable is None:
        raise ValueError("Graphviz is not installed (brew install graphviz).")
    try:
        result = subprocess.run(
            [executable, "-Tsvg"],
            input=source.encode("utf-8"),
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Graphviz failed: {error}") from error
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ValueError(message[-1] if message else "Graphviz could not draw this diagram.")
    return result.stdout.decode("utf-8")


# ---------------------------------------------------------------------------
# Math
# ---------------------------------------------------------------------------

_GREEK = {
    name: char
    for name, char in zip(
        "alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi "
        "pi varpi rho varrho sigma varsigma tau upsilon phi varphi chi psi omega "
        "Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega".split(),
        "αβγδϵεζηθϑικλμνξπϖρϱσςτυϕφχψωΓΔΘΛΞΠΣΥΦΨΩ",
    )
}
_RELATIONS = {
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "neq": "≠", "ne": "≠", "approx": "≈",
    "sim": "∼", "simeq": "≃", "equiv": "≡", "propto": "∝", "in": "∈", "notin": "∉",
    "subset": "⊂", "subseteq": "⊆", "to": "→", "rightarrow": "→", "leftarrow": "←",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "leftrightarrow": "↔", "iff": "⇔", "implies": "⇒",
    "mapsto": "↦", "gg": "≫", "ll": "≪",
}
_SYMBOLS = {
    "cdot": "·", "times": "×", "div": "÷", "pm": "±", "mp": "∓", "infty": "∞", "partial": "∂",
    "nabla": "∇", "ldots": "…", "dots": "…", "cdots": "⋯", "forall": "∀", "exists": "∃",
    "cup": "∪", "cap": "∩", "emptyset": "∅", "varnothing": "∅", "circ": "∘", "ast": "∗",
    "star": "⋆", "prime": "′", "lvert": "|", "rvert": "|", "vert": "|", "mid": "|", "Vert": "‖",
    "lVert": "‖", "rVert": "‖", "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋",
    "lceil": "⌈", "rceil": "⌉", "neg": "¬", "land": "∧", "lor": "∨", "wedge": "∧", "vee": "∨",
    "hbar": "ℏ", "ell": "ℓ", "top": "⊤", "bot": "⊥", "oplus": "⊕", "otimes": "⊗",
    "sum": "∑", "prod": "∏", "int": "∫",
}
_FUNCTIONS = set(
    "log ln exp min max sin cos tan arg lim sup inf det dim Pr argmax argmin mod gcd sgn".split()
)
_TEXT_COMMANDS = {"text", "mathrm", "textrm", "operatorname", "mathit", "textit", "texttt", "textbf", "mathbf"}
_SPACING = {"quad": "\u2003", "qquad": "\u2003\u2003", ",": "\u2009", ";": " ", ":": " ", "!": "", " ": " "}
_ESCAPED_CHARACTERS = {"{": "{", "}": "}", "%": "%", "_": "_", "#": "#", "&": "&amp;", "$": "$", "|": "‖"}


class _UnsupportedTex(Exception):
    pass


class _SimpleTex:
    """Converts a small, common subset of LaTeX math to HTML text.

    Anything outside the subset (fractions, roots, matrices...) raises
    ``_UnsupportedTex`` so the caller can fall back to an image.
    """

    def __init__(self, source):
        self.source = source
        self.index = 0

    def parse(self):
        result = self._sequence(closing=False)
        if self.index != len(self.source):
            raise _UnsupportedTex()
        return result.strip()

    def _sequence(self, closing):
        parts = []
        while self.index < len(self.source):
            char = self.source[self.index]
            if char == "}":
                if not closing:
                    raise _UnsupportedTex()
                self.index += 1
                return "".join(parts)
            if char in "^_":
                self.index += 1
                tag = "sup" if char == "^" else "sub"
                parts.append(f"<{tag}>{self._argument()}</{tag}>")
                continue
            parts.append(self._atom(first=not parts))
        if closing:
            raise _UnsupportedTex()
        return "".join(parts)

    def _argument(self):
        while self.index < len(self.source) and self.source[self.index].isspace():
            self.index += 1
        if self.index >= len(self.source):
            raise _UnsupportedTex()
        if self.source[self.index] == "{":
            self.index += 1
            return self._sequence(closing=True)
        return self._atom(first=True)

    def _raw_group(self):
        while self.index < len(self.source) and self.source[self.index].isspace():
            self.index += 1
        if self.index >= len(self.source) or self.source[self.index] != "{":
            raise _UnsupportedTex()
        depth, start = 0, self.index
        while self.index < len(self.source):
            char = self.source[self.index]
            depth += {"{": 1, "}": -1}.get(char, 0)
            self.index += 1
            if depth == 0:
                return self.source[start + 1:self.index - 1]
        raise _UnsupportedTex()

    def _command(self):
        self.index += 1  # backslash
        if self.index >= len(self.source):
            raise _UnsupportedTex()
        char = self.source[self.index]
        if not char.isalpha():
            self.index += 1
            if char in _SPACING:
                return _SPACING[char]
            if char in _ESCAPED_CHARACTERS:
                return _ESCAPED_CHARACTERS[char]
            raise _UnsupportedTex()
        start = self.index
        while self.index < len(self.source) and self.source[self.index].isalpha():
            self.index += 1
        name = self.source[start:self.index]
        if name in _GREEK:
            return f"<i>{_GREEK[name]}</i>" if name[0].islower() else _GREEK[name]
        if name in _RELATIONS:
            return f" {_RELATIONS[name]} "
        if name in _SYMBOLS:
            return _SYMBOLS[name]
        if name in _FUNCTIONS:
            return f'\u2009<span class="fn">{name}</span>\u2009'
        if name in _SPACING:
            return _SPACING[name]
        if name in _TEXT_COMMANDS:
            text = html.escape(self._raw_group())
            if name in {"textbf", "mathbf"}:
                return f"<b>{text}</b>"
            if name in {"mathit", "textit"}:
                return f"<i>{text}</i>"
            return f'<span class="fn">{text}</span>'
        if name in {"left", "right", "big", "Big", "bigl", "bigr", "Bigl", "Bigr"}:
            if self.index >= len(self.source):
                raise _UnsupportedTex()
            if self.source[self.index] == "\\":
                return self._command()
            delimiter = self.source[self.index]
            self.index += 1
            return "" if delimiter == "." else html.escape(delimiter)
        raise _UnsupportedTex()

    def _atom(self, first):
        char = self.source[self.index]
        if char == "\\":
            return self._command()
        if char == "{":
            self.index += 1
            return self._sequence(closing=True)
        self.index += 1
        if char.isspace():
            return ""
        if char.isalpha():
            return f"<i>{char}</i>"
        if char in "=<>":
            return f" {html.escape(char)} "
        if char in "+-":
            symbol = "−" if char == "-" else "+"
            return symbol if first else f" {symbol} "
        if char == "*":
            return "∗"
        if char == "'":
            return "′"
        if char == "~":
            return "\u00a0"
        if char == "&":
            raise _UnsupportedTex()
        return html.escape(char)


def tex_to_html(tex):
    """Return HTML text for simple formulas, or ``None`` when an image is needed."""
    try:
        return _SimpleTex(tex.strip()).parse()
    except (_UnsupportedTex, IndexError):
        return None


_RENDER_DPI = 288


@functools.lru_cache(maxsize=2048)
def render_math_svg(tex, font_size=10.5):
    """Render LaTeX with matplotlib's mathtext. Returns (svg_text, depth_pt) or None."""
    try:
        from matplotlib.font_manager import FontProperties
        from matplotlib.mathtext import math_to_image
    except ImportError:
        return None
    buffer = io.BytesIO()
    try:
        depth = math_to_image(
            f"${tex.strip()}$",
            buffer,
            prop=FontProperties(size=font_size),
            dpi=_RENDER_DPI,
            format="svg",
        )
    except Exception:  # mathtext raises ValueError and friends on unsupported syntax
        return None
    return buffer.getvalue().decode("utf-8"), float(depth or 0) * 72 / _RENDER_DPI


def _math_image(tex, css_class):
    rendered = render_math_svg(tex)
    if rendered is None:
        return None
    svg, depth = rendered
    style = f' style="vertical-align: -{depth:.2f}pt"' if css_class == "math-inline" else ""
    return f'<img class="{css_class}" alt="{html.escape(tex, quote=True)}"{style} src="{_svg_data_uri(svg)}">'


def inline_math_html(tex):
    simple = tex_to_html(tex)
    if simple is not None:
        return f'<span class="math">{simple}</span>'
    image = _math_image(tex, "math-inline")
    return image or f'<code class="tex">{html.escape(tex)}</code>'


_ENVIRONMENT = re.compile(r"\\(?:begin|end)\{(?:aligned|align\*?|gathered|gather\*?|split|equation\*?)\}")


def display_math_html(tex):
    image = _math_image(tex, "math-display")
    if image is None:
        # Multi-line environments: render each line on its own.
        lines = [line.replace("&", "").strip() for line in _ENVIRONMENT.sub("", tex).split("\\\\")]
        images = [_math_image(line, "math-display") for line in lines if line]
        if images and all(images):
            image = "".join(images)
    if image is None:
        return f'<pre class="tex">{html.escape(tex.strip())}</pre>'
    return f'<div class="math-block">{image}</div>'


# ---------------------------------------------------------------------------
# Code
# ---------------------------------------------------------------------------

def highlight_code(code, language):
    try:
        from pygments import highlight
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import TextLexer, get_lexer_by_name
        from pygments.util import ClassNotFound
    except ImportError:
        return f'<pre class="code"><code>{html.escape(code)}</code></pre>'
    try:
        lexer = get_lexer_by_name(language) if language else TextLexer()
    except ClassNotFound:
        lexer = TextLexer()
    body = highlight(code, lexer, HtmlFormatter(nowrap=True))
    return f'<pre class="code highlight"><code>{body}</code></pre>'


def pygments_css():
    try:
        from pygments.formatters import HtmlFormatter
    except ImportError:
        return ""
    return HtmlFormatter(style="friendly").get_style_defs(".highlight")


# ---------------------------------------------------------------------------
# Markdown -> print HTML
# ---------------------------------------------------------------------------

def _figure(inner, caption=""):
    caption_html = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
    return f'<figure class="diagram">{inner}{caption_html}</figure>\n'


def _render_fence(self, tokens, index, options, env):
    token = tokens[index]
    language = fence_language(token)
    content = token.content
    if language in GRAPHVIZ_LANGUAGES:
        try:
            svg = render_graphviz_svg(content)
        except ValueError as error:
            return highlight_code(content, "text") + (
                f'<p class="diagram-note">Diagram could not be drawn: {html.escape(str(error))}</p>\n'
            )
        return _figure(f'<img alt="Diagram" src="{_svg_data_uri(svg)}">')
    if language == "svg" and "<svg" in content:
        return _figure(f'<img alt="Diagram" src="{_svg_data_uri(content)}">')
    if language == "mermaid":
        return highlight_code(content, "text") + (
            '<p class="diagram-note">Mermaid diagram (not drawn in the PDF; use a dot block instead).</p>\n'
        )
    if language in MATH_LANGUAGES:
        return display_math_html(content)
    return highlight_code(content, language)


def _render_image(self, tokens, index, options, env):
    token = tokens[index]
    source = token.attrGet("src") or ""
    alt = self.renderInlineAsText(token.children or [], options, env)
    local = resolve_local_image(env["folder"], source, env["allowed_root"])
    if local is not None:
        source = local.as_uri()
    elif not (is_remote_url(source) or source.lower().startswith("data:")):
        return f'<span class="missing-image">[Image not found: {html.escape(alt or source)}]</span>'
    caption = f'<span class="caption">{html.escape(alt)}</span>' if alt else ""
    return f'<img class="note-image" src="{html.escape(source, quote=True)}" alt="{html.escape(alt, quote=True)}">{caption}'


def _render_inline_math(self, tokens, index, options, env):
    return inline_math_html(tokens[index].content)


def _render_block_math(self, tokens, index, options, env):
    return display_math_html(tokens[index].content)


@functools.lru_cache(maxsize=1)
def _print_parser():
    parser = create_markdown_parser()
    parser.add_render_rule("fence", _render_fence)
    parser.add_render_rule("image", _render_image)
    for name in ("math_inline", "math_inline_double"):
        parser.add_render_rule(name, _render_inline_math)
    for name in ("math_block", "math_block_label"):
        parser.add_render_rule(name, _render_block_math)
    return parser


def notes_to_print_html(notes, folder, allowed_root, depth=0, title="", anchor=""):
    """Render one topic's notes as an HTML ``<section>`` for the PDF.

    ``depth`` shifts heading levels so nested subtopics nest in the outline.
    The first level-1 heading becomes the topic title; if the notes have none,
    ``title`` is used instead.
    """
    parser = _print_parser()
    env = {"folder": str(folder), "allowed_root": str(allowed_root)}
    tokens = parser.parse(protect_table_math(notes), env)
    title_level = min(depth + 1, 6)

    has_title = bool(tokens) and tokens[0].type == "heading_open" and tokens[0].tag == "h1"
    for position, token in enumerate(tokens):
        if token.type not in {"heading_open", "heading_close"}:
            continue
        level = int(token.tag[1])
        token.tag = f"h{min(level + depth, 6)}"
        if token.type == "heading_close":
            continue
        if position == 0 and has_title:
            token.attrSet("class", "topic-title")
            token.attrSet("id", anchor)
            token.attrSet("style", f"bookmark-level: {title_level}")
        elif level == 2:
            token.attrSet("style", f"bookmark-level: {depth + 2}")

    body = parser.renderer.render(tokens, parser.options, env)
    if not has_title:
        tag = f"h{title_level}"
        body = (
            f'<{tag} class="topic-title" id="{anchor}" style="bookmark-level: {title_level}">'
            f"{html.escape(title)}</{tag}>\n{body}"
        )
    return f'<section class="topic depth-{depth}">\n{body}</section>\n'


# ---------------------------------------------------------------------------
# Display helpers for the Streamlit reader
# ---------------------------------------------------------------------------

def split_notes_for_display(notes, folder, allowed_root):
    """Split notes into Markdown, Graphviz and local-image segments.

    Streamlit's Markdown renderer cannot draw Graphviz blocks or load images
    from the topic folder, so those pieces are returned separately as
    ("markdown", text), ("graphviz", source) or ("image", path, caption).
    """
    try:
        parser = create_markdown_parser()
    except ImportError:
        return [("markdown", notes)]
    notes = protect_table_math(notes)
    lines = notes.splitlines(keepends=True)
    tokens = parser.parse(notes)
    segments, cursor = [], 0

    def flush(until):
        text = "".join(lines[cursor:until])
        if text.strip():
            segments.append(("markdown", text))

    for index, token in enumerate(tokens):
        if token.level != 0 or not token.map:
            continue
        start, end = token.map
        special = None
        if token.type == "fence" and fence_language(token) in GRAPHVIZ_LANGUAGES:
            special = ("graphviz", token.content)
        elif token.type == "paragraph_open" and index + 1 < len(tokens):
            children = [
                child for child in (tokens[index + 1].children or [])
                if not (child.type == "text" and not child.content.strip()) and child.type != "softbreak"
            ]
            if len(children) == 1 and children[0].type == "image":
                image = children[0]
                path = resolve_local_image(folder, image.attrGet("src") or "", allowed_root)
                if path is not None:
                    caption = "".join(child.content for child in image.children or [])
                    special = ("image", str(path), caption)
        if special is None:
            continue
        flush(start)
        segments.append(special)
        cursor = end
    flush(len(lines))
    return segments
