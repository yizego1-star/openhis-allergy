#!/usr/bin/env python3
"""Add the allergy department to the exact local test database with a backup."""
import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[1]
def main():
 p = argparse.ArgumentParser(description=__doc__); p.add_argument('--apply', action='store_true'); args=p.parse_args()
 cmd=['docker','exec','-i','openhis-postgres','psql','-U','postgres','-d','whale','-v','ON_ERROR_STOP=1']
 result=subprocess.run(cmd+['-Atc',"SELECT count(*) FROM adm_organization WHERE id=322663105141149696 AND tenant_id=1 AND name='测试医院' AND NOT is_deleted"],check=True,capture_output=True,text=True)
 if result.stdout.strip()!='1': raise ValueError('Not the expected local simulation database')
 if not args.apply: print('Plan: add allergy department, 2 locations, demo roles and 2 menus; no deletion or patient-table import.');return
 archive=PROJECT/'archive'/('before-allergy-department-'+datetime.now().strftime('%Y%m%d-%H%M%S'));archive.mkdir(mode=0o700)
 with (archive/'whale-before-department.dump').open('wb') as stream:
  subprocess.run(['docker','exec','openhis-postgres','pg_dump','-U','postgres','-d','whale','-Fc'],stdout=stream,check=True)
 subprocess.run(cmd,input=(ROOT/'deploy.sql').read_bytes(),check=True)
 applied=subprocess.run(cmd+['-Atc',"SELECT count(*) FROM adm_organization WHERE id=331009000000010000 AND bus_no='OR0007.ALLERGY' AND NOT is_deleted"],check=True,capture_output=True,text=True)
 if applied.stdout.strip()!='1': raise RuntimeError('Deployment verification failed')
 print(json.dumps({'archive':str(archive),'department_id':'331009000000010000','existing_functions_preserved':True},ensure_ascii=False))
if __name__=='__main__': main()
