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
assert first[0]['Config']['Labels'][u.PROJ]=='ppeip-school-3373'
assert u.PANEL=='school-3373' and u.AGENT=='school-3373-update'
assert first[2] in ('18001:8000','0.0.0.0:18001:8000')
try:
    u.verify_pair(u.inspect('ppe-panel'))
except u.Failure:
    pass
else:
    raise AssertionError('Updater accepted a different project')
assert u.health(first[0]['Id'],20)=='0.0.1'
assert u.docker('image','inspect','--format','{{.Id}}','ppe-ci-step:1')==first[0]['Image']
marker = u.DATA / 'test-marker'
marker.write_text('before')
original=u.SPEC.read_bytes()
print('Testing rollback on a version mismatch',flush=True)
try:
    u.deploy(first,'0.0.1','0.0.0',image,print)
except u.Failure:
    if u.TX.exists() or not list(u.BACKUPS.glob('*/failed-*')):
        raise
else:
    raise RuntimeError('Rollback not triggered')
assert u.SPEC.read_bytes()==original and u.find_id(u.PANEL)==first[0]['Id']
assert marker.read_text()=='before'
print('Testing two sequential container switches', flush=True)
from unittest.mock import patch

# Local test tags instead of the registry. Keep real label and health checks,
# Docker operations, data backups, container IDs and Compose persistence.
steps = [dict(target='0.0.2',image='ppe-ci-step:2'), dict(target=version,image=image)]
plan = dict(repo=u.REPO, current='0.0.1', target=version, image=image,
            newer=True, steps=steps, token='test')
real_docker = u.docker
pulls = []


def local_docker(*args, **kwargs):
    if args[0] == 'pull':
        pulls.append(args[1])
        return ''
    return real_docker(*args, **kwargs)


with patch.object(u.release, 'latest', return_value=plan), patch.object(u, 'docker', local_docker):
    stamp = u.install(plan, print)
assert pulls == ['ppe-ci-step:2', image]
assert (u.BACKUPS/stamp/'data/test-marker').read_text()=='before'
assert 'ppe-ci-step:2' in (u.BACKUPS/stamp/'panel.yml').read_text()
assert u.find_id(u.PANEL)!=first[0]['Id'] and u.health(u.PANEL)==version
assert marker.read_text()=='before' and not u.TX.exists()
assert u.settings()[0]['Config']['Image']==image
u.docker('restart','-t','20',u.PANEL)
assert u.health(u.PANEL,25)==version and marker.read_text()=='before'
print('Container switch and rollback OK',flush=True)
