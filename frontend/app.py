from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

# Ensure repo root is importable when launched via `streamlit run frontend/app.py`
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from frontend.api_client import ApiClient, ApiError  # noqa: E402
from frontend.components.sidebar import render_sidebar  # noqa: E402
from frontend.config import config  # noqa: E402
from frontend.state import (  # noqa: E402
    INVITE_TOKEN_KEY,
    ME_KEY,
    clear_auth_session,
    get_role_flags,
    init_session,
)
from frontend.views.admin_view import render_admin_view  # noqa: E402
from frontend.views.auth_view import (  # noqa: E402
    render_account_view,
    render_unauthenticated_view,
)
from frontend.views.chat_view import render_chat_view  # noqa: E402
from frontend.views.dashboard_view import render_dashboard_view  # noqa: E402
from frontend.views.documents_view import render_documents_view  # noqa: E402
from frontend.views.platform_view import render_platform_view  # noqa: E402


def main() -> None:
    st.set_page_config(
        page_title=config.app_name,
        page_icon="🛡️",
        layout="wide",
    )
    init_session(st.session_state)

    # Capture ?invite_token=... into server-side session state and clear from URL immediately.
    if "invite_token" in st.query_params:
        token = st.query_params.get("invite_token")
        if token:
            st.session_state[INVITE_TOKEN_KEY] = str(token)
        st.query_params.pop("invite_token", None)

    client = ApiClient(st.session_state)
    flags = get_role_flags(st.session_state)

    if not flags.is_authenticated:
        render_unauthenticated_view(client)
        return

    if st.session_state.get(INVITE_TOKEN_KEY):
        st.warning("You opened an invitation link while signed in.")
        b1, b2 = st.columns(2)
        if b1.button("Log out & Accept Invite", type="primary"):
            try:
                client.logout()
            except ApiError:
                clear_auth_session(st.session_state)
            st.rerun()
        if b2.button("Dismiss Invite"):
            st.session_state.pop(INVITE_TOKEN_KEY, None)
            st.rerun()

    if ME_KEY not in st.session_state:
        try:
            client.get_me()
            flags = get_role_flags(st.session_state)
        except ApiError as exc:
            if exc.status_code == 401:
                clear_auth_session(st.session_state)
                st.rerun()
            st.error(f"Failed to load profile ({exc.status_code}): {exc.detail}")
            return

    page = render_sidebar(client, flags)

    try:
        if page == "Platform Admin":
            render_platform_view(client, flags)
        elif page == "Dashboard":
            render_dashboard_view(client, flags)
        elif page == "Documents":
            render_documents_view(client, flags)
        elif page == "Chat":
            render_chat_view(client, flags)
        elif page == "Administration":
            render_admin_view(client, flags)
        elif page == "Account":
            render_account_view(client)
    except ApiError as exc:
        if exc.status_code == 401:
            clear_auth_session(st.session_state)
            st.warning("Your session expired. Please sign in again.")
            st.rerun()
        elif exc.status_code == 403:
            st.error(f"Access denied by server: {exc.detail}")
        else:
            st.error(f"API error ({exc.status_code}): {exc.detail}")


if __name__ == "__main__":
    main()
