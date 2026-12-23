"""
Staff governance, oversight, users/invites, ML review queue & models, departments, SLA,
priority rules, analytics/forecasting/anomalies, notifications, chatbot, and privacy routes.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from analytics.anomaly import detect_anomalies, get_anomaly_alerts
from analytics.forecast import get_scoped_volume_forecast
from analytics.resolution_predictor import train_resolution_time_model
from backend.deps import get_current_user
from core.auth import (
    change_user_role,
    get_all_users,
    get_audit_logs,
    invite_staff_member,
    reset_user_password,
    set_user_active,
    set_user_department,
    set_user_jurisdiction,
)
from core.chatbot import answer_citizen_query
from core.complaints import get_appeals_for_district
from core.departments import (
    create_department,
    get_all_departments,
    rename_department,
    set_department_active,
)
from core.ml_service import (
    activate_ml_model,
    count_pending_review_items,
    get_review_queue,
    list_ml_models,
    resolve_review_item,
    retrain_ml_models,
)
from core.moderation import get_moderation_audit_logs, lift_spam_block
from core.oversight import (
    get_admin_oversight_metrics,
    get_audit_logs_filtered,
    get_district_ranking_metrics,
    get_mandal_ranking_metrics,
    get_super_admin_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    run_unassigned_escalation_check,
)
from core.performance import get_employee_own_performance, get_performance_metrics
from core.priority_rules import (
    get_priority_rule_audit_logs,
    load_priority_rules,
    save_priority_rules,
)
from core.privacy import anonymize_own_account, export_own_data
from core.reports import generate_weekly_admin_summary
from core.sla import get_sla_policies, update_sla_policy
from core.auth import get_staff_vacancies
from notifications.service import (
    get_unread_count,
    get_user_inbox,
    mark_all_user_notifications_read,
    mark_user_notification_read,
)

router = APIRouter(prefix="/api", tags=["governance"])


class InviteStaffRequest(BaseModel):
    email: str
    full_name: str
    phone: str = ""
    employee_id: str = ""
    role: str | None = None
    department_id: int | None = None
    district_id: int | None = None
    mandal_id: int | None = None
    urban_body_unit_id: int | None = None
    town_village_ids: list[int] | None = None


class UserActiveRequest(BaseModel):
    is_active: bool


class UserRoleRequest(BaseModel):
    new_role: str
    department_id: int | None = None


class UserDepartmentRequest(BaseModel):
    department_id: int | None = None


class UserJurisdictionRequest(BaseModel):
    district_id: int | None = None
    mandal_id: int | None = None
    town_village_ids: list[int] | None = None
    urban_body_unit_id: int | None = None


class LiftSpamRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


class ReviewResolveRequest(BaseModel):
    action: str
    target_department_id: int | None = None
    note: str = ""
    corrected_priority: str | None = None


class DepartmentCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    description: str = ""


class DepartmentRenameRequest(BaseModel):
    new_name: str = Field(..., min_length=2, max_length=100)
    description: str | None = None


class DepartmentActiveRequest(BaseModel):
    is_active: bool


class SlaUpdateRequest(BaseModel):
    department_id: int
    priority: str
    target_hours: int = Field(..., ge=1, le=8760)


class PriorityRulesSaveRequest(BaseModel):
    rules: dict[str, Any]
    note: str = ""


class ActivateModelRequest(BaseModel):
    version: str


class ChatbotRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)


class AnonymizeRequest(BaseModel):
    reason: str = ""


# ── Staff / Users / Oversight ─────────────────────────────────────────────────

@router.get("/admin/users")
def list_users(user: dict[str, Any] = Depends(get_current_user)) -> list[dict[str, Any]]:
    return get_all_users(user)


@router.post("/admin/invite")
def invite_staff(
    payload: InviteStaffRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return invite_staff_member(
        user,
        email=payload.email.strip(),
        full_name=payload.full_name.strip(),
        phone=payload.phone.strip(),
        employee_id=payload.employee_id.strip(),
        role=payload.role,
        department_id=payload.department_id,
        district_id=payload.district_id,
        mandal_id=payload.mandal_id,
        urban_body_unit_id=payload.urban_body_unit_id,
        town_village_ids=payload.town_village_ids,
    )


@router.patch("/admin/users/{target_id}/active")
def toggle_user_active(
    target_id: int,
    payload: UserActiveRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return set_user_active(user, target_id, payload.is_active)


@router.patch("/admin/users/{target_id}/role")
def update_user_role(
    target_id: int,
    payload: UserRoleRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return change_user_role(user, target_id, payload.new_role, department_id=payload.department_id)


@router.patch("/admin/users/{target_id}/department")
def update_user_department(
    target_id: int,
    payload: UserDepartmentRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return set_user_department(user, target_id, payload.department_id)


@router.post("/admin/users/{target_id}/reset-password")
def admin_reset_password(
    target_id: int,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, str]:
    temp_pw = reset_user_password(user, target_id)
    return {"temporary_password": temp_pw}


@router.put("/admin/users/{target_id}/jurisdiction")
def update_user_jurisdiction(
    target_id: int,
    payload: UserJurisdictionRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return set_user_jurisdiction(
        user,
        target_id,
        payload.district_id,
        payload.mandal_id,
        town_village_ids=payload.town_village_ids,
        urban_body_unit_id=payload.urban_body_unit_id,
    )


@router.post("/admin/users/{target_id}/lift-spam-block")
def admin_lift_spam_block(
    target_id: int,
    payload: LiftSpamRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return lift_spam_block(user, target_id, payload.reason)


@router.get("/admin/oversight")
def oversight_overview(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    run_unassigned_escalation_check()
    detect_anomalies(notify=True)
    return {
        "admin_metrics": get_admin_oversight_metrics(user),
        "vacancies": get_staff_vacancies(user),
    }


@router.get("/admin/audit-logs")
def admin_audit_logs(
    admin_user_id: int | None = None,
    district_id: int | None = None,
    limit: int = Query(100, ge=1, le=500),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return {
        "complaint_updates": get_audit_logs_filtered(
            user,
            admin_user_id=admin_user_id,
            district_id=district_id,
            limit=limit,
        ),
        "system_audit_logs": get_audit_logs(user, limit=limit),
    }


@router.get("/admin/appeals")
def list_appeals(
    status_filter: str | None = "Pending",
    user: dict[str, Any] = Depends(get_current_user),
) -> list[dict[str, Any]]:
    return get_appeals_for_district(user, status_filter=status_filter or None)


@router.get("/admin/moderation-logs")
def list_moderation_logs(
    limit: int = Query(50, ge=1, le=200),
    user: dict[str, Any] = Depends(get_current_user),
) -> list[dict[str, Any]]:
    return get_moderation_audit_logs(user, limit=limit)


# ── Review Queue & ML ─────────────────────────────────────────────────────────

@router.get("/admin/review-queue")
def list_review_queue(
    status_filter: str = "Pending",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return {
        "items": get_review_queue(user, status_filter=status_filter, limit=limit, offset=offset),
        "pending_count": count_pending_review_items(user),
    }


@router.post("/admin/review-queue/{review_id}/resolve")
def resolve_review(
    review_id: int,
    payload: ReviewResolveRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, bool]:
    resolve_review_item(
        user,
        review_id,
        payload.action,
        target_department_id=payload.target_department_id,
        note=payload.note,
        corrected_priority=payload.corrected_priority,
    )
    return {"ok": True}


@router.get("/admin/ml-models")
def get_ml_models(user: dict[str, Any] = Depends(get_current_user)) -> list[dict[str, Any]]:
    return list_ml_models(user)


@router.post("/admin/ml-models/retrain")
def trigger_retrain(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    cls_res = retrain_ml_models(user)
    try:
        res_pred = train_resolution_time_model()
    except Exception as exc:
        res_pred = {"error": str(exc)}
    return {"classifier": cls_res, "resolution_model": res_pred}


@router.post("/admin/ml-models/activate")
def activate_model(
    payload: ActivateModelRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return activate_ml_model(user, payload.version)


# ── Departments, SLA, Priority Rules ──────────────────────────────────────────

@router.get("/admin/departments")
def list_all_departments(user: dict[str, Any] = Depends(get_current_user)) -> list[dict[str, Any]]:
    return get_all_departments(user)


@router.post("/admin/departments")
def create_dept(
    payload: DepartmentCreateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return create_department(user, payload.name.strip(), description=payload.description.strip())


@router.patch("/admin/departments/{dept_id}")
def rename_dept(
    dept_id: int,
    payload: DepartmentRenameRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return rename_department(
        user,
        dept_id,
        payload.new_name.strip(),
        description=payload.description,
    )


@router.patch("/admin/departments/{dept_id}/active")
def toggle_dept_active(
    dept_id: int,
    payload: DepartmentActiveRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return set_department_active(user, dept_id, payload.is_active)


@router.get("/admin/sla-policies")
def list_sla_policies(user: dict[str, Any] = Depends(get_current_user)) -> list[dict[str, Any]]:
    return get_sla_policies(user)


@router.put("/admin/sla-policies")
def save_sla_policy(
    payload: SlaUpdateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return update_sla_policy(user, payload.department_id, payload.priority, payload.target_hours)


@router.get("/admin/priority-rules")
def read_priority_rules(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {
        "rules": load_priority_rules(),
        "audit_logs": get_priority_rule_audit_logs(user, limit=30)
        if user.get("role") == "state_head"
        else [],
    }


@router.put("/admin/priority-rules")
def update_priority_rules(
    payload: PriorityRulesSaveRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return save_priority_rules(user, payload.rules, note=payload.note)


# ── Analytics & Forecasts ─────────────────────────────────────────────────────

@router.get("/analytics/performance")
def analytics_performance(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if user.get("role") == "employee":
        return {"own": get_employee_own_performance(user)}
    return get_performance_metrics(user)


@router.get("/analytics/rankings")
def analytics_rankings(
    district_id: int | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    districts = get_district_ranking_metrics(user) if user.get("role") == "state_head" else []
    mandals = get_mandal_ranking_metrics(user, district_id=district_id)
    return {"districts": districts, "mandals": mandals}


@router.get("/analytics/forecast")
def analytics_forecast(
    department_name: str | None = None,
    district_id: int | None = None,
    horizon: int = Query(4, ge=1, le=12),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return get_scoped_volume_forecast(
        user,
        department_name=department_name or None,
        district_id=district_id,
        horizon=horizon,
    )


@router.get("/analytics/anomalies")
def analytics_anomalies(user: dict[str, Any] = Depends(get_current_user)) -> list[dict[str, Any]]:
    detect_anomalies(notify=False)
    return get_anomaly_alerts(user, unread_only=False, limit=25)


@router.get("/analytics/weekly-summary")
def weekly_summary(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    summary = generate_weekly_admin_summary(user)
    return {**summary, "markdown": str(summary.get("body") or "")}


# ── Notifications (Inbox + Staff Oversight Alerts) ───────────────────────────

@router.get("/notifications")
def list_notifications(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    items = get_user_inbox(user, limit=30)
    unread = get_unread_count(user)
    oversight_alerts: list[dict[str, Any]] = []
    if user.get("role") in ("super_admin", "state_head"):
        oversight_alerts = get_super_admin_notifications(user, unread_only=True, limit=15)
    return {"items": items, "unread_count": unread, "oversight_alerts": oversight_alerts}


@router.post("/notifications/{notif_id}/read")
def read_notification(notif_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, bool]:
    mark_user_notification_read(user, notif_id)
    return {"ok": True}


@router.post("/notifications/read-all")
def read_all_notifications(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, bool]:
    mark_all_user_notifications_read(user)
    return {"ok": True}


@router.post("/notifications/oversight/{notif_id}/read")
def read_oversight_alert(notif_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, bool]:
    mark_notification_read(user, notif_id)
    return {"ok": True}


@router.post("/notifications/oversight/read-all")
def read_all_oversight_alerts(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, bool]:
    mark_all_notifications_read(user)
    return {"ok": True}


# ── Citizen Chatbot & DPDP Privacy ────────────────────────────────────────────

@router.post("/chatbot/ask")
def chatbot_ask(
    payload: ChatbotRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return answer_citizen_query(user, payload.question.strip())


@router.get("/privacy/export")
def privacy_export(
    fmt: str = Query("json", pattern="^(json|csv)$"),
    user: dict[str, Any] = Depends(get_current_user),
) -> Response:
    res = export_own_data(user, fmt=fmt)
    return Response(
        content=res["content"],
        media_type=res["mime_type"],
        headers={"Content-Disposition": f'attachment; filename="{res["filename"]}"'},
    )


@router.post("/privacy/anonymize")
def privacy_anonymize(
    payload: AnonymizeRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return anonymize_own_account(user, reason=payload.reason)
