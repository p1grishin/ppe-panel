"""Public MP3 names. Objects on disk stay immutable and content-addressed."""
import re

MANAGED = 'github_audio_bindings'


def free_name(key, occupied):
    name = key + '.mp3'
    number = 1
    while name.casefold() in occupied:
        number += 1
        name = f'{key} ({number}).mp3'
    occupied.add(name.casefold())
    return name


def release_manual(db, cx, names):
    managed = db.get_setting(cx, MANAGED, {})
    keep = {sid: pair for sid, pair in managed.items() if pair[0] not in names}
    if len(keep) != len(managed):
        db.set_setting(cx, MANAGED, keep)


def migrate_names(db):
    """Rename only verified GitHub assignments in one transaction, without network I/O."""
    with db.write() as cx:
        managed = db.get_setting(cx, MANAGED, {})
        if not managed:
            return
        known = dict(cx.execute("SELECT name,sha256 FROM media WHERE category='instructions'"))
        occupied = {name.casefold() for name in known}
        subjects = dict(cx.execute('SELECT id,audio_file FROM subjects'))
        renamed = {}
        for sid, name in subjects.items():
            match = re.fullmatch(r'github-([a-z0-9_]{3,100})-([0-9a-f]{16})\.mp3', name)
            digest = known.get(name)
            if (not match or not digest or not digest.startswith(match[2])
                    or managed.get(sid) != [name, digest]):
                continue
            if name not in renamed:
                new = renamed[name] = free_name(match[1], occupied)
                cx.execute("INSERT INTO media SELECT category,?,sha256,size,mime FROM media "
                           "WHERE category='instructions' AND name=?", (new, name))
            cx.execute('UPDATE subjects SET audio_file=? WHERE id=?', (renamed[name], sid))
            managed[sid] = [renamed[name], digest]
        if renamed:
            for old in renamed:
                cx.execute("DELETE FROM media WHERE category='instructions' AND name=? "
                           "AND NOT EXISTS (SELECT 1 FROM subjects WHERE audio_file=?)", (old, old))
            db.set_setting(cx, MANAGED, managed)
            db.bump(cx)


def target_names(rows, files, managed, known):
    """A catalog name can be replaced only if all its users follow that same key."""
    occupied = {name.casefold() for name in known}
    protected, reusable = set(), {}
    for row in rows:
        name = row['audio_file']
        if not name:
            continue
        occupied.add(name.casefold())
        key = row['preset_key'] if row['preset_key'] in files else row['audio_group']
        if (row['preset_key'] and key in files and managed.get(row['id']) == [name, known.get(name)]
                and re.fullmatch(re.escape(key) + r'(?: \([0-9]+\))?\.mp3', name)):
            reusable.setdefault(key, []).append(name)
        else:
            protected.add(name.casefold())
    targets = {}
    for key in sorted(files):
        existing = next((n for n in reusable.get(key, []) if n.casefold() not in protected), None)
        targets[key] = existing or free_name(key, occupied)
    return targets
