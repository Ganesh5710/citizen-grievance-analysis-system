# Automated Test Cases Catalog

Generated directly from `unittest` discovery across `tests/`. Total automated test cases discovered: **98**.

| # | Module | Test Class | Test Method | Verification Scope |
| --- | --- | --- | --- | --- |
| 1 | `test_duration_priority` | `TestDurationExtractorAndMapping` | `test_01_gold_clear_duration_extraction_100_percent` | Test 01 gold clear duration extraction 100 percent |
| 2 | `test_duration_priority` | `TestDurationExtractorAndMapping` | `test_02_gold_pure_duration_to_priority_mapping_100_percent` | Test 02 gold pure duration to priority mapping 100 percent |
| 3 | `test_duration_priority` | `TestDurationExtractorAndMapping` | `test_03_gold_negative_recurring_and_ambiguous_cases` | Test 03 gold negative recurring and ambiguous cases |
| 4 | `test_duration_priority` | `TestDurationExtractorAndMapping` | `test_04_patterns_per_language_at_least_three_each` | Test 04 patterns per language at least three each |
| 5 | `test_duration_priority` | `TestDurationExtractorAndMapping` | `test_05_priority_precedence_unit_cases_and_monotonicity` | Test 05 priority precedence unit cases and monotonicity |
| 6 | `test_duration_priority` | `TestPriorityRulesConfigServiceAndAging` | `test_01_yaml_config_change_takes_effect_immediately_and_audits` | Test 01 yaml config change takes effect immediately and audits |
| 7 | `test_duration_priority` | `TestPriorityRulesConfigServiceAndAging` | `test_02_complaint_persists_duration_low_conf_review_and_continuous_feedback` | Test 02 complaint persists duration low conf review and continuous feedback |
| 8 | `test_duration_priority` | `TestPriorityRulesConfigServiceAndAging` | `test_03_open_priority_aging_writes_system_audit` | Test 03 open priority aging writes system audit |
| 9 | `test_hierarchy_jurisdiction` | `TestHierarchyAndJurisdiction` | `test_01_pincode_lookup_cascading_and_submission_centroid_fallback` | Test 01 pincode lookup cascading and submission centroid fallback |
| 10 | `test_hierarchy_jurisdiction` | `TestHierarchyAndJurisdiction` | `test_02_admin_jurisdiction_isolation_district_and_department` | Test 02 admin jurisdiction isolation district and department |
| 11 | `test_hierarchy_jurisdiction` | `TestHierarchyAndJurisdiction` | `test_03_assign_task_dept_jurisdiction_matching_and_suggestion` | Test 03 assign task dept jurisdiction matching and suggestion |
| 12 | `test_hierarchy_jurisdiction` | `TestHierarchyAndJurisdiction` | `test_04_employee_restrictions_accept_after_photos_and_resolve` | Test 04 employee restrictions accept after photos and resolve |
| 13 | `test_hierarchy_jurisdiction` | `TestHierarchyAndJurisdiction` | `test_05_unassigned_beyond_threshold_escalates_to_super_admin` | Test 05 unassigned beyond threshold escalates to super admin |
| 14 | `test_hierarchy_jurisdiction` | `TestHierarchyAndJurisdiction` | `test_06_deactivate_admin_returns_open_complaints_and_preserves_history` | Test 06 deactivate admin returns open complaints and preserves history |
| 15 | `test_hierarchy_jurisdiction` | `TestHierarchyAndJurisdiction` | `test_07_admin_status_override_mandatory_reason_and_audit` | Test 07 admin status override mandatory reason and audit |
| 16 | `test_hierarchy_jurisdiction` | `TestHierarchyAndJurisdiction` | `test_08_loader_reporting_mandal_handling_idempotency_and_public_suppression` | Test 08 loader reporting mandal handling idempotency and public suppression |
| 17 | `test_ml` | `TestMLPhase1` | `test_01_model_comparison_stratified_group_artifacts_and_no_auto_activate` | Test 01 model comparison stratified group artifacts and no auto activate |
| 18 | `test_ml` | `TestMLPhase1` | `test_02_classifier_prediction_emergency_override_and_explainability` | Test 02 classifier prediction emergency override and explainability |
| 19 | `test_ml` | `TestMLPhase1` | `test_03_citizen_choice_preserved_mismatch_queued_and_admin_resolves` | Test 03 citizen choice preserved mismatch queued and admin resolves |
| 20 | `test_ml` | `TestMLPhase1` | `test_04_offline_rule_fallback_when_no_model_artifact` | Test 04 offline rule fallback when no model artifact |
| 21 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_01_citizen_submits_to_any_active_dept_and_saved_matches` | Test 01 citizen submits to any active dept and saved matches |
| 22 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_02_nonexistent_or_deactivated_dept_raises_value_error` | Test 02 nonexistent or deactivated dept raises value error |
| 23 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_03_only_users_can_submit_complaints` | Test 03 only users can submit complaints |
| 24 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_04_priority_auto_detected_via_classify` | Test 04 priority auto detected via classify |
| 25 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_05_image_upload_validation_limits_and_formats` | Test 05 image upload validation limits and formats |
| 26 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_06_image_access_control_and_removal` | Test 06 image access control and removal |
| 27 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_07_exif_gps_stripped_downscaled_and_persists` | Test 07 exif gps stripped downscaled and persists |
| 28 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_08_no_district_rejected_no_auto_assign_and_suggested_employee` | Test 08 no district rejected no auto assign and suggested employee |
| 29 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_09_employee_scope_claim_restricted_and_admin_reassign` | Test 09 employee scope claim restricted and admin reassign |
| 30 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_10_sla_due_at_recalc_and_escalations` | Test 10 sla due at recalc and escalations |
| 31 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_11_feedback_reopen_closing_remark_and_7day_autoclose` | Test 11 feedback reopen closing remark and 7day autoclose |
| 32 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_12_performance_metrics_calculation` | Test 12 performance metrics calculation |
| 33 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_13_user_management_security_and_regression` | Test 13 user management security and regression |
| 34 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_14_migration_preserves_users_complaints_and_audit_history` | Test 14 migration preserves users complaints and audit history |
| 35 | `test_permissions` | `TestCitizenGrievanceFullSuite` | `test_15_phase0_hardening_wards_and_synthetic_data` | Test 15 phase0 hardening wards and synthetic data |
| 36 | `test_phase0_master` | `TestPhase0MasterBootstrap` | `test_fresh_init_has_zero_users_and_no_default_passwords` | Test fresh init has zero users and no default passwords |
| 37 | `test_phase0_master` | `TestPhase0MasterBootstrap` | `test_legacy_submit_and_self_claim_bypasses_remain_locked` | Test legacy submit and self claim bypasses remain locked |
| 38 | `test_phase0_master` | `TestPhase0MasterBootstrap` | `test_live_smtp_mode_never_leaks_token_to_return_or_stdout` | Test live smtp mode never leaks token to return or stdout |
| 39 | `test_phase0_master` | `TestPhase0MasterBootstrap` | `test_redeem_invite_token_activates_and_rejects_replay_and_expiry` | Test redeem invite token activates and rejects replay and expiry |
| 40 | `test_phase0_master` | `TestPhase0MasterBootstrap` | `test_seed_production_requires_email_and_creates_48h_hashed_invite` | Test seed production requires email and creates 48h hashed invite |
| 41 | `test_phase1_clusters` | `TestPhase1DuplicateClusters` | `test_01_radius_and_fallback_similarity_detection` | Test 01 radius and fallback similarity detection |
| 42 | `test_phase1_clusters` | `TestPhase1DuplicateClusters` | `test_02_support_uniqueness_self_guard_and_threshold_escalation` | Test 02 support uniqueness self guard and threshold escalation |
| 43 | `test_phase1_clusters` | `TestPhase1DuplicateClusters` | `test_03_merge_unmerge_jurisdiction_and_primary_resolution` | Test 03 merge unmerge jurisdiction and primary resolution |
| 44 | `test_phase1_hierarchy` | `TestPhase1MasterHierarchy` | `test_01_strict_downward_invites_domain_allowlist_and_scope` | Test 01 strict downward invites domain allowlist and scope |
| 45 | `test_phase1_hierarchy` | `TestPhase1MasterHierarchy` | `test_02_complaint_scopes_readonly_statehead_and_cross_mandal_superadmin` | Test 02 complaint scopes readonly statehead and cross mandal superadmin |
| 46 | `test_phase1_hierarchy` | `TestPhase1MasterHierarchy` | `test_03_village_coverage_vacancies_and_upward_deactivation_cascade` | Test 03 village coverage vacancies and upward deactivation cascade |
| 47 | `test_phase1_hierarchy` | `TestPhase1MasterHierarchy` | `test_04_non_destructive_legacy_4_tier_migration_and_apptest` | Test 04 non destructive legacy 4 tier migration and apptest |
| 48 | `test_phase2_analytics` | `TestPhase2ForecastPredictionAnomaly` | `test_01_volume_forecast_shape_baseline_and_scope` | Test 01 volume forecast shape baseline and scope |
| 49 | `test_phase2_analytics` | `TestPhase2ForecastPredictionAnomaly` | `test_02_resolution_time_model_beats_baseline_and_fallback` | Test 02 resolution time model beats baseline and fallback |
| 50 | `test_phase2_analytics` | `TestPhase2ForecastPredictionAnomaly` | `test_03_anomaly_normal_silent_then_fires_on_spike_and_cleans_up` | Test 03 anomaly normal silent then fires on spike and cleans up |
| 51 | `test_phase2_identity_otp` | `TestPhase2IdentityOtpSessions` | `test_01_email_uniqueness_email_login_and_indian_e164_mobile` | Test 01 email uniqueness email login and indian e164 mobile |
| 52 | `test_phase2_identity_otp` | `TestPhase2IdentityOtpSessions` | `test_02_email_otp_hash_cooldown_attempts_expiry_and_live_silence` | Test 02 email otp hash cooldown attempts expiry and live silence |
| 53 | `test_phase2_identity_otp` | `TestPhase2IdentityOtpSessions` | `test_03_staff_login_otp_rules_email_change_and_persistent_sessions` | Test 03 staff login otp rules email change and persistent sessions |
| 54 | `test_phase2_identity_otp` | `TestPhase2IdentityOtpSessions` | `test_04_brevo_daily_quota_90_pct_nonessential_pause_and_100_pct_lock` | Test 04 brevo daily quota 90 pct nonessential pause and 100 pct lock |
| 55 | `test_phase3_notifications` | `TestPhase3Notifications` | `test_01_email_validation_verification_reset_and_privacy_body` | Test 01 email validation verification reset and privacy body |
| 56 | `test_phase3_notifications` | `TestPhase3Notifications` | `test_02_smtp_failure_records_retries_up_to_3_without_crashing` | Test 02 smtp failure records retries up to 3 without crashing |
| 57 | `test_phase3_notifications` | `TestPhase3Notifications` | `test_03_all_complaint_events_inbox_and_preferences` | Test 03 all complaint events inbox and preferences |
| 58 | `test_phase4_abuse_spam` | `TestPhase4AbuseAndSpam` | `test_01_gibberish_repeat_and_multilingual_abuse_flagged` | Test 01 gibberish repeat and multilingual abuse flagged |
| 59 | `test_phase4_abuse_spam` | `TestPhase4AbuseAndSpam` | `test_02_daily_limit_and_cooldown_enforced` | Test 02 daily limit and cooldown enforced |
| 60 | `test_phase4_abuse_spam` | `TestPhase4AbuseAndSpam` | `test_03_confirm_spam_blocks_user_and_only_super_admin_lifts_block` | Test 03 confirm spam blocks user and only super admin lifts block |
| 61 | `test_phase4_workflow_gaps` | `TestPhase4WorkflowGaps` | `test_01_db_and_gcs_fallback_image_storage_backends` | Test 01 db and gcs fallback image storage backends |
| 62 | `test_phase4_workflow_gaps` | `TestPhase4WorkflowGaps` | `test_02_cross_village_ranking_and_bulk_assign_close` | Test 02 cross village ranking and bulk assign close |
| 63 | `test_phase4_workflow_gaps` | `TestPhase4WorkflowGaps` | `test_03_sla_pause_resume_and_4_tier_vacancy_skipping_escalation` | Test 03 sla pause resume and 4 tier vacancy skipping escalation |
| 64 | `test_phase4_workflow_gaps` | `TestPhase4WorkflowGaps` | `test_04_citizen_appeal_closed_ticket_and_district_superadmin_decision` | Test 04 citizen appeal closed ticket and district superadmin decision |
| 65 | `test_phase5_selfservice` | `TestPhase5SelfService` | `test_01_forgot_password_reset_ttl_single_use_and_rate_limit` | Test 01 forgot password reset ttl single use and rate limit |
| 66 | `test_phase5_selfservice` | `TestPhase5SelfService` | `test_02_withdraw_direct_vs_admin_reviewed_and_transfer` | Test 02 withdraw direct vs admin reviewed and transfer |
| 67 | `test_phase5_selfservice` | `TestPhase5SelfService` | `test_03_internal_notes_hidden_from_citizens_and_other_staff` | Test 03 internal notes hidden from citizens and other staff |
| 68 | `test_phase5_selfservice` | `TestPhase5SelfService` | `test_04_dpdp_export_and_account_anonymization` | Test 04 dpdp export and account anonymization |
| 69 | `test_phase6_master_analytics` | `TestPhase6MasterAnalytics` | `test_01_district_and_mandal_ranking_metrics` | Test 01 district and mandal ranking metrics |
| 70 | `test_phase6_master_analytics` | `TestPhase6MasterAnalytics` | `test_02_public_transparency_by_area_suppression` | Test 02 public transparency by area suppression |
| 71 | `test_phase6_master_analytics` | `TestPhase6MasterAnalytics` | `test_03_apptest_renders_all_roles_and_public_without_error` | Test 03 apptest renders all roles and public without error |
| 72 | `test_phase6_public_reports_backup` | `TestPhase6PublicReportsBackup` | `test_01_public_status_lookup_qr_and_rate_limit` | Test 01 public status lookup qr and rate limit |
| 73 | `test_phase6_public_reports_backup` | `TestPhase6PublicReportsBackup` | `test_02_filtered_reports_csv_xlsx_pdf_audit_and_weekly_digest` | Test 02 filtered reports csv xlsx pdf audit and weekly digest |
| 74 | `test_phase6_public_reports_backup` | `TestPhase6PublicReportsBackup` | `test_03_online_backup_encryption_rotation_and_restore` | Test 03 online backup encryption rotation and restore |
| 75 | `test_phase7_chatbot_public` | `TestPhase7ChatbotAndPublicLookup` | `test_01_public_lookup_first3_email_and_last4_mobile` | Test 01 public lookup first3 email and last4 mobile |
| 76 | `test_phase7_chatbot_public` | `TestPhase7ChatbotAndPublicLookup` | `test_02_citizen_chatbot_grounded_and_idor_safe` | Test 02 citizen chatbot grounded and idor safe |
| 77 | `test_phase7_chatbot_public` | `TestPhase7ChatbotAndPublicLookup` | `test_03_citizen_apptest_with_assistant_tab_renders_cleanly` | Test 03 citizen apptest with assistant tab renders cleanly |
| 78 | `test_security` | `TestSecurityAndPlatform` | `test_01_sql_injection_attempts_stay_inert` | Test 01 sql injection attempts stay inert |
| 79 | `test_security` | `TestSecurityAndPlatform` | `test_02_direct_role_bypass_blocked` | Test 02 direct role bypass blocked |
| 80 | `test_security` | `TestSecurityAndPlatform` | `test_03_idor_isolation_between_citizens` | Test 03 idor isolation between citizens |
| 81 | `test_security` | `TestSecurityAndPlatform` | `test_04_cross_district_admin_isolation` | Test 04 cross district admin isolation |
| 82 | `test_security` | `TestSecurityAndPlatform` | `test_05_employee_tampering_and_self_claim_disabled` | Test 05 employee tampering and self claim disabled |
| 83 | `test_security` | `TestSecurityAndPlatform` | `test_06_malicious_file_uploads_rejected` | Test 06 malicious file uploads rejected |
| 84 | `test_security` | `TestSecurityAndPlatform` | `test_07_brute_force_lockout_and_session_timeout` | Test 07 brute force lockout and session timeout |
| 85 | `test_security` | `TestSecurityAndPlatform` | `test_08_public_status_tampering_and_rate_limit` | Test 08 public status tampering and rate limit |
| 86 | `test_security` | `TestSecurityAndPlatform` | `test_09_xss_escaping_and_formula_injection_neutralized` | Test 09 xss escaping and formula injection neutralized |
| 87 | `test_security` | `TestSecurityAndPlatform` | `test_10_otp_reset_reuse_expiry_and_database_abstraction_health` | Test 10 otp reset reuse expiry and database abstraction health |
| 88 | `test_security` | `TestSecurityAndPlatform` | `test_11_phase8_hierarchy_abuse_quota_and_pg_dml_translation` | Test 11 phase8 hierarchy abuse quota and pg dml translation |
| 89 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_01_loader_idempotent_district_normalization_and_skipped_rows` | Test 01 loader idempotent district normalization and skipped rows |
| 90 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_02_parent_filters_children_at_every_level` | Test 02 parent filters children at every level |
| 91 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_03_pincode_auto_fill_and_server_side_mismatch_rejection` | Test 03 pincode auto fill and server side mismatch rejection |
| 92 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_04_digipin_official_test_vectors_validation_and_faraway_flag` | Test 04 digipin official test vectors validation and faraway flag |
| 93 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_05_village_landmark_vs_empty_street_and_landmark_and_privacy_export` | Test 05 village landmark vs empty street and landmark and privacy export |
| 94 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_06_location_correction_reroutes_district_and_audits` | Test 06 location correction reroutes district and audits |
| 95 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_07_duplicate_detection_cascade_digipin_area_pincode` | Test 07 duplicate detection cascade digipin area pincode |
| 96 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_08_migration_backfills_formatted_address_and_public_hides_pii` | Test 08 migration backfills formatted address and public hides pii |
| 97 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_09_streamlit_apptest_cascading_selects_and_pincode_autofill` | Test 09 streamlit apptest cascading selects and pincode autofill |
| 98 | `test_structured_address` | `TestStructuredAddressAndDigipin` | `test_10_all_roles_render_cleanly_in_apptest` | Test 10 all roles render cleanly in apptest |
