from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlparse

import streamlit as st
import streamlit.components.v1 as components

# Ensure repo root is importable when launched via `streamlit run frontend/app.py`
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from frontend.api_client import ApiClient, ApiError  # noqa: E402
from frontend.components.sidebar import render_sidebar  # noqa: E402
from frontend.config import config  # noqa: E402
from frontend.state import (  # noqa: E402
    COOKIE_NAME,
    COOKIE_RESTORE_ATTEMPTED_KEY,
    INVITE_TOKEN_KEY,
    ME_KEY,
    PENDING_COOKIE_CLEAR_KEY,
    PENDING_COOKIE_SYNC_KEY,
    clear_auth_session,
    get_role_flags,
    init_session,
)
from frontend.styles import inject_styles  # noqa: E402
from frontend.views.admin_view import render_admin_view  # noqa: E402
from frontend.views.auth_view import (  # noqa: E402
    render_account_view,
    render_unauthenticated_view,
)
from frontend.views.chat_view import render_chat_view  # noqa: E402
from frontend.views.dashboard_view import render_dashboard_view  # noqa: E402
from frontend.views.documents_view import render_documents_view  # noqa: E402
from frontend.views.platform_view import render_platform_view  # noqa: E402


def _sync_httponly_cookie(client: ApiClient) -> None:
    """Ask the browser to set/clear the FastAPI HttpOnly refresh cookie when session changes."""
    api_port = urlparse(config.api_base_url).port or 8000
    sync_needed = bool(st.session_state.pop(PENDING_COOKIE_SYNC_KEY, False))
    clear_needed = bool(st.session_state.pop(PENDING_COOKIE_CLEAR_KEY, False))

    if sync_needed:
        try:
            ticket = client.create_session_ticket()
        except ApiError:
            ticket = None
        if not ticket:
            return
        payload_js = json.dumps({"ticket": ticket})
        action_js = (
            f"fetch(apiBase + '/auth/session-cookie', {{method: 'POST', credentials: 'include', "
            f"headers: {{'Content-Type': 'application/json'}}, body: {json.dumps(payload_js)}}});"
        )
    elif clear_needed:
        action_js = (
            "fetch(apiBase + '/auth/session-cookie', "
            "{method: 'DELETE', credentials: 'include'});"
        )
    else:
        return

    components.html(
        f"""<script>
        (function() {{
            let proto = window.location.protocol;
            let host = window.location.hostname;
            if (!host) {{
                try {{
                    proto = window.parent.location.protocol;
                    host = window.parent.location.hostname;
                }} catch (e) {{}}
            }}
            if (!host && document.referrer) {{
                try {{
                    const u = new URL(document.referrer);
                    proto = u.protocol;
                    host = u.hostname;
                }} catch (e) {{}}
            }}
            if (!host) return;
            const apiBase = proto + '//' + host + ':{api_port}';
            {action_js}
        }})();
        </script>""",
        height=0,
    )


def main() -> None:
    st.set_page_config(
        page_title=config.app_name,
        page_icon="🛡️",
        layout="wide",
    )
    inject_styles()
    init_session(st.session_state)

    # Capture ?invite_token=... into server-side session state and clear from URL immediately.
    if "invite_token" in st.query_params:
        token = st.query_params.get("invite_token")
        if token:
            st.session_state[INVITE_TOKEN_KEY] = str(token)
        st.query_params.pop("invite_token", None)

    client = ApiClient(st.session_state)
    flags = get_role_flags(st.session_state)

    if not flags.is_authenticated and not st.session_state.get(COOKIE_RESTORE_ATTEMPTED_KEY):
        st.session_state[COOKIE_RESTORE_ATTEMPTED_KEY] = True
        try:
            cookie_rt = st.context.cookies.get(COOKIE_NAME)
        except Exception:
            cookie_rt = None
        if cookie_rt and client.restore_session_from_refresh_token(str(cookie_rt)):
            flags = get_role_flags(st.session_state)

    if not flags.is_authenticated:
        _sync_httponly_cookie(client)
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

    _sync_httponly_cookie(client)


if __name__ == "__main__":
    main()
