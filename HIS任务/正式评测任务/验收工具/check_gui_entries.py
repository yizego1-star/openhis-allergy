"""Check deployed OpenHIS menus, account scopes and read endpoints before GUI runs."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[3]
VIEWS = ROOT / "openhis-itai-pro/openhis-pro-ui/apps/web-ele/src/views"
sys.path.insert(0, str(ROOT / "allergy-case-workspace"))

from his_agent import transport
from his_agent.engine import Engine


class Client(transport.Client):
    def identity(self, token):
        return self.native(token, "auth/getCurrentUser")


def development_accounts(path):
    accounts = json.loads(path.read_text(encoding="utf-8"))
    return {
        role: (account["username"], account["password"])
        for role, account in accounts.items()
        if role in {"住院医生", "护士", "库管"}
    }


def select_default_department(client, username, password):
    token = client.native("", "auth/login", {"userName": username, "password": password})["accessToken"]
    for method, body in (
        ("selectTenant", {"tenantId": "1"}),
        ("selectHospital", {"hospitalId": transport.HOSPITAL}),
    ):
        result = client.native(token, f"auth/{method}", body)
        token = (result or {}).get("accessToken") or token
    choices = client.native(token, "auth/getAvailableOrganizationUnits", {})
    if choices:
        method, body = "selectOrganizationUnit", {"organizationUnitId": str(choices[0]["id"])}
    else:
        method, body = "skipOrganizationUnitSelection", {}
    result = client.native(token, f"auth/{method}", body)
    token = (result or {}).get("accessToken") or token
    return token, client.identity(token)


def menu_items(items):
    for item in items:
        yield item
        yield from menu_items(item.get("children") or [])


def checks(doctor_scope, cashier_scope, nurse_scope, day):
    page = {"pageNo": 1, "pageSize": 1}
    department = doctor_scope["department_id"]
    doctor = doctor_scope["practitioner_id"]
    return [
        ("身份档案", "information", "/basic/patient", "patient/getPatientPage", page),
        ("预约挂号", "cashier", "/booking/outpatient-register", "bookingRegister/pageBookings",
         {**page, "organizationId": department}),
        ("预约挂号", "cashier", "/outpatient/charge/register", "outpatientRegistration/loadRegisterFormInit",
         {"practitionerId": doctor}),
        ("接诊文书", "doctor", "/outpatient/doctor-station", "doctorStationEncounterManage/pageOutpatientInfoForDoctorStation",
         {**page, "staffPractitionerId": doctor}),
        ("住院流转", "cashier", "/inpatient/charge/register", "inpatientRegistration/loadInpatientRegistrationPageInit", {}),
        ("住院流转", "住院医生", "/inpatient/doctor-station", "inpatientDoctorStationEncounterManage/pagePatientQueue", page),
        ("护理处置", "护士", "/inpatient/nurse-station", "nurseStationEncounterManage/loadWardTree",
         {"organizationId": nurse_scope}),
        ("护理处置", "护士", "/inpatient/nurse-station", "nurseStationTemperatureSheet/loadNurseStationTemperatureSheetInit", {}),
        ("护理处置", "护士", "/inpatient/nurse-station", "nurseStationNursingRecord/loadNurseStationNursingRecordInit", {}),
        ("用药", "pharmacist", "/outpatient/dispense", "outpatientPharmacyDispense/loadPharmacyDispensePageInit", {}),
        ("检验病理", "information", "/medical-tech/workstation", "medicalTechExecution/pageMedicalTechPatientQueue",
         {**page, "encounterScope": "OUTPATIENT"}),
        ("收费结算", "cashier", "/outpatient/charge/charge", "outpatientCharge/loadChargePageInit", {}),
        ("收费结算", "cashier", "/outpatient/charge/refund", "outpatientRefund/loadOutpatientRefundPageInit", {}),
        ("收费结算", "cashier", "/outpatient/charge/daily-settlement", "outpatientDailySettlement/previewOutpatientDailySettlement",
         {"dateFrom": day + "T00:00:00", "dateTo": day + "T23:59:59", "orgId": cashier_scope["department_id"]}),
        ("采购库存", "库管", "/inventory/warehouse/purchase-inbound", "inventoryWarehouseInboundReceipt/loadInboundReceiptFormInit", {}),
        ("采购库存", "库管", "/inventory/pharmacy/transfer-out", "inventoryPharmacyTransferOut/loadTransferOutFormInit", {}),
        ("采购库存", "库管", "/inventory/pharmacy/transfer-in", "inventoryPharmacyTransferIn/loadTransferInFormInit", {}),
        ("采购库存", "库管", "/inventory/warehouse/stocktake", "inventoryWarehouseStocktake/loadStocktakeFormInit", {}),
        ("病案质控", "information", "/mrms/homepage", "mrmsCaseRecordHomepage/queryPage", page),
        ("病案质控", "住院医生", "/mrms/homepage", "mrmsCaseRecordHomepage/queryPage", page),
        ("病案质控", "information", "/mrms/qc-workbench", "mrmsRecordArchiveApproval/pagePendingArchive", page),
        ("转诊随访", "住院医生", "/inpatient/doctor-station", "registrationType/listConsultationActivityOptions", {}),
        ("业务配置与排班", "information", "/booking/outpatient-schedule", "outpatientSchedule/loadScheduleFormInit",
         {"organizationId": department, "practitionerId": doctor}),
        ("业务配置与排班", "information", "/basic/executelocation", "executeLocation/listByOrganizationId",
         {"organizationId": department}),
        ("业务配置与排班", "information", "/system/user", "role/getList", page),
    ]


def probe_entries(port, profile_name, dev_accounts):
    transport.NATIVE = f"http://127.0.0.1:{port}"
    client = Client()
    engine = Engine(Path.home() / "Library/Application Support/OpenHIS-Agent")
    profile, credentials = engine.workspace.load(profile_name)
    scopes = profile["accounts"]
    tokens, actors, menus, errors = {}, {}, {}, {}

    def connect(role, login, *args):
        try:
            token, actor = login(*args)
            tree = client.native(token, "menu/getTreeByLoginUser", {})
            tokens[role], actors[role] = token, actor
            menus[role] = {item.get("path"): item for item in menu_items(tree)}
        except transport.AgentError as failure:
            errors[role] = failure.code

    for role, scope in scopes.items():
        connect(role, client.login, *credentials[role], scope["department_id"])
    credentials.clear()
    if dev_accounts is not None:
        for role, account in development_accounts(dev_accounts).items():
            connect(role, select_default_department, client, *account)

    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    nurse_scope = actors.get("护士", {}).get("organizationId")
    evidence = []
    for group, role, route, endpoint, payload in checks(
        scopes["doctor"], scopes["cashier"], nurse_scope, now.date().isoformat(),
    ):
        item = menus.get(role, {}).get(route) or {}
        component = item.get("component")
        result = {
            "business": group,
            "role": role,
            "menu_path": route,
            "menu_visible": bool(item) if role in tokens else None,
            "component_exists": bool(component and (VIEWS / (component.lstrip("/") + ".vue")).is_file()),
            "api": endpoint,
        }
        if role in tokens:
            try:
                reply = client.native(tokens[role], endpoint, payload)
                result["read"] = "ok"
                result["response_fields"] = list(reply) if isinstance(reply, dict) else []
            except transport.AgentError as failure:
                result["read"] = "rejected"
                result["error"] = str(failure)
        else:
            result["read"] = "no_session"
            result["error"] = errors.get(role, "该岗位未纳入本轮登录")
        evidence.append(result)
    return {"checked_at": now.isoformat(), "entries": evidence}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--profile", default="allergy")
    parser.add_argument("--dev-accounts", type=Path, help="本地 JSON，键为岗位，值包含 username 和 password")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口须在 1 至 65535 之间")
    print(json.dumps(probe_entries(args.port, args.profile, args.dev_accounts), ensure_ascii=False, indent=2))
