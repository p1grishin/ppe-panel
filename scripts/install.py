"""Interactive installation from the release ZIP or a source checkout (Python 3.9+)."""
import getpass
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTANCES = ROOT / 'instances'
NAME = re.compile(r'[a-z0-9][a-z0-9_-]*')
REPO = 'p1grishin/ppe-panel'


def docker(*args, cwd=ROOT, capture=True):
    # A shell variable for another installation must never override the local .env.
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PPE_', 'COMPOSE_'))}
    result = subprocess.run(['docker', *args], cwd=cwd, env=env, check=True,
                            capture_output=capture, encoding='utf8', errors='replace')
    return result.stdout if capture else ''


def name_error(name):
    if os.name == "nt" and Path(name).is_reserved():
        return "Это имя зарезервировано в Windows."
    if not NAME.fullmatch(name):
        return 'Начните с буквы a–z или цифры. Допустимы также дефис и подчёркивание.'
    if (INSTANCES / name).exists() or (INSTANCES / name).is_symlink():
        return f'Папка instances/{name} уже существует.'
    project = 'ppeip-' + name
    rows = docker('ps', '-a', '--format', '{{.Names}}\t{{.Label "com.docker.compose.project"}}')
    for line in rows.splitlines():
        other, _, owner = line.partition('\t')
        if other in (name, name + '-update'):
            return f'Имя контейнера {other} уже занято.'
        if owner == project:
            return f'Проект {project} уже существует.'
    if project + '_default' in docker('network', 'ls', '--format', '{{.Name}}').splitlines():
        return f'Сеть проекта {project} уже существует.'
    return ''


def port_error(port):
    # Docker can publish a port through NAT without a host listener.
    ports = docker('ps', '--format', '{{.Ports}}')
    for lo, hi in re.findall(r':(\d+)(?:-(\d+))?->[^, ]+/tcp', ports):
        if int(lo) <= port <= int(hi or lo):
            return f'Порт {port} занят контейнером Docker.'
    for family, address in [(socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::')]:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                if os.name == 'nt':
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                if family == socket.AF_INET6:
                    probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                probe.bind((address, port))
        except OSError as exc:
            import errno
            if family == socket.AF_INET6 and exc.errno in (
                    errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT, errno.EADDRNOTAVAIL):
                continue
            return f'Порт {port} занят службой или недоступен.'
    return ''


def ask_name():
    while True:
        name = input('Имя контейнера [ppe-panel]: ').strip() or 'ppe-panel'
        error = name_error(name)
        if not error:
            return name
        print(error, 'Введите другое имя.')


def ask_port():
    while True:
        value = input('Порт [8000]: ').strip() or '8000'
        if not re.fullmatch('[0-9]{1,5}', value) or not 1 <= int(value) <= 65535:
            print('Введите номер порта от 1 до 65535.')
            continue
        error = port_error(int(value))
        if not error:
            return int(value)
        print(error, 'Введите другой порт.')


def ask_password():
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        while True:
            password = getpass.getpass('Пароль администратора (ввод скрыт): ')
            if password.strip():
                return password
            print('Пароль не может быть пустым. Повторите ввод.')


def check_choices(name, port):
    while True:
        error = name_error(name)
        if error:
            print(error, 'Введите другое имя.')
            name = ask_name()
            continue
        error = port_error(port)
        if not error:
            return name, port
        print(error, 'Введите другой порт.')
        port = ask_port()


def verify_config(folder, path, name, port, password):
    cmd = ('compose', '--env-file', str(path), 'config')
    raw = docker(*cmd, '--environment', cwd=folder)
    config = json.loads(docker(*cmd, '--format', 'json', cwd=folder))
    panel = config['services']['ppe-panel']
    agent = config['services']['ppe-updater']
    env = agent['environment']
    project = 'ppeip-' + name
    # Some Compose versions escape dollar signs again for reusable config output.
    if ('PPE_ADMIN_PASSWORD='+password not in raw.split('\n')
            or panel['environment']['PPE_ADMIN_PASSWORD'] not in (password, password.replace('$', '$$'))
            or config['name'] != project or env['PPE_EXPECTED_PROJECT'] != project
            or panel['container_name'] != name or env['PPE_PANEL_NAME'] != name
            or agent['container_name'] != name+'-update' or env['PPE_UPDATER_NAME'] != name+'-update'
            or len(panel['ports']) != 1 or str(panel['ports'][0]['published']) != str(port)
            or panel['ports'][0]['target'] != 8000):
        raise RuntimeError('Настройки Docker Compose не совпали с введёнными данными. Запуск отменён.')


def write_env(folder, content, password, name, port):
    # Compose interpolates $ in double quotes. Check the decoded value before replacing .env.
    quoted = json.dumps(password, ensure_ascii=False).replace('$', '$$')
    content, count = re.subn(r'(?m)^PPE_ADMIN_PASSWORD=.*$', lambda _: 'PPE_ADMIN_PASSWORD='+quoted, content)
    if count != 1:
        raise RuntimeError('В .env должна быть одна строка PPE_ADMIN_PASSWORD.')
    with tempfile.NamedTemporaryFile(mode='w', dir=folder, encoding='utf8', delete=False) as tmp:
        tmp.write(content)
    path = Path(tmp.name)
    try:
        verify_config(folder, path, name, port, password)
        os.replace(path, folder / '.env')
    finally:
        path.unlink(missing_ok=True)


def build_sources():
    # Release archives contain immutable image references and need no build tools.
    if not (ROOT / 'Dockerfile').exists():
        return None
    sys.path.insert(0, str(ROOT))
    from scripts.package import runtime_config, VERSION
    images = ['ppe-panel-local:'+VERSION, 'ppe-updater-local:'+VERSION]
    for file, image in zip(['Dockerfile', 'Dockerfile.updater'], images):
        docker('build', '--build-arg', 'PPE_BUILD_REPO='+REPO, '-f', file, '-t', image, '.', capture=False)
    return runtime_config(REPO, images[1]), 'services:\n  panel:\n    image: '+images[0]+'\n'


def prepare(folder, name, port, password, built):
    for child in ('data', 'backups', 'deployment'):
        (folder / child).mkdir()
    for index, file in enumerate(('docker-compose.yml', 'deployment/panel.yml')):
        if built:
            (folder / file).write_text(built[index], encoding='utf8')
        else:
            shutil.copyfile(ROOT / file, folder / file)
    content = (ROOT / '.env.example').read_text(encoding='utf8')
    for key, value in {'COMPOSE_PROJECT_NAME': 'ppeip-'+name, 'PPE_PANEL_NAME': name,
                       'PPE_UPDATER_NAME': name+'-update', 'PPE_PORT': port}.items():
        content = re.sub(r'(?m)^'+key+r'=.*$', key+'='+str(value), content)
    (folder / ".env").touch(mode=0o600, exist_ok=False)
    write_env(folder, content, password, name, port)


def wait_ready(name, port):
    check = ("import json, pathlib, time; p=pathlib.Path('/data/.maintenance/status.json'); "
             "s=json.loads(p.read_text()); assert s['state']=='ready' and time.time()-s['time']<35")
    health = ("import json, urllib.request; "
              "d=json.load(urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3)); "
              "assert d['ok'] and d['database']=='ready'")
    for _ in range(45):
        try:
            docker('exec', name, 'python', '-c', health)
            docker('exec', name+'-update', 'python', '-c', check)
            print(f'Панель {name} и служба {name}-update готовы. Логин — admin')
            print(f'На сервере — http://127.0.0.1:{port}/admin')
            print(f'С другого ПК — http://<IP сервера>:{port}/admin')
            return
        except subprocess.CalledProcessError:
            time.sleep(2)
    raise RuntimeError(f'Проверьте журналы командой docker logs {name} и docker logs {name}-update.')


def main():
    docker('info', '--format', '{{.ServerVersion}}')
    docker('compose', 'version')
    if INSTANCES.is_symlink():
        raise RuntimeError('Каталог instances не должен быть ссылкой.')
    if len(sys.argv) == 3 and sys.argv[1] == '--password' and NAME.fullmatch(sys.argv[2]):
        name = sys.argv[2]
        folder = INSTANCES / name
        if folder.is_symlink() or not (folder / '.env').is_file():
            raise RuntimeError('Установка не найдена в instances.')
        content = (folder / '.env').read_text(encoding='utf8')
        port = int(re.search(r'(?m)^PPE_PORT=([0-9]+)$', content)[1])
        write_env(folder, content, ask_password(), name, port)
        docker('compose', 'up', '-d', '--no-deps', '--force-recreate', 'ppe-panel', cwd=folder, capture=False)
    elif len(sys.argv) == 1:
        name, port, password = ask_name(), ask_port(), ask_password()
        built = build_sources()
        INSTANCES.mkdir(exist_ok=True)
        while True:
            name, port = check_choices(name, port)
            folder = INSTANCES / name
            try:
                folder.mkdir(mode=0o700)
                break
            except FileExistsError:
                print('Папка уже занята. Введите другое имя.')
                name = ask_name()
        try:
            prepare(folder, name, port, password, built)
        except BaseException:
            shutil.rmtree(folder)
            raise
        print(f'Установка — {folder}\nКонтейнеры — {name} и {name}-update', flush=True)
        docker('compose', 'up', '-d', cwd=folder, capture=False)
    else:
        raise RuntimeError('Запустите установщик без параметров или с --password ИМЯ.')
    wait_ready(name, port)


if __name__ == '__main__':
    try:
        main()
    except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        sys.exit('Ввод прерван. Запустите установщик в интерактивном терминале.')
    except subprocess.CalledProcessError as exc:
        sys.exit('Ошибка Docker. Проверьте доступ к Docker, наличие Compose и доступность образов. Команда — '
                 + ' '.join(exc.cmd[:2]))
    except (OSError, RuntimeError) as exc:
        sys.exit(str(exc))
