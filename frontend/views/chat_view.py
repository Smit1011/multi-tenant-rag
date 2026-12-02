from __future__ import annotations

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.state import RoleFlags


def render_chat_view(client: ApiClient, flags: RoleFlags) -> None:
    """Render permission-aware RAG chat interface and citations."""
    if flags.is_superadmin:
        st.warning("Superadmin cannot query tenant documents directly.")
        return

    h1, h2 = st.columns([4, 1])
    h1.header("RAG Chat")
    if h2.button("New Conversation", use_container_width=True):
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
            _render_citations(
                client,
                msg.get("citations") or [],
                key_prefix=msg.get("request_id", "hist"),
            )

    prompt = st.chat_input("Ask a question about your authorized documents...")
    if not prompt:
        return

    st.session_state["chat_messages"].append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Querying authorized knowledge base..."):
            try:
                resp = client.query(
                    question=prompt,
                    conversation_id=st.session_state.get("conversation_id"),
                )
            except ApiError as exc:
                st.error(f"Query failed ({exc.status_code}): {exc.detail}")
                return

        if resp.get("conversation_id"):
            st.session_state["conversation_id"] = resp["conversation_id"]

        answer = resp.get("answer") or ""
        citations = resp.get("citations") or []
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

        _render_citations(client, citations, key_prefix=request_id)

        st.session_state["chat_messages"].append(
            {
                "role": "assistant",
                "content": answer,
                "citations": citations,
                "status": status,
                "no_answer_reason": no_answer_reason,
                "request_id": request_id,
            }
        )


def _render_citations(client: ApiClient, citations: list[dict], *, key_prefix: str) -> None:
    if not citations:
        return
    st.markdown("**Sources & Citations**")
    for idx, cit in enumerate(citations, start=1):
        title = cit.get("document_title", "Document")
        page = f"p.{cit['page']}" if cit.get("page") is not None else "p.—"
        section = cit.get("section") or "—"
        score = cit.get("score", 0.0)
        with st.expander(f"[{idx}] {title} ({page}, {section}, score: {score:.3f})"):
            st.write(cit.get("content", ""))
            doc_id = cit.get("document_id")
            if doc_id and st.button("Download Source", key=f"cit_dl_{key_prefix}_{idx}_{doc_id}"):
                try:
                    content, dl_name = client.download_document(doc_id)
                    st.download_button(
                        label=f"Save {dl_name}",
                        data=content,
                        file_name=dl_name,
                        key=f"cit_save_{key_prefix}_{idx}_{doc_id}",
                    )
                except ApiError as exc:
                    st.error(f"Download denied or unavailable ({exc.status_code}): {exc.detail}")
