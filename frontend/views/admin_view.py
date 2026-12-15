from __future__ import annotations

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.state import ME_KEY, RoleFlags
from frontend.styles import render_page_header


def render_admin_view(client: ApiClient, flags: RoleFlags) -> None:
    """Render tenant administration (members, groups, invites, audit)."""
    if not flags.is_tenant_admin:
        st.error("Only tenant owners and admins can access Administration.")
        return

    render_page_header(
        "Tenant Administration",
        "Manage workspace members, departments, invitations, and audit integrity.",
    )
    section = st.radio(
        "Section",
        options=["Members", "Departments", "Invites", "Audit & Integrity"],
        horizontal=True,
        label_visibility="collapsed",
        key="admin_section_radio",
    )

    if section == "Members":
        _render_members_tab(client)
    elif section == "Departments":
        _render_departments_tab(client)
    elif section == "Invites":
        _render_invites_tab(client)
    elif section == "Audit & Integrity":
        _render_audit_tab(client)


def _format_member_label(m: dict) -> str:
    name = m.get("full_name") or m.get("email") or m.get("user_email") or m["user_id"]
    email = m.get("email") or m.get("user_email")
    identity = f"{name} ({email})" if email and name != email else name
    return f"{identity} — {m.get('role', 'member')}, L{m.get('clearance', 1)}"


def _render_members_tab(client: ApiClient) -> None:
    try:
        resp = client.list_members(limit=100)
        members = resp.get("members", [])
    except ApiError as exc:
        st.error(f"Failed to load members ({exc.status_code}): {exc.detail}")
        return

    if not members:
        st.info("No members found.")
        return

    display_rows = [
        {
            "full_name": m.get("full_name") or "—",
            "email": m.get("email") or "—",
            "department": m.get("department") or "—",
            "role": m.get("role"),
            "clearance": m.get("clearance"),
            "status": m.get("status"),
            "joined_at": m.get("joined_at"),
        }
        for m in members
    ]
    st.dataframe(display_rows, width="stretch", hide_index=True)

    user_options = [m["user_id"] for m in members]
    label_map = {m["user_id"]: _format_member_label(m) for m in members}
    selected_uid = st.selectbox(
        "Select Member",
        options=user_options,
        format_func=lambda uid: label_map.get(uid, uid),
        key="admin_member_select",
    )
    selected_member = next(m for m in members if m["user_id"] == selected_uid)

    with st.form("update_member_form"):
        role_options = ["member", "owner"]
        current_role = selected_member.get("role", "member")
        role_idx = role_options.index(current_role) if current_role in role_options else 1
        role = st.selectbox("Role", options=role_options, index=role_idx)
        clearance = st.selectbox(
            "Clearance Level",
            options=[0, 1, 2, 3],
            index=int(selected_member.get("clearance", 1)),
        )
        status = st.selectbox(
            "Status",
            options=["active", "inactive", "pending"],
            index=["active", "inactive", "pending"].index(selected_member["status"])
            if selected_member["status"] in ("active", "inactive", "pending")
            else 0,
        )
        submitted = st.form_submit_button("Update Member", type="primary")

    if submitted:
        try:
            client.update_member(selected_uid, role=role, clearance=int(clearance), status=status)
            st.toast("Member updated.")
            st.success("Member updated.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Update failed ({exc.status_code}): {exc.detail}")

    if st.button("Remove Selected Member", key="remove_member_btn"):
        try:
            client.remove_member(selected_uid)
            st.success("Member removed.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Remove failed ({exc.status_code}): {exc.detail}")


def _render_departments_tab(client: ApiClient) -> None:
    with st.form("create_dept_form"):
        d_name = st.text_input("New Department Name")
        d_desc = st.text_input("Description (optional)")
        if st.form_submit_button("Create Department") and d_name.strip():
            try:
                client.create_group(d_name.strip(), description=d_desc.strip() or None)
                st.success("Department created.")
                st.rerun()
            except ApiError as exc:
                st.error(f"Create department failed ({exc.status_code}): {exc.detail}")

    try:
        departments = client.list_groups(limit=100).get("groups", [])
    except ApiError as exc:
        st.error(f"Failed to load departments ({exc.status_code}): {exc.detail}")
        return

    if not departments:
        st.info("No departments created yet.")
        return

    dept_map = {g["id"]: g["name"] for g in departments}
    selected_gid = st.selectbox(
        "Manage Department",
        options=[g["id"] for g in departments],
        format_func=lambda gid: dept_map.get(gid, gid),
        key="admin_dept_select",
    )
    st.caption(f"Department ID: `{selected_gid}`")

    gm_list: list[dict] = []
    try:
        gm_resp = client.list_group_members(selected_gid)
        gm_list = gm_resp.get("members", [])
        if gm_list:
            dept_rows = [
                {
                    "id": gm.get("id"),
                    "full_name": gm.get("full_name") or "—",
                    "email": gm.get("email") or "—",
                    "user_id": gm.get("user_id"),
                    "created_at": gm.get("created_at"),
                }
                for gm in gm_list
            ]
            st.dataframe(dept_rows, width="stretch", hide_index=True)
        else:
            st.caption("No members in this department.")
    except ApiError as exc:
        st.error(f"Could not load department members ({exc.status_code}): {exc.detail}")

    try:
        all_members = client.list_members(limit=100).get("members", [])
    except ApiError:
        all_members = []
    member_labels = {m["user_id"]: _format_member_label(m) for m in all_members}

    c1, c2 = st.columns(2)
    with c1:
        if all_members:
            add_uid = st.selectbox(
                "Add Member to Department",
                options=[m["user_id"] for m in all_members],
                format_func=lambda uid: member_labels.get(uid, uid),
                key="add_dept_uid_select",
            )
        else:
            add_uid = st.text_input("Add User UUID to Department", key="add_gm_uid")
        if st.button("Add to Department", key="add_gm_btn") and str(add_uid).strip():
            try:
                client.add_group_member(selected_gid, str(add_uid).strip())
                st.success("Member added to department.")
                st.rerun()
            except ApiError as exc:
                st.error(f"Add failed ({exc.status_code}): {exc.detail}")
    with c2:
        if gm_list:
            rem_uid = st.selectbox(
                "Remove Member from Department",
                options=[m["user_id"] for m in gm_list],
                format_func=lambda uid: member_labels.get(uid, uid),
                key="rem_dept_uid_select",
            )
        else:
            rem_uid = st.text_input("Remove User UUID from Department", key="rem_gm_uid")
        if st.button("Remove from Department", key="rem_gm_btn") and str(rem_uid).strip():
            try:
                client.remove_group_member(selected_gid, str(rem_uid).strip())
                st.success("Member removed from department.")
                st.rerun()
            except ApiError as exc:
                st.error(f"Remove failed ({exc.status_code}): {exc.detail}")

    if st.button("Delete Selected Department", key="delete_group_btn"):
        try:
            client.delete_group(selected_gid)
            st.success("Department deleted.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Delete department failed ({exc.status_code}): {exc.detail}")


def _render_invites_tab(client: ApiClient) -> None:
    me = st.session_state.get(ME_KEY) or {}
    tenant_id = me.get("tenant_id")
    if not tenant_id:
        st.error("Missing active tenant ID.")
        return

    try:
        departments = client.list_groups(limit=100).get("groups", [])
    except ApiError:
        departments = []
    dept_map = {g["id"]: g["name"] for g in departments}
    dept_options = [None] + [g["id"] for g in departments]

    with st.form("create_invite_form"):
        email = st.text_input("Invitee Email", placeholder="member@example.com")
        role = st.selectbox("Role", options=["member", "owner"], index=0)
        selected_dept_id = st.selectbox(
            "Department",
            options=dept_options,
            format_func=lambda gid: (
                "None (No Department)" if gid is None else dept_map.get(gid, gid)
            ),
        )
        max_uses = st.number_input("Max Uses", min_value=1, max_value=100, value=1)
        expires_hours = st.number_input("Expires In (hours)", min_value=1, max_value=8760, value=72)
        submitted = st.form_submit_button("Create Invite", type="primary")
    if submitted:
        if not email.strip():
            st.error("Invitee email is required.")
            return
        try:
            created = client.create_invite(
                tenant_id,
                email=email.strip(),
                role=role,
                group_id=selected_dept_id,
                max_uses=int(max_uses),
                expires_in_hours=int(expires_hours),
            )
            st.success(f"Invite `{created['id']}` sent to `{email.strip()}`.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Create invite failed ({exc.status_code}): {exc.detail}")

    try:
        invites = client.list_invites(tenant_id, limit=100).get("invites", [])
    except ApiError as exc:
        st.error(f"Failed to load invites ({exc.status_code}): {exc.detail}")
        return

    if not invites:
        st.info("No invites found.")
        return

    st.dataframe(invites, width="stretch", hide_index=True)

    inv_labels = {
        i["id"]: f"{i.get('email') or 'Open link'} ({i['role']}, {i['status']})"
        for i in invites
    }
    inv_id = st.selectbox(
        "Select Invite",
        options=[i["id"] for i in invites],
        format_func=lambda iid: inv_labels.get(iid, iid),
        key="admin_invite_select",
    )
    b1, b2 = st.columns(2)
    if b1.button("Resend Invite", key="resend_inv_btn"):
        try:
            client.resend_invite(tenant_id, inv_id)
            st.success("Invite resent.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Resend failed ({exc.status_code}): {exc.detail}")
    if b2.button("Revoke Invite", key="revoke_inv_btn"):
        try:
            client.revoke_invite(tenant_id, inv_id)
            st.success("Invite revoked.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Revoke failed ({exc.status_code}): {exc.detail}")


def _render_audit_tab(client: ApiClient) -> None:
    v1, v2 = st.columns([1, 3])
    if v1.button("Verify Hash Chain", type="primary", key="verify_audit_btn"):
        try:
            st.session_state["last_audit_verify"] = client.verify_audit_chain()
            if st.session_state["last_audit_verify"].get("valid"):
                st.toast("Audit hash chain verified.")
        except ApiError as exc:
            st.error(f"Audit verification failed ({exc.status_code}): {exc.detail}")

    verify_res = st.session_state.get("last_audit_verify")
    if verify_res is None:
        v2.info("Audit integrity: **Unverified** — click *Verify Hash Chain* to check.")
    elif verify_res.get("valid"):
        v2.success(
            f"Hash chain valid ({verify_res.get('verified_count', 0)} events verified): "
            f"{verify_res.get('details', '')}"
        )
    else:
        v2.error(
            f"Hash chain BROKEN at event `{verify_res.get('first_invalid_event_id')}`: "
            f"{verify_res.get('details', '')}"
        )

    st.divider()
    event_filter = st.text_input("Filter by Event Type (optional)", placeholder="e.g. user.login")
    try:
        audit_resp = client.list_audit_logs(limit=50, event_type=event_filter.strip() or None)
        events = audit_resp.get("events", [])
        total_events = audit_resp.get("total", len(events))
        st.caption(f"Showing {len(events)} of {total_events} audit event(s)")
        if events:
            st.dataframe(events, width="stretch", hide_index=True)
        else:
            st.info("No audit events match the filter.")
    except ApiError as exc:
        st.error(f"Failed to load audit logs ({exc.status_code}): {exc.detail}")
