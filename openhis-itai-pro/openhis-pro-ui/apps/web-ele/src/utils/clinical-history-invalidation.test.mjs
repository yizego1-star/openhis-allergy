import assert from 'node:assert/strict';
import test from 'node:test';
import {isClinicalHistoryMutation,notifyClinicalHistoryMutation,announceClinicalHistoryChange,relayClinicalHistoryChange,CLINICAL_HISTORY_CHANGED,CLINICAL_HISTORY_SIGNAL,CLINICAL_ENCOUNTERS_CHANGED} from './clinical-history-invalidation.ts';
test('execution undo and restore refresh history and queues; previews stay read-only',()=>{
 const target=new EventTarget();let queues=0,history=0;
 target.addEventListener(CLINICAL_ENCOUNTERS_CHANGED,()=>queues++);target.addEventListener(CLINICAL_HISTORY_CHANGED,()=>history++);
 for(const route of ['/allergy-review-api/hospital/agent-execution-logs/task/delete-preview','/allergy-review-api/hospital/agent-execution-logs/recycle-bin/batch/restore-preview']){
  notifyClinicalHistoryMutation(route,'POST',true,target);
 }
 assert.equal(queues,0);assert.equal(history,0);
 for(const route of ['/allergy-review-api/hospital/agent-execution-logs/task/delete','/allergy-review-api/hospital/agent-execution-logs/recycle-bin/batch/restore']){
  notifyClinicalHistoryMutation(route,'POST',false,target);notifyClinicalHistoryMutation(route,'POST',true,target);
 }
 assert.equal(queues,2);assert.equal(history,2);
});
test('successful clinical writes invalidate history without treating POST queries as writes',()=>{
 for(const path of ['/document/save','/document/create','/document/delete','/doctorStationEncounterManage/startOutpatientReception',
  '/doctorStationAdviceManage/signDoctorStationAdviceBatch','/allergy-review-api/hospital/specialty-note',
  '/allergy-review-api/cases/new-case/publish','/allergy-review-api/cases/new-case/withdraw',
  '/allergy-review-api/cases/new-case/restore-publication','/allergy-review-api/cases/new-case/correct-record/r1',
  '/allergy-review-api/cases/new-case/record-date/r1']){
  assert.equal(isClinicalHistoryMutation(path,'post'),true,path);
 }
 for(const path of ['/document/getContent','/document/getList','/doctorStationEncounterManage/pageOutpatientInfoForDoctorStation',
  '/doctorStationAdviceManage/listDoctorStationAdvice','/allergy-review-api/clinic/session','/allergy-review-api/hospital/activities',
  '/allergy-review-api/cases/new-case/preview','/allergy-review-api/cases/new-case/date-review-queue','/print/pdf']){
  assert.equal(isClinicalHistoryMutation(path,'POST'),false,path);
 }
 assert.equal(isClinicalHistoryMutation('/document/save','GET'),false);
 assert.equal(isClinicalHistoryMutation('http://[','POST'),false);
 const target=new EventTarget();let signals=0;target.addEventListener(CLINICAL_HISTORY_CHANGED,()=>signals++);
 notifyClinicalHistoryMutation('/document/save','POST',false,target);
 notifyClinicalHistoryMutation('/document/getList','POST',true,target);
 assert.equal(signals,0);
 notifyClinicalHistoryMutation('/document/save','POST',true,target);assert.equal(signals,1);
});
test('archiving refreshes native department queues with no patient IDs in the cross-tab signal',()=>{
 const source=new EventTarget(),destination=new EventTarget();let local=0,remote=0;let signal;
 source.localStorage={setItem:(key,newValue)=>{signal={key,newValue};}};
 source.addEventListener(CLINICAL_ENCOUNTERS_CHANGED,()=>local++);
 destination.addEventListener(CLINICAL_ENCOUNTERS_CHANGED,()=>remote++);
 notifyClinicalHistoryMutation('/allergy-review-api/hospital/archive-encounter','POST',false,source);assert.equal(local,0);
 notifyClinicalHistoryMutation('/allergy-review-api/hospital/archive-encounter','POST',true,source);assert.equal(local,1);
 assert.match(signal.newValue,/^encounter:[\d.]+-[\d.]+$/);
 relayClinicalHistoryChange(signal,destination);assert.equal(remote,1);
 notifyClinicalHistoryMutation('/document/save','POST',true,source);assert.equal(local,1);
});
test('cross-tab invalidation transmits only an opaque revision signal and does not loop',()=>{
 const source=new EventTarget(),destination=new EventTarget();let local=0,remote=0;const written=[];
 source.addEventListener(CLINICAL_HISTORY_CHANGED,()=>local++);
 destination.addEventListener(CLINICAL_HISTORY_CHANGED,()=>remote++);
 source.localStorage={setItem:(key,value)=>written.push({key,newValue:value})};
 announceClinicalHistoryChange(source);assert.equal(local,1);assert.equal(written.length,1);
 assert.equal(written[0].key,CLINICAL_HISTORY_SIGNAL);assert.match(written[0].newValue,/^[\d.]+-[\d.]+$/);
 relayClinicalHistoryChange(written[0],destination);assert.equal(remote,1);assert.equal(written.length,1);
 relayClinicalHistoryChange({key:'unrelated',newValue:'x'},destination);
 relayClinicalHistoryChange({key:CLINICAL_HISTORY_SIGNAL,newValue:null},destination);assert.equal(remote,1);
 Object.defineProperty(source,'localStorage',{get(){throw new Error('blocked');}});
 announceClinicalHistoryChange(source);assert.equal(local,2);
});
