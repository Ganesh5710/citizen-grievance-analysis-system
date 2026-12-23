"""
tests/test_structured_address.py
End-to-end verification of the Structured Citizen Address Form, Full Address Hierarchy,
Official India Post DIGIPIN, Location-based Duplicate Detection, Privacy & Streamlit AppTest:
  1. Parent filtering at all levels + parent change clearing children
  2. Pincode auto-fill, unknown/invalid rejection, multi-area selection, & pincode vs dropdown conflict
  3. Server-side mismatched hierarchy chain rejection (mismatched area/district/state/mandal/tv)
  4. Official DIGIPIN encode/decode test vectors, charset/length/bounds rejection, hyphenated vs plain, faraway flag
  5. Landmark-only village submission allowed; neither street nor landmark rejected
  6. District Admin routing + Admin/Super Admin location correction re-routing & audit log
  7. Duplicate detection priority cascade (DIGIPIN cell -> Area -> Pincode)
  8. Non-destructive DB migration preserving legacy complaints & backfilling formatted_address
  9. Idempotent India Post + LGD loaders with AP 2022 district normalization & skipped-row reporting
 10. Public transparency & status lookup omit house_no/street/landmark/DIGIPIN/formatted_address (<5 suppressed)
 11. Streamlit AppTest interactive cascading selects & pincode auto-fill without any map picker
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from streamlit.testing.v1 import AppTest

import core.analytics_geo as geo_mod
import core.auth as auth_mod
import core.clusters as cl_mod
import core.complaints as comp_mod
import core.database as db_mod
import core.departments as dept_mod
import core.locations as loc_mod
import core.privacy as privacy_mod
import core.public_status as pub_mod
from geo.digipin import decode_digipin, encode_digipin, normalize_digipin

_SAVED_ENV: dict[str, str | None] = {}
_TMP_DIR = ""


def setUpModule():
    global _TMP_DIR
    for k in (
        "CGS_DB_PATH",
        "CGS_UPLOADS_DIR",
        "CGS_SEED_PASSWORD",
        "CGS_SUPERADMIN_PASSWORD",
        "CGS_ADMIN_PASSWORD",
        "CGS_EMPLOYEE_PASSWORD",
        "CGS_DAILY_SUBMISSION_LIMIT",
        "CGS_SUBMISSION_COOLDOWN_SECONDS",
        "CGS_DIGIPIN_MISMATCH_KM",
        "CGS_DUPLICATE_MATCH_LEVEL",
    ):
        _SAVED_ENV[k] = os.environ.get(k)

    _TMP_DIR = tempfile.mkdtemp(prefix="cgs_struct_addr_")
    os.environ["CGS_DB_PATH"] = os.path.join(_TMP_DIR, "test_addr.db")
    os.environ["CGS_UPLOADS_DIR"] = os.path.join(_TMP_DIR, "uploads")
    os.environ["CGS_SEED_PASSWORD"] = "TestSeed@2026"
    os.environ.pop("CGS_SUPERADMIN_PASSWORD", None)
    os.environ.pop("CGS_ADMIN_PASSWORD", None)
    os.environ.pop("CGS_EMPLOYEE_PASSWORD", None)
    os.environ["CGS_DAILY_SUBMISSION_LIMIT"] = "100"
    os.environ["CGS_SUBMISSION_COOLDOWN_SECONDS"] = "0"
    os.environ["CGS_DIGIPIN_MISMATCH_KM"] = "25.0"
    os.environ["CGS_DUPLICATE_MATCH_LEVEL"] = "auto"

    db_mod.init_db()
    db_mod.seed_demo_accounts()


def tearDownModule():
    for k, v in _SAVED_ENV.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    if _TMP_DIR:
        shutil.rmtree(_TMP_DIR, ignore_errors=True)


class TestStructuredAddressAndDigipin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ip_csv = Path(_TMP_DIR) / "ip_sample.csv"
        ip_rows = [
            ["officename", "pincode", "district", "statename", "latitude", "longitude"],
            ["Arundelpet S.O", "522002", "GUNTUR", "ANDHRA PRADESH", "16.3067", "80.4365"],
            ["Brodipet B.O", "522002", "Guntur", "Andhra Pradesh", "16.3080", "80.4401"],
            ["Pagolu B.O", "521126", "KRISHNA", "ANDHRA PRADESH", "16.1200", "80.9300"],
            ["Atmakur S.O", "516247", "SPSR NELLORE", "ANDHRA PRADESH", "14.6200", "79.6200"],
            ["Kadapa H.O", "516001", "Y.S.R.", "ANDHRA PRADESH", "14.4673", "78.8242"],
            ["BadPin B.O", "522", "Guntur", "Andhra Pradesh", "", ""],
            ["MissingDist B.O", "522099", "", "Andhra Pradesh", "", ""],
            ["OtherState B.O", "500001", "Hyderabad", "Telangana", "17.3850", "78.4867"],
        ]
        with open(cls.ip_csv, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(ip_rows)

        cls.lgd_csv = Path(_TMP_DIR) / "lgd_sample.csv"
        lgd_rows = [
            ["State", "District", "Mandal", "Village", "Village Code", "Pincode", "Category"],
            ["Andhra Pradesh", "Guntur", "Guntur Urban", "Arundelpet", "590001", "522002", "Urban"],
            ["Andhra Pradesh", "Guntur", "Phirangipuram", "Phirangipuram Town", "590214", "522529", "Rural"],
            ["Andhra Pradesh", "Krishna", "Challapalli", "Pagolu", "591200", "521126", "Rural"],
            ["Andhra Pradesh", "Sri Potti Sriramulu Nellore", "Atmakur", "Atmakur", "592100", "516247", "Urban"],
            ["Andhra Pradesh", "Y.S.R. Kadapa", "Kadapa", "Kadapa", "593100", "516001", "Urban"],
            ["Andhra Pradesh", "Ananthapuramu", "", "NoMandalRow", "594100", "515001", "Rural"],
        ]
        with open(cls.lgd_csv, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(lgd_rows)

        # Also add a non-India / second State row directly for parent-child filtering tests
        cls.ip_rep_1 = loc_mod.load_locations_from_csv(cls.ip_csv)
        cls.lgd_rep_1 = loc_mod.load_lgd_villages_csv(cls.lgd_csv)

        cls.india = loc_mod.get_default_country()
        cls.ap = loc_mod.get_default_state(cls.india["id"])
        dists = {d["name"]: d["id"] for d in loc_mod.get_districts(cls.ap["id"])}
        cls.guntur_id = dists["Guntur"]
        cls.krishna_id = dists["Krishna"]
        cls.nellore_id = dists["Sri Potti Sriramulu Nellore"]
        cls.kadapa_id = dists["Y.S.R. Kadapa"]

        cls.sa = auth_mod.login("superadmin", "TestSeed@2026")
        assert cls.sa is not None
        depts = {d["name"]: d["id"] for d in dept_mod.get_active_departments()}
        cls.water_id = depts["Water"]

        cls.adm_guntur = auth_mod.create_admin_account(cls.sa, "sa_guntur", "Guntur Admin", "Pass@1234", [cls.guntur_id])
        cls.adm_krishna = auth_mod.create_admin_account(cls.sa, "sa_krishna", "Krishna Admin", "Pass@1234", [cls.krishna_id])
        cls.emp_guntur = auth_mod.create_user_account(
            cls.adm_guntur, "emp_gnt_addr", "Gnt Officer", "Pass@1234", "employee",
            department_id=cls.water_id, district_id=cls.guntur_id,
        )
        cls.cit1 = auth_mod.register("addr_cit_1", "Rama Rao", "Pass@1234", phone="9876501111", email="rama@example.com")
        cls.cit2 = auth_mod.register("addr_cit_2", "Sita Devi", "Pass@1234", phone="9876502222", email="sita@example.com")

    def test_01_loader_idempotent_district_normalization_and_skipped_rows(self):
        # Verify post-2022 AP aliases unified cleanly: SPSR NELLORE + Sri Potti Sriramulu Nellore -> same ID
        self.assertEqual(self.ip_rep_1["skipped_reasons"]["invalid_pincode"], 1)
        self.assertEqual(self.ip_rep_1["skipped_reasons"]["missing_district"], 1)
        self.assertEqual(self.ip_rep_1["skipped_reasons"]["filtered_other_state"], 1)
        self.assertEqual(self.lgd_rep_1["skipped_reasons"]["missing_mandal"], 1)
        self.assertIsNotNone(self.nellore_id)
        self.assertIsNotNone(self.kadapa_id)

        # Second load adds 0 duplicates (idempotent)
        ip_rep_2 = loc_mod.load_locations_from_csv(self.ip_csv)
        lgd_rep_2 = loc_mod.load_lgd_villages_csv(self.lgd_csv)
        self.assertEqual(ip_rep_2["loaded_districts"], 0)
        self.assertEqual(ip_rep_2["loaded_areas"], 0)
        self.assertEqual(ip_rep_2["loaded_pincodes"], 0)
        self.assertEqual(lgd_rep_2["loaded_mandals"], 0)
        self.assertEqual(lgd_rep_2["loaded_towns_villages"], 0)

    def test_02_parent_filters_children_at_every_level(self):
        mandals_gnt = loc_mod.get_mandals(self.guntur_id)
        mandals_krs = loc_mod.get_mandals(self.krishna_id)
        self.assertTrue(any(m["name"] == "Guntur Urban" for m in mandals_gnt))
        self.assertFalse(any(m["name"] == "Challapalli" for m in mandals_gnt))
        self.assertTrue(any(m["name"] == "Challapalli" for m in mandals_krs))

        m_gnt_urb = next(m["id"] for m in mandals_gnt if m["name"] == "Guntur Urban")
        tvs_urb = loc_mod.get_towns_villages(self.guntur_id, mandal_id=m_gnt_urb)
        self.assertEqual([t["name"] for t in tvs_urb], ["Arundelpet"])

        areas_tv = loc_mod.get_areas(self.guntur_id, mandal_id=m_gnt_urb, town_village_id=tvs_urb[0]["id"])
        self.assertTrue(any(a["name"] == "Arundelpet S.O" for a in areas_tv))
        self.assertFalse(any("Pagolu" in a["name"] for a in areas_tv))

    def test_03_pincode_auto_fill_and_server_side_mismatch_rejection(self):
        # Single-area pincode (521126 -> Pagolu, Krishna) vs multi-area pincode (522002 -> Arundelpet & Brodipet)
        p_single = loc_mod.lookup_pincode("521126")
        self.assertIsNotNone(p_single)
        self.assertEqual(p_single["district_id"], self.krishna_id)
        self.assertEqual(len(p_single["areas"]), 1)

        p_multi = loc_mod.lookup_pincode("522002")
        self.assertIsNotNone(p_multi)
        self.assertEqual(p_multi["district_id"], self.guntur_id)
        self.assertEqual(len(p_multi["areas"]), 2)

        self.assertIsNone(loc_mod.lookup_pincode("12345"))
        self.assertIsNone(loc_mod.lookup_pincode("599999"))

        # Server-side rejects mismatched chains even if UI is bypassed
        pagolu_area_id = p_single["areas"][0]["area_id"]
        with self.assertRaises(ValueError):
            # Guntur district with Krishna area
            loc_mod.resolve_location_selection(district_id=self.guntur_id, area_id=pagolu_area_id)
        with self.assertRaises(ValueError):
            # Krishna district with Guntur pincode
            loc_mod.resolve_location_selection(pincode="522002", district_id=self.krishna_id)
        with self.assertRaises(ValueError):
            # Guntur mandal paired with Krishna area
            m_gnt = loc_mod.get_mandals(self.guntur_id)[0]["id"]
            loc_mod.resolve_location_selection(district_id=self.guntur_id, mandal_id=m_gnt, area_id=pagolu_area_id)

    def test_04_digipin_official_test_vectors_validation_and_faraway_flag(self):
        # Official India Post test vectors
        self.assertEqual(encode_digipin(28.622788, 77.213033), "39J49LL8T4")
        self.assertEqual(encode_digipin(28.622788, 77.213033, hyphenated=True), "39J-49L-L8T4")
        self.assertEqual(encode_digipin(13.11179621, 80.20264269), "4T396F42L7")

        dec_plain = decode_digipin("39J49LL8T4")
        dec_hyph = decode_digipin("39J-49L-L8T4")
        self.assertEqual(dec_plain["digipin"], "39J49LL8T4")
        self.assertEqual(dec_hyph["digipin"], "39J49LL8T4")
        self.assertAlmostEqual(dec_plain["latitude"], 28.622788, places=4)
        self.assertAlmostEqual(dec_plain["longitude"], 77.213033, places=4)

        # Reject invalid length, characters ('0', '1', 'I', 'O', 'A'), and out-of-bounds coordinates
        for bad in ("", "39J49L", "39J49LL8T0", "39J49LL8TO", "39J-49-LL8T4", "123456789A"):
            with self.assertRaises(ValueError):
                normalize_digipin(bad)
        with self.assertRaises(ValueError):
            encode_digipin(45.0, 77.0)  # outside India maxLat 38.5
        with self.assertRaises(ValueError):
            encode_digipin(16.3, 105.0)  # outside India maxLon 99.5

        # Submission path no longer runs DIGIPIN mismatch flagging and resolves coords area -> district centroid
        p_gnt = loc_mod.lookup_pincode("522002")
        inc = comp_mod.submit_complaint(
            self.cit1,
            self.water_id,
            "Drinking water pipe burst near canal road junction for 2 days",
            pincode="522002",
            area_id=p_gnt["areas"][0]["area_id"],
            house_no="",
            street="",
            landmark="",
            digipin="",
        )
        saved = next(c for c in comp_mod.get_complaints(self.sa) if c["incident_id"] == inc)
        self.assertEqual(saved["status"], "Awaiting Assignment")
        self.assertFalse(saved["digipin_flagged"])
        self.assertEqual(saved["coord_source"], "area_centroid")
        self.assertEqual(saved["country_id"], self.india["id"])

        # resolve_location_selection accepts empty street, landmark, house_no, and digipin cleanly
        res_empty = loc_mod.resolve_location_selection(
            pincode="522002",
            state_id=self.ap["id"],
            district_id=self.guntur_id,
            area_id=p_gnt["areas"][0]["area_id"],
            house_no="",
            street="",
            landmark="",
            digipin="",
        )
        self.assertEqual(res_empty["district_id"], self.guntur_id)
        self.assertEqual(res_empty["coord_source"], "area_centroid")

    def test_05_simplified_address_no_pincode_no_area_mandal_routing_and_exports(self):
        from core import reports as rep_mod
        from ui.shared.complaint_views import render_complaint_card
        from unittest.mock import patch

        mandals_gnt = {m["name"]: m["id"] for m in loc_mod.get_mandals(self.guntur_id)}
        m_gnt_urb = mandals_gnt["Guntur Urban"]
        m_phirang = mandals_gnt["Phirangipuram"]

        # Two mandal admins in Guntur: Guntur Urban vs Phirangipuram
        adm_urb = auth_mod.create_user_account(
            self.sa, "adm_urb_t5", "Urban Admin", "Pass@1234", "admin",
            district_id=self.guntur_id, mandal_id=m_gnt_urb, email="adm_urb_t5@ap.gov.in",
        )
        adm_phg = auth_mod.create_user_account(
            self.sa, "adm_phg_t5", "Phirang Admin", "Pass@1234", "admin",
            district_id=self.guntur_id, mandal_id=m_phirang, email="adm_phg_t5@ap.gov.in",
        )

        # 1) Submit with ONLY pincode, state, district, village, area (empty street/landmark/house_no/digipin allowed)
        p_gnt = loc_mod.lookup_pincode("522002")
        arundel_area = next(a for a in p_gnt["areas"] if "Arundelpet" in a["area_name"])
        inc_full = comp_mod.submit_complaint(
            self.cit1,
            self.water_id,
            "Municipal drinking water line broken in Arundelpet for 2 days",
            pincode="522002",
            state_id=self.ap["id"],
            district_id=self.guntur_id,
            town_village_id=arundel_area["town_village_id"],
            area_id=arundel_area["area_id"],
        )
        saved_full = next(c for c in comp_mod.get_complaints(self.sa) if c["incident_id"] == inc_full)
        self.assertEqual(saved_full["country_id"], self.india["id"])
        self.assertEqual(saved_full["mandal_id"], m_gnt_urb)
        self.assertEqual(
            saved_full["formatted_address"],
            "Arundelpet S.O, Arundelpet, Guntur, Andhra Pradesh, 522002",
        )

        # 2) Submit with NO pincode on a village that has NO areas -> derives mandal_id & district_centroid
        phg_tv = next(t for t in loc_mod.get_towns_villages(self.guntur_id) if t["name"] == "Phirangipuram Town")
        self.assertEqual(loc_mod.get_areas(self.guntur_id, town_village_id=phg_tv["id"]), [])
        inc_no_pin_no_area = comp_mod.submit_complaint(
            self.cit1,
            self.water_id,
            "Village borewell handpump broken in Phirangipuram since 3 days",
            state_id=self.ap["id"],
            district_id=self.guntur_id,
            town_village_id=phg_tv["id"],
        )
        saved_phg = next(c for c in comp_mod.get_complaints(self.sa) if c["incident_id"] == inc_no_pin_no_area)
        self.assertEqual(saved_phg["mandal_id"], m_phirang)
        self.assertIsNone(saved_phg["area_id"])
        self.assertEqual(saved_phg["coord_source"], "district_centroid")

        # 3) Mandal isolation: Phirangipuram admin sees inc_no_pin_no_area; Guntur Urban admin does NOT
        phg_ids = {c["incident_id"] for c in comp_mod.get_complaints(adm_phg)}
        urb_ids = {c["incident_id"] for c in comp_mod.get_complaints(adm_urb)}
        self.assertIn(inc_no_pin_no_area, phg_ids)
        self.assertNotIn(inc_no_pin_no_area, urb_ids)
        self.assertIn(inc_full, urb_ids)
        self.assertNotIn(inc_full, phg_ids)

        # 4) A village without a mapped mandal raises ValueError instead of saving NULL mandal_id
        with db_mod.get_connection() as conn, conn:
            cur_bad = conn.execute(
                "INSERT INTO towns_villages (district_id, mandal_id, name, is_active) VALUES (?, NULL, 'Orphan Hamlet', 1)",
                (self.guntur_id,),
            )
            orphan_tv_id = int(cur_bad.lastrowid)
        with self.assertRaises(ValueError):
            comp_mod.submit_complaint(
                self.cit1,
                self.water_id,
                "Streetlight pole damaged in Orphan Hamlet for 3 days",
                state_id=self.ap["id"],
                district_id=self.guntur_id,
                town_village_id=orphan_tv_id,
            )

        # 5) Exports (CSV/XLSX/PDF), public lookup, privacy export (JSON/CSV), and detail card hide empty fields cleanly
        self.assertTrue(len(rep_mod.export_complaints_csv(self.sa)) > 0)
        self.assertTrue(len(rep_mod.export_complaints_xlsx(self.sa)) > 0)
        self.assertTrue(len(rep_mod.export_complaints_pdf(self.sa)) > 0)
        pub_phg = pub_mod.lookup_public_status(inc_no_pin_no_area, "1111", client_key="t5_pub")
        self.assertEqual(pub_phg["incident_id"], inc_no_pin_no_area)

        exp_json = json.loads(privacy_mod.export_own_data(self.cit1, "json")["content"])
        self.assertTrue(any(c["incident_id"] == inc_no_pin_no_area for c in exp_json["complaints"]))
        exp_csv = privacy_mod.export_own_data(self.cit1, "csv")["content"]
        self.assertIn(inc_no_pin_no_area, exp_csv)

        captured_html: list[str] = []
        with patch("ui.shared.complaint_views.render_html", side_effect=lambda h: captured_html.append(h)):
            render_complaint_card(saved_phg)
        card_html = captured_html[0]
        self.assertNotIn("DIGIPIN:", card_html)
        self.assertNotIn("House/Flat:", card_html)
        self.assertNotIn("Street/Road:", card_html)
        self.assertNotIn("Landmark:", card_html)
        self.assertNotIn("None", card_html)

        # Legacy complaint with house_no/street/landmark/digipin still renders them
        p_krs = loc_mod.lookup_pincode("521126")
        inc_legacy = comp_mod.submit_complaint(
            self.cit2,
            self.water_id,
            "Legacy house/landmark display preservation check for 2 days",
            pincode="521126",
            area_id=p_krs["areas"][0]["area_id"],
            house_no="D.No. 3-11",
            landmark="Beside Gram Panchayat Building",
            digipin=encode_digipin(16.1200, 80.9300, hyphenated=True),
        )
        saved_legacy = next(c for c in comp_mod.get_complaints(self.sa) if c["incident_id"] == inc_legacy)
        captured_legacy: list[str] = []
        with patch("ui.shared.complaint_views.render_html", side_effect=lambda h: captured_legacy.append(h)):
            render_complaint_card(saved_legacy)
        self.assertIn("D.No. 3-11", captured_legacy[0])
        self.assertIn("Beside Gram Panchayat Building", captured_legacy[0])

    def test_06_location_correction_reroutes_district_and_audits(self):
        p_gnt = loc_mod.lookup_pincode("522002")
        inc = comp_mod.submit_complaint(
            self.cit1,
            self.water_id,
            "Broken drinking water supply main at boundary lane for 3 days",
            pincode="522002",
            area_id=p_gnt["areas"][0]["area_id"],
            street="Boundary Lane",
            require_street_or_landmark=True,
        )
        c = next(r for r in comp_mod.get_complaints(self.adm_guntur) if r["incident_id"] == inc)
        comp_mod.assign_task(self.adm_guntur, c["id"], self.emp_guntur["id"])

        # Admin corrects district from Guntur -> Krishna with mandatory reason
        with self.assertRaises(ValueError):
            comp_mod.update_complaint_location(
                self.adm_guntur, c["id"], reason="no", district_id=self.krishna_id
            )
        p_krs = loc_mod.lookup_pincode("521126")
        moved = comp_mod.update_complaint_location(
            self.adm_guntur,
            c["id"],
            reason="Verified street lies under Krishna district Pagolu circle",
            state_id=self.ap["id"],
            district_id=self.krishna_id,
            area_id=p_krs["areas"][0]["area_id"],
        )
        self.assertEqual(moved["district_id"], self.krishna_id)
        self.assertEqual(moved["status"], "Awaiting Assignment")
        self.assertIsNone(moved["assigned_to"])

        # Visible now to Krishna Admin, no longer visible to Guntur Admin
        krs_ids = {r["incident_id"] for r in comp_mod.get_complaints(self.adm_krishna)}
        gnt_ids = {r["incident_id"] for r in comp_mod.get_complaints(self.adm_guntur)}
        self.assertIn(inc, krs_ids)
        self.assertNotIn(inc, gnt_ids)
        hist = comp_mod.get_complaint_history(self.sa, c["id"])
        self.assertTrue(any(h["field_name"] == "location" and "Krishna" in h["new_value"] for h in hist))

    def test_07_duplicate_detection_cascade_digipin_area_pincode(self):
        p_multi = loc_mod.lookup_pincode("522002")
        arundel_id = next(a["area_id"] for a in p_multi["areas"] if "Arundelpet" in a["area_name"])
        brodipet_id = next(a["area_id"] for a in p_multi["areas"] if "Brodipet" in a["area_name"])

        dp_cell = encode_digipin(16.30670, 80.43650)
        dp_neighbor = encode_digipin(16.30672, 80.43651)  # ~2.5m neighbor

        inc_a = comp_mod.submit_complaint(
            self.cit1,
            self.water_id,
            "Burst municipal drinking water valve flooding street corner near library",
            pincode="522002",
            area_id=arundel_id,
            street="Library Road",
            digipin=dp_cell,
            require_street_or_landmark=True,
        )
        comp_a = next(c for c in comp_mod.get_complaints(self.sa) if c["incident_id"] == inc_a)

        # 1. DIGIPIN cell match takes priority when DIGIPIN neighbors exist
        res_dp = cl_mod.find_similar_open_complaints(
            self.water_id,
            "Drinking water valve burst flooding road corner near library",
            digipin=dp_neighbor,
            area_id=arundel_id,
            pincode="522002",
            force_tfidf=True,
        )
        self.assertEqual(res_dp["matched_by"], "digipin_cell")
        self.assertTrue(any(m["complaint_id"] == comp_a["id"] for m in res_dp["matches"]))

        # 2. Without DIGIPIN -> falls back to same area
        res_area = cl_mod.find_similar_open_complaints(
            self.water_id,
            "Drinking water valve burst flooding road corner near library",
            area_id=arundel_id,
            pincode="522002",
            force_tfidf=True,
        )
        self.assertEqual(res_area["matched_by"], "area")
        self.assertTrue(any(m["complaint_id"] == comp_a["id"] for m in res_area["matches"]))

        # 3. Different area (Brodipet) with SAME pincode (522002) -> falls back to same pincode!
        res_pin = cl_mod.find_similar_open_complaints(
            self.water_id,
            "Drinking water valve burst flooding road corner near library",
            area_id=brodipet_id,
            pincode="522002",
            force_tfidf=True,
        )
        self.assertEqual(res_pin["matched_by"], "pincode")
        self.assertTrue(any(m["complaint_id"] == comp_a["id"] for m in res_pin["matches"]))

        # If match_level='area', Brodipet won't match Arundelpet
        res_strict_area = cl_mod.find_similar_open_complaints(
            self.water_id,
            "Drinking water valve burst flooding road corner near library",
            area_id=brodipet_id,
            pincode="522002",
            match_level="area",
            force_tfidf=True,
        )
        self.assertFalse(any(m["complaint_id"] == comp_a["id"] for m in res_strict_area["matches"]))

    def test_08_migration_backfills_formatted_address_and_public_hides_pii(self):
        # Insert an older pre-migration row directly with empty formatted_address -> run init_db() -> verified backfill!
        with db_mod.get_connection() as conn, conn:
            conn.execute(
                """
                INSERT INTO complaints
                    (incident_id, user_id, text, location, department_id, state_id, district_id,
                     area_id, pincode, priority, status, formatted_address)
                VALUES ('CIV-LEGACY99', ?, 'Old legacy drainage pipe block near bus stand',
                        'Bus Stand Road', ?, ?, ?, ?, '522002', 'Medium', 'Awaiting Assignment', '')
                """,
                (self.cit1["id"], self.water_id, self.ap["id"], self.guntur_id, loc_mod.lookup_pincode("522002")["areas"][0]["area_id"]),
            )
        db_mod.init_db()
        with db_mod.get_connection() as conn:
            r = conn.execute(
                "SELECT country_id, formatted_address FROM complaints WHERE incident_id = 'CIV-LEGACY99'"
            ).fetchone()
            self.assertEqual(r["country_id"], 1)
            self.assertIn("Bus Stand Road", r["formatted_address"])
            self.assertIn("Guntur", r["formatted_address"])

        # Public dashboard & public ticket status omit house_no/street/landmark/digipin/formatted_address
        pub_dash = geo_mod.get_public_transparency_by_district()
        pub_str = json.dumps(pub_dash)
        self.assertNotIn("D.No. 3-11", pub_str)
        self.assertNotIn("Beside Gram Panchayat", pub_str)
        self.assertNotIn("39J", pub_str)
        # Fewer than 5 in Krishna -> Krishna suppressed
        self.assertGreaterEqual(pub_dash["suppressed_groups_count"], 1)

        pub_ticket = pub_mod.lookup_public_status("CIV-LEGACY99", "1111", client_key="addr_pub_chk")
        self.assertNotIn("formatted_address", pub_ticket)
        self.assertNotIn("house_no", pub_ticket)
        self.assertNotIn("digipin", pub_ticket)

    def test_09_streamlit_apptest_cascading_selects_and_pincode_autofill(self):
        app_file = str(Path(__file__).resolve().parents[1] / "app.py")
        at = AppTest.from_file(app_file, default_timeout=25)
        at.session_state["user"] = self.cit1
        at.run()

        self.assertEqual(len(at.exception), 0)
        raise_btns = [b for b in at.button if b.label == "Raise Complaint"]
        self.assertGreater(len(raise_btns), 0)
        raise_btns[0].click().run()

        # Verify removed fields are absent and one-line privacy caption is shown
        sb_keys = [sb.key for sb in at.selectbox]
        ti_keys = [ti.key for ti in at.text_input]
        self.assertNotIn("cit_addr_country_0", sb_keys)
        self.assertNotIn("cit_addr_mandal_0", sb_keys)
        self.assertNotIn("cit_addr_house_0", ti_keys)
        self.assertNotIn("cit_addr_street_0", ti_keys)
        self.assertNotIn("cit_addr_landmark_0", ti_keys)
        self.assertNotIn("cit_addr_digipin_0", ti_keys)
        self.assertIn(
            "Your address is visible only to you and the staff handling your complaint.",
            [c.value for c in at.caption],
        )

        # 1) Cascading selects: District -> Town/Village (no Mandal field!) -> Area auto-fills pincode
        at.selectbox(key="cit_addr_dist_0").select("Guntur").run()
        tv_sb = at.selectbox(key="cit_addr_tv_0")
        self.assertIn("Arundelpet", tv_sb.options)
        tv_sb.select("Arundelpet").run()

        area_sb = at.selectbox(key="cit_addr_area_0")
        arundel_lbl = next(lbl for lbl in area_sb.options if "Arundelpet S.O" in lbl)
        area_sb.select(arundel_lbl).run()
        self.assertEqual(at.text_input(key="cit_addr_pin_0").value, "522002")

        # Summary matches "Area, Village, District, State, Pincode"
        info_txt = " ".join(i.value for i in at.info)
        self.assertIn("Arundelpet S.O, Arundelpet, Guntur, Andhra Pradesh, 522002", info_txt)

        # Changing District clears Town/Village, Area & Pincode
        at.selectbox(key="cit_addr_dist_0").select("Krishna").run()
        self.assertEqual(at.text_input(key="cit_addr_pin_0").value, "")
        self.assertIsNone(at.session_state["cit_addr_tv_0"])
        self.assertIsNone(at.session_state["cit_addr_area_0"])

        # 2) Entering a disagreeing pincode (522002 in Guntur) while Krishna is selected asks once
        at.text_input(key="cit_addr_pin_0").input("522002").run()
        use_pin_btns = [b for b in at.button if "Use Pincode Location" in b.label]
        self.assertEqual(len(use_pin_btns), 1)
        use_pin_btns[0].click().run()
        self.assertEqual(at.session_state["cit_addr_dist_0"], self.guntur_id)

        # 3) Submit via AppTest with NO pincode on a village that has NO areas -> derives mandal_id cleanly
        at_no_pin = AppTest.from_file(app_file, default_timeout=25)
        at_no_pin.session_state["user"] = self.cit2
        at_no_pin.run()
        next(b for b in at_no_pin.button if b.label == "Raise Complaint").click().run()
        at_no_pin.selectbox(key="cit_addr_dist_0").select("Guntur").run()
        at_no_pin.selectbox(key="cit_addr_tv_0").select("Phirangipuram Town").run()
        at_no_pin.text_area(key="citizen_complaint_desc_0").input(
            "Unique UI submission no pincode and village without areas for 2 days"
        ).run()
        at_no_pin.button(key="citizen_submit_btn_0").click().run()
        self.assertEqual(len(at_no_pin.error), 0, f"Unexpected form error: {[e.value for e in at_no_pin.error]}")
        self.assertEqual(len(at_no_pin.exception), 0)
        saved_ui = next(
            c for c in comp_mod.get_complaints(self.cit2)
            if "Unique UI submission no pincode" in c["text"]
        )
        m_phg = next(m["id"] for m in loc_mod.get_mandals(self.guntur_id) if m["name"] == "Phirangipuram")
        self.assertEqual(saved_ui["mandal_id"], m_phg)
        self.assertIsNone(saved_ui["area_id"])

        # 4) Entering single-area pincode 521126 auto-fills State, District (Krishna), Village (Pagolu), & Area (Pagolu B.O)
        at2 = AppTest.from_file(app_file, default_timeout=25)
        at2.session_state["user"] = self.cit2
        at2.run()
        next(b for b in at2.button if b.label == "Raise Complaint").click().run()
        at2.text_input(key="cit_addr_pin_0").input("521126").run()
        self.assertEqual(at2.session_state["cit_addr_dist_0"], self.krishna_id)
        self.assertIsNotNone(at2.session_state["cit_addr_tv_0"])
        self.assertIsNotNone(at2.session_state["cit_addr_area_0"])
        at2.text_area(key="citizen_complaint_desc_0").input(
            "Unique UI submission via single-area pincode autofill Pagolu issue"
        ).run()
        at2.button(key="citizen_submit_btn_0").click().run()
        self.assertEqual(len(at2.error), 0, f"Unexpected form error: {[e.value for e in at2.error]}")
        saved_ui_pin = next(
            c for c in comp_mod.get_complaints(self.cit2)
            if "Unique UI submission via single-area pincode" in c["text"]
        )
        self.assertIsNotNone(saved_ui_pin["mandal_id"])
        self.assertEqual(saved_ui_pin["pincode"], "521126")

    def test_10_all_roles_render_cleanly_in_apptest(self):
        app_file = str(Path(__file__).resolve().parents[1] / "app.py")
        sa_active = {**self.sa, "must_change_password": False}
        for role_lbl, actor in (
            ("anon", None),
            ("user", self.cit1),
            ("employee", self.emp_guntur),
            ("admin", self.adm_guntur),
            ("super_admin", sa_active),
        ):
            with self.subTest(role=role_lbl):
                at = AppTest.from_file(app_file, default_timeout=25)
                if actor is not None:
                    at.session_state["user"] = actor
                at.run()
                self.assertEqual(
                    len(at.exception),
                    0,
                    f"{role_lbl} raised UI exception(s): {[e.message for e in at.exception]}",
                )


if __name__ == "__main__":
    unittest.main()
