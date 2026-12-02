from __future__ import annotations

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.state import INVITE_TOKEN_KEY


def render_unauthenticated_view(client: ApiClient) -> None:
    """Render Login, Invite Acceptance, and Password Reset views."""
    pending_invite = st.session_state.get(INVITE_TOKEN_KEY)
    if pending_invite:
        _render_invite_registration_page(client, str(pending_invite))
        return

    st.title("Multi-Tenant RAG — Sign In")
    tabs = st.tabs(["Login", "Accept Invite", "Reset Password"])

    with tabs[0]:
        _render_login_form(client)

    with tabs[1]:
        _render_manual_invite_form(client)

    with tabs[2]:
        _render_password_reset_forms(client)


def _render_invite_registration_page(client: ApiClient, token: str) -> None:
    """Dedicated invite-link registration page without exposing the raw token."""
    h1, h2 = st.columns([4, 1])
    h1.title("Accept Invitation")
    if h2.button("Back to Sign In", use_container_width=True):
        st.session_state.pop(INVITE_TOKEN_KEY, None)
        st.session_state.pop("invite_preview_data", None)
        st.rerun()

    preview = st.session_state.get("invite_preview_data")
    if preview is None:
        try:
            preview = client.preview_invite(token)
            st.session_state["invite_preview_data"] = preview
        except ApiError as exc:
            st.error(f"This invitation is invalid or expired ({exc.status_code}): {exc.detail}")
            return

    st.caption("Review your workspace details below and complete your account setup.")

    c1, c2 = st.columns(2)
    c1.text_input("Tenant Name", value=preview.get("tenant_name", ""), disabled=True)
    c2.text_input("Tenant Slug", value=preview.get("tenant_slug", ""), disabled=True)

    c3, c4 = st.columns(2)
    c3.text_input("Assigned Role", value=preview.get("role", ""), disabled=True)
    if preview.get("email"):
        c4.text_input("Invited Email", value=preview["email"], disabled=True)
    elif preview.get("group_name"):
        c4.text_input("Group", value=preview["group_name"], disabled=True)

    with st.form("accept_invite_registration_form"):
        full_name = st.text_input("Full Name", placeholder="Enter your full name")
        password = st.text_input("Password (min 8 chars)", type="password")
        confirm_password = st.text_input("Confirm Password", type="password")
        submitted = st.form_submit_button(
            "Complete Registration & Sign In",
            type="primary",
            use_container_width=True,
        )

    if submitted:
        if not full_name.strip():
            st.error("Full name is required.")
            return
        if len(password) < 8:
            st.error("Password must be at least 8 characters long.")
            return
        if password != confirm_password:
            st.error("Passwords do not match.")
            return
        try:
            client.accept_invite(token=token, password=password, full_name=full_name.strip())
            st.session_state.pop(INVITE_TOKEN_KEY, None)
            st.session_state.pop("invite_preview_data", None)
            st.rerun()
        except ApiError as exc:
            st.error(f"Invite acceptance failed ({exc.status_code}): {exc.detail}")


def _render_login_form(client: ApiClient) -> None:
    with st.form("login_form"):
        email = st.text_input("Email", placeholder="user@example.com")
        password = st.text_input("Password", type="password")
        tenant_slug = st.text_input(
            "Tenant Slug (optional)",
            placeholder="Leave blank to use default tenant",
        )
        submitted = st.form_submit_button("Sign In", type="primary", use_container_width=True)

    if submitted:
        if not email.strip() or not password:
            st.error("Email and password are required.")
            return
        try:
            client.login(email=email.strip(), password=password, tenant_slug=tenant_slug)
            st.rerun()
        except ApiError as exc:
            st.error(f"Login failed ({exc.status_code}): {exc.detail}")


def _render_manual_invite_form(client: ApiClient) -> None:
    """Fallback form if a user opens the app manually and pastes an invite token."""
    st.info("If you received an invitation email, clicking its link opens registration directly.")
    with st.form("manual_invite_lookup_form"):
        token_input = st.text_input("Invite Token", placeholder="Paste your invitation token")
        lookup_btn = st.form_submit_button("Continue to Registration", type="primary")
    if lookup_btn:
        token = token_input.strip()
        if not token:
            st.error("Please enter an invite token.")
            return
        st.session_state[INVITE_TOKEN_KEY] = token
        st.session_state.pop("invite_preview_data", None)
        st.rerun()


def _render_password_reset_forms(client: ApiClient) -> None:
    st.subheader("Request Password Reset")
    with st.form("forgot_password_form"):
        email = st.text_input("Account Email")
        req_submitted = st.form_submit_button("Send Reset Email")
    if req_submitted:
        if not email.strip():
            st.error("Email is required.")
        else:
            try:
                res = client.forgot_password(email.strip())
                st.success(res.get("detail", "If the email exists, a reset link has been sent."))
            except ApiError as exc:
                st.error(f"Request failed ({exc.status_code}): {exc.detail}")

    st.divider()
    st.subheader("Confirm Password Reset")
    with st.form("confirm_reset_form"):
        token = st.text_input("Reset Token")
        new_password = st.text_input("New Password (min 8 chars)", type="password")
        confirm_submitted = st.form_submit_button("Reset Password")
    if confirm_submitted:
        if not token.strip() or len(new_password) < 8:
            st.error("Provide the reset token and a new password (8+ chars).")
        else:
            try:
                res = client.reset_password(token.strip(), new_password)
                st.success(res.get("detail", "Password reset successful. You can now sign in."))
            except ApiError as exc:
                st.error(f"Reset failed ({exc.status_code}): {exc.detail}")


def render_account_view(client: ApiClient) -> None:
    """Render authenticated password change and active session list."""
    st.header("Account & Security")

    col1, col2 = st.columns(2)
    with col1:
        st.subheader("Change Password")
        st.caption("Changing your password revokes all active sessions and requires re-login.")
        with st.form("change_password_form"):
            current_pw = st.text_input("Current Password", type="password")
            new_pw = st.text_input("New Password (min 8 chars)", type="password")
            submitted = st.form_submit_button("Update Password", type="primary")
        if submitted:
            if not current_pw or len(new_pw) < 8:
                st.error("Enter your current password and a new password (8+ chars).")
            else:
                try:
                    client.change_password(current_pw, new_pw)
                    st.success("Password updated. Please sign in again.")
                    st.rerun()
                except ApiError as exc:
                    st.error(f"Password change failed ({exc.status_code}): {exc.detail}")

    with col2:
        st.subheader("Active Sessions")
        try:
            sessions = client.list_sessions()
            if not sessions:
                st.info("No active refresh-token sessions found.")
            else:
                st.dataframe(sessions, use_container_width=True, hide_index=True)
        except ApiError as exc:
            st.error(f"Could not load sessions ({exc.status_code}): {exc.detail}")
