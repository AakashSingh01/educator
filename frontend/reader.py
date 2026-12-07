"""Read-only course browser for notes and prepared learning items."""

import hashlib
import html
import logging
from pathlib import Path

import streamlit as st

from backend.notes_render import split_notes_for_display
from backend.pdf_export import pdf_export_unavailable_reason
from frontend.search import render_search_panel


logger = logging.getLogger(__name__)


def _key_fragment(value):
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]


def _render_notes(notes, folder=None, allowed_root=None):
    if not notes:
        st.info("No notes.txt content is available in this folder.")
        return
    if folder is None or allowed_root is None:
        st.markdown(notes)
        return
    for segment in split_notes_for_display(notes, folder, allowed_root):
        if segment[0] == "graphviz":
            try:
                st.graphviz_chart(segment[1])
            except Exception:  # invalid dot source: show it instead of failing the page
                st.code(segment[1], language="dot")
        elif segment[0] == "image":
            st.image(segment[1], caption=segment[2] or None)
        else:
            st.markdown(segment[1])


def _pdf_download(backend, topic, include_subtopics):
    subject, scope = topic["subject"], topic["relative_topic"]

    def build():
        try:
            return backend.build_notes_pdf(subject, scope, include_subtopics)
        except Exception as error:  # the download runs on a worker thread; never crash it
            logger.exception("PDF export failed for %s / %s", subject, scope)
            return _error_pdf(str(error))

    return build


def _error_pdf(message):
    message = html.escape(message)
    try:
        from weasyprint import HTML

        return HTML(string=(
            "<h2 style='font-family: Helvetica'>PDF export failed</h2>"
            f"<p style='font-family: Helvetica'>{message}</p>"
        )).write_pdf()
    except Exception:
        return f"PDF export failed: {message}".encode("utf-8")


def _render_pdf_buttons(backend, topic):
    unavailable = pdf_export_unavailable_reason()
    subject, scope = topic["subject"], topic["relative_topic"]
    key = _key_fragment(topic["label"])
    row = st.container(horizontal=True, vertical_alignment="center")
    row.download_button(
        "Current notes PDF",
        data=_pdf_download(backend, topic, include_subtopics=False),
        file_name=backend.notes_pdf_filename(subject, scope, include_subtopics=False),
        mime="application/pdf",
        icon=":material/picture_as_pdf:",
        key=f"reader_pdf_current_{key}",
        on_click="ignore",
        disabled=bool(unavailable) or not topic["notes"],
        help=unavailable or "Download this topic's notes as a PDF.",
    )
    if topic["children"]:
        row.download_button(
            "Full notes PDF",
            data=_pdf_download(backend, topic, include_subtopics=True),
            file_name=backend.notes_pdf_filename(subject, scope, include_subtopics=True),
            mime="application/pdf",
            icon=":material/library_books:",
            key=f"reader_pdf_full_{key}",
            on_click="ignore",
            disabled=bool(unavailable) or not backend.has_pdf_notes(subject, scope, include_subtopics=True),
            help=unavailable or (
                "Download this topic and every subtopic beneath it as one PDF with a contents page. "
                "Large topics can take a little while the first time."
            ),
        )


def _render_objective(items):
    if not items:
        st.info("No prepared objective questions are available in this folder.")
        return
    for index, item in enumerate(items, 1):
        with st.container(border=True):
            st.caption(f"{item.get('difficulty', '').title()} · Question {index}")
            st.markdown(item.get("question", "Question unavailable"))
            for option in item.get("options", []):
                st.markdown(f"- {option}")
            with st.expander("Show answer and explanation"):
                st.markdown(f"**Correct answer:** {item.get('correct_option', 'Unavailable')}")
                if item.get("explanation"):
                    st.markdown(item["explanation"])
                if item.get("reason"):
                    st.markdown(f"**Other options:** {item['reason']}")


def _render_subjective(items):
    if not items:
        st.info("No prepared subjective questions are available in this folder.")
        return
    for index, item in enumerate(items, 1):
        with st.container(border=True):
            st.caption(f"{item.get('difficulty', '').title()} · Question {index}")
            st.markdown(item.get("question", "Question unavailable"))
            with st.expander("Show model answer"):
                st.markdown(item.get("answer", "Answer unavailable"))


def _render_theory(items):
    if not items:
        st.info("No prepared theory cards are available in this folder.")
        return
    for index, item in enumerate(items, 1):
        with st.expander(
            f"{index}. {item.get('title', 'Theory card')} · "
            f"{item.get('difficulty', '').title()}"
        ):
            st.markdown(item.get("content", "Content unavailable"))


def _render_content(kind, topic, course_path=None):
    if kind == "Notes":
        _render_notes(topic["notes"], topic.get("folder"), course_path)
    elif kind == "Objective":
        _render_objective(topic["objective"])
    elif kind == "Subjective":
        _render_subjective(topic["subjective"])
    else:
        _render_theory(topic["theory"])


@st.dialog("Expanded reader", width="large")
def _show_expanded_reader(kind, topic, course_path=None):
    st.subheader(topic["label"])
    st.caption(kind)
    _render_content(kind, topic, course_path)


def _open_topic(subject, scope):
    st.session_state.read_subject = subject
    st.session_state.read_scope = scope


def _render_topic_navigator(backend):
    subject = st.session_state.read_subject
    scope = st.session_state.read_scope
    with st.container(border=True, height=560):
        st.subheader("Topics")
        if subject is None:
            st.caption("Choose a subject")
            categories = backend.get_categories()
            if not categories:
                st.info("No subject folders are available.")
            for category in categories:
                st.button(
                    category,
                    key=f"read_subject_{_key_fragment(category)}",
                    width="stretch",
                    on_click=_open_topic,
                    args=(category, ""),
                )
            return

        st.caption(subject if not scope else f"{subject} / {scope}")
        if st.button(
            "All subjects",
            icon=":material/home:",
            key="reader_all_subjects",
            width="stretch",
        ):
            _open_topic(None, "")
            st.rerun()
        if st.button(
            "Parent topic",
            icon=":material/arrow_upward:",
            key=f"reader_parent_{_key_fragment(subject + scope)}",
            disabled=not scope,
            width="stretch",
        ):
            parent = str(Path(scope).parent)
            _open_topic(subject, "" if parent == "." else parent)
            st.rerun()

        topic = backend.get_reader_topic(subject, scope)
        st.divider()
        st.caption("Subtopics")
        if not topic["children"]:
            st.caption("No direct subtopics")
        for child in topic["children"]:
            child_scope = str(Path(scope) / child) if scope else child
            st.button(
                child,
                key=f"read_child_{_key_fragment(subject + child_scope)}",
                width="stretch",
                on_click=_open_topic,
                args=(subject, child_scope),
            )


def _render_topic_content(backend):
    subject = st.session_state.read_subject
    if subject is None:
        st.title("Read")
        st.caption("Choose a subject from the topic navigator.")
        return

    topic = backend.get_reader_topic(subject, st.session_state.read_scope)
    st.title(topic["label"].split(" / ")[-1])
    st.caption(topic["label"])
    _render_pdf_buttons(backend, topic)

    tab_specs = (
        ("Notes", 1 if topic["notes"] else 0),
        ("Objective", len(topic["objective"])),
        ("Subjective", len(topic["subjective"])),
        ("Theory", len(topic["theory"])),
    )
    labels = [f"{name} ({count})" for name, count in tab_specs]
    tabs = st.tabs(
        labels,
        key=f"reader_tabs_{_key_fragment(topic['label'])}",
        on_change="rerun",
    )
    for tab, (kind, _) in zip(tabs, tab_specs):
        if not tab.open:
            continue
        with tab:
            if st.button(
                "Expand",
                icon=":material/open_in_full:",
                key=f"reader_expand_{kind}_{_key_fragment(topic['label'])}",
            ):
                _show_expanded_reader(kind, topic, backend.course_path)
            _render_content(kind, topic, backend.course_path)


def render_reader(backend):
    controls = st.container(horizontal=True, vertical_alignment="center")
    if controls.button("Home", icon=":material/arrow_back:", key="reader_home"):
        st.session_state.mode = "learn"
        st.session_state.home_panel = None
        st.session_state.read_subject = None
        st.session_state.read_scope = ""
        st.rerun()
    st.session_state.setdefault("read_search_open", False)

    if (
        st.session_state.read_subject is not None
        and st.session_state.read_subject not in backend.get_categories()
    ):
        st.session_state.read_subject = None
        st.session_state.read_scope = ""
    if st.session_state.read_subject is None:
        st.session_state.read_search_open = False
    else:
        searching = st.session_state.read_search_open
        if controls.button(
            "Close search" if searching else "Search",
            icon=":material/close:" if searching else ":material/search:",
            key="reader_search_toggle",
            type="secondary" if searching else "primary",
        ):
            st.session_state.read_search_open = not searching
            st.rerun()
    controls.caption("Read-only workspace")

    navigator, content = st.columns([1, 3], gap="large")
    with navigator:
        _render_topic_navigator(backend)
    with content:
        if st.session_state.read_search_open:
            render_search_panel(backend, st.session_state.read_subject, st.session_state.read_scope)
        else:
            _render_topic_content(backend)
