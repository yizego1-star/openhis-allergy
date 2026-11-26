#!/usr/bin/env python3
"""Backup and install the additive local native-history bridge."""
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from identity import DOCKER

root=Path(__file__).resolve().parent
project=root.parents[1]
archive=project/'archive'/('before-native-integration-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
archive.mkdir(mode=0o700)
with (archive/'whale.dump').open('wb') as output:
 subprocess.run([DOCKER,'exec','openhis-postgres','pg_dump','-U','postgres','-d','whale','-Fc'],stdout=output,check=True)
runtime=root.parent/'.review-runtime'
if runtime.exists(): shutil.copytree(runtime,archive/'review-runtime')
subprocess.run([DOCKER,'exec','-i','openhis-postgres','psql','-X','-U','postgres','-d','whale','-v','ON_ERROR_STOP=1'],
 input=(root/'native.sql').read_bytes(),check=True)
print('Backup:',archive)
