"""Build the small end-user install package, without Git history or media."""
import sys
from pathlib import Path
import zipfile

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
from ppe import VERSION
from update import change_image
from ppe.release import repository, version

version(VERSION)
repo = repository(sys.argv[1])
digest = sys.argv[2]
import re
if not re.fullmatch('sha256:[a-f0-9]{64}', digest):
    raise ValueError('Invalid digest')
compose = change_image((base/'docker-compose.yml').read_bytes(), f'ghcr.io/{repo}@{digest}')
with zipfile.ZipFile(f'PPE-IP-{VERSION}-install.zip', 'w', zipfile.ZIP_DEFLATED) as z:
    z.writestr('docker-compose.yml', compose)
    for name in ['.env.example','update.py','ppe/__init__.py','ppe/release.py']:
        z.write(base/name, name)
