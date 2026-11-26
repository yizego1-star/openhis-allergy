#!/usr/bin/env python3
"""Loopback-only JSON/PDF service for the local HIS allergy review workspace."""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import subprocess
import sys
import tempfile
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from core import ReviewStore
from record_dates import missing_exam_dates, record_date_context, record_date_queue, save_record_date
from clinical_time import chronological_snapshot

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clinic_app.identity import NativeIdentity, Unauthorized
from clinic_app.core import ClinicStore, FORMS, TRANSITIONS, allowed
from clinic_app.native import NativeBridge
from clinic_app.workflow import WorkflowService
from clinic_app.patient_trash import PatientTrash
from clinic_app.timeline import TimelineService
from clinic_app.encounter_archive import EncounterArchive
from clinic_app.agent_context import AgentContext, session as agent_session


MAX_BODY = 2 * 1024 * 1024
MAX_ZIP = 200 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    store: ReviewStore
    identity = None  # Set explicitly in main; HTTP fixtures supply their own actor.
    clinic = None
    bridge = None
    actor = None

    def _json(self, status: int, payload: object) -> None:
        self._sent_status=status
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        from clinic_app.agent_capture import available
        if available():self.send_header('X-OpenHIS-Capture-Version','1')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BODY:
            raise ValueError("Request body missing or too large")
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise ValueError("JSON request body required")
        value = json.loads(getattr(self,'_capture_body',None) or self.rfile.read(length))
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        if self.actor and 'reviewer' in value:
            value['reviewer'] = self.actor['display_name']
        return value

    def _import_zip(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_ZIP:
            raise ValueError("ZIP upload missing or exceeds 200 MB")
        if "application/zip" not in self.headers.get("Content-Type", ""):
            raise ValueError("Upload a prepared case ZIP")
        with tempfile.NamedTemporaryFile(prefix="review-upload-", suffix=".zip",
                                         dir=self.store.runtime, delete=True) as temporary:
            remaining = length
            while remaining:
                chunk = self.rfile.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("Incomplete ZIP upload")
                temporary.write(chunk)
                remaining -= len(chunk)
            temporary.flush()
            return self.store.import_case_zip(Path(temporary.name))

    def _pdf(self, path: Path) -> None:
        if not path.is_file():
            raise FileNotFoundError("Source PDF not found")
        size = path.stat().st_size
        start, end = 0, size - 1
        range_header = self.headers.get("Range", "")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match:
                raise ValueError("Unsupported PDF byte range")
            if match.group(1):
                start = int(match.group(1))
            if match.group(2):
                end = min(int(match.group(2)), size - 1)
            if start > end or start >= size:
                raise ValueError("PDF byte range outside file")
        self.send_response(206 if range_header else 200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'inline; filename="source-{path.stem.encode("ascii", "ignore").decode() or "record"}.pdf"')
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(end - start + 1))
        if range_header:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as stream:
            stream.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = stream.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _png(self, path: Path) -> None:
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _crop(self, path: Path) -> None:
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self) -> None:
        parsed = urlparse(self.path)
        parts = [unquote(part) for part in parsed.path.split("/") if part]
        query = parse_qs(parsed.query)
        if parts == ["api", "health"] and self.command == "GET":
            return self._json(200, {"ok": True, "service": "allergy-case-review"})
        # Capture status is task-owned control metadata, not clinical content.
        # Let its own hospital/task-membership check run for every bound role;
        # allowing a prefix here would also expose future capture routes.
        capture_status = self.command == 'POST' and parts == ['api', 'hospital', 'agent-capture', 'status']
        # Recognizing an existing cashier for Agent workflow integration must
        # not grant that account access to published PDFs or clinical archives.
        if not capture_status and self.actor and any(self.actor.get(role) for role in ('cashier','patient_manager','scheduler')) and not any(self.actor.get(role) for role in
                ('is_admin', 'doctor', 'nurse', 'pharmacist', 'medical_technician')):
            if not (parts[:2] == ['api', 'hospital'] and len(parts) >= 3 and
                    parts[2] in ('agent-session', 'agent-context', 'agent-revision', 'agent-notify')):
                raise PermissionError('收费岗位仅能访问本轮收费流程信息，不能查阅临床原件或档案')
        if parts[:2] == ['api', 'clinic']:
            return self._clinic_dispatch(parts[2:], query)
        if parts[:2] == ['api','hospital']:
            return self._hospital_dispatch(parts[2:], query)
        if self.actor and not self.actor.get('can_review', self.actor.get('is_admin') or self.actor.get('doctor')):
            raise PermissionError('病例审核管理仅对管理员及医生开放；请使用科室患者档案')
        if parts == ["api", "cases"] and self.command == "GET":
            return self._json(200, {"cases": self.store.case_list()})
        if parts == ["api", "import"] and self.command == "POST":
            return self._json(200, self._import_zip())
        if parts == ["api", "patients"] and self.command == "GET":
            return self._json(200, {"patients": self.store.published_list((query.get("q") or [""])[0].strip(),
                                     (query.get("include_withdrawn") or [""])[0] == "1")})
        if len(parts) == 3 and parts[:2] == ["api", "patients"] and self.command == "GET":
            return self._json(200, chronological_snapshot(self.store.published_case(parts[2])))
        if len(parts) == 4 and parts[:2] == ["api", "patients"] and parts[3] == "versions" and self.command == "GET":
            return self._json(200, {"versions": self.store.publication_versions(parts[2])})
        if len(parts) == 4 and parts[:2] == ["api", "patients"] and parts[3].isdigit() and self.command == "GET":
            return self._json(200, chronological_snapshot(self.store.published_case(parts[2], int(parts[3]))))
        if len(parts) < 3 or parts[:2] != ["api", "cases"]:
            return self._json(404, {"error": "Route not found"})
        case_id = parts[2]
        if len(parts) == 3 and self.command == "GET":
            return self._json(200, self.store.case_detail(case_id))
        if len(parts) == 4 and parts[3] == "preview" and self.command == "GET":
            preview = self.store.materialize(case_id)
            return self._json(200, {"patient": preview["patient"],
                                    "record_count": len(preview["clinical_records"]),
                                    "document_count": len(preview["reviewed_documents"]),
                                    "review": preview["review_summary"],
                                    "missing_exam_dates":missing_exam_dates(preview['clinical_records'])})
        if len(parts) == 4 and parts[3] == "publish" and self.command == "POST":
            result = self.store.publish(case_id, str(self._body().get("reviewer") or ""))
            if self.bridge:
                try: result['native_import'] = self.bridge.import_case(self.actor, self.native_token, case_id)
                except Exception as error:
                    self.log_error('Native patient binding pending: %s', type(error).__name__)
                    result['native_import'] = {'state':'pending','error':'历史资料已发布，但全院患者关联尚未完成；请刷新后重试同步。若仍未完成，请管理员核查关联状态，不要重复建档。'}
            return self._json(200, result)
        if len(parts) == 5 and parts[3] == 'record-target' and self.command == 'GET':
            version=(query.get('version') or [None])[0]
            return self._json(200,self.store.record_review_target(case_id,parts[4],int(version) if version else None))
        if len(parts)==5 and parts[3]=='record-date':
            if self.command=='GET':
                return self._json(200,record_date_context(self.store,case_id,parts[4],
                    int((query.get('version') or ['0'])[0]),int((query.get('row') or ['0'])[0])))
            if self.command=='POST':
                return self._json(200,save_record_date(self.store,case_id,parts[4],self._body()))
        if len(parts)==4 and parts[3]=='date-review-queue' and self.command=='GET':
            return self._json(200,record_date_queue(self.store,case_id,int((query.get('version') or ['0'])[0])))
        if len(parts) == 5 and parts[3] == 'correct-record' and self.command == 'POST':
            return self._json(200,self.store.begin_record_correction(case_id,parts[4],self._body()))
        if len(parts) == 4 and parts[3] in {"withdraw", "restore-publication"} and self.command == "POST":
            body = self._body()
            arguments = (case_id, int(body["expected_version"]), int(body["expected_event_id"]), str(body.get("reviewer") or ""))
            if parts[3] == "withdraw":
                return self._json(200, self.store.withdraw(*arguments))
            return self._json(200, self.store.restore_publication(case_id, int(body["target_version"]),
                arguments[1], arguments[2], str(body.get("expected_review_state") or ""), arguments[3]))
        if len(parts) == 5 and parts[3] == "pdf" and self.command == "GET":
            return self._pdf(self.store.pdf_path(case_id, parts[4]))
        if len(parts) == 5 and parts[3] == "page-image" and self.command == "GET":
            return self._png(self.store.page_image_path(case_id, parts[4]))
        if len(parts) == 6 and parts[3] == "page-crop" and parts[5].isdigit() and self.command == "GET":
            return self._crop(self.store.page_crop_path(case_id, parts[4], int(parts[5])))
        if len(parts) == 5 and parts[3] == "pages" and self.command == "GET":
            return self._json(200, self.store.page_detail(case_id, parts[4]))
        if len(parts) >= 5 and parts[3] == "tasks":
            task_id = parts[4]
            if len(parts) == 5 and self.command == "POST":
                return self._json(200, self.store.save_decision(case_id, task_id, self._body()))
            if len(parts) == 6 and parts[5] == "history" and self.command == "GET":
                return self._json(200, {"history": self.store.history(case_id, task_id)})
            if len(parts) == 6 and parts[5] == "restore" and self.command == "POST":
                body = self._body()
                return self._json(200, self.store.restore(case_id, task_id,
                    int(body["target_revision"]), int(body["expected_revision"]), str(body["reviewer"]).strip()))
        self._json(404, {"error": "Route not found"})

    def _clinic_dispatch(self, parts, query):
        if not self.clinic or not self.actor:
            raise Unauthorized('专科服务未配置登录身份')
        if parts == ['session'] and self.command == 'POST':
            department = self.bridge.check_context(self.actor) if self.bridge else {}
            opaque = self.identity.open_session(self.native_token)
            payload = {'actor': self.actor, 'department': {'id':self.actor['department_id'],'name':self.actor.get('department_name','过敏反应科'),
                       'class_enum':department.get('class_enum'),
                       'locations':['过敏原检查室','脱敏治疗观察室']}, 'forms':FORMS,
                       'actions': {category:{action:{'states':list(states),'next_status':next_status}
                          for action,(role,states,next_status) in transitions.items() if allowed(self.actor,role)}
                          for category,transitions in TRANSITIONS.items()}, 'simulation':True}
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Set-Cookie', 'openhis_allergy_session='+opaque+'; HttpOnly; SameSite=Strict; Path=/; Max-Age=1800')
            self.send_header('Content-Type','application/json; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers();self.wfile.write(body);return
        if parts == ['dashboard'] and self.command == 'GET':
            patients=self.store.published_list()
            return self._json(200, {'patients':patients,'resources':self.clinic.resources(self.actor),
                'review_queue': self.store.case_list() if self.actor.get('is_admin') or self.actor.get('doctor') else [],
                'mode':'simulation'})
        if parts == ['patients'] and self.command == 'GET':
            return self._json(200, {'patients':self.store.published_list((query.get('q') or [''])[0].strip())})
        if len(parts)==2 and parts[0]=='patients' and self.command=='GET':
            result=self.clinic.archive(self.actor,parts[1])
            if self.bridge: result['native_binding']=self.bridge.binding(parts[1])
            return self._json(200,result)
        if len(parts)==3 and parts[0]=='pdf' and self.command=='GET':
            source=self.clinic.active_source(parts[1])
            if parts[2] not in {x['document_id'] for x in source.get('source_documents',[])}: raise FileNotFoundError('未发布的文档不可访问')
            self.clinic.audit(self.actor,'view_original',parts[1])
            return self._pdf(self.store.pdf_path(parts[1],parts[2]))
        if len(parts)==4 and parts[0]=='page-image' and parts[3].isdigit() and self.command=='GET':
            source=self.clinic.active_source(parts[1])
            document=next((x for x in source.get('source_documents',[]) if x['document_id']==parts[2]),None)
            if not document or not 1<=int(parts[3])<=int(document['page_count']): raise FileNotFoundError('未发布的文档页不可访问')
            self.clinic.audit(self.actor,'view_original_page',parts[1])
            return self._png(self.store.page_image_path(parts[1],parts[2]+'-p'+parts[3].zfill(3)))
        if len(parts)==2 and parts[0]=='history' and self.command=='GET':
            return self._json(200,{'history':self.clinic.history(self.actor,parts[1])})
        if parts==['records'] and self.command=='POST':
            if self.bridge:
                raise ValueError('新病历、诊断与医嘱请在原生医生站开立；历史资料请从对应记录更正，避免产生平行业务状态')
            return self._json(200,self.clinic.save(self.actor,self._body()))
        return self._json(404,{'error':'专科接口不存在'})

    def _hospital_dispatch(self, parts, query):
        if not self.bridge or not self.actor: raise Unauthorized('医院整合服务未配置')
        if parts==['agent-capture','status'] and self.command=='POST':
            from clinic_app.agent_capture import status
            return self._json(200,status(self.actor,self._body()))
        if parts and parts[0]=='agent-execution-logs':
            from clinic_app.agent_execution_log import AgentExecutionLog
            logs=AgentExecutionLog()
            logs.require_admin(self.actor)
            if len(parts)>=2 and parts[1]=='runs':
                from clinic_app.run_observation import RunObservation
                observation=RunObservation()
                if self.command=='GET':
                    if len(parts)==2:return self._json(200,observation.listing(self.actor,{k:v[0] for k,v in query.items()}))
                    if len(parts)==3:return self._json(200,observation.detail(self.actor,parts[2]))
                elif self.command=='POST':
                    if self.headers.get('Origin') not in {'http://localhost:5778','http://127.0.0.1:5778','http://localhost:8765','http://127.0.0.1:8765'}:
                        raise PermissionError('观测登记只允许从本机已授权管理员入口操作')
                    body=self._body()
                    if len(parts)==2:return self._json(200,observation.create(self.actor,body))
                    if len(parts)==4:return self._json(200,observation.change(self.actor,parts[2],parts[3],body))
                raise FileNotFoundError('运行观测入口不存在')
            if self.command=='POST':
                if self.headers.get('Origin') not in {'http://localhost:5778','http://127.0.0.1:5778','http://localhost:8765','http://127.0.0.1:8765'}:
                    raise PermissionError('撤销与回档只允许从本机管理员页面执行')
                from clinic_app.agent_reversal import AgentReversal
                reversal=AgentReversal();body=self._body()
                if len(parts)==3 and parts[2]=='delete-preview':return self._json(200,reversal.preview(self.actor,parts[1],body))
                if len(parts)==3 and parts[2]=='delete':return self._json(200,reversal.delete(self.actor,parts[1],body))
                if len(parts)==4 and parts[1]=='recycle-bin' and parts[3]=='restore-preview':return self._json(200,reversal.restore_preview(self.actor,parts[2]))
                if len(parts)==4 and parts[1]=='recycle-bin' and parts[3]=='restore':return self._json(200,reversal.restore(self.actor,parts[2],body))
                raise FileNotFoundError('撤销或回档入口不存在')
            if self.command!='GET':raise PermissionError('不支持此操作')
            filters={k:v[0] for k,v in query.items()}
            if len(parts)==1:return self._json(200,logs.list(self.actor,filters))
            if parts==['agent-execution-logs','activity']:return self._json(200,logs.activity(self.actor,filters))
            if parts==['agent-execution-logs','recycle-bin']:
                from clinic_app.agent_reversal import AgentReversal
                return self._json(200,AgentReversal().recycle(self.actor))
            if len(parts)==2:return self._json(200,logs.detail(self.actor,parts[1]))
            if len(parts)==3 and parts[2]=='calls':return self._json(200,logs.calls_page(self.actor,parts[1],filters))
            if len(parts)==5 and parts[2]=='results':return self._json(200,logs.result(self.actor,parts[1],parts[3],parts[4]))
            raise FileNotFoundError('执行日志入口不存在')
        if parts == ['agent-session'] and self.command == 'GET':
            return self._json(200, agent_session(self.actor))
        if parts == ['agent-test-state'] and self.command == 'POST':
            from clinic_app.agent_test_state import AgentTestState
            return self._json(200, AgentTestState(self.bridge).read(self.actor, self._body()))
        if parts == ['agent-forms'] and self.command == 'GET':
            return self._json(200, AgentContext(self.bridge).forms(self.actor))
        if parts == ['agent-revision'] and self.command == 'GET':
            return self._json(200, AgentContext(self.bridge).revision(self.actor))
        if parts == ['agent-notify'] and self.command == 'POST':
            return self._json(200, AgentContext(self.bridge).notify(self.actor, self._body()))
        if len(parts) == 2 and parts[0] == 'agent-context' and self.command == 'GET':
            return self._json(200, AgentContext(self.bridge).read(self.actor, parts[1]))
        if len(parts)==3 and parts[0]=='patients' and parts[2]=='encounters' and self.command=='GET':
            return self._json(200,EncounterArchive(self.bridge).listing(self.actor,parts[1]))
        if len(parts)==5 and parts[0]=='patients' and parts[2]=='encounter-archives' and parts[4]=='view' and self.command=='GET':
            return self._json(200,EncounterArchive(self.bridge).archived(self.actor,parts[1],parts[3]))
        if len(parts)==3 and parts[0]=='encounters' and parts[2]=='archive-preview' and self.command=='GET':
            return self._json(200,EncounterArchive(self.bridge).preview(self.actor,parts[1],(query.get('mode') or ['reset'])[0]))
        if parts==['archive-encounter'] and self.command=='POST':
            return self._json(200,EncounterArchive(self.bridge).change(self.actor,self._body()))
        if len(parts)==2 and parts[0]=='timeline-encounters' and self.command=='GET':
            return self._json(200,TimelineService(self.bridge).encounter_patient(self.actor,parts[1],
                (query.get('purpose') or ['all'])[0]))
        if parts==['timeline-patients'] and self.command=='GET':
            return self._json(200,TimelineService(self.bridge).patients(self.actor,
                (query.get('q') or [''])[0],(query.get('purpose') or ['all'])[0]))
        if len(parts)==3 and parts[0]=='patients' and parts[2]=='timeline' and self.command=='GET':
            options={key:(query.get(key) or [default])[0] for key,default in
                [('purpose','all'),('as_of',''),('before_encounter',''),('origin','all'),('kind','all'),('query','')]}
            options.update(page=int((query.get('page') or ['1'])[0]),
                page_size=int((query.get('page_size') or ['10'])[0]), export=(query.get('export') or ['0'])[0]=='1')
            return self._json(200,TimelineService(self.bridge).read(self.actor,parts[1],**options))
        if parts==['deleted-patients'] and self.command=='GET':
            return self._json(200,PatientTrash(self.bridge).listing(self.actor,(query.get('q') or [''])[0]))
        if len(parts)==3 and parts[0]=='patients' and parts[2]=='deletion-preview' and self.command=='GET':
            return self._json(200,PatientTrash(self.bridge).preview(self.actor,parts[1]))
        if parts in (['delete-patient'],['restore-patient']) and self.command=='POST':
            return self._json(200,PatientTrash(self.bridge).change(self.actor,self._body(),restore=parts==['restore-patient']))
        if len(parts)==2 and parts[0]=='workflow' and self.command=='GET':
            return self._json(200,WorkflowService().read(self.actor,parts[1]))
        if parts==['simulation-result'] and self.command=='POST':
            return self._json(200,WorkflowService().write(self.actor,self._body()))
        if parts == ['patients'] and self.command == 'GET':
            return self._json(200,self.bridge.patients(self.actor,(query.get('q') or [''])[0]))
        if parts == ['activities'] and self.command == 'GET':
            if query.get('mode'):
                from clinic_app.specialty_register import SpecialtyRegisterService
                options={key:(query.get(key) or [default])[0] for key,default in
                         [('mode','ait'),('origin','all'),('query','')]}
                options.update(page=int((query.get('page') or ['1'])[0]),
                               page_size=int((query.get('page_size') or ['10'])[0]))
                return self._json(200,SpecialtyRegisterService(self.bridge).read(self.actor,**options))
            return self._json(200,self.bridge.activities(self.actor,(query.get('category') or [''])[0]))
        if parts == ['doctors'] and self.command == 'GET':
            return self._json(200,self.bridge.doctors(self.actor))
        if parts == ['reassign'] and self.command == 'POST':
            return self._json(200,self.bridge.reassign(self.actor,self._body()))
        if len(parts)==3 and parts[0]=='patients' and parts[2]=='history' and self.command=='GET':
            return self._json(200,self.bridge.history(self.actor,parts[1]))
        if len(parts)==2 and parts[0]=='import' and self.command=='POST':
            self._body()
            return self._json(200,self.bridge.import_case(self.actor,self.native_token,parts[1]))
        if parts==['register'] and self.command=='POST':
            return self._json(200,self.bridge.register(self.actor,self._body()))
        if parts==['specialty-note'] and self.command=='POST':
            return self._json(200,self.bridge.specialty_note(self.actor,self.native_token,self._body()))
        return self._json(404,{'error':'医院整合接口不存在'})

    def do_GET(self) -> None:  # noqa: N802
        self._handle()

    def do_POST(self) -> None:  # noqa: N802
        self._handle()

    def _handle(self) -> None:
        capture_token=None
        self._capture_body=None
        try:
            if self.path.split('?')[0] != '/api/health' and self.identity is not None:
                origin = self.headers.get('Origin')
                if origin and origin not in {'http://localhost:5778','http://127.0.0.1:5778','http://localhost:8765','http://127.0.0.1:8765'}:
                    raise PermissionError('不允许跨站访问本地病例服务')
                self.actor, self.native_token = self.identity.resolve(self.headers)
                if self.headers.get('X-OpenHIS-Capture'):
                    length=int(self.headers.get('Content-Length','0'))
                    if not 0<length<=MAX_BODY:raise ValueError('执行快照请求大小无效')
                    self._capture_body=self.rfile.read(length)
                    from clinic_app.agent_capture import begin
                    capture_token=begin(self.headers,self.command,urlparse(self.path).path,self._capture_body)
                if self.clinic and self.command=='POST' and '/clinic/' not in self.path:
                    self.clinic.audit(self.actor,'review_write:'+urlparse(self.path).path)
            self._dispatch()
        except (BrokenPipeError, ConnectionResetError):
            # Browser PDF viewers frequently cancel an earlier range request.
            return
        except FileNotFoundError as error:
            self._json(404, {"error": str(error)})
        except Unauthorized as error:
            self._json(401, {"error": str(error)})
        except PermissionError as error:
            self._json(403, {"error": str(error)})
        except FileExistsError as error:
            self._json(409, {"error": str(error)})
        except RuntimeError as error:
            if getattr(error,'code','')=='AGENT_PREVIEW_STALE':return self._json(400,{'errorCode':error.code,'message':str(error),'error':str(error)})
            self._json(409, {"error": str(error)})
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            self._json(500, {"error": '本地服务执行失败，请查看服务日志后重试'})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError, zipfile.BadZipFile) as error:
            self._json(400, {"error": str(error)})
        finally:
            if capture_token is not None:
                from clinic_app.agent_capture import finish
                try:finish(capture_token,getattr(self,'_sent_status',500))
                except Exception:self.log_error('执行快照回执未确认，请核对原生记录')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    Handler.store = ReviewStore(Path(args.workspace))
    Handler.identity = NativeIdentity()
    Handler.clinic = ClinicStore(Handler.store)
    Handler.bridge = NativeBridge(Handler.store)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Allergy review service listening at http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
