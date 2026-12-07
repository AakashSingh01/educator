"""Free, local hybrid search over notes and question banks.

* Embeddings come from a small open model on Hugging Face
  (``BAAI/bge-small-en-v1.5``) run on the CPU through ``fastembed``.
* Everything is stored in one SQLite file per subject
  (``course/<Subject>/.search_index.db``): the text, the vectors (compared
  with the ``sqlite-vec`` extension, or numpy if the extension cannot load)
  and an FTS5 keyword index for exact terms.
* Results from vector and keyword search are merged with reciprocal-rank fusion.

Nothing here calls the language model.
"""

import functools
import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from config.question_bank import QUESTION_BANK_DIFFICULTIES, QUESTION_BANK_FILES


MODEL_NAME = "BAAI/bge-small-en-v1.5"
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
INDEX_FILENAME = ".search_index.db"
INDEX_VERSION = 1
SEARCH_KINDS = ("notes", "mcq", "subjective", "theory")
_CHUNK_TARGET = 1200
_CHUNK_LIMIT = 1800
_CANDIDATES = 60
_RRF_K = 60
# Small batches of similar-length texts avoid padding work: measured ~3x faster
# on CPU than batches of 32 in arbitrary order.
_EMBED_BATCH = 8
_COMMIT_EVERY = 256


def model_cache_dir():
    """A durable folder for the downloaded model (fastembed defaults to a temp dir)."""
    return Path(os.environ.get("EDUCATOR_MODEL_CACHE", Path.home() / ".cache" / "educator" / "fastembed"))


def search_unavailable_reason():
    try:
        import fastembed  # noqa: F401
        import numpy  # noqa: F401
    except ImportError as error:
        return f"Search needs extra libraries: {error.name} is missing (pip install -r requirements.txt)."
    try:
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE VIRTUAL TABLE probe USING fts5(text)")
        connection.close()
    except sqlite3.OperationalError:
        return "This Python's SQLite was built without FTS5, which search needs."
    return None


class LocalEmbedder:
    """Wraps fastembed; the model downloads from Hugging Face on first use."""

    def __init__(self, model_name=MODEL_NAME, cache_dir=None):
        self.model_name = model_name
        self.cache_dir = Path(cache_dir) if cache_dir else model_cache_dir()
        self._model = None

    @property
    def model(self):
        if self._model is None:
            from fastembed import TextEmbedding

            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._model = TextEmbedding(model_name=self.model_name, cache_dir=str(self.cache_dir))
        return self._model

    def embed_passages(self, texts):
        return list(self.model.embed(list(texts), batch_size=_EMBED_BATCH))

    def embed_query(self, text):
        return next(iter(self.model.embed([QUERY_INSTRUCTION + text])))


@functools.lru_cache(maxsize=1)
def default_embedder():
    return LocalEmbedder()


# ---------------------------------------------------------------------------
# Building entries from course files
# ---------------------------------------------------------------------------

_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")


def _split_long(text):
    if len(text) <= _CHUNK_LIMIT:
        return [text]
    pieces, current = [], ""
    for paragraph in re.split(r"\n\s*\n", text):
        if current and len(current) + len(paragraph) > _CHUNK_TARGET:
            pieces.append(current.strip())
            current = ""
        current += paragraph + "\n\n"
    if current.strip():
        pieces.append(current.strip())
    return pieces


def split_notes_sections(notes, topic_title):
    """Split notes at #, ## and ### headings (ignoring code blocks).

    Returns ``(heading, text)`` pairs; long sections are split by paragraph.
    """
    sections, heading, buffer, in_fence = [], topic_title, [], False

    def flush():
        text = "\n".join(buffer).strip()
        if text:
            for piece in _split_long(text):
                sections.append((heading, piece))

    for line in notes.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        match = None if in_fence else _HEADING.match(line)
        if match:
            flush()
            buffer = []
            heading = match.group(2).strip()
            continue
        buffer.append(line)
    flush()
    return sections


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _question_entry(kind, item):
    if kind == "mcq":
        title = _text(item.get("question"))
        options = [option for option in item.get("options", []) if isinstance(option, str)]
        body = "\n".join(filter(None, [
            title, *(f"- {option}" for option in options),
            f"Correct answer: {_text(item.get('correct_option'))}",
            _text(item.get("explanation")), _text(item.get("reason")),
        ]))
        payload = {key: item.get(key) for key in ("question", "options", "correct_option", "explanation", "reason")}
    elif kind == "subjective":
        title = _text(item.get("question"))
        body = "\n".join(filter(None, [title, _text(item.get("answer"))]))
        payload = {key: item.get(key) for key in ("question", "answer")}
    else:
        title = _text(item.get("title"))
        body = "\n".join(filter(None, [title, _text(item.get("content"))]))
        payload = {key: item.get(key) for key in ("title", "content")}
    return title, body, payload


def _bank_items(folder, kind, difficulty):
    path = folder / QUESTION_BANK_FILES[kind][difficulty]
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = data.get("items") if isinstance(data, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _topic_folders(root):
    """Yield (relative_topic, folder) for the subject and every visible subfolder."""
    for current, directories, _ in os.walk(root):
        directories[:] = sorted(name for name in directories if not name.startswith("."))
        folder = Path(current)
        relative = folder.relative_to(root)
        yield ("" if relative == Path(".") else relative.as_posix()), folder


def source_fingerprint(root):
    """Cheap fingerprint of every notes.txt and bank file under a subject."""
    names = {"notes.txt", *(name for files in QUESTION_BANK_FILES.values() for name in files.values())}
    digest = hashlib.sha256(f"v{INDEX_VERSION}".encode("utf-8"))
    for relative, folder in _topic_folders(root):
        for name in sorted(names):
            path = folder / name
            try:
                stat = path.stat()
            except OSError:
                continue
            digest.update(f"{relative}/{name}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8"))
    return digest.hexdigest()


def collect_entries(subject, root):
    entries = []
    for relative, folder in _topic_folders(root):
        parts = [subject, *Path(relative).parts] if relative else [subject]
        breadcrumb = " › ".join(parts)
        notes_path = folder / "notes.txt"
        try:
            notes = notes_path.read_text(encoding="utf-8").strip() if notes_path.is_file() else ""
        except OSError:
            notes = ""
        for index, (heading, text) in enumerate(split_notes_sections(notes, parts[-1])):
            entries.append({
                "key": f"notes|{relative}|{index}",
                "kind": "notes",
                "difficulty": "",
                "topic": relative,
                "title": heading,
                "body": text,
                "payload": {},
                "embed_text": f"{breadcrumb} — {heading}\n{text}",
            })
        for kind in ("mcq", "subjective", "theory"):
            for difficulty in QUESTION_BANK_DIFFICULTIES:
                for index, item in enumerate(_bank_items(folder, kind, difficulty)):
                    title, body, payload = _question_entry(kind, item)
                    if not body:
                        continue
                    entries.append({
                        "key": f"{kind}|{relative}|{difficulty}|{index}",
                        "kind": kind,
                        "difficulty": difficulty,
                        "topic": relative,
                        "title": title,
                        "body": body,
                        "payload": payload,
                        "embed_text": f"{breadcrumb}\n{body}",
                    })
    for entry in entries:
        entry["hash"] = _hash(entry["embed_text"])
    return entries


# ---------------------------------------------------------------------------
# SQLite storage
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    difficulty TEXT NOT NULL,
    topic TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    payload TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS items_kind ON items (kind, difficulty);
CREATE INDEX IF NOT EXISTS items_topic ON items (topic);
CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(title, body, tokenize = 'porter unicode61');
"""


def _connect(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    has_vec = False
    try:
        import sqlite_vec

        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.enable_load_extension(False)
        has_vec = True
    except (ImportError, AttributeError, sqlite3.OperationalError):
        pass
    return connection, has_vec


def _to_blob(vector):
    import numpy as np

    array = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(array))
    return (array / norm if norm else array).tobytes()


def _fts_query(text):
    terms = re.findall(r"[\w]+", text.casefold())
    unique = list(dict.fromkeys(term for term in terms if len(term) > 1 or term.isdigit()))
    return " OR ".join(f'"{term}"' for term in unique[:24])


def _snippet(body, query, width=220):
    plain = re.sub(r"[`*_#>|]+", " ", body)
    plain = re.sub(r"\$+", "", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    terms = [term for term in re.findall(r"\w+", query.casefold()) if len(term) > 2]
    lowered = plain.casefold()
    positions = [lowered.find(term) for term in terms if term in lowered]
    start = max(0, min(positions) - width // 3) if positions else 0
    text = plain[start:start + width]
    return ("…" if start else "") + text + ("…" if start + width < len(plain) else "")


class SearchIndexMixin:
    """Build and query the per-subject search index."""

    search_embedder = None

    def _search_embedder(self):
        return self.search_embedder or default_embedder()

    def search_index_path(self, subject):
        return self.course_path / self._folder_name(subject) / INDEX_FILENAME

    def search_index_status(self, subject):
        subject = self._folder_name(subject)
        path = self.search_index_path(subject)
        status = {"exists": False, "entries": 0, "updated_at": None, "outdated": True}
        if not path.is_file():
            return status
        connection, _ = _connect(path)
        try:
            meta = dict(connection.execute("SELECT key, value FROM meta").fetchall())
            entries = connection.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        except sqlite3.DatabaseError:
            return status
        finally:
            connection.close()
        fingerprint = source_fingerprint(self.course_path / subject)
        return {
            "exists": True,
            "entries": entries,
            "updated_at": meta.get("updated_at"),
            "outdated": meta.get("fingerprint") != fingerprint or meta.get("model") != self._embedder_name(),
        }

    def _embedder_name(self):
        embedder = self._search_embedder()
        return getattr(embedder, "model_name", type(embedder).__name__)

    def build_search_index(self, subject, progress=None):
        """Create or refresh the index; only new or changed entries are embedded.

        ``progress(done, total)`` is called while embedding.
        Returns counts of added, removed and total entries.
        """
        subject = self._folder_name(subject)
        root = self.course_path / subject
        if not root.is_dir():
            raise ValueError("Choose a valid subject to index.")
        embedder = self._search_embedder()
        model = self._embedder_name()
        fingerprint = source_fingerprint(root)
        entries = collect_entries(subject, root)

        connection, _ = _connect(self.search_index_path(subject))
        try:
            connection.executescript(_SCHEMA)
            meta = dict(connection.execute("SELECT key, value FROM meta").fetchall())
            if meta.get("model") != model or meta.get("version") != str(INDEX_VERSION):
                connection.execute("DELETE FROM items")
                connection.execute("DELETE FROM items_fts")

            existing = {
                row["key"]: (row["id"], row["content_hash"])
                for row in connection.execute("SELECT id, key, content_hash FROM items")
            }
            wanted = {entry["key"]: entry for entry in entries}
            stale_ids = [
                item_id for key, (item_id, content_hash) in existing.items()
                if key not in wanted or wanted[key]["hash"] != content_hash
            ]
            for item_id in stale_ids:
                connection.execute("DELETE FROM items WHERE id = ?", (item_id,))
                connection.execute("DELETE FROM items_fts WHERE rowid = ?", (item_id,))
            stale_set = set(stale_ids)
            kept = {key for key, (item_id, _) in existing.items() if item_id not in stale_set}
            pending = sorted(
                (entry for entry in entries if entry["key"] not in kept),
                key=lambda entry: len(entry["embed_text"]),
            )

            total = len(pending)
            if progress:
                progress(0, total)
            for start in range(0, total, _COMMIT_EVERY):
                batch = pending[start:start + _COMMIT_EVERY]
                vectors = embedder.embed_passages([entry["embed_text"] for entry in batch])
                for entry, vector in zip(batch, vectors):
                    cursor = connection.execute(
                        "INSERT INTO items (key, kind, difficulty, topic, title, body, payload, content_hash, embedding)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            entry["key"], entry["kind"], entry["difficulty"], entry["topic"], entry["title"],
                            entry["body"], json.dumps(entry["payload"], ensure_ascii=False), entry["hash"],
                            _to_blob(vector),
                        ),
                    )
                    connection.execute(
                        "INSERT INTO items_fts (rowid, title, body) VALUES (?, ?, ?)",
                        (cursor.lastrowid, entry["title"], entry["body"]),
                    )
                connection.commit()
                if progress:
                    progress(min(start + len(batch), total), total)

            for key, value in {
                "model": model,
                "version": str(INDEX_VERSION),
                "fingerprint": fingerprint,
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }.items():
                connection.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
            connection.commit()
            count = connection.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        finally:
            connection.close()
        return {"added": total, "removed": len(stale_ids), "total": count}

    @staticmethod
    def _filter_sql(kinds, difficulties, scope, alias="items"):
        clauses, params = [], []
        kinds = [kind for kind in (kinds or SEARCH_KINDS) if kind in SEARCH_KINDS]
        clauses.append(f"{alias}.kind IN ({','.join('?' * len(kinds))})")
        params.extend(kinds)
        if difficulties:
            difficulties = [level for level in difficulties if level in QUESTION_BANK_DIFFICULTIES]
            clauses.append(
                f"({alias}.kind = 'notes' OR {alias}.difficulty IN ({','.join('?' * len(difficulties))}))"
            )
            params.extend(difficulties)
        if scope:
            escaped = scope.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append(f"({alias}.topic = ? OR {alias}.topic LIKE ? ESCAPE '\\')")
            params.extend([scope, f"{escaped}/%"])
        return " AND ".join(clauses), params

    def search_course(self, subject, query, kinds=None, difficulties=None, scope="", limit=20):
        """Hybrid search. Returns result dicts ordered best first."""
        query = (query or "").strip()
        path = self.search_index_path(subject)
        if not query or not path.is_file():
            return []
        if difficulties is not None and not difficulties:
            # Questions always have a difficulty, so no difficulty means notes only.
            kinds = [kind for kind in (kinds if kinds is not None else SEARCH_KINDS) if kind == "notes"]
            difficulties = None
        if kinds is not None and not kinds:
            return []
        where, params = self._filter_sql(kinds, difficulties, scope)
        connection, has_vec = _connect(path)
        try:
            vector_ranked = self._vector_candidates(connection, has_vec, query, where, params)
            keyword_ranked = self._keyword_candidates(connection, query, where, params)
            scores = {}
            for ranked in (vector_ranked, keyword_ranked):
                for rank, item_id in enumerate(ranked):
                    scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (_RRF_K + rank + 1)
            best = sorted(scores, key=scores.get, reverse=True)[:limit]
            if not best:
                return []
            rows = {
                row["id"]: row
                for row in connection.execute(
                    f"SELECT id, kind, difficulty, topic, title, body, payload FROM items"
                    f" WHERE id IN ({','.join('?' * len(best))})",
                    best,
                )
            }
        finally:
            connection.close()
        keyword_set, vector_set = set(keyword_ranked), set(vector_ranked)
        results = []
        for item_id in best:
            row = rows[item_id]
            results.append({
                "kind": row["kind"],
                "difficulty": row["difficulty"],
                "topic": row["topic"],
                "title": row["title"],
                "snippet": _snippet(row["body"], query),
                "payload": json.loads(row["payload"]),
                "score": scores[item_id],
                "matched": [name for name, hit in (("meaning", item_id in vector_set), ("keywords", item_id in keyword_set)) if hit],
            })
        return results

    def _vector_candidates(self, connection, has_vec, query, where, params):
        query_blob = _to_blob(self._search_embedder().embed_query(query))
        if has_vec:
            rows = connection.execute(
                f"SELECT id FROM items WHERE {where}"
                " ORDER BY vec_distance_cosine(embedding, ?) LIMIT ?",
                [*params, query_blob, _CANDIDATES],
            ).fetchall()
            return [row["id"] for row in rows]
        import numpy as np

        rows = connection.execute(f"SELECT id, embedding FROM items WHERE {where}", params).fetchall()
        if not rows:
            return []
        matrix = np.frombuffer(b"".join(row["embedding"] for row in rows), dtype=np.float32)
        matrix = matrix.reshape(len(rows), -1)
        similarities = matrix @ np.frombuffer(query_blob, dtype=np.float32)
        order = np.argsort(-similarities)[:_CANDIDATES]
        return [rows[index]["id"] for index in order]

    @staticmethod
    def _keyword_candidates(connection, query, where, params):
        match = _fts_query(query)
        if not match:
            return []
        try:
            rows = connection.execute(
                "SELECT items.id FROM items_fts JOIN items ON items.id = items_fts.rowid"
                f" WHERE items_fts MATCH ? AND {where}"
                " ORDER BY bm25(items_fts, 4.0, 1.0) LIMIT ?",
                [match, *params, _CANDIDATES],
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [row["id"] for row in rows]
