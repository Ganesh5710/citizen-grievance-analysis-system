"""
core/chatbot.py
Master Spec Phase 7: Deterministic, service-grounded Citizen Assistant Chatbot.
Strictly scoped to the authenticated citizen's own grievances (`view_own_complaints`).
Never exposes other citizens' records or internal staff notes. Optional LLM enhancement
is disabled by default (`ENABLE_LLM_CHATBOT=1`) and gracefully falls back to rule-based answers.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from core.complaints import get_appeal_for_complaint, get_complaint_detail, get_complaints
from core.permissions import require
from core.security import sanitize_text
from core.sla import parse_utc


_TICKET_PATTERN = re.compile(r"\b(?:CIV|INC)-(?:\d{4}-)?[A-Z0-9]{4,12}\b", re.IGNORECASE)


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)


def _format_ticket_answer(actor: dict, comp: dict, now_dt: datetime) -> str:
    detail = get_complaint_detail(actor, comp["id"])
    status = detail.get("status") or "Unknown"
    dept = detail.get("department") or "General"
    prio = detail.get("priority") or "Low"
    loc_parts = [p for p in (detail.get("area_name"), detail.get("mandal_name"), detail.get("district_name")) if p]
    loc_str = ", ".join(loc_parts) or "Registered address"
    due_dt = parse_utc(detail.get("due_at"))

    lines = [
        f"Ticket **{detail['incident_id']}** ({dept} | Priority: {prio})",
        f"- **Status:** {status}",
        f"- **Location:** {loc_str}",
    ]
    if detail.get("assigned_to_name"):
        lines.append(f"- **Assigned Officer:** {detail['assigned_to_name']}")
    elif status == "Awaiting Assignment":
        lines.append("- **Assignment:** Waiting in Mandal queue (auto-escalates after 4 hours if unassigned).")

    if status == "Paused":
        lines.append("- **SLA Clock:** Paused while waiting for external dependencies/citizen confirmation.")
    elif status in ("Resolved", "Closed", "Withdrawn"):
        if detail.get("resolved_at"):
            lines.append(f"- **Resolved At:** {detail['resolved_at']} UTC")
    elif due_dt is not None:
        rem_h = (due_dt - now_dt).total_seconds() / 3600.0
        if rem_h >= 0:
            lines.append(f"- **SLA Due:** {detail['due_at']} UTC (about {rem_h:.1f} hours remaining)")
        else:
            lines.append(
                f"- **SLA Status:** Overdue by {abs(rem_h):.1f} hours (Escalation Level L{detail.get('escalation_level', 0)})."
            )

    if status == "Closed":
        ap = get_appeal_for_complaint(actor, detail["id"])
        if ap is not None:
            lines.append(f"- **Appeal:** {ap['status']}" + (f" ({ap['decision_note']})" if ap.get("decision_note") else ""))
        else:
            lines.append("- **Next Step:** If unresolved, you can file a one-time Appeal under My Complaints.")
    elif status == "Resolved":
        lines.append("- **Next Step:** You can rate this resolution or request Reopen under My Complaints.")

    return "\n".join(lines)


def answer_citizen_query(
    actor: dict | None,
    query: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Answer a citizen's question strictly using their own complaints and platform workflow rules.
    Raises PermissionError if actor lacks `view_own`.
    """
    require(actor, "view_own")
    clean_q = sanitize_text(query or "", max_length=600, field_name="Question").strip()
    if not clean_q:
        return {
            "reply": (
                "Hello! Ask me about any of your Ticket IDs (for example `CIV-2026-0001`), "
                "your pending complaints, SLA timelines, how to appeal or reopen a ticket, "
                "or how priority and escalation work."
            ),
            "referenced_incidents": [],
            "mode": "rule_based",
        }

    now_dt = _utc_now(now)
    own_complaints = get_complaints(actor)
    by_inc = {str(c.get("incident_id", "")).upper(): c for c in own_complaints if c.get("incident_id")}

    # 1. Explicit Ticket ID mentioned in the prompt
    matched_ids = _TICKET_PATTERN.findall(clean_q)
    if matched_ids:
        inc_upper = matched_ids[0].upper()
        if inc_upper not in by_inc:
            return {
                "reply": (
                    f"I could not find ticket `{inc_upper}` under your account. "
                    "Please verify the Ticket ID or inspect your own tickets in the My Complaints tab."
                ),
                "referenced_incidents": [],
                "mode": "rule_based",
            }
        comp = by_inc[inc_upper]
        return {
            "reply": _format_ticket_answer(actor, comp, now_dt),
            "referenced_incidents": [comp["incident_id"]],
            "mode": "rule_based",
        }

    q_lower = clean_q.lower()

    # 2. Appeal / Reopen workflow help
    if any(k in q_lower for k in ("appeal", "reopen", "feedback", "rating", "unsatisfied")):
        closed_cnt = sum(1 for c in own_complaints if c.get("status") == "Closed")
        resolved_cnt = sum(1 for c in own_complaints if c.get("status") == "Resolved")
        return {
            "reply": (
                "**Appeal & Reopen Guide:**\n"
                "- **Resolved ticket:** Open **My Complaints**, select your ticket, and either submit a 1-5 star rating or click **Reopen** with a reason.\n"
                "- **Closed ticket:** You can submit a one-time **Appeal** under **My Complaints** to escalate to the District Super Admin.\n"
                f"- You currently have **{resolved_cnt}** Resolved ticket(s) and **{closed_cnt}** Closed ticket(s)."
            ),
            "referenced_incidents": [],
            "mode": "rule_based",
        }

    # 3. Escalation / Priority / SLA policy questions
    if any(k in q_lower for k in ("escalat", "sla", "due", "deadline", "how long", "eta", "overdue", "priority")):
        active = [c for c in own_complaints if c.get("status") not in ("Resolved", "Closed", "Withdrawn")]
        lines = [
            "**SLA, Priority & Escalation Summary:**",
            "- Priorities reflect emergency keywords plus problem duration (Low < 24h, Medium 1-6 days, High 7+ days; faster for Water & Electricity).",
            "- Unassigned complaints escalate after 4 hours; SLA breaches escalate across Mandal Admin -> District Super Admin -> State Head.",
        ]
        if active:
            lines.append(f"- You have **{len(active)}** open complaint(s):")
            for c in active[:5]:
                due = c.get("due_at") or "N/A"
                ov_tag = " (Overdue)" if c.get("is_overdue") else ""
                lines.append(f"  - `{c['incident_id']}`: **{c['status']}** | {c['priority']} | Due {due} UTC{ov_tag}")
        else:
            lines.append("- You currently have no open complaints.")
        return {
            "reply": "\n".join(lines),
            "referenced_incidents": [c["incident_id"] for c in active[:5]],
            "mode": "rule_based",
        }

    # 4. Status / Summary / Track queries (default helpful overview of user's own tickets)
    if any(k in q_lower for k in ("status", "my ", "complaint", "ticket", "track", "pending", "open", "list", "hi", "hello", "help")):
        if not own_complaints:
            return {
                "reply": (
                    "You have not submitted any complaints yet. "
                    "Use the **Submit Complaint** tab to file a grievance and receive a Trackable Ticket ID + QR code."
                ),
                "referenced_incidents": [],
                "mode": "rule_based",
            }
        open_list = [c for c in own_complaints if c.get("status") not in ("Resolved", "Closed", "Withdrawn")]
        resolved_cnt = sum(1 for c in own_complaints if c.get("status") in ("Resolved", "Closed"))
        lines = [
            f"You have **{len(own_complaints)}** total complaint(s): **{len(open_list)}** open and **{resolved_cnt}** resolved/closed.",
            "Recent tickets (ask about a specific Ticket ID like `CIV-...` for full details):",
        ]
        for c in own_complaints[:5]:
            lines.append(f"- `{c['incident_id']}` ({c['department']}): **{c['status']}** | Priority: {c['priority']}")
        return {
            "reply": "\n".join(lines),
            "referenced_incidents": [c["incident_id"] for c in own_complaints[:5]],
            "mode": "rule_based",
        }

    return {
        "reply": (
            "I can help with your own grievances! Try asking:\n"
            "- *What is the status of my complaints?*\n"
            "- *Check ticket CIV-2026-0001*\n"
            "- *When is my SLA due or why was it prioritized High?*\n"
            "- *How do I appeal or reopen a resolved complaint?*"
        ),
        "referenced_incidents": [],
        "mode": "rule_based",
    }
