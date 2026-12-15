from __future__ import annotations

import hashlib
import mimetypes
import os
import stat
import sqlite3
from contextlib import suppress
import unicodedata
import zipfile
import zlib
import lzma
from pathlib import Path, PurePosixPath

from .config import AUDIO_EXTENSIONS, MAX_AUDIO_BYTES
from .db import DomainError

MAX_ZIP_BYTES = 512 * 1024 * 1024
MAX_EXPANDED_BYTES = 1024 * 1024 * 1024
MAX_ZIP_MEMBERS = 1000
MAX_AUDIO_FILES = 200


def import_instruction_zip(archive_path, staging, db, expected_revision, replace_existing=False):
    """Stage and validate the complete archive before publishing one library revision."""
    staged = []
    names = set()
    skipped = 0
    total = 0
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = archive.infolist()
            if len(members) > MAX_ZIP_MEMBERS:
                raise DomainError("В ZIP слишком много записей: максимум 1000", 422)
            if sum(item.file_size for item in members) > MAX_EXPANDED_BYTES:
                raise DomainError("Размер распакованного ZIP превышает 1 ГБ", 413)
            for item in members:
                raw = item.filename.replace("\\", "/")
                path = PurePosixPath(raw)
                mode = item.external_attr >> 16
                if path.is_absolute() or ".." in path.parts or ":" in raw or "\x00" in item.orig_filename:
                    raise DomainError("ZIP содержит недопустимый путь", 422)
                if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))):
                    raise DomainError("ZIP содержит ссылки или специальные файлы", 422)
                if item.is_dir():
                    continue
                if any(part.startswith(".") or part == "__MACOSX" for part in path.parts) or path.suffix.lower() not in AUDIO_EXTENSIONS:
                    skipped += 1
                    continue
                name = unicodedata.normalize("NFC", path.name)
                if not name or len(name) > 220 or any(ord(c) < 32 or c in '<>:"|?*' for c in name):
                    raise DomainError("ZIP содержит недопустимое имя аудиофайла", 422)
                if name.casefold() in names:
                    raise DomainError(f"В ZIP повторяется имя {name}. Имена записей в разных папках должны отличаться.", 422)
                names.add(name.casefold())
                if len(names) > MAX_AUDIO_FILES:
                    raise DomainError("В одном ZIP допустимо до 200 аудиофайлов", 422)
                if item.flag_bits & 1:
                    raise DomainError("ZIP с паролем не поддерживается", 422)
                if item.file_size > MAX_AUDIO_BYTES:
                    raise DomainError(f"Файл {name} больше 256 МБ", 413)
                destination = staging / (str(len(staged)) + ".audio")
                size = 0
                sha = hashlib.sha256()
                with archive.open(item) as source, destination.open("wb") as output:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)
                        total += len(chunk)
                        if size > MAX_AUDIO_BYTES or total > MAX_EXPANDED_BYTES:
                            raise DomainError("Превышен допустимый размер распакованных записей", 413)
                        sha.update(chunk)
                        output.write(chunk)
                if not size:
                    raise DomainError(f"Аудиофайл {name} пуст", 422)
                staged.append({"name": name, "path": destination, "size": size, "sha": sha.hexdigest()})
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, ValueError, zlib.error, lzma.LZMAError) as error:
        raise DomainError("Не удалось распаковать ZIP. Проверьте целостность архива и способ сжатия.", 422) from error
    if not staged:
        raise DomainError("В ZIP не найдены аудиоинструкции MP3, WAV, OGG, M4A, AAC или FLAC", 422)

    objects = db.data_dir / "media/instructions/objects"
    objects.mkdir(exist_ok=True)
    replaced = 0
    published = []
    try:
        with db.write() as cx:
            db.check_revision(cx, expected_revision)
            existing = {row[0].casefold(): row[0] for row in cx.execute("SELECT name FROM media WHERE category='instructions'")}
            conflicts = [item["name"] for item in staged if item["name"].casefold() in existing]
            if conflicts and not replace_existing:
                sample = ", ".join(conflicts[:5])
                raise DomainError(f"Файлы уже существуют: {sample}. Для замены включите «Заменять совпадающие файлы».", 409)
            for item in staged:
                name = existing.get(item["name"].casefold(), item["name"])
                replaced += int(item["name"].casefold() in existing)
                destination = objects / (item["sha"] + Path(name).suffix.lower())
                if not destination.exists():
                    os.replace(item["path"], destination)
                    published.append(destination)
                cx.execute(
                    "INSERT INTO media VALUES('instructions',?,?,?,?) ON CONFLICT(category,name) DO UPDATE SET sha256=excluded.sha256,size=excluded.size,mime=excluded.mime",
                    (name, item["sha"], item["size"], mimetypes.guess_type(name)[0] or "application/octet-stream"),
                )
            from .instruction_names import release_manual
            release_manual(db, cx, set(conflicts))
            revision = db.bump(cx)
    except Exception:
        # A failed file publication or database commit must leave no partial import.
        # Recheck under the writer lock in case another import reused a blob.
        if published:
            with suppress(OSError, sqlite3.Error):
                with db.write() as cx:
                    for path in published:
                        if not cx.execute("SELECT 1 FROM media WHERE category='instructions' AND sha256=?", (path.stem,)).fetchone():
                            path.unlink(missing_ok=True)
        raise

    return {"revision": revision, "added": len(staged) - replaced, "replaced": replaced, "skipped": skipped}
