"""Build downloadable PDFs from topic notes without calling the language model."""

import hashlib
import html
import re
from datetime import date
from pathlib import Path

from .notes_render import IMAGE_SUFFIXES, notes_to_print_html, pygments_css


RENDERER_VERSION = 3
PDF_CACHE_FOLDER = ".pdf_cache"
_REMOTE_IMAGE_LIMIT = 15 * 1024 * 1024


def pdf_export_unavailable_reason():
    """Return a short explanation when PDF export cannot run, else ``None``."""
    try:
        import markdown_it  # noqa: F401
        import mdit_py_plugins  # noqa: F401
        import weasyprint  # noqa: F401
    except ImportError as error:
        return f"PDF export needs extra libraries: {error.name} is missing (pip install -r requirements.txt)."
    except OSError as error:
        return f"PDF export needs Pango (brew install pango): {error}"
    return None


def _safe_filename(name):
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name).strip()
    return re.sub(r"\s+", " ", cleaned) or "notes"


def _make_url_fetcher(allowed_roots, image_cache):
    """Fetcher that only reads local files under ``allowed_roots`` and caches web images."""
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    roots = [Path(root).resolve() for root in allowed_roots]

    class NotesUrlFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            lowered = url.lower()
            if lowered.startswith("file:"):
                from urllib.parse import unquote, urlparse

                path = Path(unquote(urlparse(url).path)).resolve()
                if not any(root == path or root in path.parents for root in roots):
                    raise ValueError(f"Blocked file outside the course folder: {path}")
                return super().fetch(url, headers)
            if lowered.startswith(("http://", "https://")):
                return self._fetch_remote(url, headers)
            if lowered.startswith("data:"):
                return super().fetch(url, headers)
            raise ValueError(f"Unsupported resource: {url}")

        def _fetch_remote(self, url, headers):
            key = hashlib.sha256(url.encode("utf-8")).hexdigest()
            body_path = image_cache / key
            type_path = image_cache / f"{key}.type"
            if body_path.is_file() and type_path.is_file():
                return URLFetcherResponse(
                    url,
                    body=body_path.read_bytes(),
                    headers={"Content-Type": type_path.read_text(encoding="utf-8")},
                )
            response = super().fetch(url, headers)
            try:
                body = response.read(_REMOTE_IMAGE_LIMIT + 1)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            if len(body) > _REMOTE_IMAGE_LIMIT:
                raise ValueError(f"Image too large: {url}")
            if content_type.split(";")[0].strip().lower().startswith("image/"):
                image_cache.mkdir(parents=True, exist_ok=True)
                body_path.write_bytes(body)
                type_path.write_text(content_type, encoding="utf-8")
            return URLFetcherResponse(url, body=body, headers={"Content-Type": content_type})

    return NotesUrlFetcher(timeout=15)


_STYLESHEET = """
@page {
  size: A4;
  margin: 18mm 16mm 20mm 16mm;
  @top-right { content: string(topic); font-size: 8pt; color: #86868b; }
  @bottom-center { content: counter(page) " / " counter(pages); font-size: 8pt; color: #86868b; }
}
@page cover { @top-right { content: none; } @bottom-center { content: none; } }
html { font-family: "Helvetica Neue", Helvetica, Arial, sans-serif; font-size: 10.5pt;
       line-height: 1.5; color: #1d1d1f; }
h1, h2, h3, h4, h5, h6 { bookmark-level: none; line-height: 1.25; margin: 1.2em 0 0.45em;
                         break-after: avoid; color: #111; }
h1 { font-size: 21pt; } h2 { font-size: 16pt; } h3 { font-size: 13.5pt; }
h4 { font-size: 12pt; } h5, h6 { font-size: 11pt; }
.topic-title { string-set: topic content(); margin-top: 0; padding-bottom: 0.25em;
               border-bottom: 1.5pt solid #0071e3; }
section.topic + section.topic { break-before: page; }
p, li { orphans: 3; widows: 3; }
a { color: #0066cc; text-decoration: none; }
blockquote { margin: 0.8em 0; padding: 0.4em 0.9em; border-left: 3pt solid #0071e3;
             background: #f2f7fd; color: #333; }
blockquote p { margin: 0.3em 0; }
table { border-collapse: collapse; width: 100%; margin: 0.8em 0; font-size: 9pt; }
thead { display: table-header-group; }
th, td { border: 0.6pt solid #d2d2d7; padding: 4pt 6pt; text-align: left; vertical-align: top; }
th { background: #f5f5f7; }
tr { break-inside: avoid; }
code { font-family: Menlo, "SF Mono", Consolas, monospace; font-size: 0.88em;
       background: #f5f5f7; padding: 0.05em 0.25em; border-radius: 2pt; }
pre { font-family: Menlo, "SF Mono", Consolas, monospace; font-size: 8.4pt; line-height: 1.4;
      background: #f6f8fa; border: 0.6pt solid #e1e4e8; border-radius: 3pt; padding: 7pt 9pt;
      white-space: pre-wrap; overflow-wrap: anywhere; }
pre code { background: none; padding: 0; font-size: inherit; }
pre.tex { background: #fffbea; border-color: #f0e2a8; }
.math { font-family: "Times New Roman", "STIX Two Text", serif; font-size: 1.05em; white-space: nowrap; }
.math .fn { font-style: normal; }
.math sup, .math sub { font-size: 0.72em; }
img.math-inline { height: auto; }
.math-block { text-align: center; margin: 0.7em 0; break-inside: avoid; }
img.math-display { display: block; margin: 0.2em auto; max-width: 100%; }
figure.diagram { margin: 1em 0; text-align: center; break-inside: avoid; }
figure.diagram img { max-width: 100%; max-height: 220mm; }
figcaption, .caption { display: block; font-size: 8.5pt; color: #6e6e73; text-align: center;
                       margin-top: 0.3em; }
img.note-image { display: block; max-width: 100%; max-height: 200mm; margin: 0.8em auto 0;
                 break-inside: avoid; }
.diagram-note, .missing-image, .empty-note { font-size: 8.5pt; color: #b25000; font-style: italic; }
.empty-note { color: #86868b; }
.cover { page: cover; break-after: page; padding-top: 70mm; }
.cover .path { color: #6e6e73; font-size: 10pt; margin-bottom: 6pt; }
.cover h1 { font-size: 30pt; border: none; margin: 0 0 10pt; }
.cover .meta { color: #6e6e73; font-size: 10pt; }
nav.toc { break-after: page; }
nav.toc h2 { font-size: 16pt; margin-top: 0; }
nav.toc ul { list-style: none; padding: 0; margin: 0; }
nav.toc li { margin: 2.5pt 0; }
nav.toc a { color: #1d1d1f; }
nav.toc a::after { content: leader('.') target-counter(attr(href), page); color: #6e6e73; }
"""


class NotesPdfMixin:
    """Collect notes for a topic (optionally with its subtopics) and print them."""

    def _pdf_topics(self, subject, relative_topic, include_subtopics):
        root = self._topic_folder(subject, relative_topic)
        if not root.is_dir():
            raise ValueError("The selected topic does not exist.")

        def child_folders(folder):
            return [
                folder / name
                for name in sorted(
                    child.name for child in folder.iterdir()
                    if child.is_dir() and not child.name.startswith(".")
                )
            ]

        def read_notes(folder):
            path = folder / "notes.txt"
            try:
                return path.read_text(encoding="utf-8").strip() if path.is_file() else ""
            except OSError:
                return ""

        topics = []

        def walk(folder, depth):
            notes = read_notes(folder)
            entry = {"folder": folder, "depth": depth, "notes": notes, "title": folder.name}
            start = len(topics)
            topics.append(entry)
            if include_subtopics:
                for child in child_folders(folder):
                    walk(child, depth + 1)
            # Drop folders that have no notes anywhere beneath them.
            if not notes and len(topics) == start + 1:
                topics.pop()

        walk(root, 0)
        return topics

    def has_pdf_notes(self, subject, relative_topic="", include_subtopics=False):
        root = self._topic_folder(subject, relative_topic)
        if not root.is_dir():
            return False
        if not include_subtopics:
            notes = root / "notes.txt"
            return notes.is_file() and notes.stat().st_size > 0
        return any(
            path.stat().st_size > 0
            for path in root.rglob("notes.txt")
            if not any(part.startswith(".") for part in path.relative_to(root).parts)
        )

    def notes_pdf_filename(self, subject, relative_topic="", include_subtopics=False):
        name = Path(relative_topic).name if relative_topic else self._folder_name(subject)
        suffix = "full notes" if include_subtopics else "notes"
        return f"{_safe_filename(name)} - {suffix}.pdf"

    @staticmethod
    def _pdf_fingerprint(topics, include_subtopics):
        digest = hashlib.sha256(f"v{RENDERER_VERSION}|{include_subtopics}".encode("utf-8"))
        for topic in topics:
            folder = topic["folder"]
            digest.update(str(folder).encode("utf-8"))
            for path in sorted(folder.iterdir()):
                if path.is_file() and (path.name == "notes.txt" or path.suffix.lower() in IMAGE_SUFFIXES):
                    stat = path.stat()
                    digest.update(f"{path.name}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8"))
        return digest.hexdigest()

    def _pdf_html(self, subject, relative_topic, topics, include_subtopics):
        allowed_root = self.course_path
        sections = []
        for index, topic in enumerate(topics):
            anchor = f"topic-{index}"
            if topic["notes"]:
                sections.append(notes_to_print_html(
                    topic["notes"], topic["folder"], allowed_root,
                    depth=topic["depth"], title=topic["title"], anchor=anchor,
                ))
            else:
                level = min(topic["depth"] + 1, 6)
                sections.append(
                    f'<section class="topic depth-{topic["depth"]}">'
                    f'<h{level} class="topic-title" id="{anchor}" style="bookmark-level: {level}">'
                    f'{html.escape(topic["title"])}</h{level}>'
                    '<p class="empty-note">No notes for this topic yet.</p></section>'
                )

        front = ""
        root_title = topics[0]["title"]
        if include_subtopics:
            breadcrumb = " / ".join([self._folder_name(subject), *Path(relative_topic).parts][:-1])
            entries = "".join(
                f'<li style="padding-left: {topic["depth"] * 12}pt">'
                f'<a href="#topic-{index}">{html.escape(topic["title"])}</a></li>'
                for index, topic in enumerate(topics)
            )
            front = (
                '<div class="cover">'
                f'<div class="path">{html.escape(breadcrumb)}</div>'
                f"<h1>{html.escape(root_title)}</h1>"
                f'<div class="meta">Full notes · {len(topics)} topic{"s" if len(topics) != 1 else ""}'
                f" · {date.today():%d %B %Y}</div></div>"
                f'<nav class="toc"><h2>Contents</h2><ul>{entries}</ul></nav>'
            )
        return (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<title>{html.escape(root_title)}</title>"
            f"<style>{_STYLESHEET}\n{pygments_css()}</style></head>"
            f"<body>{front}{''.join(sections)}</body></html>"
        )

    def build_notes_pdf(self, subject, relative_topic="", include_subtopics=False):
        """Return PDF bytes for a topic, reusing a cached copy when nothing changed."""
        reason = pdf_export_unavailable_reason()
        if reason:
            raise ValueError(reason)
        topics = self._pdf_topics(subject, relative_topic, include_subtopics)
        if not topics:
            raise ValueError("There are no notes to export for this topic.")

        cache_dir = self.course_path / PDF_CACHE_FOLDER
        scope_key = hashlib.sha1(
            f"{subject}\0{relative_topic}\0{include_subtopics}".encode("utf-8")
        ).hexdigest()[:12]
        fingerprint = self._pdf_fingerprint(topics, include_subtopics)[:16]
        cached = cache_dir / f"{scope_key}-{fingerprint}.pdf"
        if cached.is_file():
            return cached.read_bytes()

        from weasyprint import HTML

        document = self._pdf_html(subject, relative_topic, topics, include_subtopics)
        fetcher = _make_url_fetcher([self.course_path], cache_dir / "images")
        pdf = HTML(
            string=document,
            base_url=str(self._topic_folder(subject, relative_topic)),
            url_fetcher=fetcher,
        ).write_pdf()

        cache_dir.mkdir(parents=True, exist_ok=True)
        for stale in cache_dir.glob(f"{scope_key}-*.pdf"):
            stale.unlink(missing_ok=True)
        temporary = cached.with_suffix(".tmp")
        temporary.write_bytes(pdf)
        temporary.replace(cached)
        return pdf
