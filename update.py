"""PPE IP maintenance container. No inbound ports and no host command API."""
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from ppe import VERSION, release

PANEL = os.getenv('PPE_PANEL_NAME') or 'ppe-panel'
AGENT = os.getenv('PPE_UPDATER_NAME') or 'ppe-updater'
EXPECTED_PROJECT = os.getenv('PPE_EXPECTED_PROJECT')
DATA = Path('/data')
BACKUPS = Path('/backups')
DEPLOY = Path('/deployment')
SPEC = DEPLOY / 'panel.yml'
TX = DEPLOY / '.transaction.json'
BOX = DATA / '.maintenance'
STATUS = BOX / 'status.json'
JOB = BOX / 'job.json'
PROJ = 'com.docker.compose.project'
SERVICE = 'com.docker.compose.service'
REPO = release.repository(os.environ.get('PPE_TRUSTED_REPOSITORY', 'p1grishin/ppe-panel'))


class Failure(RuntimeError):
    pass


def atomic(path, value):
    tmp = tempfile.NamedTemporaryFile('w', dir=path.parent, encoding='utf8', delete=False)
    try:
        with tmp:
            tmp.write(value)
            tmp.flush()
            # Compose reads the image reference as the host user. Keep all
            # maintenance and transaction files private (mkstemp default).
            if path == SPEC:
                os.fchmod(tmp.fileno(), 0o644)
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def docker(*args, timeout=65, env=None):
    # Do not print inspect output or inherited application secrets.
    proc = subprocess.run(['docker', *args], capture_output=True, timeout=timeout,
                          env=env, text=True, encoding='utf8', errors='replace')
    if proc.returncode:
        if args[0] == 'pull':
            raise Failure('Не удалось скачать образ из GHCR. Проверьте доступ к реестру и место на диске.')
        raise Failure('Ошибка Docker при выполнении операции ' + args[0] + '.')
    return proc.stdout.strip()


def inspect(name):
    return json.loads(docker('container', 'inspect', name))[0]


def find_id(name):
    return docker('ps','-aq','--no-trunc','--filter',f'name=^/{re.escape(name)}$')


def health(ident, attempts=1):
    for attempt in range(attempts):
        try:
            raw = docker('exec', ident, 'python', '-c',
                         "from urllib.request import urlopen;print(urlopen('http://127.0.0.1:8000/health',timeout=3).read().decode())",
                         timeout=7)
            data = json.loads(raw)
            if data['ok'] and data['database'] == 'ready':
                release.version(data['version'])
                return data['version']
        except (Failure, KeyError, ValueError, OSError, subprocess.SubprocessError):
            pass
        if attempt + 1 < attempts:
            time.sleep(2)
    raise Failure('Панель не подтвердила готовность приложения и базы данных.')


def data_path(container, dest):
    mounts = [m for m in container['Mounts'] if m['Destination'] == dest and m['Type'] == 'bind' and m['RW'] is True]
    if len(mounts) != 1 or not isinstance(mounts[0]['Source'], str) or not mounts[0]['Source']:
        raise Failure('Ожидалась стандартная папка данных ППЭ.')
    return mounts[0]['Source']


def same_source(left, right):
    """Match a Windows drive path with its Docker Desktop VM spelling only."""
    if not left or not right:
        return False
    if left == right:
        return True
    # No case folding for directory names, no realpath in the updater's
    # filesystem, no matching by suffix or by the name of the data folder.
    for host, vm in ((left, right), (right, left)):
        win = re.fullmatch(r'([A-Za-z]):[\\/](.+)', host)
        linux = re.fullmatch(r'/run/desktop/mnt/host/([a-z])/(.+)', vm)
        if not win or not linux:
            continue
        parts = win[2].replace('\\', '/').split('/')
        if any(part in ('', '.', '..') or ':' in part for part in parts):
            return False
        return win[1].lower() == linux[1] and parts == linux[2].split('/')
    return False


def check_inherited_mount(old, new):
    if len(new['Mounts']) != 1 or not same_source(
            data_path(old, '/app/data'), data_path(new, '/app/data')):
        raise Failure('Новый контейнер не получил исходную папку данных.')


def check_before_stop(old, image):
    """Try the actual image and inherited bind before touching the running service."""
    probe = docker('create', '--pull', 'never', '--network', 'none',
                   '--name', 'ppe-check-' + secrets.token_hex(8),
                   '--volumes-from', old['Id'] + ':rw', image)
    try:
        check_inherited_mount(old, inspect(probe))
    finally:
        docker('rm', probe)


def failure_reason(exc):
    # Only Failure messages are written by us. Raw Docker errors, command
    # lines, host paths and subprocess environments may contain secrets.
    if isinstance(exc, Failure):
        return str(exc)
    if isinstance(exc, subprocess.TimeoutExpired):
        return 'Превышено время ожидания Docker.'
    if isinstance(exc, OSError) and exc.errno is not None:
        return f'{type(exc).__name__} (errno={exc.errno})'
    return type(exc).__name__


def verify_pair(old):
    agent = inspect(AGENT)
    labels = old['Config']['Labels']
    own = agent['Config']['Labels']
    project = own.get(PROJ)
    if (not project or labels.get(PROJ) != project or (EXPECTED_PROJECT and project != EXPECTED_PROJECT)
            or own.get(SERVICE) != 'ppe-updater' or labels.get(SERVICE) != 'ppe-panel' or len(old['Mounts']) != 1
            or not same_source(data_path(old, '/app/data'), data_path(agent, '/data'))):
        raise Failure('Сервисы должны принадлежать одному проекту Compose и использовать общую папку data.')
    return agent


def settings():
    old = inspect(PANEL)
    agent = verify_pair(old)
    if not (DATA / 'ppe.sqlite3').is_file() or not SPEC.is_file() or SPEC.is_symlink():
        raise Failure('Проверьте файлы data/ppe.sqlite3 и deployment/panel.yml.')
    networks = old['NetworkSettings']['Networks']
    if len(networks) != 1 or next(iter(networks)) not in agent['NetworkSettings']['Networks']:
        raise Failure('Требуется общая сеть двух сервисов Compose.')
    ports = old['HostConfig']['PortBindings']
    if set(ports) != {'8000/tcp'} or len(ports['8000/tcp']) != 1:
        raise Failure('Ожидается один порт панели.')
    binding = ports['8000/tcp'][0]
    host, port = binding.get('HostIp',''), binding['HostPort']
    if not re.fullmatch('[0-9]{1,5}',port) or host not in ('','0.0.0.0','127.0.0.1'):
        raise Failure('Проверьте привязку порта панели в Docker.')
    return old, next(iter(networks)), (host+':' if host else '') + port + ':8000'


def pin_existing_panel(config):
    """First start next to an older ZIP installation. Preserve its actual image."""
    old=config[0]
    ref=old['Config']['Image']
    if not re.fullmatch('ghcr.io/'+re.escape(REPO)+r'@sha256:[0-9a-f]{64}',ref):
        return
    current=SPEC.read_text(encoding='utf8')
    if ref in current or not re.search(r'(?m)^    image: ghcr\.io/',current):
        return
    if health(old['Id']) in ('2.1.0','2.1.1'):
        atomic(SPEC,f'services:\n  panel:\n    image: {ref}\n')
        print('Сохранён работающий образ предыдущей установки.',flush=True)


def create_panel(config, image, stamp):
    old, network, port = config
    labels = old['Config']['Labels']
    args = ['create','--name',PANEL,'--network',network,'--network-alias',PANEL,
            '--restart','unless-stopped','--stop-timeout','20','--publish',port,
            '--log-driver','json-file','--log-opt','max-size=10m','--log-opt','max-file=3',
            '--label','ppe.operation='+stamp]
    # The stopped panel has exactly one verified bind. Reuse it without
    # translating a Windows path on the Linux side of Docker Desktop.
    if PANEL != 'ppe-panel':
        args.extend(['--network-alias', 'ppe-panel'])
    args.extend(['--volumes-from',old['Id']+':rw'])
    for k, v in labels.items():
        if k.startswith('com.docker.compose.') and k not in ('com.docker.compose.image','com.docker.compose.replace'):
            args += ['--label', k+'='+v]
    args += ['--label','com.docker.compose.image='+docker('image','inspect','--format','{{.Id}}',image)]
    env = dict(os.environ)
    for entry in old['Config']['Env']:
        key, _, val = entry.partition('=')
        if key == 'TZ' or (re.fullmatch('PPE_[A-Z0-9_]+',key) and key != 'PPE_BUILD_REPO'):
            env[key] = val
            args.extend(['--env',key])
    ident = docker(*args,image,env=env)
    new = inspect(ident)
    check_inherited_mount(old, new)
    return ident


def restore(backup):
    saved = backup/'data'
    if not (saved/'ppe.sqlite3').is_file():
        raise Failure('Нет полной копии базы. Требуется проверка резервной копии.')
    # First materialize an independent copy. Keep the original snapshot intact.
    staging = backup / ('restore-'+secrets.token_hex(4))
    shutil.copytree(saved,staging,symlinks=True)
    failed = backup / ('failed-'+secrets.token_hex(4))
    failed.mkdir()
    for src in DATA.iterdir():
        if src.name != '.maintenance':
            shutil.move(str(src),str(failed/src.name))
    for src in staging.iterdir():
        shutil.move(str(src),str(DATA/src.name))
    staging.rmdir()


def recover():
    if not TX.exists():
        return
    tx = json.loads(TX.read_text())
    stamp = tx['stamp']
    backup = BACKUPS / stamp
    ident = tx['id']
    if tx.get('panel','ppe-panel') != PANEL or tx.get('agent','ppe-updater') != AGENT:
        raise Failure('Данные восстановления относятся к другой установке.')
    running = find_id(PANEL)
    if running:
        verify_pair(inspect(running))
    if tx['phase'] != 'committed' or find_id('ppe-old-'+stamp) == ident:
        verify_pair(inspect(ident))
    if tx['phase'] == 'committed':
        if not running or running == ident or inspect(running)['Config']['Labels'].get('ppe.operation') != stamp:
            raise Failure('Проверьте состояние нового контейнера.')
        try:
            ready = health(running, 20) == tx['target']
        except Failure:
            ready = False
        if ready:
            if find_id('ppe-old-'+stamp)==ident:
                docker('rm',ident)
            TX.unlink()
            return
        if find_id('ppe-old-'+stamp)!=ident:
            raise Failure('Старый контейнер уже удалён. Проверьте новую версию.')
    if running and running != ident:
        if inspect(running)['Config']['Labels'].get('ppe.operation') != stamp:
            raise Failure('Обнаружен другой контейнер панели. Автоматическое восстановление остановлено.')
        if inspect(running)['State']['Running']:
            docker('stop','-t','20',running)
        docker('rm',running)
    if tx['phase'] in ('replacing','committed'):
        if inspect(ident)['State']['Running']:
            docker('stop','-t','20',ident)
        restore(backup)
        atomic(TX,json.dumps({**tx,'phase':'restored'}))
    atomic(SPEC,(backup/'panel.yml').read_text('utf8'))
    if find_id(PANEL)!=ident:
        docker('rename',ident,PANEL)
    if not inspect(ident)['State']['Running']:
        docker('start',ident)
    if health(ident,35) != tx['version']:
        raise Failure('Предыдущая версия не ответила после восстановления.')
    TX.unlink()


def deploy(config, old_version, target, image, report):
    old = config[0]
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(4)
    backup = BACKUPS / stamp
    ident = old['Id']
    if find_id(PANEL) != ident or health(ident) != old_version:
        raise Failure('Работающая версия изменилась. Повторите проверку.')
    if any(p.is_symlink() for p in DATA.rglob('*')):
        raise Failure('В data найдены символические ссылки. Установка отменена до остановки панели.')
    size = sum(p.stat().st_size for p in DATA.rglob('*') if p.is_file())
    if shutil.disk_usage(BACKUPS).free < size * 3 + 134217728:
        raise Failure('Мало места для создания копии и восстановления.')
    report('installing','Проверяем подключение папки данных до остановки панели…')
    check_before_stop(old, image)
    backup.mkdir(mode=0o700)
    shutil.copyfile(SPEC,backup/'panel.yml')
    tx = dict(stamp=stamp,id=ident,panel=PANEL,agent=AGENT,version=old_version,target=target)

    def phase(value):
        atomic(TX,json.dumps({**tx,'phase':value}))

    report('installing','Сохраняем резервную копию и переключаем панель…')
    phase('stopping')
    step = 'остановка панели'
    try:
        docker('stop','-t','20',ident)
        step = 'резервное копирование'
        shutil.copytree(DATA,backup/'data',symlinks=True,ignore=shutil.ignore_patterns('.maintenance'))
        if not (backup/'data/ppe.sqlite3').is_file():
            raise Failure('Не удалось сохранить базу.')
        step = 'переименование старого контейнера'
        docker('rename',ident,'ppe-old-'+stamp)
        step = 'создание контейнера и проверка папки данных'
        new_id = create_panel(config,image,stamp)
        # Only from this point can the new panel modify the database.
        # A failed create/mount check does not require rewriting user data.
        step = 'запуск новой панели'
        phase('replacing')
        docker('start',new_id)
        step = 'проверка версии и базы'
        if health(new_id,35) != target:
            raise Failure('Версия запущенного приложения отличается от релиза.')
        step = 'сохранение конфигурации Compose'
        atomic(SPEC, f'services:\n  panel:\n    image: {image}\n')
        phase('committed')
    except Exception as exc:
        detail = f'Этап «{step}». {failure_reason(exc)}'
        print(detail, flush=True)
        recover()
        raise Failure(f'Обновление отменено. Восстановлена версия {old_version}. {detail}') from exc
    docker('rm',ident)
    TX.unlink()
    return stamp


def install(job, report):
    report('installing','Проверяем релиз и версию сервера…')
    config = settings()
    old = health(config[0]['Id'])
    result = release.latest(REPO,old)
    if not result['newer'] or any(job.get(k)!=result[k] for k in ('repo','current','target','image')):
        raise Failure('Версия или источник изменились. Проверьте обновление заново.')
    steps = result['steps']
    # A legacy panel could confirm just one target, never a batch.
    if job.get('token') != result['token'] and not ('token' not in job and len(steps) == 1):
        raise Failure('Список версий или описания изменились. Проверьте обновления заново.')
    for index, step in enumerate(steps, 1):
        image, target = step['image'], step['target']
        prefix = f'Шаг {index} из {len(steps)} · {target}. '

        def progress(state, message):
            report(state, prefix + message)

        try:
            if index > 1:
                config = settings()
                if health(config[0]['Id']) != old:
                    raise Failure('Работающая версия изменилась.')
            progress('installing', 'Скачиваем образ из GHCR. Панель продолжает работать.')
            docker('pull',image,timeout=1200)
            labels = json.loads(docker('image','inspect','--format','{{json .Config.Labels}}',image))
            if (labels.get('org.opencontainers.image.version') != target or
                    labels.get('org.opencontainers.image.source','').lower() != 'https://github.com/'+REPO):
                raise Failure('Версия или источник образа не прошли проверку.')
            stamp = deploy(config,old,target,image,progress)
            old = target
        except Exception as exc:
            raise Failure(prefix + 'Установка остановлена. ' + failure_reason(exc)) from exc
    return stamp


def read_job(nonce):
    if BOX.is_symlink():
        raise Failure('Недопустимый каталог обслуживания.')
    if not JOB.exists():
        return
    if JOB.is_symlink() or not JOB.is_file() or JOB.stat().st_size>4096:
        JOB.unlink(missing_ok=True)
        raise Failure('Некорректный запрос на обновление.')
    raw=JOB.read_bytes()
    JOB.unlink(missing_ok=True)
    job=json.loads(raw)
    if (not isinstance(job,dict) or job.get('nonce')!=nonce or job.get('repo')!=REPO
            or not -5 <= time.time()-job['time'] <= 90):
        raise Failure('Запрос устарел. Повторите проверку.')
    return job


def serve():
    if BOX.is_symlink():
        raise Failure('Недопустимая ссылка вместо каталога обслуживания.')
    BOX.mkdir(exist_ok=True)
    nonce=secrets.token_hex(24)

    def report(state, message=''):
        if BOX.is_symlink():
            raise Failure('Каталог обслуживания был заменён.')
        atomic(STATUS,json.dumps(dict(repo=REPO,nonce=nonce,time=time.time(),state=state,
                                      message=message,service=AGENT,protocol=2,updater_version=VERSION)))
        if state!='ready':
            print(state,message,flush=True)

    if TX.exists():
        report('installing','Восстанавливаем состояние после перезапуска…')
        recover()
    JOB.unlink(missing_ok=True)
    last=''
    while True:
        try:
            pin_existing_panel(settings())
            break
        except (Failure,OSError,subprocess.SubprocessError) as e:
            report('unavailable',str(e) if isinstance(e,Failure) else 'Нет доступа к Docker.')
            time.sleep(8)
    print('Готов к обновлению', REPO, f'({AGENT} {VERSION})', flush=True)
    beat=0
    while True:
        if time.monotonic()>=beat:
            report('ready',last)
            beat=time.monotonic()+6
        try:
            job=read_job(nonce)
            if job is None:
                time.sleep(2)
                continue
            stamp=install(job,report)
            last=f"Установлена версия {job['target']}. Последняя резервная копия в backups/{stamp}."
            report('done',last)
        except Exception as exc:
            if TX.exists():
                report('error','Восстановление после прерванного обновления. Проверьте журнал ppe-updater.')
                raise
            last=str(exc) if isinstance(exc,(Failure,release.UpdateError)) else 'Не удалось выполнить обновление. Проверьте журнал ppe-updater.'
            report('error',last)
            if not isinstance(exc, (Failure, release.UpdateError)):
                print('Сбой:', failure_reason(exc), flush=True)
        nonce=secrets.token_hex(24)
        time.sleep(12)
        beat=0


if __name__=='__main__':
    with (DEPLOY/'.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        serve()
