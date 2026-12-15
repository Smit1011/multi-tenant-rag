from __future__ import annotations

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.state import RoleFlags
from frontend.styles import render_page_header


def render_chat_view(client: ApiClient, flags: RoleFlags) -> None:
    """Render permission-aware RAG chat interface and citations."""
    if flags.is_superadmin:
        st.warning("Superadmin cannot query tenant documents directly.")
        return

    h1, h2 = st.columns([4, 1])
    with h1:
        render_page_header(
            "RAG Chat",
            "Answers are grounded strictly in documents your role and clearance can access.",
        )
    with h2:
        st.markdown("<div style='height: 1.25rem'></div>", unsafe_allow_html=True)
        if st.button("New Conversation", width="stretch"):
            st.session_state["chat_messages"] = []
            st.session_state.pop("conversation_id", None)
            st.rerun()

    for msg in st.session_state.get("chat_messages", []):
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("status") == "not_configured":
                st.info(
                    f"Backend RAG status: `not_configured` — "
                    f"{msg.get('no_answer_reason') or 'RAG pipeline not yet integrated.'}"
                )
            elif msg.get("no_answer_reason"):
                st.caption(f"Reason: {msg['no_answer_reason']}")

    prompt = st.chat_input("Ask a question about your authorized documents...")
    if not prompt:
        return

    st.session_state["chat_messages"].append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.status("Searching authorized documents...", expanded=False) as status_box:
            try:
                resp = client.query(
                    question=prompt,
                    conversation_id=st.session_state.get("conversation_id"),
                )
            except ApiError as exc:
                status_box.update(label="Query failed", state="error", expanded=False)
                st.error(f"Query failed ({exc.status_code}): {exc.detail}")
                return
            status_box.update(label="Answer ready", state="complete", expanded=False)

        if resp.get("conversation_id"):
            st.session_state["conversation_id"] = resp["conversation_id"]

        answer = resp.get("answer") or ""
        status = resp.get("status", "completed")
        no_answer_reason = resp.get("no_answer_reason")
        request_id = str(resp.get("request_id", ""))

        st.markdown(answer)
        if status == "not_configured":
            st.info(
                f"Backend RAG status: `not_configured` — "
                f"{no_answer_reason or 'RAG pipeline not yet integrated.'}"
            )
        elif no_answer_reason:
            st.caption(f"Reason: {no_answer_reason}")

        st.session_state["chat_messages"].append(
            {
                "role": "assistant",
                "content": answer,
                "status": status,
                "no_answer_reason": no_answer_reason,
                "request_id": request_id,
            }
        )
