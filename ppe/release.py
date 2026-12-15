"""Shared by the host installer and server. Only public GitHub endpoints."""
import hashlib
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


def changelog():
    """Used by the publisher and web panel only. The worker reads GitHub."""
    from pathlib import Path
    raw = (Path(__file__).resolve().parents[1] / 'CHANGELOG.md').read_text('utf8')
    parts = re.split(r'^## +([^\n]+)$', raw, flags=re.M)
    entries = {}
    last = None
    for number, notes in zip(parts[1::2], parts[2::2]):
        number = number.strip()
        key = version(number)
        if (last is not None and key >= last) or not notes.strip() or re.search(r'^PPE-', notes, re.M):
            raise UpdateError('Проверьте порядок версий и описания в CHANGELOG.md.')
        entries[number] = notes.strip()
        last = key
    return entries


def release_list(repo):
    by_version = {}
    for page in range(1, 11):
        url = f'https://api.github.com/repos/{repo}/releases?per_page=100&page={page}'
        try:
            rows = json.loads(fetch(url, 8 * 1024**2))
        except (ValueError, RecursionError) as exc:
            raise UpdateError('Не удалось прочитать список релизов GitHub.') from exc
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise UpdateError('Неизвестный формат списка релизов GitHub.')
        for row in rows:
            tag = str(row.get('tag_name', ''))
            if row.get('draft') or row.get('prerelease') or not re.fullmatch('v' + VERSION_RE, tag):
                continue
            if tag[1:] in by_version:
                raise UpdateError('Список релизов изменился. Повторите проверку.')
            by_version[tag[1:]] = str(row.get('body') or '').replace('\r\n', '\n')
        if len(rows) < 100:
            return by_version
    raise UpdateError('Слишком много страниц релизов. Установка неполного списка отменена.')


def latest(repo, current):
    repo = repository(repo)
    installed = version(current)
    releases = release_list(repo)
    if not releases:
        raise UpdateError('Нет подходящего стабильного релиза.')
    ordered = sorted(releases, key=version)
    steps = []
    previous = current
    for number in ordered:
        if version(number) <= installed:
            continue
        body = releases[number]
        lines = body.splitlines()
        images = [line for line in lines if line.startswith('PPE-Image:')]
        parents = [line for line in lines if line.startswith('PPE-Previous:')]
        if len(images) != 1 or not re.fullmatch('PPE-Image: ghcr.io/' + re.escape(repo) + '@sha256:[0-9a-f]{64}', images[0]):
            raise UpdateError(f'В релизе {number} отсутствует корректный идентификатор образа. Проверьте сборку Actions.')
        if parents and parents != ['PPE-Previous: v' + previous]:
            raise UpdateError(f'Нарушена последовательность релизов между {previous} и {number}. Проверьте промежуточные версии.')
        if version(number) >= (2, 1, 5) and not parents:
            raise UpdateError(f'В релизе {number} не указана предыдущая версия (PPE-Previous).')
        notes = '\n'.join(line for line in lines if line not in images + parents).strip()
        steps.append(dict(target=number, image=images[0].split(' ', 1)[1], notes=notes,
                          url=f'https://github.com/{repo}/releases/tag/v{number}'))
        previous = number
    target = ordered[-1]
    token = hashlib.sha256(json.dumps([repo, current, steps], sort_keys=True).encode()).hexdigest()
    return dict(repo=repo, current=current, target=target, newer=bool(steps), steps=steps,
                image=steps[-1]['image'] if steps else '', token=token,
                url=f'https://github.com/{repo}/releases/tag/v{target}')
