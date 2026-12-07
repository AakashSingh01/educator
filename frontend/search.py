"""Search panel for the read-only workspace (local hybrid search, no LLM calls)."""

import hashlib
from datetime import datetime
from pathlib import Path

import streamlit as st

from backend.search import search_unavailable_reason


_KIND_OPTIONS = {"Notes": "notes", "Objective": "mcq", "Subjective": "subjective", "Theory": "theory"}
_KIND_LABELS = {value: label for label, value in _KIND_OPTIONS.items()}
_DIFFICULTY_OPTIONS = {"Easy": "easy", "Medium": "medium", "Hard": "hard"}


def _key(*parts):
    return hashlib.sha1("\0".join(parts).encode("utf-8")).hexdigest()[:12]


def _open_result(subject, topic):
    st.session_state.read_subject = subject
    st.session_state.read_scope = topic
    st.session_state.read_search_open = False


def _format_time(value):
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%d %b %Y, %H:%M")
    except (TypeError, ValueError):
        return "unknown"


def _render_index_controls(backend, subject, status):
    row = st.container(horizontal=True, vertical_alignment="center")
    if status["exists"]:
        detail = f"{status['entries']:,} entries indexed · updated {_format_time(status['updated_at'])}"
        if status["outdated"]:
            detail += " · notes or questions changed since then"
        row.caption(detail)
    else:
        row.caption("No search index yet for this subject.")
    label = "Update index" if status["exists"] else "Build search index"
    if not row.button(
        label,
        icon=":material/refresh:" if status["exists"] else ":material/database:",
        type="primary" if status["outdated"] else "secondary",
        key=f"search_build_{_key(subject)}",
        help="Runs on this computer with a free Hugging Face model. Only new or changed entries are processed.",
    ):
        return
    bar = st.progress(0.0, text="Loading the embedding model (the first run downloads it from Hugging Face)…")

    def progress(done, total):
        if total:
            bar.progress(done / total, text=f"Embedding {done:,} of {total:,} new or changed entries…")

    try:
        result = backend.build_search_index(subject, progress=progress)
    except Exception as error:  # surface download or parsing problems instead of crashing the page
        bar.empty()
        st.error(f"Could not build the search index: {error}")
        return
    bar.empty()
    st.toast(
        f"Search index ready: {result['total']:,} entries "
        f"({result['added']:,} added, {result['removed']:,} removed)."
    )
    st.rerun()


def _render_answer(result):
    payload = result["payload"]
    kind = result["kind"]
    if kind == "mcq":
        for option in payload.get("options") or []:
            st.markdown(f"- {option}")
        with st.expander("Show answer and explanation"):
            st.markdown(f"**Correct answer:** {payload.get('correct_option') or 'Unavailable'}")
            if payload.get("explanation"):
                st.markdown(payload["explanation"])
            if payload.get("reason"):
                st.markdown(f"**Other options:** {payload['reason']}")
    elif kind == "subjective":
        with st.expander("Show model answer"):
            st.markdown(payload.get("answer") or "Answer unavailable")
    elif kind == "theory":
        with st.expander("Show card"):
            st.markdown(payload.get("content") or "Content unavailable")
    else:
        st.markdown(result["snippet"])


def _render_result(subject, index, result):
    topic = result["topic"]
    path = " › ".join([subject, *Path(topic).parts]) if topic else subject
    meta = _KIND_LABELS.get(result["kind"], result["kind"])
    if result["difficulty"]:
        meta += f" · {result['difficulty'].title()}"
    with st.container(border=True):
        st.caption(f"{meta} · {path}")
        st.markdown(f"**{result['title'] or 'Untitled'}**")
        _render_answer(result)
        footer = st.container(horizontal=True, vertical_alignment="center")
        footer.button(
            "Open topic",
            icon=":material/arrow_forward:",
            key=f"search_open_{index}_{_key(subject, topic, result['title'])}",
            on_click=_open_result,
            args=(subject, topic),
        )
        footer.caption("Matched by " + " and ".join(result["matched"]))


def render_search_panel(backend, subject, scope):
    st.title("Search")
    st.caption(f"Find notes and prepared questions in {subject}. Runs locally, no Gemini calls.")
    unavailable = search_unavailable_reason()
    if unavailable:
        st.warning(unavailable)
        return

    status = backend.search_index_status(subject)
    _render_index_controls(backend, subject, status)
    if not status["exists"]:
        st.info("Build the index once to start searching. Later updates only process what changed.")
        return

    subject_key = _key(subject)
    query = st.text_input(
        "Search",
        key=f"search_query_{subject_key}",
        placeholder="Try: fixing skewed classes, ADASYN, class_weight balanced",
        label_visibility="collapsed",
    )
    filters = st.container(horizontal=True, vertical_alignment="center")
    kinds = filters.pills(
        "Content",
        list(_KIND_OPTIONS),
        selection_mode="multi",
        default=list(_KIND_OPTIONS),
        key=f"search_kinds_{subject_key}",
    )
    difficulties = filters.pills(
        "Difficulty",
        list(_DIFFICULTY_OPTIONS),
        selection_mode="multi",
        default=list(_DIFFICULTY_OPTIONS),
        key=f"search_difficulties_{subject_key}",
        help="Applies to questions; notes have no difficulty.",
    )
    topic_name = Path(scope).name if scope else subject
    only_here = filters.toggle(
        f"Only in {topic_name}",
        key=f"search_scope_{subject_key}",
        disabled=not scope,
        help="Limit results to the topic open in the reader and its subtopics.",
    )

    if not query.strip():
        return
    results = backend.search_course(
        subject,
        query,
        kinds=[_KIND_OPTIONS[label] for label in kinds],
        difficulties=[_DIFFICULTY_OPTIONS[label] for label in difficulties],
        scope=scope if only_here and scope else "",
        limit=20,
    )
    if not results:
        st.info("No matches. Try other words or loosen the filters.")
        return
    st.caption(f"Top {len(results)} results")
    for index, result in enumerate(results):
        _render_result(subject, index, result)
