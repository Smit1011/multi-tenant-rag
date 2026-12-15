from __future__ import annotations

import html
from collections import Counter

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.state import ME_KEY, RoleFlags
from frontend.styles import clearance_badge_html, render_page_header
from frontend.views.platform_view import render_platform_view


def render_dashboard_view(client: ApiClient, flags: RoleFlags) -> None:
    """Render tenant overview for tenant users, or delegate to platform view for superadmin."""
    if flags.is_superadmin:
        render_platform_view(client, flags)
        return

    me = st.session_state.get(ME_KEY) or {}
    render_page_header(
        "Dashboard",
        "Overview of your workspace clearance, departments, and document readiness.",
    )

    try:
        tenant = client.get_current_tenant()
    except ApiError as exc:
        st.error(f"Could not load tenant details ({exc.status_code}): {exc.detail}")
        return

    clearance_val = me.get("clearance")
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Tenant", tenant.get("name", "—"))
    col2.metric("Role", flags.role_label.capitalize())
    col3.metric("Clearance", f"L{clearance_val}" if clearance_val is not None else "—")
    col4.metric("Departments", len(me.get("groups") or []))

    meta_parts = [clearance_badge_html(clearance_val)]
    for grp in me.get("groups") or []:
        meta_parts.append(f'<span class="rag-dept-chip">{html.escape(str(grp))}</span>')
    st.markdown(
        f'<div class="rag-meta-strip">{"".join(meta_parts)}</div>',
        unsafe_allow_html=True,
    )

    st.divider()
    st.subheader("Document Summary")

    try:
        docs: list[dict] = []
        total = 0
        skip = 0
        page_limit = 100
        with client.pooled():
            while True:
                doc_resp = client.list_documents(skip=skip, limit=page_limit)
                batch = doc_resp.get("documents", [])
                if skip == 0:
                    total = doc_resp.get("total", len(batch))
                docs.extend(batch)
                if len(batch) < page_limit or len(docs) >= total:
                    break
                skip += page_limit
    except ApiError as exc:
        st.error(f"Could not load documents ({exc.status_code}): {exc.detail}")
        return

    counts = Counter(d.get("status", "unknown") for d in docs)
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Visible Total", total)
    m2.metric("Ready", counts.get("ready", 0))
    m3.metric("Pending", counts.get("pending", 0))
    m4.metric("Processing", counts.get("processing", 0))
    m5.metric("Failed", counts.get("failed", 0))

    if me.get("groups"):
        st.caption(f"Departments: {', '.join(me['groups'])}")
