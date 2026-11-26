"""Read-only date-order acceptance across published versions and patient history."""
import argparse
import copy
import json
from collections import Counter
from pathlib import Path

from review_app.core import ReviewStore
from review_app.clinical_time import chronological_snapshot, source_sort_key, time_sort_key
from clinic_app.accept_timeline import fingerprints
from clinic_app.native import NativeBridge
from clinic_app.timeline import HOSPITAL_ID, TimelineService, build_timeline


def run(workspace):
    before=fingerprints(workspace)
    review=ReviewStore(workspace);service=TimelineService(NativeBridge(review))
    actor={'tenant_id':'1','hospital_id':HOSPITAL_ID,'is_admin':True}
    cases=[];versions=0
    for listed in service.patients(actor)['patients']:
        patient,snapshot,bundle,withdrawn=service.load(listed['id'])
        if not snapshot:continue
        for version in review.publication_versions(snapshot['case_id']):
            raw=review.published_case(snapshot['case_id'],version['version']);original=copy.deepcopy(raw)
            view=chronological_snapshot(raw);rows=view['clinical_records']
            keys=[time_sort_key(r['history_time'],source_sort_key(r)) for r in rows]
            assert keys==sorted(keys),'Published date order mismatch'
            assert raw==original,'Read projection modified snapshot'
            by_id={r['record_id']:r for r in raw['clinical_records']}
            assert len(rows)==len(by_id)
            for r in rows:
                assert {k:v for k,v in r.items() if not k.startswith('history_time') and k not in ('history_date_context','history_date_review')}==by_id[r['record_id']], 'Source values changed'
            versions+=1
        result=build_timeline(patient,snapshot,bundle,export=True)
        group_keys=[time_sort_key(g['date'],g['id']) for g in result['groups']]
        assert group_keys==sorted(group_keys),'Patient day groups out of order'
        events=[]
        for group in result['groups']:
            keys=[time_sort_key(e['clinical_time'],source_sort_key(e)) for e in group['events']]
            assert keys==sorted(keys),'Patient events out of order'
            events.extend(group['events'])
        refs={s['record_id'] for e in events for s in e['evidence'] if s.get('record_id')}
        assert refs=={r['record_id'] for r in snapshot['clinical_records']},'Source coverage gap'
        cases.append({'case_id':snapshot['case_id'],'version':snapshot['publication']['version'],
                      'source_records':len(refs),'events':len(events),
                      'precision':dict(Counter(e['time_precision'] for e in events))})
    assert before==fingerprints(workspace),'Business/source data changed or concurrent write occurred'
    return {'checks':'passed','published_versions_checked':versions,'cases':cases,
            'business_and_source_fingerprints_unchanged':True}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,default=Path('allergy-case-workspace'))
    parser.add_argument('--output',type=Path);args=parser.parse_args();result=run(args.workspace)
    if args.output:args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))
