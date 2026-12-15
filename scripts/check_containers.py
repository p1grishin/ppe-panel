"""CI only, executed in a throwaway Compose project on an isolated runner."""
import sys
import time
import json

import update as u

# Compose on Windows and --volumes-from in the Linux VM report the
# same directory in two different forms. Check both directions.
host = r'C:\Users\test\Downloads\PPE-IP-2.1.0-install\data'
vm = '/run/desktop/mnt/host/c/Users/test/Downloads/PPE-IP-2.1.0-install/data'
assert u.same_source(host, vm) and u.same_source(vm, host)
assert u.same_source('d:/ППЭ 1/data', '/run/desktop/mnt/host/d/ППЭ 1/data')
assert u.same_source('/srv/ppe/data', '/srv/ppe/data')
assert not u.same_source('/srv/PPE/data', '/srv/ppe/data')
for other in (vm.replace('/c/', '/d/'), vm + '-other', vm.replace('test/', 'other/'),
              vm.replace('test/', '../test/'), vm.replace('/run/desktop/mnt/host/', '/mnt/')):
    assert not u.same_source(host, other)
mount = dict(Destination='/app/data', Source=host, Type='bind', RW=True)
original_mount = {'Mounts': [mount]}
u.check_inherited_mount(original_mount, {'Mounts': [dict(mount, Source=vm)]})
for mounts in ([], [mount, mount], [dict(mount, Type='volume')], [dict(mount, RW=False)],
               [dict(mount, Source=vm + '2')], [dict(mount, Destination='/other')]):
    try:
        u.check_inherited_mount(original_mount, {'Mounts': mounts})
    except u.Failure:
        continue
    raise AssertionError('Unsafe mount was accepted')
print('Docker Desktop path checks OK', flush=True)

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
