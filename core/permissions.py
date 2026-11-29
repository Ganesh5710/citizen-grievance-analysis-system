"""
core/permissions.py
Five-tier RBAC permission matrix and role-enforcement helpers:
  state_head > super_admin (district) > admin (mandal / urban_body) > employee (villages) > user (citizen)
Every service-layer operation enforces `require(user, permission)` before executing.
"""

from __future__ import annotations

PERMISSIONS: dict[str, set[str]] = {
    # Citizen actions
    "submit_complaint":         {"user"},
    "view_own":                 {"user"},
    "add_images":               {"user"},
    "submit_feedback":          {"user"},
    "withdraw_complaint":       {"user"},
    "support_complaint":        {"user"},
    "export_own_data":          {"user"},
    "appeal_complaint":         {"user"},

    # Shared staff visibility & oversight
    "view_all":                 {"employee", "admin", "super_admin", "state_head"},
    "view_analytics":           {"employee", "admin", "super_admin", "state_head"},
    "export_reports":           {"admin", "super_admin", "state_head"},
    "view_admin_oversight":     {"super_admin", "state_head"},

    # Employee execution
    "accept_task":              {"employee"},
    "claim_complaint":          {"employee"},
    "update_status_remark":     {"employee", "admin", "super_admin"},  # state_head is READ-ONLY on complaints
    "update_task_status":       {"employee", "admin", "super_admin"},  # state_head cannot mutate complaints
    "add_internal_note":        {"employee", "admin", "super_admin"},

    # Mandal / Urban Admin & District Super Admin operational authority
    "edit_complaint_fields":    {"admin", "super_admin"},
    "assign_complaint":         {"admin", "super_admin"},
    "assign_task":              {"admin", "super_admin"},
    "transfer_complaint":       {"admin", "super_admin"},
    "pause_sla":                {"admin", "super_admin"},
    "merge_complaints":         {"admin", "super_admin"},
    "remove_image":             {"admin", "super_admin"},
    "view_review_queue":        {"admin", "super_admin", "state_head"},
    "resolve_review_item":      {"admin", "super_admin"},
    "manage_village_coverage":  {"admin"},

    # District Super Admin exclusive operational oversight
    "override_complaint_status": {"super_admin"},
    "delete_complaint":          {"super_admin"},
    "reassign_cross_mandal":     {"super_admin"},
    "manage_moderation":         {"super_admin", "state_head"},

    # Hierarchical staff lifecycle & invite management (strictly 1 tier down in service layer)
    "manage_super_admins":      {"state_head"},
    "manage_admins":            {"super_admin"},
    "manage_employees":         {"admin"},
    "manage_users":             {"admin", "super_admin", "state_head"},

    # State Head ONLY global configuration
    "manage_locations":         {"state_head"},
    "manage_departments":       {"state_head"},
    "manage_sla":               {"state_head"},
    "manage_priority_rules":    {"state_head"},
    "manage_ml":                {"state_head"},

    # Public transparency dashboard (pre-login / all roles)
    "view_public_dashboard":    {"user", "employee", "admin", "super_admin", "state_head"},
}

ROLE_RANK: dict[str, int] = {
    "user": 0,
    "employee": 1,
    "admin": 2,
    "super_admin": 3,
    "state_head": 4,
}

ALLOWED_CHILD_ROLE: dict[str, str] = {
    "state_head": "super_admin",
    "super_admin": "admin",
    "admin": "employee",
}

VALID_ROLES = {"user", "employee", "admin", "super_admin", "state_head"}


def has_permission(user: dict | None, permission: str) -> bool:
    if permission == "view_public_dashboard":
        return True
    if not isinstance(user, dict):
        return False
    role = user.get("role")
    if role not in VALID_ROLES or not user.get("is_active", True):
        return False
    return role in PERMISSIONS.get(permission, set())


can = has_permission


def require(user: dict | None, permission: str) -> None:
    if permission == "view_public_dashboard":
        return
    if not isinstance(user, dict) or "id" not in user or "role" not in user:
        raise PermissionError("Authentication required to perform this action.")
    if not user.get("is_active", True):
        raise PermissionError("Your account has been deactivated. Please contact an administrator.")
    if not has_permission(user, permission):
        raise PermissionError(
            f"Access denied: role '{user.get('role')}' does not have '{permission}' permission."
        )
