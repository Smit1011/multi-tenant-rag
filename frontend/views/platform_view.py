from __future__ import annotations

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.state import RoleFlags
from frontend.styles import render_page_header


def render_platform_view(client: ApiClient, flags: RoleFlags) -> None:
    """Render superadmin-only platform stats, tenant directory, and tenant-admin invites."""
    if not flags.is_superadmin:
        st.error("Platform administration requires superadmin access.")
        return

    render_page_header(
        "Platform Administration",
        "Global overview of tenants, users, documents, and tenant-admin invitations.",
    )

    try:
        stats = client.get_platform_stats()
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Total Tenants", stats.get("total_tenants", 0))
        c2.metric("Active Tenants", stats.get("active_tenants", 0))
        c3.metric("Total Users", stats.get("total_users", 0))
        c4.metric("Total Documents", stats.get("total_documents", 0))
        c5.metric("Total Chunks", stats.get("total_chunks", 0))
    except ApiError as exc:
        st.error(f"Could not load platform stats ({exc.status_code}): {exc.detail}")

    tabs = st.tabs(["Tenants", "Tenant-Admin Invites"])

    with tabs[0]:
        status_filter = st.selectbox(
            "Status Filter",
            options=["active", "suspended", "all"],
            key="platform_tenant_filter",
        )
        try:
            tenants_resp = client.list_platform_tenants(status_filter=status_filter, limit=100)
            tenants = tenants_resp.get("tenants", [])
        except ApiError as exc:
            st.error(f"Failed to load tenants ({exc.status_code}): {exc.detail}")
            tenants = []

        if tenants:
            st.dataframe(tenants, width="stretch", hide_index=True)
            tenant_labels = {t["id"]: f"{t['name']} ({t['slug']})" for t in tenants}
            tid = st.selectbox(
                "Manage Tenant",
                options=[t["id"] for t in tenants],
                format_func=lambda i: tenant_labels.get(i, i),
                key="platform_tenant_select",
            )
            b1, b2, b3 = st.columns(3)
            if b1.button("Activate", key="plat_act"):
                try:
                    client.update_platform_tenant(tid, "active")
                    st.toast("Tenant activated.")
                    st.rerun()
                except ApiError as exc:
                    st.error(f"Update failed: {exc.detail}")
            if b2.button("Suspend", key="plat_susp"):
                try:
                    client.update_platform_tenant(tid, "suspended")
                    st.toast("Tenant suspended.")
                    st.rerun()
                except ApiError as exc:
                    st.error(f"Update failed: {exc.detail}")
            if b3.button("Soft Delete", key="plat_del"):
                try:
                    client.delete_platform_tenant(tid, force=False)
                    st.toast("Tenant soft-deleted.")
                    st.rerun()
                except ApiError as exc:
                    st.error(f"Delete failed: {exc.detail}")
        else:
            st.info("No tenants found.")

    with tabs[1]:
        with st.form("invite_tenant_admin_form"):
            email = st.text_input("Tenant Admin Email")
            tenant_name = st.text_input("Tenant Name")
            tenant_slug = st.text_input("Tenant Slug (lowercase, hyphens)")
            expires_hours = st.number_input(
                "Expires In (hours)", min_value=1, max_value=8760, value=72
            )
            submitted = st.form_submit_button("Send Tenant-Admin Invite", type="primary")
        if submitted:
            if not email.strip() or not tenant_name.strip() or not tenant_slug.strip():
                st.error("Email, tenant name, and tenant slug are required.")
            else:
                try:
                    client.invite_tenant_admin(
                        email=email.strip(),
                        tenant_name=tenant_name.strip(),
                        tenant_slug=tenant_slug.strip(),
                        expires_in_hours=int(expires_hours),
                    )
                    st.success("Tenant-admin invite sent.")
                    st.rerun()
                except ApiError as exc:
                    st.error(f"Invite failed ({exc.status_code}): {exc.detail}")

        try:
            inv_resp = client.list_tenant_admin_invites(limit=100)
            invites = inv_resp.get("invites", [])
            if invites:
                st.dataframe(invites, width="stretch", hide_index=True)
                resend_labels = {
                    i["id"]: f"{i.get('email')} ({i.get('tenant_slug')}, {i.get('status')})"
                    for i in invites
                }
                resend_id = st.selectbox(
                    "Resend Pending Invite",
                    options=[i["id"] for i in invites],
                    format_func=lambda iid: resend_labels.get(iid, iid),
                    key="plat_resend_select",
                )
                if st.button("Resend Tenant-Admin Invite", key="plat_resend_btn"):
                    try:
                        client.resend_tenant_admin_invite(resend_id)
                        st.success("Invite resent.")
                        st.rerun()
                    except ApiError as exc:
                        st.error(f"Resend failed ({exc.status_code}): {exc.detail}")
            else:
                st.info("No tenant-admin invites yet.")
        except ApiError as exc:
            st.error(f"Failed to load invites ({exc.status_code}): {exc.detail}")
