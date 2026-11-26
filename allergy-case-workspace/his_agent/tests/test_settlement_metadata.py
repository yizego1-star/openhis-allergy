import copy
import json
import unittest
from datetime import datetime,timedelta
from unittest.mock import Mock,patch

from his_agent.contract_repairs import settlement_metadata
from his_agent.errors import AgentError,Uncertain
from his_agent.schema import Contracts,validate
from . import test_cash_recovery as cash_tests
from .fakes import CONTRACTS


class SettlementMetadataTests(unittest.TestCase):
    def test_native_required_fields_are_visible_and_defaults_validate(self):
        fixture=copy.deepcopy(CONTRACTS['outpatientCharge/confirmOutpatientChargeSettlement'])
        document={'openapi':'3.0.1','paths':{'/api/app/outpatientCharge/confirmOutpatientChargeSettlement':{'post':{'requestBody':{'content':{'application/json':{'schema':fixture['request_schema']}}}}}},'components':{'schemas':fixture['components']}}
        client=Mock();client.request.return_value=document
        schema=Contracts(client).get('SYNTHETIC','outpatientCharge/confirmOutpatientChargeSettlement')
        body={'paymentDraftId':'8802','encounterId':'2001','chargeItemIds':['7101'],'paymentDetails':[{'amount':13.36,'payChannelCode':'CASH'}]}
        with self.assertRaises(AgentError):validate(body,schema['request_schema'],schema['components'])
        normalized=settlement_metadata('outpatientCharge.confirmOutpatientChargeSettlement',body)
        validate(normalized,schema['request_schema'],schema['components'])
        self.assertEqual(normalized['outcomeEnum'],'COMPLETED');self.assertNotIn('billDate',body)
        self.assertTrue(schema['contract_notes'])
        self.assertIn('billDate',schema['components']['ConfirmOutpatientChargeSettlementRequest']['required'])
        self.assertIn('outcomeEnum',schema['components']['ConfirmOutpatientChargeSettlementRequest']['required'])

    def test_supplied_dates_and_refund_contract_are_not_overwritten(self):
        body={'billDate':'2026-10-28 09:30:00','outcomeEnum':'COMPLETED'}
        self.assertEqual(settlement_metadata('outpatientCharge.confirmOutpatientChargeSettlement',body),body)
        refund={'encounterId':'2001','originalPaymentId':'8802','refundingChargeItemIds':['7101']}
        self.assertEqual(settlement_metadata('outpatientRefund.executeOutpatientBillRefundByPayment',refund),refund)
        with self.assertRaises(AgentError):settlement_metadata('outpatientCharge.confirmOutpatientChargeSettlement',{'billDate':'2026-10-28T09:30:00Z'})
        with self.assertRaises(AgentError):settlement_metadata('outpatientCharge.confirmOutpatientChargeSettlement',{'billDate':'2026-10-28'})


class SettlementRecoveryTests(unittest.TestCase):
    def setUp(self):
        cash_tests.CashRecoveryTests.setUp(self)
        self.native.data['encounter']['status_enum']='IN_PROGRESS'
        self.native.data['charges']=[{'id':'7101','encounter_id':'2001','status_enum':'PLANNED','total_price':13.36}]
        native=self.native.native;hospital=self.native.hospital
        def call(token,route,body=None,write=False):
            if route=='outpatientCharge/preSettleOutpatientCharges' and write:
                self.native.writes.append((route,copy.deepcopy(body)))
                self.native.payments=[{'id':'8802','encounter_id':'2001','display_amount':13.36,'status_enum':'DRAFT','charge_item_ids':'7101'}]
                self.receipts=[{'id':'9902','reconciliation_id':'8802','pay_enum':'CASHIER','result_enum':'DRAFT','amount':13.36}]
                return {'paymentDraftId':'8802','displayAmount':13.36}
            if route=='outpatientCharge/confirmOutpatientChargeSettlement' and write:
                self.payment_calls+=1;self.native.writes.append((route,copy.deepcopy(body)))
                if self.mode=='posted_timeout':
                    self.native.payments[0]['status_enum']='SUCCESS';self.native.data['charges'][0]['status_enum']='SETTLED'
                    self.receipts=[{'id':'9903','reconciliation_id':'8802','amount':13.36,'pay_enum':'CASH','result_enum':'COMPLETED'}]
                raise Uncertain()
            return native(token,route,body,write)
        def read(token,route,body=None,write=False):
            result=hospital(token,route,body,write)
            if route=='agent-test-state':result['clinical']={'charges':copy.deepcopy(self.native.data['charges'])}
            return result
        self.native.native=call;self.native.hospital=read
        self.scope['operations']+=['outpatientCharge.preSettleOutpatientCharges','outpatientCharge.confirmOutpatientChargeSettlement']
        self.scope['encounter_ids']=['2001'];self.scope['entity_ids']+=['7101']
        self.e.hospital.open(self.scope,list(self.ids.values()),self.sid)
        self.observed=self.e.hospital.read(self.sid,self.ids['information'],'patient.getPatient',{'value':'1001'})
        p=self.e.hospital.prepare(self.sid,self.ids['cashier'],'outpatientCharge.preSettleOutpatientCharges',{'encounterId':'2001','chargeItemIds':['7101'],'contractId':'801'},[self.observed['observation_id']],'生成原生模拟费用草稿','settlement-pre-settle-001')
        self.e.hospital.commit(p['id'])

    def tearDown(self):cash_tests.CashRecoveryTests.tearDown(self)

    def prepare(self):
        return self.e.hospital.prepare(self.sid,self.ids['cashier'],'outpatientCharge.confirmOutpatientChargeSettlement',
            {'encounterId':'2001','chargeItemIds':['7101'],'paymentDraftId':'8802','paymentDetails':[{'amount':13.36,'payChannelCode':'CASH'}]},
            [self.observed['observation_id']],'确认本题原生费用','settlement-confirm-once-001')

    def test_repeated_prepare_keeps_same_timestamp_and_request(self):
        first=self.prepare()
        class Later(datetime):
            @classmethod
            def now(cls,tz=None):return datetime.now(tz)+timedelta(minutes=2)
        with patch('his_agent.contract_repairs.datetime',Later):second=self.prepare()
        self.assertEqual(first['id'],second['id'])
        self.assertEqual(first['body']['payload']['billDate'],second['body']['payload']['billDate'])
        self.assertEqual(first['body']['payload']['outcomeEnum'],'COMPLETED')
        self.assertEqual(self.payment_calls,0)

    def test_legacy_missing_metadata_is_resolved_without_treating_placeholder_as_cash(self):
        prepared=self.prepare();body=prepared['body'];body['payload'].pop('billDate');body['payload'].pop('outcomeEnum')
        failure={'code':'OUTCOME_UNKNOWN','upstream_error':{'http_status':400,'native_error_code':'PAYMENT_RECONCILIATION_001','native_message':'EX-OPC-401: 结算时间不能为空'}}
        self.e.store.db.execute("UPDATE operation SET state='UNKNOWN',body=?,result=? WHERE id=?",(json.dumps(body),json.dumps(failure),prepared['id']))
        self.e.store.db.execute("UPDATE scenario SET mode='pending' WHERE id=?",(self.sid,))
        result=self.e.hospital.reconcile(prepared['id'])
        self.assertEqual(result['operation']['state'],'RECONCILED_NOT_APPLIED')
        self.assertEqual(result['native_verification']['receipt_count'],0)
        self.assertEqual(result['native_verification']['draft_detail_count'],1)
        self.assertEqual(self.e.hospital.get(self.sid)['mode'],'full')
        self.assertEqual(self.payment_calls,0)

    def test_cash_receipt_resolves_lost_response_without_second_confirmation(self):
        self.mode='posted_timeout';p=self.prepare();result=self.e.hospital.commit(p['id'])
        self.assertEqual(result['state'],'RECONCILED_DONE')
        self.assertEqual(result['result']['native_verification']['receipt_count'],1)
        self.e.hospital.commit(p['id']);self.assertEqual(self.payment_calls,1)

    def test_unanswered_timeout_with_draft_placeholder_stays_unknown(self):
        p=self.prepare()
        with self.assertRaises(Uncertain):self.e.hospital.commit(p['id'])
        self.assertEqual(self.e.store.operation(p['id'])['state'],'UNKNOWN')
        result=self.e.hospital.reconcile(p['id'])
        self.assertEqual(result['native_verification']['outcome'],'unknown')
        self.assertEqual(self.payment_calls,1)
