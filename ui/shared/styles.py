"""Theme-aware CSS styles and HTML rendering helpers."""

import streamlit as st

SHARED_CSS = """
<style>
#MainMenu,
footer,
[data-testid="stToolbar"],
[data-testid="stDeployButton"] {
    display: none !important;
}

[data-testid="InputInstructions"] {
    display: none !important;
}

button[data-baseweb="tab"]:focus,
button[data-baseweb="tab"]:focus-visible {
    outline: none !important;
    box-shadow: none !important;
}

html, body, [data-testid="stAppViewContainer"] {
    font-size: 15px;
    line-height: 1.5;
}

[data-testid="stMetric"] {
    background: var(
        --secondary-background-color,
        color-mix(in srgb, currentColor 5%, var(--background-color, transparent))
    );
    border: 1px solid color-mix(in srgb, var(--text-color, currentColor) 16%, transparent);
    padding: 16px 18px;
    border-radius: 12px;
}

[data-testid="stBaseButton-primary"] button,
[data-testid="stBaseButton-secondary"] button,
[data-testid="stFormSubmitButton"] button {
    border-radius: 8px;
    font-weight: 600;
}

.cgs-card {
    background: var(
        --secondary-background-color,
        color-mix(in srgb, currentColor 5%, var(--background-color, transparent))
    );
    border: 1px solid color-mix(in srgb, var(--text-color, currentColor) 18%, transparent);
    border-radius: 12px;
    padding: 18px 20px;
    margin-bottom: 14px;
    color: var(--text-color, currentColor);
}

.cgs-dept-card {
    min-height: 140px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
}

.cgs-hero-card {
    text-align: center;
    padding: 22px 20px;
}

.cgs-top-bar {
    background: var(
        --secondary-background-color,
        color-mix(in srgb, currentColor 5%, var(--background-color, transparent))
    );
    border: 1px solid color-mix(in srgb, var(--text-color, currentColor) 18%, transparent);
    border-radius: 12px;
    padding: 14px 18px;
    margin-bottom: 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    color: var(--text-color, currentColor);
}

.cgs-muted {
    color: color-mix(in srgb, var(--text-color, currentColor) 75%, transparent);
}

.cgs-accent {
    color: var(--primary-color, currentColor);
}

.cgs-divider {
    border: none;
    border-top: 1px solid color-mix(in srgb, var(--text-color, currentColor) 16%, transparent);
    margin: 12px 0;
}

.cgs-badge {
    display: inline-block;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    color: var(--text-color, currentColor);
}

.cgs-badge-neutral {
    background: color-mix(in srgb, var(--text-color, currentColor) 10%, transparent);
    border: 1px solid color-mix(in srgb, var(--text-color, currentColor) 26%, transparent);
}

.cgs-badge-primary {
    background: color-mix(in srgb, var(--primary-color, currentColor) 16%, transparent);
    border: 1px solid color-mix(in srgb, var(--primary-color, currentColor) 45%, transparent);
}

.cgs-badge-warning {
    background: rgba(245, 158, 11, 0.18);
    border: 1px solid rgba(245, 158, 11, 0.55);
}

.cgs-badge-success {
    background: rgba(34, 197, 94, 0.18);
    border: 1px solid rgba(34, 197, 94, 0.55);
}

.cgs-badge-danger {
    background: rgba(239, 68, 68, 0.18);
    border: 1px solid rgba(239, 68, 68, 0.55);
}

.cgs-badge-purple {
    background: rgba(139, 92, 246, 0.18);
    border: 1px solid rgba(139, 92, 246, 0.55);
}

@media (max-width: 768px) {
    .cgs-card, .cgs-top-bar {
        padding: 14px;
    }
    .cgs-dept-card {
        min-height: auto;
    }
}
</style>
"""


def render_html(markup: str) -> None:
    """Render HTML cleanly via st.markdown without CommonMark indented-code pitfalls."""
    lines = [line.strip() for line in markup.splitlines() if line.strip()]
    st.markdown("\n".join(lines), unsafe_allow_html=True)


def inject_shared_css() -> None:
    """Inject theme-aware CSS once per run."""
    st.markdown(SHARED_CSS, unsafe_allow_html=True)


