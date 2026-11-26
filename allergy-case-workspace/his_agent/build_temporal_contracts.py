"""Offline source manifest generation; does not connect to or modify HIS."""
import argparse
import hashlib
import json
import re
from pathlib import Path

def build(document,root):
    index={}
    for path in root.rglob('*.java'):
        if '/src/main/java/' in path.as_posix():index.setdefault(path.stem,[]).append(path)
    found={}
    for name,schema in document.get('components',{}).get('schemas',{}).items():
        paths=index.get(name,[])
        # SpringDoc short-name collisions require separate review, not guessing.
        if len(paths)!=1:continue
        path=paths[0];text=path.read_text()
        fields={n:t for t,n in re.findall(r'^\s*private\s+(?:final\s+)?(?:java\.time\.)?(LocalDateTime|OffsetDateTime|ZonedDateTime|Instant)\s+(\w+)\s*;',text,re.M)
                if n in schema.get('properties',{})}
        if fields:found[name]={'source':str(path.relative_to(root)),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'fields':fields}
    return found

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--openapi',type=Path,required=True);p.add_argument('--root',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();result=build(json.loads(a.openapi.read_text()),a.root)
    a.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({'schemas':len(result),'fields':sum(len(x['fields']) for x in result.values())}))
