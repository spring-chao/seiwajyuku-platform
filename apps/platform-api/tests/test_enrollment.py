from __future__ import annotations

import json
import os
import secrets
import unittest
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from app.core.privacy import decrypt_text, phone_hash
from app.core.settings import get_settings
from app.db import execute, fetch_all, fetch_one, transaction
from app.main import app, read_only_request_allowed
from app.services.iam import create_user
from app.services.members import create_member, get_member_edit_profile


def _phone() -> str:
    return f"139{uuid4().int % 100_000_000:08d}"


class EnrollmentApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()
        login = cls.client.post(
            "/api/v1/auth/login",
            json={
                "username": "admin",
                "password": os.environ["BOOTSTRAP_ADMIN_PASSWORD"],
            },
        )
        if login.status_code != 200:
            raise AssertionError(login.text)
        cls.headers = {
            "Authorization": f"Bearer {login.json()['data']['access_token']}"
        }
        cls.admin_id = fetch_one(
            "SELECT id FROM app_users WHERE username='admin'"
        )["id"]
        now = datetime.now(UTC).isoformat()
        with transaction() as connection:
            if not execute(
                connection,
                "SELECT id FROM org_units WHERE id='enrollment-test-center'",
            ).fetchone():
                execute(
                    connection,
                    "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, "
                    "is_active, created_at, updated_at) VALUES "
                    "('enrollment-test-center', 'ENROLLMENT_TEST_CENTER', ?, "
                    "'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
                    ("入塾申请测试分中心", now, now),
                )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client_context.__exit__(None, None, None)

    def setUp(self) -> None:
        with transaction() as connection:
            execute(connection, "DELETE FROM member_enrollment_submission_guards")
            execute(connection, "DELETE FROM enrollment_application_referrer_centers")
            execute(connection, "DELETE FROM member_enrollment_applications")
            execute(connection, "DELETE FROM member_enrollment_links")
            execute(connection, "DELETE FROM enrollment_shuku_contacts")
            execute(connection, "DELETE FROM enrollment_shuku_profile_terms")
            execute(connection, "DELETE FROM enrollment_shuku_profiles")

    def _create_link(self) -> tuple[int, str]:
        response = self.client.post(
            "/api/v1/enrollment-links",
            headers=self.headers,
            json={"name": "全局入塾申请码"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        return data["id"], data["raw_token"]

    def _submit(self, token: str, phone: str, **overrides):
        payload = {
            "name": "申请测试学长",
            "target_shuku_org_unit_id": "org-suzhou",
            "phone": phone,
            "privacy_consent": True,
            "rules_acknowledged": True,
            "gender": "MALE",
            "birthday": "1980-01-02",
            "political_status": "群众",
            "social_role": None,
            "company_name": "申请测试企业",
            "company_tax_id": "91320000TEST2026",
            "company_address": "苏州工业园区测试路1号",
            "position": "总经理",
            "referrer": "推荐测试学长",
            "invoice_type": "NORMAL",
            "invoice_title": "申请测试企业",
            "invoice_tax_id": "91320000TEST2026",
            "industry_category": "制造业",
            "company_products": "测试产品",
            "employee_count": 20,
            "annual_sales": "测试销售额区间",
            "profit_margin": "GE_10_PERCENT",
            "goal_years": "3",
            "revenue_growth_target": "2",
            "profit_growth_target": "1.5",
            "notes": "希望了解学习安排",
        }
        payload.update(overrides)
        return self.client.post(
            f"/api/v1/public/enrollment/{token}", json=payload
        )

    def _visit_actor_headers(self, roles, scopes=None):
        username = "visit-" + uuid4().hex[:12]
        password = secrets.token_urlsafe(24)
        create_user(self.admin_id, username=username, display_name="走访导出测试员",
            password=password, roles=roles,
            scopes=scopes or [{"scope_type": "SUBTREE", "org_unit_id": "org-suzhou"}])
        login = self.client.post("/api/v1/auth/login", json={"username": username, "password": password})
        self.assertEqual(login.status_code, 200)
        return {"Authorization": "Bearer " + login.json()["data"]["access_token"]}

    def _visit_application(self):
        _, token = self._create_link()
        phone = _phone()
        submitted = self._submit(token, phone)
        self.assertEqual(submitted.status_code, 200, submitted.text)
        return fetch_one("SELECT id FROM member_enrollment_applications WHERE phone_hash=?", (phone_hash(phone),))["id"], phone

    def test_assistant_auto_review_only_eligible_and_never_enrolls(self):
        _, token = self._create_link()
        for name in ("自动合格", "自动冲突", "自动缺项", "自动同名", "自动同名"):
            self.assertEqual(self._submit(token, _phone(), name=name).status_code, 200)
        with transaction() as c:
            execute(c, "UPDATE member_enrollment_applications SET duplicate_member_risk=1 WHERE name='自动冲突'")
            execute(c, "UPDATE member_enrollment_applications SET company_products='' WHERE name='自动缺项'")
        def run():
            return self.client.post("/api/v1/assistant/operations", headers=self.headers,
                                    json={"text": "自动初审入塾申请"}).json()["data"]["text"]
        self.assertIn("初审 1 份，留待人工核对 4 份", run())
        self.assertIn("初审 0 份", run())
        for name in ("自动合格", "自动冲突", "自动缺项"):
            row = fetch_one("SELECT application_status,payment_status,converted_member_id,reviewed_by "
                            "FROM member_enrollment_applications WHERE name=?", (name,))
            self.assertEqual(row["application_status"], "APPROVED" if name == "自动合格" else "SUBMITTED")
            self.assertEqual(row["payment_status"], "UNCONFIRMED")
            self.assertIsNone(row["converted_member_id"])
            self.assertEqual(row["reviewed_by"], self.admin_id if name == "自动合格" else None)

    def test_referrer_center_suggestion_is_ephemeral_scoped_and_minimal(self):
        application_id, _ = self._visit_application()
        name = 'Synthetic Referrer ' + uuid4().hex[:8]
        create_member(self.admin_id,member_code='REF-'+uuid4().hex[:10],name=name,
                      org_unit_id='enrollment-test-center',development_org_unit_id=None,phone=None)
        url=f'/api/v1/enrollment-applications/{application_id}/referrer-center-suggestion'
        before=fetch_one('SELECT * FROM member_enrollment_applications WHERE id=?',(application_id,))
        response=self.client.get(url,headers=self.headers,params={'referrer':' '+name+' '})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['data'],{'status':'MATCHED','referrer_org_unit_id':'enrollment-test-center','referrer_org_unit_name':'入塾申请测试分中心'})
        self.assertEqual(fetch_one('SELECT * FROM member_enrollment_applications WHERE id=?',(application_id,)),before)
        self.assertIsNone(fetch_one('SELECT * FROM enrollment_application_referrer_centers WHERE application_id=?',(application_id,)))
        self.assertEqual(self.client.get(url,params={'referrer':name}).status_code,401)
        readonly=self._visit_actor_headers(['read_only'])
        self.assertEqual(self.client.get(url,headers=readonly,params={'referrer':name}).status_code,403)
        scoped=self._visit_actor_headers(['operations_admin'],[{'scope_type':'SUBTREE','org_unit_id':'enrollment-test-center'}])
        self.assertEqual(self.client.get(url,headers=scoped,params={'referrer':name}).status_code,403)
        with transaction() as connection:
            execute(connection,'UPDATE member_enrollment_applications SET org_unit_id=? WHERE id=?',('enrollment-test-center',application_id))
        self.assertEqual(self.client.get(url,headers=scoped,params={'referrer':name}).json()['data']['status'],'MATCHED')
        # Another authorized application's reviewer cannot discover the center
        # of a matching learner outside their own organization scope.
        with transaction() as connection:
            other='referrer-foreign-'+uuid4().hex[:12]
            execute(connection,"INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,created_at,updated_at) VALUES (?,?,?,'REGIONAL_CENTER','org-suzhou',1,?,?)",
                    (other,other,'Synthetic foreign center',datetime.now(UTC).isoformat(),datetime.now(UTC).isoformat()))
            execute(connection,"UPDATE members SET org_unit_id=? WHERE name=?",(other,name))
        self.assertEqual(self.client.get(url,headers=scoped,params={'referrer':name}).json()['data'],{'status':'MANUAL','referrer_org_unit_id':None,'referrer_org_unit_name':None})
        self.assertEqual(self.client.get(url,headers=self.headers,params={'referrer':name}).json()['data']['referrer_org_unit_id'],other)

    def test_referrer_suggestion_does_not_guess_duplicates_inactive_or_legacy_ownership(self):
        application_id, _ = self._visit_application()
        url=f'/api/v1/enrollment-applications/{application_id}/referrer-center-suggestion'
        for case in ('missing','duplicate','inactive_duplicate','inactive','invalid_owner'):
            with self.subTest(case=case):
                name='Synthetic '+case+' '+uuid4().hex[:8]
                if case!='missing':
                    member=create_member(self.admin_id,member_code='REF-'+uuid4().hex[:10],name=name,
                        org_unit_id='enrollment-test-center',development_org_unit_id=None,phone=None)
                    with transaction() as connection:
                        if case=='inactive':execute(connection,"UPDATE members SET status='INACTIVE' WHERE id=?",(member,))
                        if case=='invalid_owner':execute(connection,"UPDATE members SET org_unit_id='org-suzhou' WHERE id=?",(member,))
                    if case in ('duplicate','inactive_duplicate'):
                        create_member(self.admin_id,member_code='REF-'+uuid4().hex[:10],name=name,
                            org_unit_id='enrollment-test-center',development_org_unit_id=None,phone=None,
                            status='INACTIVE' if case=='inactive_duplicate' else 'ACTIVE')
                response=self.client.get(url,headers=self.headers,params={'referrer':name})
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(response.json()['data'],{'status':'MANUAL','referrer_org_unit_id':None,'referrer_org_unit_name':None})
        self.assertEqual(self.client.get(url,headers=self.headers,params={'referrer':'x'*256}).status_code,422)
        self.assertEqual(self.client.get(url,headers=self.headers,params={'referrer':'  '}).status_code,400)

    def test_referrer_center_roundtrip_validation_and_atomic_failure(self):
        application_id, _ = self._visit_application()
        url = f"/api/v1/enrollment-applications/{application_id}/review"
        saved = self.client.patch(url, headers=self.headers,
            json={"decision": "SAVE", "referrer_org_unit_id": "enrollment-test-center"})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["data"]["referrer_org_unit_id"], "enrollment-test-center")
        read = self.client.get(url.removesuffix("/review"), headers=self.headers)
        self.assertEqual(read.json()["data"]["referrer_org_unit_name"], "入塾申请测试分中心")
        invalid = self.client.patch(url, headers=self.headers,
            json={"decision": "SAVE", "name": "不应保存", "referrer_org_unit_id": "org-suzhou"})
        self.assertEqual(invalid.status_code, 400)
        row = fetch_one("SELECT name FROM member_enrollment_applications WHERE id=?", (application_id,))
        self.assertEqual(row["name"], "申请测试学长")
        cleared = self.client.patch(url, headers=self.headers,
            json={"decision": "SAVE", "referrer_org_unit_id": None})
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(cleared.json()["data"]["referrer_org_unit_id"])

    def test_old_schema_preserves_detail_and_rejects_referrer_write(self):
        application_id, _ = self._visit_application()
        url = f"/api/v1/enrollment-applications/{application_id}"
        with patch("app.services.enrollment._referrer_center", return_value=(False, None)):
            read = self.client.get(url, headers=self.headers)
            self.assertEqual(read.status_code, 200)
            self.assertFalse(read.json()["data"]["referrer_center_available"])
            saved = self.client.patch(url + "/review", headers=self.headers,
                json={"decision": "SAVE", "referrer_org_unit_id": "enrollment-test-center", "name": "不应保存"})
            self.assertEqual(saved.status_code, 400)
        self.assertEqual(fetch_one("SELECT name FROM member_enrollment_applications WHERE id=?", (application_id,))["name"], "申请测试学长")

    def test_visit_export_returns_complete_data_and_metadata_only_audit(self):
        application_id, phone = self._visit_application()
        headers = self._visit_actor_headers(["operations_admin"])
        response = self.client.post(f"/api/v1/enrollment-applications/{application_id}/visit-image-data",
            headers=headers, json={"recipient": "DIRECTOR", "confirmed": True})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data["application"]["phone"], phone)
        self.assertEqual(data["application"]["annual_sales"], "测试销售额区间")
        self.assertEqual(data["application"]["invoice_tax_id"], "91320000TEST2026")
        self.assertEqual(data["purpose"], "董事走访面聊")
        audit = fetch_one("SELECT * FROM audit_logs WHERE action='enrollment.application.visit_image_export' AND resource_id=? ORDER BY id DESC", (str(application_id),))
        self.assertIsNotNone(audit)
        serialized = json.dumps(audit, ensure_ascii=False, default=str)
        self.assertNotIn(phone, serialized)
        self.assertNotIn("91320000TEST2026", serialized)
        self.assertNotIn("测试销售额区间", serialized)

    def test_visit_export_uses_enrollment_work_permission_and_keeps_scope_and_confirmation(self):
        application_id, _ = self._visit_application()
        url = f"/api/v1/enrollment-applications/{application_id}/visit-image-data"
        request = {"recipient": "CLASS_TEACHER", "confirmed": True}
        self.assertEqual(self.client.post(url, json=request).status_code, 401)
        # Highest admin and enrollment staff need no extra export role.
        self.assertEqual(self.client.post(url, headers=self.headers, json=request).status_code, 200)
        for roles in (["data_security_admin"], ["read_only"], ["employee_operations_management"]):
            headers = self._visit_actor_headers(roles)
            self.assertEqual(self.client.post(url, headers=headers, json=request).status_code, 403)
        headers = self._visit_actor_headers(["operations_admin"],
            [{"scope_type": "SUBTREE", "org_unit_id": "enrollment-test-center"}])
        self.assertEqual(self.client.post(url, headers=headers, json=request).status_code, 403)
        full = self._visit_actor_headers(["operations_admin"])
        self.assertEqual(self.client.post(url, headers=full, json={**request, "confirmed": False}).status_code, 422)
        self.assertEqual(self.client.post(url, headers=full, json={**request, "recipient": "OTHER"}).status_code, 422)

    def test_enrollment_staff_without_enterprise_grant_can_export_full_visit_data(self):
        application_id, phone = self._visit_application()
        assigned = self.client.patch(f"/api/v1/enrollment-applications/{application_id}/review",
            headers=self.headers, json={"decision":"SAVE", "org_unit_id":"enrollment-test-center"})
        self.assertEqual(assigned.status_code, 200)
        review_role = "visit-review-" + uuid4().hex[:12]
        now = datetime.now(UTC).isoformat()
        with transaction() as connection:
            execute(connection, "INSERT INTO roles(role_key,role_name,is_system,is_active,created_at,updated_at) VALUES (?,?,0,1,?,?)",
                (review_role, "合成入塾资料专员", now, now))
            for permission in ("enrollment:read", "enrollment:review"):
                execute(connection, "INSERT INTO role_permissions(role_key,permission_key) VALUES (?,?)", (review_role, permission))
        for role in ("regional_manager", "employee_operations_lead", "employee_development_management", review_role):
            headers = self._visit_actor_headers([role], [{"scope_type":"SUBTREE", "org_unit_id":"enrollment-test-center"}])
            detail = self.client.get(f"/api/v1/enrollment-applications/{application_id}", headers=headers)
            if role == review_role:
                self.assertFalse(detail.json()["data"]["financial_fields_visible"])
            exported = self.client.post(f"/api/v1/enrollment-applications/{application_id}/visit-image-data",
                headers=headers, json={"recipient":"CLASS_TEACHER", "confirmed":True})
            self.assertEqual(exported.status_code, 200, exported.text)
            data = exported.json()["data"]["application"]
            self.assertEqual(data["phone"], phone)
            self.assertEqual(data["annual_sales"], "测试销售额区间")
            self.assertEqual(data["invoice_tax_id"], "91320000TEST2026")
            self.assertTrue(data["financial_fields_visible"])
            self.assertTrue(data["invoice_fields_visible"])

    def test_referrer_selection_cannot_escape_reviewer_scope(self):
        application_id, _ = self._visit_application()
        url = f"/api/v1/enrollment-applications/{application_id}/review"
        assigned = self.client.patch(url, headers=self.headers,
            json={"decision": "SAVE", "org_unit_id": "enrollment-test-center"})
        self.assertEqual(assigned.status_code, 200)
        with transaction() as connection:
            execute(connection, "INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,created_at,updated_at) VALUES (?,?,?,?,?,1,?,?)",
                ("visit-other-" + str(application_id), "VISIT_OTHER_" + str(application_id), "另一个测试中心", "REGIONAL_CENTER", "org-suzhou", "2026-10-09", "2026-10-09"))
        headers = self._visit_actor_headers(["regional_manager"],
            [{"scope_type": "SUBTREE", "org_unit_id": "enrollment-test-center"}])
        denied = self.client.patch(url, headers=headers,
            json={"decision": "SAVE", "referrer_org_unit_id": "visit-other-" + str(application_id)})
        self.assertEqual(denied.status_code, 403)
        self.assertIsNone(fetch_one("SELECT * FROM enrollment_application_referrer_centers WHERE application_id=?", (application_id,)))

    def test_public_form_has_no_organization_and_rejects_org_payload(self) -> None:
        _, token = self._create_link()
        form = self.client.get(f"/api/v1/public/enrollment/{token}")
        self.assertEqual(form.status_code, 200, form.text)
        data = form.json()["data"]
        self.assertFalse(data["collects_organization"])
        self.assertIn("company_address", data["required_fields"])
        self.assertIn("target_shuku_org_unit_id", data["required_fields"])
        self.assertEqual(
            {item["id"] for item in data["target_shuku_options"]},
            {"org-suzhou", "org-changzhou", "org-wuxi"},
        )
        self.assertNotIn("org-jiangnan", {item["id"] for item in data["target_shuku_options"]})
        self.assertEqual(len(data["joining_rules"]), 5)
        self.assertTrue(any("1. 依法开展经营的企业经营者" in item for item in data["joining_rules"]))
        self.assertIn("不得利用盛和塾资源平台发布", data["joining_rules"][-1])
        self.assertIn("employee_count", data["required_fields"])
        self.assertIn("industry_category", data["required_fields"])
        for field in (
            "gender",
            "political_status",
            "profit_margin",
            "goal_years",
            "revenue_growth_target",
            "profit_growth_target",
        ):
            self.assertIn(field, data["required_fields"])
        self.assertIn("rules_acknowledged", data["required_fields"])
        self.assertNotIn("books_read", data["required_fields"])
        self.assertIn("annual_sales", data["required_fields"])
        self.assertNotIn("profit_margin", data["optional_fields"])
        self.assertNotIn("invoice_registered_address", data["optional_fields"])
        self.assertNotIn("invoice_phone", data["optional_fields"])
        self.assertNotIn("invoice_bank", data["optional_fields"])
        self.assertNotIn("invoice_account", data["optional_fields"])
        self.assertEqual(
            data["position_options"],
            ["法人代表", "董事长", "合伙人", "股东", "总经理", "经营者夫妻", "经营者二代"],
        )
        self.assertEqual(data["political_status_options"], ["群众", "党员"])
        self.assertIn("social_role", data["optional_fields"])
        self.assertNotIn("company_tax_id", data["optional_fields"])
        rejected = self._submit(
            token, _phone(), org_unit_id="enrollment-test-center"
        )
        self.assertEqual(rejected.status_code, 422, rejected.text)

    def test_public_reading_document_is_selected_by_organization_id(self) -> None:
        _, token = self._create_link()
        profile = {"status": "READY", "code": None, "display_name": "苏州塾",
            "fee_amount": "4800", "fee_unit": "元/人/年"}
        with patch("app.services.enrollment._public_shuku_profile", side_effect=lambda _: dict(profile)):
            for scope in (None, "org-suzhou", "org-wuxi", "org-changzhou"):
                response = self.client.get(f"/api/v1/public/enrollment/{token}",
                    params={"target_shuku_org_unit_id": scope} if scope else {})
                self.assertEqual(response.status_code, 200)
                data = response.json()["data"]
                document = data["joining_rules_document"]
                self.assertEqual(document, data["shuku_profile"]["joining_rules_document"])
                if scope == "org-suzhou":
                    self.assertEqual(document["scope_org_unit_id"], scope)
                    self.assertEqual(len(document["sections"]), 5)
                else:
                    self.assertIsNone(document)

    def test_public_form_loads_target_shuku_profile_only_after_target_selection(self) -> None:
        _, token = self._create_link()
        initial = self.client.get(f"/api/v1/public/enrollment/{token}")
        self.assertEqual(initial.status_code, 200, initial.text)
        initial_data = initial.json()["data"]
        self.assertIsNone(initial_data["target_shuku_org_unit_id"])
        self.assertEqual(initial_data["business_config_status"], "BUSINESS_CONFIG_REQUIRED")

        now = datetime.now(UTC).isoformat()
        with transaction() as connection:
            execute(
                connection,
                "INSERT INTO enrollment_shuku_profiles"
                "(shuku_org_unit_id, display_name, joining_notice, payment_instructions, "
                "payee_name, bank_name, bank_account, contact_name, contact_phone, contact_address, "
                "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    "org-wuxi",
                    "无锡塾",
                    "无锡加入说明（测试）",
                    "无锡缴费说明（测试）",
                    "测试收款主体",
                    "测试开户行",
                    "TEST-ACCOUNT",
                    "测试联系人",
                    "13800000000",
                    "测试地址",
                    now,
                    now,
                ),
            )
        selected = self.client.get(
            f"/api/v1/public/enrollment/{token}",
            params={"target_shuku_org_unit_id": "org-wuxi"},
        )
        self.assertEqual(selected.status_code, 200, selected.text)
        data = selected.json()["data"]
        self.assertEqual(data["target_shuku_org_unit_id"], "org-wuxi")
        self.assertEqual(data["business_config_status"], "READY")
        self.assertEqual(data["joining_notice"], "无锡加入说明（测试）")
        self.assertEqual(data["payment"]["bank_account"], "TEST-ACCOUNT")
        self.assertEqual(data["contact"]["contact_name"], "测试联系人")

    def test_public_form_returns_profile_terms_and_multiple_contacts(self) -> None:
        _, token = self._create_link()
        now = datetime.now(UTC).isoformat()
        with transaction() as connection:
            execute(
                connection,
                "INSERT INTO enrollment_shuku_profiles"
                "(shuku_org_unit_id, display_name, joining_notice, payment_instructions, "
                "payee_name, bank_name, bank_account, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    "org-changzhou",
                    "常州塾",
                    "常州加入说明（测试）",
                    None,
                    "测试收款主体",
                    "测试开户行",
                    "TEST-CHANGZHOU",
                    now,
                    now,
                ),
            )
            execute(
                connection,
                "INSERT INTO enrollment_shuku_profile_terms"
                "(shuku_org_unit_id, fee_amount, fee_unit, service_address, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                ("org-changzhou", "4800.00", "元/人/年", "常州测试服务地址", now, now),
            )
            execute(
                connection,
                "INSERT INTO enrollment_shuku_contacts"
                "(shuku_org_unit_id, contact_name, contact_phone, sort_order, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?), (?, ?, ?, ?, 1, ?, ?)",
                (
                    "org-changzhou", "常夏", "15380081186", 10, now, now,
                    "org-changzhou", "常德", "15366836286", 20, now, now,
                ),
            )
        response = self.client.get(
            f"/api/v1/public/enrollment/{token}",
            params={"target_shuku_org_unit_id": "org-changzhou"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data["fee_amount"], "4800")
        self.assertEqual(data["fee_unit"], "元/人/年")
        self.assertEqual(data["fee_applies_to"], ["ENROLLMENT", "RENEWAL"])
        self.assertEqual(data["service_address"], "常州测试服务地址")
        self.assertEqual(
            data["contacts"],
            [
                {"name": "常夏", "phone": "15380081186", "sort_order": 10},
                {"name": "常德", "phone": "15366836286", "sort_order": 20},
            ],
        )
        self.assertEqual(data["contact"]["contact_name"], "常夏")

    def test_target_shuku_is_required_for_generic_links_and_locked_for_shuku_links(self) -> None:
        generic_id, generic_token = self._create_link()
        missing = self._submit(generic_token, _phone(), target_shuku_org_unit_id=None)
        self.assertEqual(missing.status_code, 422, missing.text)

        self.client.post(
            f"/api/v1/enrollment-links/{generic_id}/disable", headers=self.headers
        )
        locked = self.client.post(
            "/api/v1/enrollment-links",
            headers=self.headers,
            json={"name": "无锡专属申请码", "target_shuku_org_unit_id": "org-wuxi"},
        )
        self.assertEqual(locked.status_code, 200, locked.text)
        locked_data = locked.json()["data"]
        locked_token = locked_data["raw_token"]
        form = self.client.get(f"/api/v1/public/enrollment/{locked_token}")
        self.assertEqual(form.status_code, 200, form.text)
        form_data = form.json()["data"]
        self.assertTrue(form_data["target_shuku_locked"])
        self.assertEqual(form_data["target_shuku_org_unit_id"], "org-wuxi")
        wrong = self._submit(
            locked_token, _phone(), target_shuku_org_unit_id="org-suzhou"
        )
        self.assertEqual(wrong.status_code, 422, wrong.text)
        accepted = self._submit(
            locked_token, _phone(), target_shuku_org_unit_id="org-wuxi"
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        stored = fetch_one(
            "SELECT target_shuku_org_unit_id FROM member_enrollment_applications "
            "ORDER BY id DESC LIMIT 1"
        )
        self.assertEqual(stored["target_shuku_org_unit_id"], "org-wuxi")

    def test_v111_structured_fields_and_rules_acknowledgement(self) -> None:
        _, token = self._create_link()
        phone = _phone()
        response = self._submit(
            token,
            phone,
            invoice_type="NONE",
            company_tax_id=None,
            invoice_title=None,
            invoice_tax_id=None,
            industry_category="信息技术 / 软件",
            goal_years="5",
            revenue_growth_target="3",
            profit_growth_target="2",
        )
        self.assertEqual(response.status_code, 200, response.text)
        row = fetch_one(
            "SELECT invoice_type, invoice_info, company_tax_id, industry_category, "
            "industry, goal_years, revenue_growth_target, profit_growth_target, "
            "rules_acknowledged, rules_acknowledged_at "
            "FROM member_enrollment_applications WHERE phone_hash=?",
            (phone_hash(phone),),
        )
        self.assertEqual(row["invoice_type"], "NONE")
        self.assertIsNone(row["invoice_info"])
        self.assertEqual(row["industry_category"], "信息技术 / 软件")
        self.assertEqual(row["industry"], "信息技术 / 软件")
        self.assertEqual(row["goal_years"], "5")
        self.assertEqual(row["revenue_growth_target"], "3")
        self.assertEqual(row["profit_growth_target"], "2")
        self.assertTrue(row["rules_acknowledged"])
        self.assertIsNotNone(row["rules_acknowledged_at"])

    def test_political_status_and_party_social_role(self) -> None:
        _, token = self._create_link()
        party_phone = _phone()
        party = self._submit(
            token,
            party_phone,
            political_status="党员",
            social_role="苏州市政协委员",
        )
        self.assertEqual(party.status_code, 200, party.text)
        party_row = fetch_one(
            "SELECT political_status, social_role FROM "
            "member_enrollment_applications WHERE phone_hash=?",
            (phone_hash(party_phone),),
        )
        self.assertEqual(party_row["political_status"], "党员")
        self.assertEqual(party_row["social_role"], "苏州市政协委员")

        masses_phone = _phone()
        masses = self._submit(
            token,
            masses_phone,
            political_status="群众",
            social_role="不应保存的角色",
        )
        self.assertEqual(masses.status_code, 200, masses.text)
        masses_row = fetch_one(
            "SELECT political_status, social_role FROM "
            "member_enrollment_applications WHERE phone_hash=?",
            (phone_hash(masses_phone),),
        )
        self.assertEqual(masses_row["political_status"], "群众")
        self.assertIsNone(masses_row["social_role"])

    def test_v111_rejects_other_gender_and_invalid_industry(self) -> None:
        _, token = self._create_link()
        other_gender = self._submit(token, _phone(), gender="OTHER")
        self.assertEqual(other_gender.status_code, 422, other_gender.text)
        invalid_industry = self._submit(
            token, _phone(), industry_category="不存在的行业"
        )
        self.assertEqual(invalid_industry.status_code, 422, invalid_industry.text)
        missing_other = self._submit(token, _phone(), industry_category="其他")
        self.assertEqual(missing_other.status_code, 422, missing_other.text)
        other = self._submit(
            token,
            _phone(),
            industry_category="其他",
            industry_other="新能源设备",
        )
        self.assertEqual(other.status_code, 200, other.text)

    def test_v111_invoice_modes_are_validated(self) -> None:
        _, token = self._create_link()
        none_invoice = self._submit(
            token,
            _phone(),
            invoice_type="NONE",
            company_tax_id=None,
            invoice_title=None,
            invoice_tax_id=None,
        )
        self.assertEqual(none_invoice.status_code, 200, none_invoice.text)

        normal_missing = self._submit(
            token,
            _phone(),
            invoice_type="NORMAL",
            company_tax_id=None,
            invoice_title=None,
            invoice_tax_id=None,
        )
        self.assertEqual(normal_missing.status_code, 422, normal_missing.text)

        special = self._submit(
            token,
            _phone(),
            invoice_type="SPECIAL",
            invoice_title="申请测试企业",
            invoice_tax_id="91320000TEST2026",
        )
        self.assertEqual(special.status_code, 200, special.text)
        special_row = fetch_one(
            "SELECT invoice_info, invoice_registered_address, invoice_phone, "
            "invoice_bank, invoice_account FROM member_enrollment_applications "
            "WHERE invoice_type='SPECIAL' ORDER BY id DESC LIMIT 1"
        )
        self.assertIsNone(special_row["invoice_registered_address"])
        self.assertIsNone(special_row["invoice_phone"])
        self.assertIsNone(special_row["invoice_bank"])
        self.assertIsNone(special_row["invoice_account"])
        self.assertNotIn("invoice_registered_address", special_row["invoice_info"])

    def test_public_required_profile_and_goal_fields_reject_empty_values(self) -> None:
        _, token = self._create_link()
        for field in (
            "gender",
            "political_status",
            "profit_margin",
            "goal_years",
            "revenue_growth_target",
            "profit_growth_target",
        ):
            response = self._submit(token, _phone(), **{field: None})
            self.assertEqual(response.status_code, 422, f"{field}: {response.text}")

        for field in ("revenue_growth_target", "profit_growth_target"):
            response = self._submit(token, _phone(), **{field: "UNSET"})
            self.assertEqual(response.status_code, 422, f"{field}: {response.text}")

    def test_public_position_must_use_catalog_option(self) -> None:
        _, token = self._create_link()
        response = self._submit(token, _phone(), position="其他职务")
        self.assertEqual(response.status_code, 422, response.text)

    def test_v111_rules_acknowledgement_is_required(self) -> None:
        _, token = self._create_link()
        response = self._submit(token, _phone(), rules_acknowledged=False)
        self.assertEqual(response.status_code, 422, response.text)

    def test_legacy_long_form_client_without_new_ack_remains_compatible(self) -> None:
        _, token = self._create_link()
        phone = _phone()
        response = self._submit(
            token,
            phone,
            rules_acknowledged=None,
            books_read="活法",
            enrollment_reason_philosophy="认同敬天爱人的理念",
            enrollment_reason_change="提升经营能力",
            enrollment_reason_other="修身齐家治企",
        )
        self.assertEqual(response.status_code, 200, response.text)
        row = fetch_one(
            "SELECT books_read, rules_acknowledged FROM "
            "member_enrollment_applications WHERE phone_hash=?",
            (phone_hash(phone),),
        )
        self.assertEqual(row["books_read"], "活法")
        self.assertFalse(row["rules_acknowledged"])

    def test_public_submit_is_protected_generic_and_does_not_create_member(self) -> None:
        _, token = self._create_link()
        phone = _phone()
        before_members = len(fetch_all("SELECT id FROM members"))
        first = self._submit(token, phone)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(
            first.json()["data"]["message"], "申请已提交，请等待工作人员联系。"
        )
        row = fetch_one(
            "SELECT * FROM member_enrollment_applications WHERE phone_hash=?",
            (phone_hash(phone),),
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["application_status"], "SUBMITTED")
        self.assertEqual(row["payment_status"], "UNCONFIRMED")
        self.assertEqual(row["target_shuku_org_unit_id"], "org-suzhou")
        self.assertIsNone(row["org_unit_id"])
        self.assertEqual(row["company_address"], "苏州工业园区测试路1号")
        self.assertEqual(row["invoice_type"], "NORMAL")
        self.assertEqual(row["invoice_title"], "申请测试企业")
        self.assertEqual(row["invoice_tax_id"], "91320000TEST2026")
        self.assertEqual(row["industry_category"], "制造业")
        self.assertEqual(row["employee_count"], 20)
        self.assertIsNone(row["books_read"])
        self.assertTrue(row["rules_acknowledged"])
        self.assertNotEqual(row["phone_ciphertext"], phone)
        self.assertNotIn("测试销售额", row["enterprise_financial_ciphertext"])
        self.assertEqual(len(fetch_all("SELECT id FROM members")), before_members)

        duplicate = self._submit(token, phone, name="再次提交也不泄露")
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertEqual(duplicate.json()["data"], first.json()["data"])
        count = fetch_one(
            "SELECT COUNT(*) AS total FROM member_enrollment_applications "
            "WHERE phone_hash=?",
            (phone_hash(phone),),
        )
        self.assertEqual(count["total"], 1)

    def test_review_payment_and_enroll_are_gated_and_idempotent(self) -> None:
        _, token = self._create_link()
        phone = _phone()
        submitted = self._submit(token, phone)
        self.assertEqual(submitted.status_code, 200, submitted.text)
        application_id = fetch_one(
            "SELECT id FROM member_enrollment_applications WHERE phone_hash=?",
            (phone_hash(phone),),
        )["id"]

        blocked = self.client.post(
            f"/api/v1/enrollment-applications/{application_id}/enroll",
            headers=self.headers,
        )
        self.assertEqual(blocked.status_code, 400, blocked.text)
        self.assertIn("审核", blocked.json()["detail"])

        reviewed = self.client.patch(
            f"/api/v1/enrollment-applications/{application_id}/review",
            headers=self.headers,
            json={
                "decision": "APPROVE",
                "org_unit_id": "enrollment-test-center",
                "join_date": "2026-08-24",
                "review_note": "资料已核对",
            },
        )
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertIn("尚未确认收款", reviewed.json()["data"]["missing_gates"])
        self.assertEqual(
            reviewed.json()["data"]["annual_sales"], "测试销售额区间"
        )

        synthetic_amount = f"{uuid4().int % 90 + 10}.00"
        paid = self.client.post(
            f"/api/v1/enrollment-applications/{application_id}/payment-confirmation",
            headers=self.headers,
            json={"payment_status": "PAID", "amount": synthetic_amount},
        )
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertTrue(paid.json()["data"]["can_enroll"])

        enrolled = self.client.post(
            f"/api/v1/enrollment-applications/{application_id}/enroll",
            headers=self.headers,
        )
        self.assertEqual(enrolled.status_code, 200, enrolled.text)
        member_id = enrolled.json()["data"]["member_id"]
        self.assertFalse(enrolled.json()["data"]["idempotent"])
        repeated = self.client.post(
            f"/api/v1/enrollment-applications/{application_id}/enroll",
            headers=self.headers,
        )
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertEqual(repeated.json()["data"]["member_id"], member_id)
        self.assertTrue(repeated.json()["data"]["idempotent"])

        member = fetch_one("SELECT * FROM members WHERE id=?", (member_id,))
        self.assertEqual(member["status"], "ACTIVE")
        self.assertEqual(member["org_unit_id"], "enrollment-test-center")
        self.assertEqual(member["phone_hash"], phone_hash(phone))
        self.assertEqual(member["political_status"], "群众")
        self.assertEqual(member["invoice_type"], "NORMAL")
        self.assertEqual(member["invoice_title"], "申请测试企业")
        self.assertEqual(member["goal_years"], "3")
        self.assertEqual(member["revenue_growth_target"], "2")
        profile = self.client.get(f"/api/v1/members/{member_id}/edit-profile", headers=self.headers)
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(profile.json()["data"]["enrollment_supplement"]["political_status"], "群众")
        url = f"/api/v1/members/{member_id}/visit-image-data"
        payload = {"recipient": "CLASS_TEACHER", "confirmed": True}
        self.assertEqual(self.client.post(url, headers=self.headers, json={**payload, "confirmed": False}).status_code, 422)
        image = self.client.post(url, headers=self.headers, json=payload)
        self.assertEqual(image.status_code, 200)
        self.assertIn("no-store", image.headers["cache-control"])
        self.assertEqual(image.json()["data"]["application"]["phone"], profile.json()["data"]["phone"])
        with patch("app.services.members.can_access_member", return_value=False):
            self.assertEqual(self.client.post(url, headers=self.headers, json=payload).status_code, 403)
        with patch("app.services.members.user_context", return_value={"permissions": ["members:manage"]}):
            restricted = get_member_edit_profile(member_id, self.admin_id)
        self.assertNotIn("invoice_tax_id", restricted)
        self.assertNotIn("invoice_title", restricted["enrollment_supplement"])
        self.assertNotIn("invoice_tax_id", restricted["enrollment_supplement"])
        self.assertIsNone(restricted["annual_sales"])
        financial = json.loads(decrypt_text(member["enterprise_financial_ciphertext"]))
        self.assertEqual(financial["annual_sales"], "测试销售额区间")
        relation = fetch_one(
            "SELECT source_type FROM member_org_relations WHERE member_id=? "
            "AND relation_type='PRIMARY_REGION'",
            (member_id,),
        )
        self.assertEqual(relation["source_type"], "ENROLLMENT_APPLICATION")
        application = fetch_one(
            "SELECT application_status, converted_member_id, active_phone_guard "
            "FROM member_enrollment_applications WHERE id=?",
            (application_id,),
        )
        self.assertEqual(application["application_status"], "ENROLLED")
        self.assertEqual(application["converted_member_id"], member_id)
        self.assertIsNone(application["active_phone_guard"])
        audits = "\n".join(
            row["after_json"] or ""
            for row in fetch_all(
                "SELECT after_json FROM audit_logs WHERE resource_type IN "
                "('member_enrollment_application', 'member') ORDER BY id DESC LIMIT 20"
            )
        )
        self.assertNotIn(phone, audits)
        self.assertNotIn("测试销售额区间", audits)
        self.assertNotIn("测试利润率区间", audits)

    def test_existing_member_is_only_a_private_risk_flag(self) -> None:
        _, token = self._create_link()
        phone = _phone()
        create_member(
            self.admin_id,
            member_code=f"ENROLLMENT-DUP-{uuid4().hex[:8]}",
            name="已有正式档案学长",
            org_unit_id="enrollment-test-center",
            development_org_unit_id=None,
            phone=phone,
        )
        submitted = self._submit(token, phone)
        self.assertEqual(submitted.status_code, 200, submitted.text)
        self.assertNotIn("已有", submitted.text)
        row = fetch_one(
            "SELECT id, duplicate_member_risk FROM member_enrollment_applications "
            "WHERE phone_hash=?",
            (phone_hash(phone),),
        )
        self.assertEqual(row["duplicate_member_risk"], 1)
        detail = self.client.get(
            f"/api/v1/enrollment-applications/{row['id']}", headers=self.headers
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertIn("疑似已有正式学员档案", "；".join(detail.json()["data"]["missing_gates"]))

    def test_confirm_existing_updates_same_member_and_preserves_history(self) -> None:
        _, token = self._create_link()
        phone = _phone()
        member_id = create_member(self.admin_id, member_code=f"CONFIRM-{uuid4().hex[:8]}", name="合成原档案", org_unit_id="enrollment-test-center", development_org_unit_id=None, phone=phone, join_date="2020-01-01", notes="原有备注")
        original = fetch_one("SELECT member_code FROM members WHERE id=?", (member_id,))
        self._submit(token, phone, name="合成更新姓名", company_name="合成新企业")
        self.assertIsNone(get_member_edit_profile(member_id, self.admin_id)["enrollment_supplement"])
        application_id = fetch_one("SELECT id FROM member_enrollment_applications WHERE phone_hash=?", (phone_hash(phone),))["id"]
        url = f"/api/v1/enrollment-applications/{application_id}"
        before = self.client.post(url + "/enroll", headers=self.headers, json={"existing_member_id": member_id})
        self.assertEqual(before.status_code, 400)
        self.assertIn("审核", before.json()["detail"])
        reviewed = self.client.patch(url + "/review", headers=self.headers, json={"decision": "APPROVE", "org_unit_id": "enrollment-test-center", "join_date": "2026-10-28"})
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertFalse(reviewed.json()["data"]["can_confirm_existing"])
        paid = self.client.post(url + "/payment-confirmation", headers=self.headers, json={"payment_status": "PAID", "amount": "50.00"})
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertTrue(paid.json()["data"]["can_confirm_existing"])
        self.assertEqual(paid.json()["data"]["existing_member_candidates"][0]["id"], member_id)
        self.assertFalse(paid.json()["data"]["can_enroll"])
        self.assertEqual(self.client.post(url + "/enroll", headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post(url + "/enroll", headers=self.headers, json={"existing_member_id": 999999999}).status_code, 400)
        # A failure after updating the profile must roll back both operations.
        with patch("app.services.enrollment.write_audit", side_effect=ValueError("模拟确认失败")):
            failed = self.client.post(url + "/enroll", headers=self.headers, json={"existing_member_id": member_id})
        self.assertEqual(failed.status_code, 400)
        self.assertEqual(fetch_one("SELECT name FROM members WHERE id=?", (member_id,))["name"], "合成原档案")
        result = self.client.post(url + "/enroll", headers=self.headers, json={"existing_member_id": member_id})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["data"]["member_id"], member_id)
        updated = fetch_one("SELECT * FROM members WHERE id=?", (member_id,))
        self.assertEqual(updated["name"], "合成更新姓名")
        self.assertEqual(updated["company_name"], "合成新企业")
        self.assertEqual(updated["political_status"], "群众")
        self.assertEqual(updated["goal_years"], "3")
        self.assertEqual(updated["invoice_title"], "申请测试企业")
        self.assertEqual(str(updated["join_date"])[:10], "2020-01-01")
        self.assertEqual(updated["member_code"], original["member_code"])
        self.assertEqual(fetch_one("SELECT COUNT(*) n FROM members WHERE phone_hash=?", (phone_hash(phone),))["n"], 1)
        self.assertEqual(self.client.get(url, headers=self.headers).json()["data"]["computed_status"], "ENROLLED")
        self.assertTrue(self.client.post(url + "/enroll", headers=self.headers, json={"existing_member_id": member_id}).json()["data"]["idempotent"])
        # A later approved application may update the same member; the older
        # confirmed application and both links must remain intact.
        submitted = self._submit(token, phone, name="合成再次更新")
        self.assertEqual(submitted.status_code, 200, submitted.text)
        next_id = fetch_one("SELECT MAX(id) id FROM member_enrollment_applications WHERE phone_hash=?", (phone_hash(phone),))["id"]
        self.assertNotEqual(next_id, application_id)
        next_url = f"/api/v1/enrollment-applications/{next_id}"
        self.assertEqual(self.client.patch(next_url+"/review",headers=self.headers,json={"decision":"APPROVE","org_unit_id":"enrollment-test-center","join_date":"2026-11-04"}).status_code,200)
        self.assertEqual(self.client.post(next_url+"/payment-confirmation",headers=self.headers,json={"payment_status":"PAID","amount":"50.00"}).status_code,200)
        again=self.client.post(next_url+"/enroll",headers=self.headers,json={"existing_member_id":member_id})
        self.assertEqual(again.status_code,200,again.text)
        self.assertEqual(fetch_one("SELECT COUNT(*) n FROM member_enrollment_applications WHERE converted_member_id=? AND application_status='ENROLLED'",(member_id,))["n"],2)
        self.assertTrue(self.client.post(next_url+"/enroll",headers=self.headers,json={"existing_member_id":member_id}).json()["data"]["idempotent"])

    def test_scoped_reviewer_cannot_see_unassigned_and_finance_stays_hidden(self) -> None:
        _, token = self._create_link()
        phone = _phone()
        self._submit(token, phone)
        application_id = fetch_one(
            "SELECT id FROM member_enrollment_applications WHERE phone_hash=?",
            (phone_hash(phone),),
        )["id"]
        suffix = uuid4().hex[:8]
        username = f"enrollment-regional-{suffix}"
        regional_password = secrets.token_urlsafe(24)
        create_user(
            self.admin_id,
            username=username,
            display_name="入塾申请区域审核员",
            password=regional_password,
            roles=["regional_manager"],
            scopes=[
                {"scope_type": "SUBTREE", "org_unit_id": "enrollment-test-center"}
            ],
        )
        login = self.client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": regional_password},
        )
        scoped_headers = {
            "Authorization": f"Bearer {login.json()['data']['access_token']}"
        }
        unassigned = self.client.get(
            "/api/v1/enrollment-applications", headers=scoped_headers
        )
        self.assertEqual(unassigned.status_code, 200, unassigned.text)
        self.assertEqual(unassigned.json()["data"], [])
        forbidden = self.client.get(
            f"/api/v1/enrollment-applications/{application_id}",
            headers=scoped_headers,
        )
        self.assertEqual(forbidden.status_code, 403, forbidden.text)

        central_username = f"enrollment-central-{suffix}"
        central_password = secrets.token_urlsafe(24)
        create_user(
            self.admin_id,
            username=central_username,
            display_name="入塾申请全局审核员",
            password=central_password,
            roles=["operations_admin"],
            scopes=[
                {"scope_type": "SUBTREE", "org_unit_id": "enrollment-test-center"}
            ],
        )
        central_login = self.client.post(
            "/api/v1/auth/login",
            json={
                "username": central_username,
                "password": central_password,
            },
        )
        central_headers = {
            "Authorization": f"Bearer {central_login.json()['data']['access_token']}"
        }
        central_list = self.client.get(
            "/api/v1/enrollment-applications", headers=central_headers
        )
        self.assertEqual(central_list.status_code, 200, central_list.text)
        # A target shuku is not a substitute for a final management scope:
        # before assignment, a center-scoped reviewer cannot see this
        # unassigned application even though it is within the same Jiangnan
        # umbrella.
        self.assertEqual(central_list.json()["data"], [])

        assigned = self.client.patch(
            f"/api/v1/enrollment-applications/{application_id}/review",
            headers=self.headers,
            json={"decision": "SAVE", "org_unit_id": "enrollment-test-center"},
        )
        self.assertEqual(assigned.status_code, 200, assigned.text)
        central_list = self.client.get(
            "/api/v1/enrollment-applications", headers=central_headers
        )
        self.assertEqual(central_list.status_code, 200, central_list.text)
        self.assertEqual(central_list.json()["data"][0]["id"], application_id)
        self.assertEqual(central_list.json()["data"][0]["phone"], phone)
        visible = self.client.get(
            f"/api/v1/enrollment-applications/{application_id}",
            headers=scoped_headers,
        )
        self.assertEqual(visible.status_code, 200, visible.text)
        data = visible.json()["data"]
        self.assertTrue(data["has_enterprise_financial_data"])
        self.assertFalse(data["financial_fields_visible"])
        self.assertIsNone(data["annual_sales"])
        self.assertEqual(data["phone"], phone)
        self.assertEqual(data["company_address"], "苏州工业园区测试路1号")
        self.assertEqual(data["employee_count"], 20)
        self.assertNotIn("phone_ciphertext", data)
        self.assertNotIn("phone_hash", data)

    def test_link_rotation_invalidates_old_token_and_never_returns_hash(self) -> None:
        link_id, old_token = self._create_link()
        stored = fetch_one(
            "SELECT token_hash FROM member_enrollment_links WHERE id=?", (link_id,)
        )
        self.assertNotEqual(stored["token_hash"], old_token)
        active = self.client.get(
            "/api/v1/enrollment-links/active", headers=self.headers
        )
        self.assertNotIn("token_hash", active.json()["data"])
        self.assertNotIn("raw_token", active.json()["data"])

        rotated = self.client.post(
            f"/api/v1/enrollment-links/{link_id}/rotate", headers=self.headers
        )
        self.assertEqual(rotated.status_code, 200, rotated.text)
        new_token = rotated.json()["data"]["raw_token"]
        self.assertLessEqual(len(new_token), 32)
        self.assertEqual(
            self.client.get(f"/api/v1/public/enrollment/{old_token}").status_code,
            404,
        )
        self.assertEqual(
            self.client.get(f"/api/v1/public/enrollment/{new_token}").status_code,
            200,
        )
        disabled = self.client.post(
            f"/api/v1/enrollment-links/{link_id}/disable", headers=self.headers
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(
            self.client.get(f"/api/v1/public/enrollment/{new_token}").status_code,
            404,
        )

    def test_mini_program_code_uses_short_scene_and_does_not_persist_image(self) -> None:
        link_id, token = self._create_link()
        with patch.dict(
            os.environ,
            {
                "WECHAT_MINIPROGRAM_APP_ID": "test-app-id",
                "WECHAT_MINIPROGRAM_APP_SECRET": "test-app-secret",
                "WECHAT_MINIPROGRAM_PAGE": "pages/enrollment/index",
            },
            clear=False,
        ), patch("app.services.enrollment.httpx.Client") as client_class:
            client = client_class.return_value.__enter__.return_value
            client.get.return_value = httpx.Response(
                200, json={"access_token": "test-access-token"}
            )
            client.post.return_value = httpx.Response(
                200,
                content=b"synthetic-png",
                headers={"content-type": "image/png"},
            )
            response = self.client.post(
                f"/api/v1/enrollment-links/{link_id}/mini-program-code",
                headers=self.headers,
                json={"raw_token": token},
            )

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertTrue(data["image_data_url"].startswith("data:image/png;base64,"))
        self.assertNotIn("raw_token", data)
        self.assertNotIn("access_token", data)
        call = client.post.call_args
        self.assertEqual(call.kwargs["params"], {"access_token": "test-access-token"})
        self.assertEqual(call.kwargs["json"]["scene"], token)
        self.assertEqual(call.kwargs["json"]["page"], "pages/enrollment/index")
        self.assertEqual(call.kwargs["json"]["env_version"], "release")
        self.assertTrue(call.kwargs["json"]["check_path"])
        audit = fetch_one(
            "SELECT after_json FROM audit_logs "
            "WHERE action='enrollment.miniprogram_code.generate' "
            "ORDER BY id DESC LIMIT 1"
        )
        self.assertIn("pages/enrollment/index", audit["after_json"])
        self.assertNotIn(token, audit["after_json"])

    def test_dedicated_links_coexist_reuse_and_manage_independently(self) -> None:
        generic_id, generic_token = self._create_link()
        def create(scope):
            response = self.client.post("/api/v1/enrollment-links", headers=self.headers,
                json={"name": "合成测试专属入口", "target_shuku_org_unit_id": scope})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["data"]
        suzhou = create("org-suzhou")
        wuxi = create("org-wuxi")
        reused = create("org-suzhou")
        self.assertEqual(reused["id"], suzhou["id"])
        self.assertTrue(reused["reused"])
        self.assertNotIn("raw_token", reused)
        links = self.client.get("/api/v1/enrollment-links", headers=self.headers).json()["data"]
        self.assertEqual({item["id"] for item in links}, {generic_id, suzhou["id"], wuxi["id"]})
        self.assertNotIn("token_hash", json.dumps(links))
        self.assertEqual(self.client.get("/api/v1/enrollment-links/active", headers=self.headers).json()["data"]["id"], generic_id)
        for token in [generic_token, suzhou["raw_token"], wuxi["raw_token"]]:
            self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{token}").status_code, 200)
        rotated = self.client.post(f"/api/v1/enrollment-links/{suzhou['id']}/rotate", headers=self.headers).json()["data"]
        self.assertEqual(rotated["target_shuku_org_unit_id"], "org-suzhou")
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{suzhou['raw_token']}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{wuxi['raw_token']}").status_code, 200)
        self.client.post(f"/api/v1/enrollment-links/{suzhou['id']}/disable", headers=self.headers)
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{generic_token}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{wuxi['raw_token']}").status_code, 200)

    def test_legacy_bound_slot_does_not_block_generic_or_other_shuku(self) -> None:
        response = self.client.post("/api/v1/enrollment-links", headers=self.headers,
            json={"name": "合成旧入口", "target_shuku_org_unit_id": "org-suzhou"})
        legacy = response.json()["data"]
        with transaction() as connection:
            execute(connection, "UPDATE member_enrollment_links SET active_slot=1 WHERE id=?", (legacy["id"],))
        self._create_link()
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{legacy['raw_token']}").status_code, 200)

    def test_managed_code_redownload_is_stable_scoped_and_revocable(self) -> None:
        from app.services.enrollment import _managed_enrollment_scene, get_public_portal
        response = self.client.post("/api/v1/enrollment-links", headers=self.headers,
            json={"name": "合成苏州入口", "target_shuku_org_unit_id": "org-suzhou"})
        link_id = response.json()["data"]["id"]
        self.assertFalse(get_public_portal()["enrollment_available"])
        with patch.dict(os.environ, {"WECHAT_MINIPROGRAM_APP_ID": "test-app-id", "WECHAT_MINIPROGRAM_APP_SECRET": "test-app-secret"}), patch("app.services.enrollment.httpx.Client") as client_class:
            client = client_class.return_value.__enter__.return_value
            client.get.return_value = httpx.Response(200, json={"access_token": "synthetic-access"})
            client.post.return_value = httpx.Response(200, content=b"synthetic-png", headers={"content-type": "image/png"})
            for _ in range(2):
                result = self.client.post(f"/api/v1/enrollment-links/{link_id}/mini-program-code", headers=self.headers, json={})
                self.assertEqual(result.status_code, 200, result.text)
            scenes = [call.kwargs["json"]["scene"] for call in client.post.call_args_list]
        self.assertEqual(scenes[0], scenes[1])
        scene = scenes[0]
        self.assertLessEqual(len(scene), 32)
        form = self.client.get(f"/api/v1/public/enrollment/{scene}").json()["data"]
        self.assertTrue(form["target_shuku_locked"])
        self.assertEqual(form["brand_region_name"], "苏州")
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{scene}", params={"target_shuku_org_unit_id": "org-wuxi"}).status_code, 404)
        self.assertEqual(self._submit(scene, _phone(), target_shuku_org_unit_id="org-wuxi").status_code, 422)
        self.assertEqual(self._submit(scene, _phone()).status_code, 200)
        self.assertEqual(fetch_one("SELECT target_shuku_org_unit_id FROM member_enrollment_applications")["target_shuku_org_unit_id"], "org-suzhou")
        changed = scene[:-2] + ("AA" if not scene.endswith("AA") else "BB")
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{changed}").status_code, 404)
        unauthorized = self.client.post(f"/api/v1/enrollment-links/{link_id}/mini-program-code", json={})
        self.assertIn(unauthorized.status_code, (401, 403))
        self.client.post(f"/api/v1/enrollment-links/{link_id}/rotate", headers=self.headers)
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{scene}").status_code, 404)
        current = fetch_one("SELECT id, token_hash FROM member_enrollment_links WHERE id=?", (link_id,))
        new_scene = _managed_enrollment_scene(current)
        self.assertNotEqual(new_scene, scene)
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{new_scene}").status_code, 200)
        self.client.post(f"/api/v1/enrollment-links/{link_id}/disable", headers=self.headers)
        self.assertEqual(self.client.get(f"/api/v1/public/enrollment/{new_scene}").status_code, 404)

    def test_public_submit_is_rate_limited_by_link_and_client_without_storing_ip(self) -> None:
        _, token = self._create_link()
        phone = _phone()
        limit = get_settings().public_enrollment_rate_limit
        for _ in range(limit):
            response = self._submit(token, phone)
            self.assertEqual(response.status_code, 200, response.text)
        limited = self._submit(token, phone)
        self.assertEqual(limited.status_code, 429, limited.text)
        guard = fetch_one(
            "SELECT guard_key, attempt_count FROM member_enrollment_submission_guards"
        )
        self.assertEqual(len(guard["guard_key"]), 64)
        self.assertEqual(guard["attempt_count"], limit)
        self.assertNotIn("testclient", guard["guard_key"])

    def test_public_submit_is_not_whitelisted_in_read_only_deployment(self) -> None:
        self.assertFalse(
            read_only_request_allowed(
                "POST", "/api/v1/public/enrollment/not-a-real-token"
            )
        )
