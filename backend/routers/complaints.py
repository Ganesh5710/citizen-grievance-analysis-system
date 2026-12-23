"""
Complaints API routes: citizen submission, ML preview, duplicate detection,
staff queue/filtering/pagination, assignment, status/remark, SLA pause/resume,
transfer, location edit, images, feedback, withdrawal, appeals, merge, and CSV/XLSX/PDF export.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field

from backend.deps import get_current_user
from core.clusters import (
    find_similar_open_complaints,
    get_cluster_info,
    merge_complaints,
    support_complaint,
    unmerge_complaint,
)
from core.complaints import (
    accept_task,
    add_internal_note,
    assign_task,
    claim_complaint,
    decide_complaint_appeal,
    delete_complaint,
    get_appeal_for_complaint,
    get_complaint_detail,
    get_complaint_feedback,
    get_complaint_history,
    get_complaints,
    get_department_employees,
    get_internal_notes,
    override_complaint_status,
    pause_complaint_sla,
    resume_complaint_sla,
    review_withdrawal_request,
    submit_complaint,
    submit_complaint_appeal,
    submit_feedback,
    suggest_employees_ranked,
    transfer_complaint,
    update_complaint,
    update_complaint_location,
    withdraw_complaint,
)
from core.images import add_after_images, add_images, get_images, remove_image
from core.reports import export_complaints_csv, export_complaints_pdf, export_complaints_xlsx
from core.sla import acknowledge_escalation
from ml.classifier import explain_with_lime, predict_complaint
from analytics.resolution_predictor import predict_resolution_hours

router = APIRouter(prefix="/api/complaints", tags=["complaints"])


class PredictRequest(BaseModel):
    text: str = Field(..., min_length=3, max_length=4000)
    department_hint: str | None = None
    district_name: str = ""


class SimilarRequest(BaseModel):
    department_id: int
    text: str
    digipin: str | None = None
    pincode: str | None = None
    state_id: int | None = None
    district_id: int | None = None
    mandal_id: int | None = None
    town_village_id: int | None = None
    area_id: int | None = None


class AssignRequest(BaseModel):
    employee_id: int | None = None
    due_at: str | None = None
    instructions: str = ""
    reason: str = ""


class StatusUpdateRequest(BaseModel):
    new_status: str | None = None
    remark: str = ""
    department_id: int | None = None
    priority: str | None = None
    override_reason: str = ""


class OverrideStatusRequest(BaseModel):
    new_status: str
    reason: str = Field(..., min_length=5)


class NoteRequest(BaseModel):
    note: str = Field(..., min_length=2, max_length=2000)


class TransferRequest(BaseModel):
    target_department_id: int
    reason: str = Field(..., min_length=5, max_length=500)


class LocationUpdateRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)
    country_id: int | None = None
    state_id: int | None = None
    district_id: int | None = None
    mandal_id: int | None = None
    town_village_id: int | None = None
    area_id: int | None = None
    pincode: str | None = None


class FeedbackRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)
    comment: str = ""
    reopen: bool = False


class WithdrawRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


class WithdrawReviewRequest(BaseModel):
    approve: bool
    reason: str = ""


class AppealRequest(BaseModel):
    reason: str = Field(..., min_length=10, max_length=1000)


class AppealDecisionRequest(BaseModel):
    decision: str = Field(..., pattern="^(Upheld_Reopened|Rejected)$")
    decision_note: str = Field(..., min_length=5, max_length=1000)


class SlaPauseRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


class SlaResumeRequest(BaseModel):
    reason: str = "Resumed work after pause"


class AckEscalationRequest(BaseModel):
    note: str = Field(..., min_length=3, max_length=500)


class MergeRequest(BaseModel):
    primary_id: int
    duplicate_ids: list[int]
    reason: str = Field(..., min_length=5, max_length=500)


class UnmergeRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


def _strip_bytes_from_images(imgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in img.items() if k != "data"} for img in imgs]


@router.get("")
def list_complaints(
    status: str | None = None,
    priority: str | None = None,
    department: str | None = None,
    district: str | None = None,
    mandal: str | None = None,
    search: str | None = None,
    overdue_only: bool = False,
    assigned_filter: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    all_rows = get_complaints(user)

    # Summary KPIs across full scoped dataset
    total_all = len(all_rows)
    open_all = sum(1 for r in all_rows if r.get("status") not in ("Resolved", "Closed", "Withdrawn"))
    awaiting_all = sum(1 for r in all_rows if r.get("status") == "Awaiting Assignment")
    resolved_all = sum(1 for r in all_rows if r.get("status") in ("Resolved", "Closed"))
    overdue_all = sum(1 for r in all_rows if r.get("is_overdue"))

    filtered = all_rows
    if status and status != "All":
        filtered = [r for r in filtered if r.get("status") == status]
    if priority and priority != "All":
        filtered = [r for r in filtered if r.get("priority") == priority]
    if department and department != "All":
        filtered = [r for r in filtered if (r.get("department") or "") == department]
    if district and district != "All":
        filtered = [r for r in filtered if (r.get("district_name") or r.get("district") or "") == district]
    if mandal and mandal != "All":
        filtered = [r for r in filtered if (r.get("mandal_name") or r.get("mandal") or "") == mandal]
    if overdue_only:
        filtered = [r for r in filtered if r.get("is_overdue")]
    if assigned_filter == "mine":
        filtered = [r for r in filtered if r.get("assigned_to") == user["id"]]
    elif assigned_filter == "unassigned":
        filtered = [r for r in filtered if r.get("assigned_to") is None and r.get("status") not in ("Resolved", "Closed", "Withdrawn")]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            r for r in filtered
            if q in str(r.get("incident_id", "")).lower()
            or q in str(r.get("text", "")).lower()
            or q in str(r.get("formatted_address", "")).lower()
            or q in str(r.get("pincode", "")).lower()
            or q in str(r.get("citizen_name", "")).lower()
        ]

    total_filtered = len(filtered)
    start = (page - 1) * page_size
    items = filtered[start : start + page_size]

    return {
        "items": items,
        "total": total_filtered,
        "page": page,
        "page_size": page_size,
        "kpis": {
            "total": total_all,
            "open": open_all,
            "awaiting_assignment": awaiting_all,
            "resolved": resolved_all,
            "overdue": overdue_all,
        },
    }


@router.post("/predict")
def preview_prediction(
    payload: PredictRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    pred = predict_complaint(payload.text.strip(), department_hint=payload.department_hint)
    est = predict_resolution_hours(
        pred.get("department") or payload.department_hint or "Other",
        pred.get("priority") or "Medium",
        district_name=payload.district_name,
        text=payload.text.strip(),
    )
    return {"prediction": pred, "estimate": est}


@router.post("/similar")
def check_similar(
    payload: SimilarRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return find_similar_open_complaints(
        payload.department_id,
        payload.text,
        digipin=payload.digipin,
        pincode=payload.pincode,
        state_id=payload.state_id,
        district_id=payload.district_id,
        mandal_id=payload.mandal_id,
        town_village_id=payload.town_village_id,
        area_id=payload.area_id,
    )


@router.post("")
async def create_complaint(
    department_id: int = Form(...),
    text: str = Form(...),
    pincode: str = Form(""),
    country_id: int | None = Form(None),
    state_id: int | None = Form(None),
    district_id: int | None = Form(None),
    mandal_id: int | None = Form(None),
    town_village_id: int | None = Form(None),
    area_id: int | None = Form(None),
    house_no: str = Form(""),
    street: str = Form(""),
    landmark: str = Form(""),
    digipin: str = Form(""),
    files: list[UploadFile] | None = File(None),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    prepared_tuples: list[tuple[str, bytes]] = []
    if files:
        for f in files:
            raw = await f.read()
            if raw:
                prepared_tuples.append((f.filename or "photo.jpg", raw))

    incident_id = submit_complaint(
        user,
        department_id,
        text.strip(),
        files=prepared_tuples or None,
        pincode=pincode.strip() or None,
        country_id=country_id,
        state_id=state_id,
        district_id=district_id,
        mandal_id=mandal_id,
        town_village_id=town_village_id,
        area_id=area_id,
        house_no=house_no.strip(),
        street=street.strip(),
        landmark=landmark.strip(),
        digipin=digipin.strip(),
        require_street_or_landmark=True,
    )
    saved = next((c for c in get_complaints(user) if c["incident_id"] == incident_id), None)
    est = None
    if saved:
        est = predict_resolution_hours(
            saved.get("department", "Other"),
            saved.get("priority", "Medium"),
            district_name=saved.get("district_name", ""),
            created_at=saved.get("created_at"),
            text=text.strip(),
        )
    return {
        "incident_id": incident_id,
        "complaint": saved,
        "estimate": est,
    }


@router.get("/export/csv")
def export_csv(
    start_date: str | None = None,
    end_date: str | None = None,
    district_id: int | None = None,
    department_id: int | None = None,
    status: str | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> Response:
    data = export_complaints_csv(
        user,
        start_date=start_date,
        end_date=end_date,
        district_id=district_id,
        department_id=department_id,
        status=status,
    )
    return Response(
        content=data,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="complaints_report.csv"'},
    )


@router.get("/export/xlsx")
def export_xlsx(
    start_date: str | None = None,
    end_date: str | None = None,
    district_id: int | None = None,
    department_id: int | None = None,
    status: str | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> Response:
    data = export_complaints_xlsx(
        user,
        start_date=start_date,
        end_date=end_date,
        district_id=district_id,
        department_id=department_id,
        status=status,
    )
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="complaints_report.xlsx"'},
    )


@router.get("/export/pdf")
def export_pdf(
    start_date: str | None = None,
    end_date: str | None = None,
    district_id: int | None = None,
    department_id: int | None = None,
    status: str | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> Response:
    data = export_complaints_pdf(
        user,
        start_date=start_date,
        end_date=end_date,
        district_id=district_id,
        department_id=department_id,
        status=status,
    )
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="complaints_report.pdf"'},
    )


@router.post("/merge")
def merge_group(payload: MergeRequest, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    dup_ids = [int(d) for d in (payload.duplicate_ids or []) if int(d) != int(payload.primary_id)]
    if not dup_ids:
        raise ValueError("Provide at least one distinct duplicate complaint ID to merge.")
    summary: dict[str, Any] = {}
    for dup_id in dup_ids:
        summary = merge_complaints(user, payload.primary_id, dup_id, reason=payload.reason)
    return summary


@router.get("/{complaint_id}")
def complaint_detail(
    complaint_id: int,
    include_explain: bool = False,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    detail = get_complaint_detail(user, complaint_id)
    history = get_complaint_history(user, complaint_id)
    feedback = get_complaint_feedback(user, complaint_id)
    imgs = _strip_bytes_from_images(get_images(user, complaint_id))
    cluster = get_cluster_info(complaint_id)
    appeal = get_appeal_for_complaint(user, complaint_id)
    notes: list[dict[str, Any]] = []
    if user.get("role") in ("employee", "admin", "super_admin", "state_head"):
        try:
            notes = get_internal_notes(user, complaint_id)
        except Exception:
            notes = []

    lime_terms: list[dict[str, Any]] = []
    raw_terms = detail.get("ml_top_terms")
    if isinstance(raw_terms, list):
        top_terms: list[Any] = raw_terms
    elif isinstance(raw_terms, str) and raw_terms.strip():
        try:
            top_terms = json.loads(raw_terms)
        except Exception:
            top_terms = []
    else:
        top_terms = []
    if include_explain and detail.get("text"):
        try:
            lime_terms = explain_with_lime(detail["text"], num_features=8)
        except Exception:
            lime_terms = []

    return {
        "complaint": detail,
        "history": history,
        "feedback": feedback,
        "images": imgs,
        "cluster": cluster,
        "appeal": appeal,
        "notes": notes,
        "ml_top_terms": top_terms,
        "lime_terms": lime_terms,
    }


@router.get("/{complaint_id}/images/{image_id}")
def get_complaint_image(
    complaint_id: int,
    image_id: int,
    user: dict[str, Any] = Depends(get_current_user),
) -> Response:
    imgs = get_images(user, complaint_id)
    match = next((img for img in imgs if img["id"] == image_id), None)
    if match is None or not match.get("data"):
        raise HTTPException(status_code=404, detail="Image not found.")
    return Response(content=match["data"], media_type=match.get("mime_type") or "image/jpeg")


@router.post("/{complaint_id}/images")
async def upload_complaint_images(
    complaint_id: int,
    stage: str = Form("initial"),
    files: list[UploadFile] = File(...),
    user: dict[str, Any] = Depends(get_current_user),
) -> list[dict[str, Any]]:
    prepared: list[tuple[str, bytes]] = []
    for f in files:
        raw = await f.read()
        if raw:
            prepared.append((f.filename or "photo.jpg", raw))
    if stage == "after":
        return add_after_images(user, complaint_id, prepared)
    return add_images(user, complaint_id, prepared)


@router.delete("/{complaint_id}/images/{image_id}")
def delete_complaint_image(
    complaint_id: int,
    image_id: int,
    reason: str = Query(""),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, bool]:
    # Ensure complaint visibility/scope before removing
    get_complaint_detail(user, complaint_id)
    remove_image(user, image_id, reason=reason)
    return {"ok": True}


@router.post("/{complaint_id}/support")
def support_existing(complaint_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return support_complaint(user, complaint_id)


@router.get("/{complaint_id}/suggested-employees")
def suggested_employees(complaint_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    detail = get_complaint_detail(user, complaint_id)
    ranked = suggest_employees_ranked(user, complaint_id)
    pool = get_department_employees(
        user,
        detail["department_id"],
        district_id=detail.get("district_id"),
        mandal_id=detail.get("mandal_id"),
    )
    return {"ranked": ranked, "employees": pool}


@router.post("/{complaint_id}/assign")
def assign_complaint_route(
    complaint_id: int,
    payload: AssignRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return assign_task(
        user,
        complaint_id,
        payload.employee_id,
        due_at=payload.due_at,
        instructions=payload.instructions,
        reason=payload.reason,
    )


@router.post("/{complaint_id}/accept")
def accept_complaint_route(complaint_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return accept_task(user, complaint_id)


@router.post("/{complaint_id}/claim")
def claim_complaint_route(complaint_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return claim_complaint(user, complaint_id)


@router.patch("/{complaint_id}/status")
def update_complaint_route(
    complaint_id: int,
    payload: StatusUpdateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    update_complaint(
        user,
        complaint_id,
        new_status=payload.new_status,
        remark=payload.remark,
        department_id=payload.department_id,
        priority=payload.priority,
        override_reason=payload.override_reason,
    )
    return {"complaint": get_complaint_detail(user, complaint_id)}


@router.post("/{complaint_id}/override")
def override_status_route(
    complaint_id: int,
    payload: OverrideStatusRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return override_complaint_status(user, complaint_id, payload.new_status, reason=payload.reason)


@router.delete("/{complaint_id}")
def delete_complaint_route(
    complaint_id: int,
    reason: str = Query(""),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, bool]:
    delete_complaint(user, complaint_id, reason=reason)
    return {"ok": True}


@router.post("/{complaint_id}/notes")
def add_note_route(
    complaint_id: int,
    payload: NoteRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return add_internal_note(user, complaint_id, payload.note)


@router.post("/{complaint_id}/transfer")
def transfer_route(
    complaint_id: int,
    payload: TransferRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return transfer_complaint(user, complaint_id, payload.target_department_id, payload.reason)


@router.patch("/{complaint_id}/location")
def update_location_route(
    complaint_id: int,
    payload: LocationUpdateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return update_complaint_location(
        user,
        complaint_id,
        reason=payload.reason,
        country_id=payload.country_id,
        state_id=payload.state_id,
        district_id=payload.district_id,
        mandal_id=payload.mandal_id,
        town_village_id=payload.town_village_id,
        area_id=payload.area_id,
        pincode=payload.pincode,
    )


@router.post("/{complaint_id}/feedback")
def feedback_route(
    complaint_id: int,
    payload: FeedbackRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    submit_feedback(
        user,
        complaint_id,
        accepted=(not payload.reopen),
        rating=payload.rating,
        comment=payload.comment,
    )
    return {"complaint": get_complaint_detail(user, complaint_id)}


@router.post("/{complaint_id}/withdraw")
def withdraw_route(
    complaint_id: int,
    payload: WithdrawRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return withdraw_complaint(user, complaint_id, payload.reason)


@router.post("/{complaint_id}/withdraw-review")
def withdraw_review_route(
    complaint_id: int,
    payload: WithdrawReviewRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return review_withdrawal_request(user, complaint_id, approve=payload.approve, reason=payload.reason)


@router.post("/{complaint_id}/appeal")
def appeal_route(
    complaint_id: int,
    payload: AppealRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return submit_complaint_appeal(user, complaint_id, payload.reason)


@router.post("/appeals/{appeal_id}/decide")
def decide_appeal_route(
    appeal_id: int,
    payload: AppealDecisionRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return decide_complaint_appeal(user, appeal_id, payload.decision, payload.decision_note)


@router.post("/{complaint_id}/sla-pause")
def pause_sla_route(
    complaint_id: int,
    payload: SlaPauseRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return pause_complaint_sla(user, complaint_id, payload.reason)


@router.post("/{complaint_id}/sla-resume")
def resume_sla_route(
    complaint_id: int,
    payload: SlaResumeRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return resume_complaint_sla(user, complaint_id, reason=payload.reason)


@router.post("/{complaint_id}/acknowledge-escalation")
def ack_escalation_route(
    complaint_id: int,
    payload: AckEscalationRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, bool]:
    acknowledge_escalation(user, complaint_id, payload.note)
    return {"ok": True}


@router.post("/{complaint_id}/unmerge")
def unmerge_route(
    complaint_id: int,
    payload: UnmergeRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return unmerge_complaint(user, complaint_id, reason=payload.reason)
