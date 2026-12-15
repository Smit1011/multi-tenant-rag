from __future__ import annotations

import html

import streamlit as st

_CLEARANCE_META: dict[int, tuple[str, str, str]] = {
    0: ("Public", "#94A3B8", "rgba(148, 163, 184, 0.14)"),
    1: ("Internal", "#38BDF8", "rgba(56, 189, 248, 0.14)"),
    2: ("Confidential", "#F59E0B", "rgba(245, 158, 11, 0.14)"),
    3: ("Restricted", "#F43F5E", "rgba(244, 63, 94, 0.14)"),
}

_STATUS_META: dict[str, tuple[str, str, str, bool]] = {
    "ready": ("Ready", "#10B981", "rgba(16, 185, 129, 0.14)", False),
    "completed": ("Completed", "#10B981", "rgba(16, 185, 129, 0.14)", False),
    "active": ("Active", "#10B981", "rgba(16, 185, 129, 0.14)", False),
    "pending": ("Pending", "#F59E0B", "rgba(245, 158, 11, 0.14)", True),
    "processing": ("Processing", "#38BDF8", "rgba(56, 189, 248, 0.14)", True),
    "uploaded": ("Uploaded", "#94A3B8", "rgba(148, 163, 184, 0.14)", False),
    "failed": ("Failed", "#EF4444", "rgba(239, 68, 68, 0.14)", False),
    "suspended": ("Suspended", "#F59E0B", "rgba(245, 158, 11, 0.14)", False),
    "deleted": ("Deleted", "#64748B", "rgba(100, 116, 139, 0.14)", False),
}

_DESIGN_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');

:root {
  --bg-canvas: #0F1419;
  --bg-surface: #161D26;
  --bg-surface-elevated: #1B2430;
  --bg-surface-hover: #212C3A;
  --border-subtle: #263140;
  --border-strong: #37475C;
  --text-primary: #EDF1F5;
  --text-secondary: #94A3B8;
  --text-muted: #6C7D93;
  --accent-primary: #3B82F6;
  --accent-primary-hover: #2563EB;
  --accent-soft: rgba(59, 130, 246, 0.14);
  --status-ready: #10B981;
  --status-warn: #F59E0B;
  --status-danger: #EF4444;
  --ease-out: cubic-bezier(0.23, 1, 0.32, 1);
  --ease-in-out: cubic-bezier(0.77, 0, 0.175, 1);
  --radius-sm: 6px;
  --radius-md: 10px;
  --radius-lg: 14px;
}

/* Base typography & canvas */
html, body, [class*="css"] {
  font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
}

.stApp {
  background:
    radial-gradient(900px 420px at 85% -6%, rgba(59, 130, 246, 0.08), transparent 65%),
    var(--bg-canvas);
  color: var(--text-primary);
}

/* Keep Streamlit header subtle instead of a heavy solid bar */
header[data-testid="stHeader"] {
  background: rgba(15, 20, 25, 0.72);
  backdrop-filter: blur(10px);
  border-bottom: 1px solid rgba(38, 49, 64, 0.55);
}

/* Main content breathing room + single subtle page entrance */
.block-container {
  padding-top: 2.2rem;
  padding-bottom: 3rem;
  max-width: 1180px;
  animation: ragPageReveal 220ms var(--ease-out) both;
}

@keyframes ragPageReveal {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes ragPulseDot {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.38; }
}

/* Typography hierarchy */
h1, h2, h3 {
  letter-spacing: -0.025em;
  color: var(--text-primary);
  font-weight: 650;
}

p, li, label, .stMarkdown {
  line-height: 1.55;
}

code {
  font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace;
  font-size: 0.85em;
  background: rgba(38, 49, 64, 0.65);
  border: 1px solid var(--border-subtle);
  border-radius: 5px;
  padding: 0.1em 0.38em;
  color: #CFE0F5;
}

/* Custom page header */
.rag-page-header {
  padding-bottom: 0.9rem;
  margin-bottom: 1.25rem;
  border-bottom: 1px solid var(--border-subtle);
}

.rag-page-title {
  margin: 0;
  font-size: 1.65rem;
  font-weight: 700;
  letter-spacing: -0.028em;
  color: var(--text-primary);
  line-height: 1.2;
}

.rag-page-subtitle {
  margin: 0.32rem 0 0 0;
  font-size: 0.92rem;
  color: var(--text-secondary);
  max-width: 72ch;
}

/* Brand mark */
.rag-brand {
  display: flex;
  align-items: center;
  gap: 0.65rem;
  margin-bottom: 0.75rem;
}

.rag-brand-icon {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: linear-gradient(135deg, rgba(59, 130, 246, 0.24), rgba(56, 189, 248, 0.12));
  border: 1px solid rgba(59, 130, 246, 0.4);
  display: flex;
  align-items: center;
  justify-content: center;
  color: #60A5FA;
  flex-shrink: 0;
}

.rag-brand-name {
  font-size: 1.02rem;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--text-primary);
  line-height: 1.15;
}

.rag-brand-meta {
  font-size: 0.76rem;
  color: var(--text-secondary);
}

/* Sidebar structure */
section[data-testid="stSidebar"] {
  background: #121820;
  border-right: 1px solid var(--border-subtle);
}

section[data-testid="stSidebar"] .block-container {
  padding-top: 1.4rem;
  animation: none;
}

.rag-sidebar-card {
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 0.78rem 0.9rem;
  margin: 0.55rem 0 0.75rem 0;
}

.rag-sidebar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  font-size: 0.82rem;
  color: var(--text-secondary);
  margin-top: 0.35rem;
}

.rag-sidebar-row:first-child {
  margin-top: 0;
}

.rag-sidebar-value {
  color: var(--text-primary);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rag-user-line {
  font-size: 0.82rem;
  color: var(--text-secondary);
  margin: 0.2rem 0 0.45rem 0;
  word-break: break-word;
}

/* Sidebar navigation radio styled as clean rail items */
section[data-testid="stSidebar"] div[data-testid="stRadio"] > div[role="radiogroup"] {
  gap: 0.22rem;
}

section[data-testid="stSidebar"] div[data-testid="stRadio"] label {
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  padding: 0.48rem 0.7rem;
  margin: 0;
  cursor: pointer;
  transition: background-color 150ms var(--ease-out), border-color 150ms var(--ease-out),
              transform 120ms var(--ease-out);
}

section[data-testid="stSidebar"] div[data-testid="stRadio"] label > div:first-child {
  display: none;
}

section[data-testid="stSidebar"] div[data-testid="stRadio"] label p {
  font-size: 0.9rem;
  font-weight: 500;
  color: var(--text-secondary);
  margin: 0;
  transition: color 140ms var(--ease-out);
}

section[data-testid="stSidebar"] div[data-testid="stRadio"] label:has(input:checked) {
  background: var(--accent-soft);
  border-color: rgba(59, 130, 246, 0.32);
  box-shadow: inset 2px 0 0 var(--accent-primary);
}

section[data-testid="stSidebar"] div[data-testid="stRadio"] label:has(input:checked) p {
  color: var(--text-primary);
  font-weight: 600;
}

section[data-testid="stSidebar"] div[data-testid="stRadio"] label:active {
  transform: scale(0.985);
}

/* Segmented horizontal radio (Admin sections) */
section[data-testid="stMain"] div[data-testid="stRadio"] > div[role="radiogroup"] {
  gap: 0.35rem;
}

section[data-testid="stMain"] div[data-testid="stRadio"] label {
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  padding: 0.38rem 0.85rem;
  transition: background-color 150ms var(--ease-out), border-color 150ms var(--ease-out),
              transform 120ms var(--ease-out);
}

section[data-testid="stMain"] div[data-testid="stRadio"] label > div:first-child {
  display: none;
}

section[data-testid="stMain"] div[data-testid="stRadio"] label:has(input:checked) {
  background: var(--accent-soft);
  border-color: rgba(59, 130, 246, 0.48);
}

section[data-testid="stMain"] div[data-testid="stRadio"] label:has(input:checked) p {
  color: #DBEAFE;
  font-weight: 600;
}

/* Badges & pills */
.rag-badge {
  display: inline-flex;
  align-items: center;
  gap: 0.36rem;
  padding: 0.16rem 0.56rem;
  border-radius: 999px;
  font-size: 0.74rem;
  font-weight: 600;
  line-height: 1.4;
  letter-spacing: 0.01em;
  border: 1px solid transparent;
  vertical-align: middle;
}

.rag-badge-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: currentColor;
  flex-shrink: 0;
}

.rag-badge-dot--pulse {
  animation: ragPulseDot 1.6s ease-in-out infinite;
}

.rag-meta-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
  margin-bottom: 0.55rem;
}

.rag-dept-chip {
  display: inline-flex;
  align-items: center;
  padding: 0.2rem 0.62rem;
  border-radius: 999px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  color: var(--text-secondary);
  font-size: 0.79rem;
  font-weight: 500;
}

/* KPI metric tiles: clean top-accent architectural strip (not generic shadowed cards) */
div[data-testid="stMetric"] {
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-top: 2px solid var(--border-strong);
  border-radius: var(--radius-md);
  padding: 0.9rem 1.05rem;
  transition: border-color 180ms var(--ease-out), background-color 180ms var(--ease-out);
}

div[data-testid="stMetric"] label[data-testid="stMetricLabel"] p {
  color: var(--text-secondary);
  font-size: 0.8rem;
  font-weight: 500;
}

div[data-testid="stMetricValue"] {
  font-variant-numeric: tabular-nums;
  font-weight: 700;
  font-size: 1.55rem;
  color: var(--text-primary);
  letter-spacing: -0.02em;
}

/* Buttons: crisp press feedback & specific transitions */
.stButton > button,
.stDownloadButton > button,
.stFormSubmitButton > button {
  border-radius: var(--radius-sm);
  font-weight: 600;
  font-size: 0.87rem;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface-elevated);
  color: var(--text-primary);
  transition: transform 140ms var(--ease-out), background-color 150ms var(--ease-out),
              border-color 150ms var(--ease-out);
}

.stButton > button[kind="primary"],
.stFormSubmitButton > button[kind="primary"] {
  background: var(--accent-primary);
  border-color: var(--accent-primary);
  color: #FFFFFF;
}

.stButton > button:active,
.stDownloadButton > button:active,
.stFormSubmitButton > button:active {
  transform: scale(0.97);
}

.stButton > button:focus-visible,
.stDownloadButton > button:focus-visible,
.stFormSubmitButton > button:focus-visible {
  outline: 2px solid var(--accent-primary);
  outline-offset: 2px;
}

/* Inputs, selects, textareas */
div[data-testid="stAppViewContainer"] div[data-baseweb="input"] > div,
div[data-testid="stAppViewContainer"] div[data-baseweb="select"] > div,
div[data-testid="stAppViewContainer"] div[data-baseweb="textarea"] > div,
div[data-testid="stForm"] div[data-baseweb="select"] > div,
div[data-testid="stSelectbox"] div[data-baseweb="select"] > div,
div[data-testid="stMultiSelect"] div[data-baseweb="select"] > div,
div[data-baseweb="select"] > div {
  background-color: var(--bg-surface) !important;
  border: 1px solid #475569 !important;
  box-shadow: inset 0 0 0 1px #475569 !important;
  border-radius: var(--radius-sm) !important;
  transition: border-color 150ms var(--ease-out), box-shadow 150ms var(--ease-out);
}

div[data-testid="stAppViewContainer"] div[data-baseweb="input"] > div:focus-within,
div[data-testid="stAppViewContainer"] div[data-baseweb="select"] > div:focus-within,
div[data-testid="stAppViewContainer"] div[data-baseweb="textarea"] > div:focus-within,
div[data-testid="stForm"] div[data-baseweb="select"] > div:focus-within {
  border-color: var(--accent-primary) !important;
  box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.3) !important;
}

div[data-baseweb="popover"] > div {
  background: var(--bg-surface-elevated) !important;
  border: 1px solid #475569 !important;
  border-radius: var(--radius-sm) !important;
}

/* Forms & bordered containers */
div[data-testid="stForm"] {
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 1.15rem 1.25rem;
}

/* Expanders */
div[data-testid="stExpander"] {
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  margin-bottom: 0.55rem;
  overflow: hidden;
  transition: border-color 160ms var(--ease-out), background-color 160ms var(--ease-out);
}

div[data-testid="stExpander"] summary {
  padding: 0.68rem 0.95rem;
  font-weight: 500;
}

/* Tabs */
button[data-baseweb="tab"] {
  font-weight: 500;
  font-size: 0.9rem;
  color: var(--text-secondary);
  padding-bottom: 0.6rem;
  transition: color 150ms var(--ease-out);
}

button[data-baseweb="tab"][aria-selected="true"] {
  color: var(--text-primary);
  font-weight: 600;
}

div[data-baseweb="tab-highlight"] {
  background-color: var(--accent-primary) !important;
}

/* Dataframes */
div[data-testid="stDataFrame"] {
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  overflow: hidden;
}

/* Chat messages: calm reading width */
div[data-testid="stChatMessage"] {
  max-width: 820px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  padding: 0.95rem 1.15rem;
  margin-bottom: 0.7rem;
}

div[data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) {
  background: rgba(59, 130, 246, 0.08);
  border-color: rgba(59, 130, 246, 0.24);
}

/* Auth screen centered frame */
.rag-auth-brand {
  text-align: center;
  padding: 1.5rem 0 1.25rem 0;
}

.rag-auth-brand .rag-brand-icon {
  margin: 0 auto 0.8rem auto;
  width: 44px;
  height: 44px;
  border-radius: 12px;
}

.rag-auth-title {
  margin: 0;
  font-size: 1.6rem;
  font-weight: 700;
  letter-spacing: -0.028em;
  color: var(--text-primary);
}

.rag-auth-subtitle {
  margin: 0.35rem 0 0 0;
  font-size: 0.92rem;
  color: var(--text-secondary);
}

/* Dividers & alerts */
hr {
  border-color: var(--border-subtle);
  margin: 1.25rem 0;
}

div[data-testid="stAlert"] {
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
}

/* Pointer-only hover polish (no sticky hover on touch devices) */
@media (hover: hover) and (pointer: fine) {
  section[data-testid="stSidebar"] div[data-testid="stRadio"] label:hover {
    background: var(--bg-surface-hover);
  }
  section[data-testid="stSidebar"] div[data-testid="stRadio"] label:hover p {
    color: var(--text-primary);
  }
  section[data-testid="stMain"] div[data-testid="stRadio"] label:hover {
    border-color: var(--border-strong);
    background: var(--bg-surface-hover);
  }
  div[data-testid="stMetric"]:hover {
    border-top-color: var(--accent-primary);
    border-color: var(--border-strong);
    background: var(--bg-surface-elevated);
  }
  div[data-testid="stExpander"]:hover {
    border-color: var(--border-strong);
  }
  .stButton > button:hover:not(:disabled),
  .stDownloadButton > button:hover:not(:disabled),
  .stFormSubmitButton > button:hover:not(:disabled) {
    border-color: var(--accent-primary);
    background: var(--bg-surface-hover);
  }
  .stButton > button[kind="primary"]:hover:not(:disabled),
  .stFormSubmitButton > button[kind="primary"]:hover:not(:disabled) {
    background: var(--accent-primary-hover);
    border-color: var(--accent-primary-hover);
  }
}

/* Respect reduced motion preferences */
@media (prefers-reduced-motion: reduce) {
  .block-container {
    animation: ragReducedFade 180ms ease both;
  }
  .rag-badge-dot--pulse {
    animation: none;
  }
  .stButton > button:active,
  .stDownloadButton > button:active,
  .stFormSubmitButton > button:active,
  section[data-testid="stSidebar"] div[data-testid="stRadio"] label:active {
    transform: none;
  }
}

@keyframes ragReducedFade {
  from { opacity: 0; }
  to { opacity: 1; }
}
</style>
"""

_SHIELD_SVG = (
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>'
    '<path d="M9 12l2 2 4-4"/>'
    "</svg>"
)


def inject_styles() -> None:
    """Inject the application design system and restrained motion rules once per render."""
    st.markdown(_DESIGN_CSS, unsafe_allow_html=True)


def render_page_header(title: str, subtitle: str | None = None) -> None:
    """Render a consistent, quiet page title and optional one-line description."""
    safe_title = html.escape(title)
    sub_html = (
        f'<p class="rag-page-subtitle">{html.escape(subtitle)}</p>' if subtitle else ""
    )
    st.markdown(
        f'<div class="rag-page-header">'
        f'<h1 class="rag-page-title">{safe_title}</h1>'
        f"{sub_html}"
        f"</div>",
        unsafe_allow_html=True,
    )


def render_sidebar_brand(app_name: str, role_label: str) -> None:
    """Render compact workspace brand mark and current role caption."""
    safe_name = html.escape(app_name)
    safe_role = html.escape(role_label.capitalize())
    st.markdown(
        f'<div class="rag-brand">'
        f'<div class="rag-brand-icon">{_SHIELD_SVG}</div>'
        f"<div>"
        f'<div class="rag-brand-name">{safe_name}</div>'
        f'<div class="rag-brand-meta">{safe_role} workspace</div>'
        f"</div>"
        f"</div>",
        unsafe_allow_html=True,
    )


def render_auth_header(title: str, subtitle: str) -> None:
    """Render centered brand header for unauthenticated auth screens."""
    st.markdown(
        f'<div class="rag-auth-brand">'
        f'<div class="rag-brand-icon">{_SHIELD_SVG}</div>'
        f'<h1 class="rag-auth-title">{html.escape(title)}</h1>'
        f'<p class="rag-auth-subtitle">{html.escape(subtitle)}</p>'
        f"</div>",
        unsafe_allow_html=True,
    )


def clearance_badge_html(level: int | None) -> str:
    """Return an inline HTML badge for clearance or sensitivity level L0-L3."""
    if level is None:
        return (
            '<span class="rag-badge" '
            'style="color:#94A3B8;background:rgba(148,163,184,0.14);">—</span>'
        )
    safe_lvl = int(level)
    label, color, bg = _CLEARANCE_META.get(
        safe_lvl, (f"Level {safe_lvl}", "#94A3B8", "rgba(148,163,184,0.14)")
    )
    return (
        f'<span class="rag-badge" style="color:{color};background:{bg};'
        f'border-color:{color}33;">L{safe_lvl} {html.escape(label)}</span>'
    )


def status_badge_html(status: str | None) -> str:
    """Return an inline HTML status pill with pulse on active ingestion states."""
    key = (status or "unknown").strip().lower()
    label, color, bg, pulse = _STATUS_META.get(
        key, (key.capitalize(), "#94A3B8", "rgba(148,163,184,0.14)", False)
    )
    dot_cls = "rag-badge-dot rag-badge-dot--pulse" if pulse else "rag-badge-dot"
    return (
        f'<span class="rag-badge" style="color:{color};background:{bg};'
        f'border-color:{color}33;"><span class="{dot_cls}"></span>{html.escape(label)}</span>'
    )
