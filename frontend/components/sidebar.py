from __future__ import annotations

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.state import ME_KEY, PAGE_KEY, RoleFlags


def render_sidebar(client: ApiClient, flags: RoleFlags) -> str:
    """Render role-aware navigation, tenant switcher, and logout controls."""
    me = st.session_state.get(ME_KEY) or {}

    with st.sidebar:
        st.title("Multi-Tenant RAG")
        st.caption(f"Signed in as **{me.get('email', 'Unknown')}**")
        st.caption(f"Role: `{flags.role_label}`")

        if not flags.is_superadmin:
            tenant_name = me.get("tenant_name") or "—"
            tenant_slug = me.get("tenant_slug") or ""
            clearance = me.get("clearance")
            st.info(
                f"**Tenant:** {tenant_name} (`{tenant_slug}`)\n\n"
                f"**Clearance:** Level {clearance if clearance is not None else '—'}"
            )

            memberships = me.get("memberships") or []
            if len(memberships) > 1:
                slug_options = [m["tenant_slug"] for m in memberships]
                label_map = {
                    m["tenant_slug"]: f"{m['tenant_name']} ({m['role']})"
                    for m in memberships
                }
                current_idx = (
                    slug_options.index(tenant_slug) if tenant_slug in slug_options else 0
                )
                selected_slug = st.selectbox(
                    "Switch Tenant",
                    options=slug_options,
                    index=current_idx,
                    format_func=lambda s: label_map.get(s, s),
                    key="sidebar_tenant_switch",
                )
                if selected_slug != tenant_slug:
                    try:
                        client.switch_tenant(selected_slug)
                        st.rerun()
                    except ApiError as exc:
                        st.error(f"Tenant switch failed: {exc.detail}")

        st.divider()

        if flags.is_superadmin:
            pages = ["Platform Admin", "Account"]
        elif flags.is_tenant_admin:
            pages = ["Dashboard", "Documents", "Chat", "Administration", "Account"]
        else:
            pages = ["Dashboard", "Documents", "Chat", "Account"]

        current_page = st.session_state.get(PAGE_KEY, pages[0])
        if current_page not in pages:
            current_page = pages[0]
            st.session_state[PAGE_KEY] = current_page

        selected_page = st.radio(
            "Navigation",
            options=pages,
            index=pages.index(current_page),
            key="sidebar_nav_radio",
        )
        st.session_state[PAGE_KEY] = selected_page

        st.divider()
        all_devices = st.checkbox("Log out all devices", value=False, key="logout_all_devices")
        if st.button("Log out", use_container_width=True):
            try:
                client.logout(all_devices=all_devices)
            except ApiError as exc:
                st.warning(f"Logout notice: {exc.detail}")
            st.rerun()

    return selected_page
