"""Administrator-initiated checks. Docker access stays outside the server."""
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from fastapi import Depends
from starlette.concurrency import run_in_threadpool

from . import VERSION
from .instruction_names import MANAGED, target_names
from .db import DomainError
from . import release as gh

PREFIX = '/api/admin/updates'
SOURCE = 'github_source'


def default_repo():
    value = os.getenv('PPE_UPDATE_REPOSITORY', '').strip() or os.getenv('PPE_BUILD_REPO', '').strip() or 'p1grishin/ppe-panel'
    try:
        return gh.repository(value)
    except gh.UpdateError:
        return ''


def source(db, cx):
    return db.get_setting(cx, SOURCE, '') or default_repo()


def maintenance(db, repo):
    folder = db.data_dir / '.maintenance'
    try:
        info = json.loads((folder / 'status.json').read_text('utf8'))
        age = time.time() - info['time']
        if not -5 <= age <= 3600:
            return {}
        if info['repo'] != repo:
            return {'state':'different_source','message':'Для установки приложения выберите доверенный репозиторий '+info['repo']+'.'}
        if info['state'] == 'ready':
            if age > 15:
                return {}
            if (folder / 'job.json').exists():
                return {'state': 'pending'}
        return info
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def catalog(repo):
    # All objects belong to one commit, even if main changes during a download.
    sha = gh.read_json(f'https://api.github.com/repos/{repo}/commits/main', 8*1024**2).get('sha')
    if not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{40}', sha):
        raise gh.UpdateError('Не удалось определить версию каталога.')
    root = f'https://raw.githubusercontent.com/{repo}/{sha}/instructions/'
    data = gh.read_json(root + 'catalog.json')
    files = data.get('files')
    if data.get('schema') != 1 or not isinstance(files, dict) or len(files) > 500:
        raise gh.UpdateError('Формат каталога аудиоинструкций не поддерживается.')
    for key, item in files.items():
        if (not re.fullmatch('[a-z0-9_]{3,100}', key) or not isinstance(item, dict)
                or type(item.get('size')) is not int or not 3 < item['size'] < 100*1024**2
                or not re.fullmatch('[0-9a-f]{64}', str(item.get('sha256', '')))):
            raise gh.UpdateError('Проверьте имена файлов, размеры и контрольные суммы в каталоге.')
    if sum(o['size'] for o in files.values()) > 512*1024**2:
        raise gh.UpdateError('Каталог больше 512 МиБ.')
    return root, files


def audio_plan(db, repo, files):
    changes, skipped, objects = [], [], {}
    with db.read() as cx:
        managed = db.get_setting(cx, MANAGED, {})
        known = dict(cx.execute("SELECT name,sha256 FROM media WHERE category='instructions'"))
        rev = db.get_setting(cx, 'revision', 1)
        rows = cx.execute('SELECT * FROM subjects ORDER BY rowid').fetchall()
        targets = target_names(rows, files, managed, known)
        for row in rows:
            key = row['preset_key'] if row['preset_key'] in files else row['audio_group']
            if not row['preset_key'] or key not in files:
                continue
            item = files[key]
            name, sid = row['audio_file'], row['id']
            previous = managed.get(sid)
            if name and (not previous or previous != [name, known.get(name)]):
                skipped.append(row['full_name'])
                continue
            digest = item['sha256']
            path = db.data_dir / 'media/instructions/objects' / (digest + '.mp3')
            if name and known.get(name) == digest and path.is_file() and path.stat().st_size == item['size']:
                continue
            target = targets[key]
            changes.append(dict(id=sid, title=row['full_name'], key=key, name=target,
                                kind='replace' if name else 'add', sha=digest))
            objects.setdefault(digest, dict(key=key, size=item['size']))
    fingerprint = hashlib.sha256(json.dumps([repo, rev, changes, objects], sort_keys=True).encode()).hexdigest()
    return dict(changes=changes, skipped=skipped, count=len(objects), size=sum(i['size'] for i in objects.values()),
                token=fingerprint), objects, rev


def audio_update(db, repo, token=None):
    root, files = catalog(repo)
    plan, objects, revision = audio_plan(db, repo, files)
    if token is None:
        return plan
    if not objects or token != plan['token']:
        raise DomainError('Каталог или назначения изменились. Повторите проверку.', 409)
    dest = db.data_dir / 'media/instructions/objects'
    dest.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as temp:
        for digest, item in objects.items():
            path = Path(temp) / digest
            with path.open('wb') as fh:
                gh.fetch(root + item['key'] + '.mp3', item['size'], fh)
            with path.open('rb') as fh:
                start = fh.read(3)
                fh.seek(0)
                if (path.stat().st_size != item['size'] or hashlib.file_digest(fh, 'sha256').hexdigest() != digest
                        or not (start == b'ID3' or (len(start) == 3 and start[0] == 255 and start[1] >= 224))):
                    raise gh.UpdateError('Проверка MP3 не пройдена. Назначения сохранены без изменений.')
        with db.write() as cx:
            db.check_revision(cx, revision)
            if source(db, cx) != repo:
                raise DomainError('Источник изменился. Повторите проверку.', 409)
            for digest in objects:
                os.replace(Path(temp) / digest, dest / (digest + '.mp3'))
            managed = db.get_setting(cx, MANAGED, {})
            for row in plan['changes']:
                sid, name, digest = row['id'], row['name'], row['sha']
                cx.execute("INSERT INTO media VALUES ('instructions',?,?,?,'audio/mpeg') "
                           "ON CONFLICT(category,name) DO UPDATE SET sha256=excluded.sha256, "
                           "size=excluded.size,mime=excluded.mime",
                           (name, digest, objects[digest]['size']))
                cx.execute('UPDATE subjects SET audio_file=? WHERE id=?', (name, sid))
                managed[sid] = [name, digest]
            db.set_setting(cx, MANAGED, managed)
            return dict(revision=db.bump(cx), count=len(objects), subjects=len(plan['changes']))


def register_updates(app, db, admin, changed):
    lock = threading.Lock()
    history = gh.changelog()

    def status():
        with db.read() as cx:
            repo = source(db, cx)
        info = maintenance(db, repo)
        return dict(ok=True, version=VERSION, repo=repo, default=default_repo(),
                    notes=history.get(VERSION, ''), history={v: history[v] for v in list(history)[1:11]},
                    sequential=info.get('protocol') == 2,
                    state=info.get('state', ''), message=info.get('message', ''))

    @app.get(PREFIX)
    def get_status(user=Depends(admin)):
        return status()

    def perform(action, payload):
        if not lock.acquire(False):
            raise DomainError('Уже выполняется операция обновления.', 409)
        try:
            here = status()
            repo = here['repo']
            if here['state'] in ('pending', 'installing'):
                raise DomainError('Идёт установка. Дождитесь завершения.', 409)
            if action == 'source':
                new = '' if payload.get('reset') is True else gh.repository(payload.get('repo'))
                with db.write() as cx:
                    db.set_setting(cx, SOURCE, new)
                return status()
            if not repo or repo != payload.get('repo'):
                raise DomainError('Сохраните адрес GitHub и повторите проверку.', 409)
            if action == 'check':
                result = gh.latest(repo, VERSION)
                for step in result['steps']:
                    if not step['notes']:
                        step['notes'] = history.get(step['target'], '')
                return {**here, **result}
            if action == 'install':
                info = maintenance(db, repo)
                if info.get('state') != 'ready':
                    raise DomainError(info.get('message') or 'Служба обновления недоступна. Проверьте контейнер ppe-updater.', 409)
                result = gh.latest(repo, VERSION)
                if len(result['steps']) > 1 and info.get('protocol') != 2:
                    raise DomainError('Для установки по порядку сначала обновите ppe-updater до 2.1.5 или новее.', 409)
                if (payload.get('token') != result['token'] or not result['newer'] or result['image'] != payload.get('image')
                        or result['target'] != payload.get('target') or payload.get('confirm') is not True):
                    raise DomainError('Релиз изменился. Повторите проверку и подтвердите установку.', 409)
                folder = db.data_dir / '.maintenance'
                if maintenance(db, repo).get('nonce') != info['nonce']:
                    raise DomainError('Служба обновления перезапустилась. Повторите проверку.', 409)
                job = {key: result[key] for key in ('repo', 'current', 'target', 'image', 'token')}
                job.update(nonce=info['nonce'], time=time.time())
                with tempfile.NamedTemporaryFile(mode='w', dir=folder, delete=False) as tmp:
                    json.dump(job, tmp)
                os.replace(tmp.name, folder / 'job.json')
                return dict(ok=True, state='pending')
            if action == 'audio':
                return dict(ok=True, **audio_update(db, repo))
            if action == 'apply-audio' and isinstance(payload.get('token'), str):
                return dict(ok=True, **audio_update(db, repo, payload['token']))
            raise DomainError('Неизвестное действие.', 400)
        except gh.UpdateError as exc:
            raise DomainError(str(exc), 502 if action != 'source' else 422) from exc
        except OSError as exc:
            raise DomainError('Проверьте доступ к папке data и свободное место на диске.', 500) from exc
        finally:
            lock.release()

    @app.post(PREFIX + '/{action}')
    async def operation(action: str, payload: dict, user=Depends(admin)):
        result = await run_in_threadpool(perform, action, payload)
        if 'revision' in result:
            await changed(result['revision'], 'media')
        return result
