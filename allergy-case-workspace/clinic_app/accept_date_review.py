"""Read-only acceptance: applicability, exact sources, queues and immutable files."""
import argparse
import copy
import json
from collections import Counter
from pathlib import Path

from review_app.core import ReviewStore
from review_app.date_review import date_projection, date_review_state
from review_app.record_dates import record_date_queue
from clinic_app.accept_timeline import fingerprints
from clinic_app.timeline import historical_events


def run(workspace):
    before=fingerprints(workspace);store=ReviewStore(workspace);results=[]
    for root in sorted(store.patients.iterdir()):
        if not root.is_dir() or not root.name.startswith('case-'):continue
        state=store.latest_publication(root.name)
        if not state:continue
        snapshot=store.published_case(root.name,state['version']);original=copy.deepcopy(snapshot)
        events=historical_events(snapshot);queue=record_date_queue(store,root.name,state['version'])
        view=date_projection(snapshot['clinical_records']);by_id={r['record_id']:r for r in view}
        refs={ref['record_id'] for e in events for ref in e['evidence']}
        assert refs==set(by_id),'Date classification dropped source evidence'
        assert snapshot==original,'Read classification mutated source'
        assert date_projection(view)==view,'Date classification not repeatable'
        for r in view:
            raw=next(row for row in snapshot['clinical_records'] if row['record_id']==r['record_id'])
            assert {k:v for k,v in r.items() if k not in ('history_date_context','history_date_review')}==raw
        if state['status']=='active':
            assert queue['missing_count']==len(queue['items'])
            for item in queue['items']:
                source=item['source'];record=by_id[source['record_id']]
                review=date_review_state(record,source['row']) if source.get('row') else record['history_date_review']
                assert review['state']=='needs_review','Resolved/nonclinical date requeued'
                assert source['document_id']==record['source_refs'][0]['document_id']
        result={'case_id':root.name,'version':state['version'],'source_records':len(by_id),
                'event_date_states':dict(Counter(e['date_review']['state'] for e in events)),
                'pending_date_targets':queue['missing_count'],
                'associated_date_records':sum(bool(r.get('history_date_context')) for r in view)}
        results.append(result)
    assert before==fingerprints(workspace),'Business data changed during read-only acceptance'
    return {'checks':'passed','cases':results,'originals_publications_and_business_data_unchanged':True}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,default=Path('allergy-case-workspace'))
    parser.add_argument('--output',type=Path);args=parser.parse_args();result=run(args.workspace)
    if args.output:args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))
