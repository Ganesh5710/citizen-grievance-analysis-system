export type Role = "user" | "employee" | "admin" | "super_admin" | "state_head";

export interface User {
  id: number;
  username: string;
  full_name: string;
  email?: string;
  phone?: string;
  role: Role;
  department_id?: number | null;
  department?: string | null;
  district_id?: number | null;
  district?: string | null;
  district_name?: string | null;
  mandal_id?: number | null;
  mandal?: string | null;
  mandal_name?: string | null;
  preferred_language?: string;
  email_verified?: boolean;
  email_notifications?: boolean;
  in_app_notifications?: boolean;
  must_change_password?: boolean;
  is_active?: boolean | number;
  is_spam_blocked?: boolean | number;
  employee_code?: string;
}

export interface Department {
  id: number;
  name: string;
  description: string;
  is_active: number | boolean;
}

export interface LocationOption {
  id: number;
  name: string;
  code?: string;
  latitude?: number | null;
  longitude?: number | null;
  pincode?: string;
  allow_self_claim?: number | boolean;
  district_id?: number;
  mandal_id?: number | null;
  town_village_id?: number | null;
}

export interface PincodeLookupResult {
  pincode: string;
  country_id: number;
  country_name: string;
  state_id: number;
  state_name: string;
  district_id: number;
  district_name: string;
  areas: Array<{
    area_id: number;
    area_name: string;
    mandal_id?: number | null;
    mandal_name?: string | null;
    town_village_id?: number | null;
    town_village_name?: string | null;
    latitude?: number | null;
    longitude?: number | null;
  }>;
}

export interface StructuredAddressValue {
  country_id: number | null;
  state_id: number | null;
  district_id: number | null;
  mandal_id: number | null;
  town_village_id: number | null;
  area_id: number | null;
  pincode: string;
  house_no: string;
  street: string;
  landmark: string;
  digipin: string;
  district_name?: string;
  formatted_preview?: string;
}

export interface Complaint {
  id: number;
  incident_id: string;
  user_id: number;
  citizen_name?: string;
  citizen_username?: string;
  department_id: number;
  department: string;
  text: string;
  status: string;
  priority: string;
  priority_reason?: string;
  created_at: string;
  updated_at: string;
  due_at?: string | null;
  resolved_at?: string | null;
  assigned_to?: number | null;
  assigned_employee_name?: string | null;
  assigned_to_username?: string | null;
  assigned_by?: number | null;
  assignment_instructions?: string;
  district_id?: number | null;
  district_name?: string | null;
  mandal_id?: number | null;
  mandal_name?: string | null;
  town_village_id?: number | null;
  town_village_name?: string | null;
  area_id?: number | null;
  area_name?: string | null;
  pincode?: string;
  formatted_address?: string;
  digipin?: string;
  digipin_flagged?: number | boolean;
  is_overdue?: boolean;
  overdue_hours?: number;
  escalation_level?: number;
  ml_suggested_department?: string | null;
  ml_confidence?: number | null;
  support_count?: number;
  withdrawal_requested?: number | boolean;
  withdrawal_request_reason?: string;
  sla_paused_at?: string | null;
  remark?: string;
}

export interface ComplaintDetailResponse {
  complaint: Complaint;
  history: Array<{
    id: number;
    actor_label?: string;
    field_name: string;
    old_value?: string;
    new_value?: string;
    old_status?: string;
    new_status?: string;
    source?: string;
    remark?: string;
    created_at: string;
  }>;
  feedback: Array<{
    id: number;
    rating: number;
    comment: string;
    reopened: number | boolean;
    created_at: string;
  }>;
  images: Array<{
    id: number;
    complaint_id: number;
    original_filename: string;
    mime_type: string;
    file_size: number;
    photo_stage: string;
    created_at: string;
  }>;
  cluster: {
    group_id?: number | null;
    is_primary?: boolean;
    primary_complaint_id?: number | null;
    members?: Array<{ id: number; incident_id: string; status: string }>;
  };
  appeal?: {
    id: number;
    status: string;
    reason: string;
    decision_note?: string;
    created_at: string;
    decided_at?: string | null;
  } | null;
  notes: Array<{
    id: number;
    author_username?: string;
    note: string;
    created_at: string;
  }>;
  ml_top_terms: Array<[string, number] | string>;
  lime_terms: Array<{ term: string; weight: number }>;
}

export interface NotificationItem {
  id: number;
  title: string;
  message?: string;
  body?: string;
  type?: string;
  is_read: number | boolean;
  created_at: string;
}
