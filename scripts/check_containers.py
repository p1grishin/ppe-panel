"""CI only, executed in a throwaway Compose project on an isolated runner."""
import sys
import time
import json

import update as u

image, version = sys.argv[1:]
for _ in range(50):
    if u.STATUS.exists() and json.loads(u.STATUS.read_text())['state']=='ready':
        break
    time.sleep(2)
else:
    raise RuntimeError('Update service did not start')
first = u.settings()
assert first[0]['Config']['Labels'][u.PROJ]=='ppe-ci'
assert u.health(first[0]['Id'],20)==version
assert u.docker('image','inspect','--format','{{.Id}}',image)==first[0]['Image']
marker = u.DATA / 'test-marker'
marker.write_text('before')
original=u.SPEC.read_bytes()
print('Testing rollback on a version mismatch',flush=True)
try:
    u.deploy(first,version,'0.0.0',image,print)
except u.Failure:
    if u.TX.exists() or not list(u.BACKUPS.glob('*/failed-*')):
        raise
else:
    raise RuntimeError('Rollback not triggered')
assert u.SPEC.read_bytes()==original and u.find_id(u.PANEL)==first[0]['Id']
assert marker.read_text()=='before'
print('Testing successful switch',flush=True)
stamp=u.deploy(u.settings(),version,version,image,print)
assert (u.BACKUPS/stamp/'data/test-marker').read_text()=='before'
assert u.find_id(u.PANEL)!=first[0]['Id'] and u.health(u.PANEL)==version
assert marker.read_text()=='before' and not u.TX.exists()
assert u.settings()[0]['Config']['Image']==image
u.docker('restart','-t','20',u.PANEL)
assert u.health(u.PANEL,25)==version and marker.read_text()=='before'
print('Container switch and rollback OK',flush=True)
