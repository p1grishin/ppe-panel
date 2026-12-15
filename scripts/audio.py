"""Create the publishable MP3 index from the existing exam preset."""
import hashlib
import json
import sys
from pathlib import Path

base = Path(__file__).resolve().parents[1]
preset = json.loads((base / 'presets/exams-2026.json').read_text(encoding='utf8'))
keys = {**preset['audio_groups'], **{s['preset_key']: s['full_name'] + ' / ' + s['room_role'] for s in preset['items']}}
folder = base / 'instructions'
folder.mkdir(exist_ok=True)
index = folder / 'catalog.json'
if '--list' in sys.argv:
    for key, label in keys.items():
        print(f'{key}.mp3  {label}')
    sys.exit()
entries = {}
for p in sorted(folder.iterdir()):
    if p.name.startswith('.') or p == index:
        continue
    if p.is_symlink() or not p.is_file() or p.stem not in keys or p.suffix != '.mp3':
        sys.exit(f'Проверьте имя {p.name}. Список имён — python scripts/audio.py --list')
    size = p.stat().st_size
    with p.open('rb') as stream:
        start = stream.read(3)
        if not 3 < size < 100*1024**2 or not (start == b'ID3' or (start[0] == 255 and start[1] >= 224)):
            sys.exit(f'Проверьте MP3 и размер файла {p.name} (меньше 100 МиБ).')
        stream.seek(0)
        entries[p.stem] = dict(size=size, sha256=hashlib.file_digest(stream, 'sha256').hexdigest())
if sum(row['size'] for row in entries.values()) > 512*1024**2:
    sys.exit('Каталог превышает 512 МиБ.')
raw = json.dumps(dict(schema=1, files=entries), indent=2) + '\n'
if '--check' in sys.argv:
    if not index.exists() or index.read_text() != raw:
        sys.exit('Обновите каталог командой python scripts/audio.py и добавьте его в коммит.')
else:
    index.write_text(raw, encoding='utf8')
print('MP3:', len(entries))
