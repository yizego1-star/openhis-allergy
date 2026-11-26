from pathlib import Path
import unittest
from unittest.mock import Mock

from his_agent.capture_protocol import CURRENT
from his_agent.checkpoints import Checkpoints
from his_agent.errors import AgentError
from his_agent.mcp import call
from . import test_hospital as fixtures


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        fixtures.HospitalTests.setUp(self)
        self.native.capture_key=None
        Path(self.e.store.runtime/'capture.key').write_text('a'*64)
        self.e.checkpoints=Checkpoints(self.e)
        self.state={'enabled':True,'archived':False,'epoch':0}
        previous=self.native.hospital
        self.native.hospital=lambda token,route,body=None,write=False:dict(self.state) if route=='agent-capture/status' else previous(token,route,body,write)
    def tearDown(self):fixtures.HospitalTests.tearDown(self)
    def read(self):return fixtures.HospitalTests.read(self)
    def prepare(self,*args,**kwargs):return fixtures.HospitalTests.prepare(self,*args,**kwargs)

    def test_commit_is_attributed_and_marks_capture_complete(self):
        p=self.prepare();self.e.checkpoints.prepared(p,self.state)
        native=self.native.native;seen=[]
        def observe(*args,**kwargs):
            if kwargs.get('write'):seen.append(dict(CURRENT.get()))
            return native(*args,**kwargs)
        self.native.native=observe
        call(self.e,'hospital_commit',{'operation_id':p['id']})
        self.assertEqual(seen[0],{'task_id':self.sid,'operation_id':p['id'],'epoch':0})
        self.assertEqual(self.e.store.db.execute('SELECT completed FROM operation_capture WHERE operation_id=?',(p['id'],)).fetchone()[0],1)
        self.assertIsNone(CURRENT.get())

    def test_archived_task_and_old_epoch_stop_before_native_submission(self):
        p=self.prepare();self.e.checkpoints.prepared(p,self.state)
        for state,code in [({'archived':True},'TASK_ARCHIVED'),({'archived':False,'epoch':2},'STALE_PREVIEW')]:
            self.state.update(state)
            with self.assertRaises(AgentError) as blocked:call(self.e,'hospital_commit',{'operation_id':p['id']})
            self.assertEqual(blocked.exception.code,code)
        self.assertFalse(self.native.writes)
        self.assertEqual(self.e.store.operation(p['id'])['state'],'PREPARED')

    def test_legacy_prepared_and_unavailable_capture_never_submit(self):
        p=self.prepare()
        with self.assertRaises(AgentError) as blocked:call(self.e,'hospital_commit',{'operation_id':p['id']})
        self.assertEqual(blocked.exception.code,'STALE_PREVIEW')
        self.state['enabled']=False
        with self.assertRaises(AgentError) as blocked:call(self.e,'hospital_commit',{'operation_id':p['id']})
        self.assertEqual(blocked.exception.code,'CAPTURE_UNAVAILABLE');self.assertFalse(self.native.writes)

    def test_invalid_prepare_arguments_are_validated_before_checkpoint_lookup(self):
        with self.assertRaises(AgentError):call(self.e,'hospital_prepare',{'session_id':self.sid})
        self.assertFalse(self.native.writes)
