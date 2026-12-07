"""Shared UI package re-exporting styles, complaint views, dashboards, and analytics tabs."""

from .analytics_views import (
    _render_ml_explainability_panel,
    render_forecast_and_predictions_tab,
    render_performance_tab,
    render_review_queue_tab,
)
from .complaint_controls import _render_edit_and_delete_controls
from .complaint_views import (
    _render_analytics_charts,
    _render_hotspot_map,
    build_complaints_df,
    render_attachments,
    render_complaint_card,
    render_history,
    render_notification_center,
)
from .staff_dashboard import (
    _render_live_staff_kpi_strip,
    render_escalations_tab,
    render_staff_dashboard,
)
from .styles import SHARED_CSS, inject_shared_css, render_html

__all__ = [
    "SHARED_CSS",
    "build_complaints_df",
    "inject_shared_css",
    "render_attachments",
    "render_complaint_card",
    "render_escalations_tab",
    "render_forecast_and_predictions_tab",
    "render_history",
    "render_html",
    "render_notification_center",
    "render_performance_tab",
    "render_review_queue_tab",
    "render_staff_dashboard",
]
