from __future__ import annotations

import html

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.config import config
from frontend.state import ME_KEY, PAGE_KEY, RoleFlags
from frontend.styles import clearance_badge_html, render_sidebar_brand


def render_sidebar(client: ApiClient, flags: RoleFlags) -> str:
    """Render role-aware navigation, tenant switcher, and logout controls."""
    me = st.session_state.get(ME_KEY) or {}

    with st.sidebar:
        render_sidebar_brand(config.app_name, flags.role_label)
        user_email = html.escape(str(me.get("email", "Unknown")))
        st.markdown(f'<p class="rag-user-line">{user_email}</p>', unsafe_allow_html=True)

        if not flags.is_superadmin:
            tenant_name = html.escape(str(me.get("tenant_name") or "—"))
            tenant_slug = html.escape(str(me.get("tenant_slug") or ""))
            clearance = me.get("clearance")
            slug_html = f" <code>{tenant_slug}</code>" if tenant_slug else ""
            st.markdown(
                f'<div class="rag-sidebar-card">'
                f'<div class="rag-sidebar-row">'
                f'<span>Workspace</span>'
                f'<span class="rag-sidebar-value">{tenant_name}</span>'
                f"</div>"
                f'<div class="rag-sidebar-row">'
                f"<span>Slug</span>"
                f"<span>{slug_html or '—'}</span>"
                f"</div>"
                f'<div class="rag-sidebar-row">'
                f"<span>Clearance</span>"
                f"<span>{clearance_badge_html(clearance)}</span>"
                f"</div>"
                f"</div>",
                unsafe_allow_html=True,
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
        if st.button("Log out", width="stretch"):
            try:
                client.logout(all_devices=all_devices)
            except ApiError as exc:
                st.warning(f"Logout notice: {exc.detail}")
            st.rerun()

    return selected_page
