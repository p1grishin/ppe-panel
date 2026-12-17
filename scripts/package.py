"""Make the small registry installation, including the updater and a migration kit."""
from pathlib import Path
import re
import sys
import zipfile

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from ppe import VERSION
from ppe.release import repository, version, changelog


def runtime_config(repo, updater):
    text = (BASE / 'docker-compose.yml').read_text(encoding='utf8')
    text, removed = re.subn(r'(?m)^    build:\n      context: \.\n      dockerfile: Dockerfile(?:\.updater)?\n', '', text)
    if removed != 2 or text.count('image: ppe-updater:local') != 1:
        raise ValueError('Unexpected source Compose structure')
    return text.replace('p1grishin/ppe-panel', repo).replace('image: ppe-updater:local', 'image: '+updater)


def notes():
    entries = changelog()
    if len(entries) < 2 or next(iter(entries)) != VERSION:
        raise ValueError('Первая запись CHANGELOG.md должна соответствовать версии ' + VERSION)
    previous = list(entries)[1]
    return entries[VERSION] + '\n\nPPE-Previous: v' + previous + '\n'


def package(repo, digest, agent_digest):
    version(VERSION)
    repo = repository(repo)
    if any(not re.fullmatch('sha256:[a-f0-9]{64}', d) for d in (digest, agent_digest)) or digest == agent_digest:
        raise ValueError('Expected two different SHA256 digests')
    Path('release-notes.txt').write_text(notes() + f'PPE-Image: ghcr.io/{repo}@{digest}\n', encoding='utf8')
    config = runtime_config(repo, f'ghcr.io/{repo}@{agent_digest}')
    with zipfile.ZipFile(f'PPE-IP-{VERSION}-install.zip','w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('docker-compose.yml', config)
        z.writestr('deployment/panel.yml',f'services:\n  panel:\n    image: ghcr.io/{repo}@{digest}\n')
        for path in ('.env.example', 'install.sh', 'scripts/install.py'):
            z.write(BASE / path, path)


if __name__ == '__main__':
    package(*sys.argv[1:])
