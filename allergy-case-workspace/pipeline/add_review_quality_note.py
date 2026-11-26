#!/usr/bin/env python3
"""Add a precise source-quality reminder, not a clinical correction.

Default is a dry run. --apply backs up the queue and DB, retains completed-page
history, and reopens only the affected page. Stop the review server first.
"""
import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

WORKSPACE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(WORKSPACE/'review_app'))
from core import ReviewStore

def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--case',required=True);p.add_argument('--page',required=True)
 p.add_argument('--record',required=True);p.add_argument('--field',required=True)
 p.add_argument('--row',type=int,required=True,help='Zero-based source table row')
 p.add_argument('--reason',required=True);p.add_argument('--apply',action='store_true')
 args=p.parse_args();store=ReviewStore(WORKSPACE);store.check_fixed_source(args.case)
 data=store.source(args.case)
 record=next((r for r in data['his_candidate.json']['clinical_records'] if r['record_id']==args.record),None)
 if not record or not any(ref['page_id']==args.page for ref in record['source_refs']): raise ValueError('Record does not belong to this page')
 rows=record['data'].get('rows',[])
 if args.row<0 or args.row>=len(rows) or args.field not in rows[args.row]: raise ValueError('Invalid row or field')
 queue=data['his_review_queue.json']
 note={'page_id':args.page,'related_record_id':args.record,'target_field':args.field,'table_row_index':args.row,
  'focus':args.field,'reason':args.reason,'review_required':True,'origin':'local_pdf_visual_spot_check'}
 if note in queue.get('manual_quality_flags',[]): print('Already recorded; no change');return
 print(json.dumps(note,ensure_ascii=False))
 if not args.apply:return
 archive=WORKSPACE.parent/'archive'/('before-quality-note-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
 archive.mkdir(mode=0o700)
 target=store.case_root(args.case)/'his_review_queue.json';shutil.copy2(target,archive/target.name)
 with store.connect() as db,sqlite3.connect(archive/'review.sqlite3') as backup:db.backup(backup)
 queue.setdefault('manual_quality_flags',[]).append(note)
 target.write_text(json.dumps(queue,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
 with store.connect() as db:
  db.execute('BEGIN IMMEDIATE')
  db.execute('CREATE TABLE IF NOT EXISTS archived_task_revision AS SELECT *, CAST(NULL AS TEXT) AS archive_tag FROM task_revision WHERE 0')
  task='page:'+args.page
  db.execute('INSERT INTO archived_task_revision SELECT *, ? FROM task_revision WHERE case_id=? AND task_id=?',(archive.name,args.case,task))
  db.execute('DELETE FROM task_revision WHERE case_id=? AND task_id=?',(args.case,task))
  db.execute('UPDATE case_source SET source_sha256=?,fixed_at=? WHERE case_id=?',(store.source_digest(args.case),archive.name,args.case))
  state=store.publication_state(args.case,db)
  if state and state['status']=='active':db.execute('INSERT INTO publication_event(case_id,action,version,reviewer,created_at) VALUES(?,?,?,?,?)',(args.case,'source_update',state['version'],'输入质控提醒（非临床签核）',datetime.now().isoformat()))
 print('Applied; backup: '+str(archive))

if __name__=='__main__':main()
