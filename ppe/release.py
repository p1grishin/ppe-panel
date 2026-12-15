"""Shared by the host installer and server. Only public GitHub endpoints."""
import http.client
import json
import re
import time
import urllib.error
import urllib.request

VERSION_RE = r'(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}'


class UpdateError(ValueError):
    pass


def repository(value):
    if isinstance(value, str):
        match = re.fullmatch(r'(?:https://github\.com/)?([a-z0-9][a-z0-9-]{0,38}/[a-z0-9][a-z0-9_.-]{0,99})/?',
                             value.strip().lower(), re.ASCII)
        if match:
            name = match[1].removesuffix('.git')
            if '..' not in name and name[-1].isalnum():
                return name
    raise UpdateError('Укажите публичный репозиторий в формате https://github.com/владелец/проект.')


def version(value):
    if not isinstance(value, str) or not re.fullmatch(VERSION_RE, value):
        raise UpdateError('Ожидается версия из трёх чисел, например 2.1.0.')
    return tuple(map(int, value.split('.')))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url, limit, sink=None):
    request = urllib.request.Request(url, headers={'User-Agent': 'PPE-IP/2.1', 'Accept': '*/*'})
    deadline = time.monotonic() + (180 if sink else 20)
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=15) as r:
            if r.status != 200:
                raise UpdateError('GitHub вернул неполный ответ.')
            total = 0
            result = bytearray()
            while True:
                if time.monotonic() > deadline:
                    raise UpdateError('Превышено время загрузки с GitHub.')
                chunk = r.read(128 * 1024)
                if not chunk:
                    return bytes(result)
                total += len(chunk)
                if total > limit:
                    raise UpdateError('Превышен ожидаемый размер файла.')
                if sink:
                    sink.write(chunk)
                else:
                    result.extend(chunk)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError('Проверьте адрес, публичный доступ и наличие релиза или каталога на GitHub.') from exc
        if exc.code in (403, 429):
            raise UpdateError('GitHub ограничил доступ. Повторите проверку позже.') from exc
        raise UpdateError(f'GitHub вернул ошибку HTTP {exc.code}.') from exc
    except (OSError, EOFError, urllib.error.URLError, http.client.HTTPException) as exc:
        raise UpdateError('Не удалось получить данные с GitHub. Проверьте сеть и доступ по HTTPS.') from exc


def read_json(url, limit=524288):
    try:
        result = json.loads(fetch(url, limit))
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise UpdateError('Не удалось прочитать ответ GitHub.') from exc
    if not isinstance(result, dict):
        raise UpdateError('Неизвестный формат ответа GitHub.')
    return result


def latest(repo, current):
    repo = repository(repo)
    info = read_json(f'https://api.github.com/repos/{repo}/releases/latest')
    tag = str(info.get('tag_name', ''))
    if info.get('draft') or info.get('prerelease') or not tag.startswith('v'):
        raise UpdateError('Нет подходящего стабильного релиза.')
    target = tag[1:]
    newer = version(target) > version(current)
    image = ''
    if newer:
        match = re.search(r'^PPE-Image: (ghcr\.io/' + re.escape(repo) + r'@sha256:[0-9a-f]{64})\r?$',
                          str(info.get('body', '')), re.M)
        if not match:
            raise UpdateError('В релизе нет контрольного идентификатора образа ППЭ. Проверьте сборку Actions.')
        image = match[1]
    return dict(repo=repo, current=current, target=target, newer=newer, image=image,
                url=f'https://github.com/{repo}/releases/tag/{tag}')
