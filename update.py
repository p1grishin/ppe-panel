"""Run on the Docker host for one short maintenance window. Python 3.11+."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from ppe.release import latest, repository, version

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / 'docker-compose.yml'
DATA = ROOT / 'data'
BOX = DATA / '.maintenance'
SERVICE = 'ppe-panel'
STATE = BOX / 'status.json'
JOB = BOX / 'job.json'


def run(*args, timeout=150):
    p = subprocess.run(['docker', *args], cwd=ROOT, stdout=subprocess.PIPE, check=True,
                       timeout=timeout, encoding='utf8', errors='replace')
    return p.stdout.strip()


def compose(*args):
    return run('compose', '-f', CONFIG.name, *args)


def health(attempts=1):
    for i in range(attempts):
        try:
            result = json.loads(compose('exec', '-T', SERVICE, 'python', '-c',
                "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3).read().decode())"))
            if result['ok'] and result['database'] == 'ready':
                version(result['version'])
                return result['version']
        except (subprocess.SubprocessError, ValueError, KeyError):
            pass
        if i + 1 < attempts:
            time.sleep(2)
    raise RuntimeError('Нет подтверждения готовности сервера и БД.')


def atomic(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(content)
    os.replace(f.name, path)


@contextmanager
def exclusive():
    with (ROOT / '.update.lock').open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def change_image(raw, image):
    text = raw.decode('utf-8')
    text, count = re.subn(r'(?m)^    image: [^\r\n]+', '    image: ' + image, text)
    if count != 1 or '      - ./data:/app/data' not in text:
        raise RuntimeError('Ожидается стандартный docker-compose.yml ППЭ ИП.')
    # An installed registry image must never be overwritten by a local --build.
    text = re.sub(r'(?m)^    build:\r?\n      context: \.\r?\n      dockerfile: Dockerfile\r?\n', '', text)
    if re.search(r'(?m)^    build:', text):
        raise RuntimeError('Нестандартная секция build. Проверьте Compose.')
    return text.encode('utf-8')


def restart(expected):
    compose('up', '-d', '--no-build', '--pull', 'never', '--force-recreate', '--no-deps', SERVICE)
    if health(35) != expected:
        raise RuntimeError('Запущена другая версия.')


def install(result):
    old, new, image = result['current'], result['target'], result['image']
    original = CONFIG.read_bytes()
    updated = change_image(original, image)
    if not (DATA / 'ppe.sqlite3').is_file() or DATA.is_symlink():
        raise RuntimeError('Проверьте расположение SQLite в ./data.')
    if compose('config', '--services') != SERVICE:
        raise RuntimeError('Поддерживается стандартный Compose с одним сервисом.')
    container = compose('ps', '-q', SERVICE)
    if not container or health() != old:
        raise RuntimeError('Исходный контейнер изменился.')
    old_id = run('inspect', '--format', '{{.Image}}', container)
    old_ref = compose('config', '--images')
    if run('image', 'inspect', '--format', '{{.Id}}', old_ref) != old_id:
        raise RuntimeError('Локальный образ для отката не совпадает с работающим.')
    print('Скачиваю', image, flush=True)
    run('pull', image, timeout=1200)
    label = run('image', 'inspect', '--format', '{{index .Config.Labels "org.opencontainers.image.version"}}', image)
    if label != new or CONFIG.read_bytes() != original or compose('ps', '-q', SERVICE) != container:
        raise RuntimeError('Версия образа или конфигурация сервера изменилась.')
    data_bytes = sum(p.stat().st_size for p in DATA.rglob('*') if p.is_file() and not p.is_symlink())
    if shutil.disk_usage(ROOT).free < 2 * data_bytes + 128 * 1024**2:
        raise RuntimeError('Недостаточно места для копии и отката. Освободите место до остановки сервера.')
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(3)
    backup = ROOT / 'backups' / stamp
    backup.mkdir(parents=True, mode=0o700)
    (backup / CONFIG.name).write_bytes(original)
    print('Копия:', backup, flush=True)
    phase = 'stopping'
    try:
        compose('stop', SERVICE)
        phase = 'copying'
        shutil.copytree(DATA, backup / 'data', symlinks=True, ignore=shutil.ignore_patterns('.maintenance'))
        atomic(CONFIG, updated)
        phase = 'starting'
        restart(new)
    except BaseException:
        print('Установка прервана. Возвращаю прежнюю версию.', flush=True)
        if phase == 'starting':
            compose('stop', SERVICE)
            shutil.copytree(backup / 'data', backup / 'restore', symlinks=True)
            DATA.rename(backup / 'failed-data')
            (backup / 'restore').rename(DATA)
            BOX.mkdir(exist_ok=True)
        atomic(CONFIG, original)
        restart(old)
        print('Прежняя версия снова работает.', flush=True)
        raise
    return stamp


def listen(repo, watch=False):
    if BOX.is_symlink() or DATA.is_symlink() or not (DATA / 'ppe.sqlite3').is_file():
        raise RuntimeError('Запустите приложение со стандартной папкой data.')
    old = health()
    BOX.mkdir(exist_ok=True)
    nonce = secrets.token_hex(24)
    JOB.unlink(missing_ok=True)
    STATE.unlink(missing_ok=True)

    def report(state, message=''):
        data = dict(repo=repo, nonce=nonce, time=time.time(), state=state, message=message)
        atomic(STATE, json.dumps(data).encode())

    mode = 'Ожидаю подтверждения администратора' if watch else 'Окно обслуживания открыто на 15 минут'
    print(f'{mode}. Источник {repo}. Версия {old}.', flush=True)
    print('В админке нажмите «Проверить обновление приложения». Для выхода нажмите Ctrl+C.', flush=True)
    deadline = time.monotonic() + 900
    try:
        while watch or time.monotonic() < deadline:
            if not STATE.exists() or time.time() - STATE.stat().st_mtime > 6:
                report('ready')
            if JOB.is_file() and not JOB.is_symlink():
                with JOB.open('rb') as stream:
                    job = json.loads(stream.read(4096))
                JOB.unlink(missing_ok=True)
                if (not isinstance(job, dict) or job.get('nonce') != nonce or job.get('repo') != repo
                        or not 0 <= time.time() - job['time'] <= 90):
                    continue
                report('installing')
                # Values from the web application are never passed to Docker.
                result = latest(repo, old)
                if not result['newer'] or any(result[k] != job.get(k) for k in ('current','target','image')):
                    raise RuntimeError('Релиз изменился. Проверьте обновление заново.')
                stamp = install(result)
                msg = f"Установлена версия {result['target']}. Копия сохранена в backups/{stamp}."
                report('done', msg)
                print(msg)
                return
            time.sleep(2)
        report('closed')
    except KeyboardInterrupt:
        report('closed')
        raise
    except BaseException:
        report('error', 'Установка прервана. Проверьте окно update.py и состояние контейнера.')
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--watch', action='store_true', help='Ожидать явных команд администратора без таймера')
    parser.add_argument('--repo', help='OWNER/REPO')
    args = parser.parse_args()
    try:
        with exclusive():
            repo = args.repo or run('inspect', '--format', '{{index .Config.Labels "org.opencontainers.image.source"}}',
                                    compose('ps', '-q', SERVICE))
            trusted = repository(repo)
            while True:
                listen(trusted, args.watch)
                if not args.watch:
                    break
                time.sleep(8)
    except KeyboardInterrupt:
        sys.exit('Окно обслуживания закрыто.')
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        sys.exit(f'Обновление не выполнено. {exc}')
