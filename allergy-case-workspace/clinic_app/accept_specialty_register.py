"""Read-only acceptance for live specialty projections; never publishes a case."""
import argparse
import json
from pathlib import Path

from clinic_app.accept_timeline import fingerprints
from clinic_app.native import NativeBridge
from clinic_app.specialty_register import SpecialtyRegisterService, build_register
from review_app.core import ReviewStore


def run(workspace):
    before=fingerprints(workspace)
    store=ReviewStore(workspace);service=SpecialtyRegisterService(NativeBridge(store))
    source=service.load();reports={}
    for mode in ('ait','followup'):
        initial=build_register(source,mode=mode,page_size=8)
        groups=[]
        for page in range(1,initial['pages']+1):
            result=build_register(source,mode=mode,page=page,page_size=8)
            groups.extend(result['groups'])
        assert initial['page_unit']=='patient'
        assert len(groups)==initial['total_patients']
        assert len({g['patient']['id'] for g in groups})==len(groups),'Patient split across pages'
        dates=[day for g in groups for day in g['timeline']]
        assert len(dates)==initial['total_groups']
        assert len({day['id'] for day in dates})==len(dates),'Duplicate timeline dates'
        events=[e for day in dates for e in day['events']]
        assert len(events)==initial['total_events']
        for group in groups:
            assert sum(len(day['events']) for day in group['timeline'])==group['total_events']
            assert sum(group['counts'].values())==group['total_events']
            assert all(e['patient']['id']==group['patient']['id'] for day in group['timeline'] for e in day['events'])
        for item in events:
            if item['origin']=='historical':
                assert all(e.get('version') and e.get('record_id') for e in item['evidence'])
                assert item['status']=='HISTORICAL'
            assert 'task_id' not in item
        reports[mode]={'patient_count':initial['total_patients'],'date_groups':initial['total_groups'],'events':initial['total_events'],
                       'sources':initial['counts'],'patients':sorted({g['patient']['name'] for g in groups})}
    after=fingerprints(workspace)
    assert before==after,'Business/source change during read-only acceptance'
    return {'checks':'passed','read_only':True,'views':reports,
            'current_publications':[{'case_id':p['case_id'],'version':p['version']} for p in store.published_list()],
            'business_tables_and_source_files_unchanged':True}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,default=Path('allergy-case-workspace'))
    parser.add_argument('--output',type=Path);args=parser.parse_args();result=run(args.workspace)
    if args.output:args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))
