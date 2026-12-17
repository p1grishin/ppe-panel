from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from . import VERSION, instruction_names
from .organizations import normalize_organizations, render_organizations, organization_display
EVENT_PRESET=json.loads((Path(__file__).resolve().parent.parent/"presets/events-defaults.json").read_text(encoding="utf-8"))
from .catalog import BUILTIN, DEFAULT_TEMPLATE, KINDS, ROLES, default_statuses, match_legacy, merge_preset, validate_preset, results_date_key

ROOM_UPSERT = """
    INSERT INTO rooms(session_id,number,subject_id,organization_ids_json,class_code,
                      class_category,class_values_json,import_sources_json,import_details_json)
    VALUES(?,?,?,?,?,?,?,?,?)
    ON CONFLICT(session_id,number) DO UPDATE SET
        subject_id=excluded.subject_id,
        organization_ids_json=excluded.organization_ids_json,
        class_code=excluded.class_code,
        class_category=excluded.class_category,
        class_values_json=excluded.class_values_json,
        import_sources_json=excluded.import_sources_json,
        import_details_json=excluded.import_details_json
"""

MOSCOW = ZoneInfo("Europe/Moscow")
UI_DEFAULTS = {"side-title":"40px", "org-body":"26px", "date-body":"32px", "clock-font":"140px", "gap":"16px", "left-w":"600px", "bottom-h":"160px", "side-pad-pen":"6px", "side-pad-eraser":"18px"}
LEGACY_FILES = ["data.json", "template.json", "subjects.json", "room_subjects.json", "ui_config.json", "stats.json", "requests.json", "status_events.json"]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def legacy_time(value: str) -> str:
    if not value:
        return now()
    try:
        return datetime.strptime(value, "%H:%M %d.%m.%Y").replace(tzinfo=MOSCOW).astimezone(timezone.utc).isoformat()
    except ValueError:
        try:
            return datetime.fromisoformat(value).isoformat()
        except ValueError:
            raise ValueError(f"Некорректная дата в старых данных: {value!r}")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def minutes(value, *, extra=False):
    if value is None or value == "":
        return 0 if extra else None
    if isinstance(value, str) and re.fullmatch("[0-9]{1,4}", value):
        value = int(value)
    if type(value) is not int or not (0 if extra else 1) <= value < 1440:
        raise DomainError("Укажите целое число минут меньше суток. Дополнительное время может быть нулевым.", 422)
    return value


def room_key(value: str):
    return [(0, int(x)) if x.isdigit() else (1, x.casefold()) for x in re.split(r"(\d+)", str(value))]


class DomainError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


class Database:
    def __init__(self, data_dir: Path, static_dir: Path):
        self.data_dir = data_dir
        self.static_dir = static_dir
        self.path = data_dir / "ppe.sqlite3"

    def connect(self):
        cx = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        cx.row_factory = sqlite3.Row
        cx.execute("PRAGMA foreign_keys=ON")
        cx.execute("PRAGMA busy_timeout=15000")
        return cx

    @contextmanager
    def read(self):
        cx = self.connect()
        try:
            cx.execute("BEGIN")
            yield cx
        finally:
            cx.rollback()
            cx.close()

    @contextmanager
    def write(self):
        cx = self.connect()
        try:
            cx.execute("BEGIN IMMEDIATE")
            yield cx
            cx.commit()
        except BaseException:
            cx.rollback()
            raise
        finally:
            cx.close()

    @staticmethod
    def get_setting(cx, key, default=None):
        row = cx.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def set_setting(cx, key, value):
        cx.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key,dumps(value)))

    @staticmethod
    def display_config(cx):
        return {"auto_time": True, **Database.get_setting(cx, "display", {"seq": 0, "audio": True, "statuses": True, "calls": True})}

    def set_display(self, key, visible):
        # Independent from day revisions so toggling controls never invalidates an open draft.
        if key not in ("audio", "statuses", "calls", "auto_time") or not isinstance(visible, bool):
            raise DomainError("Проверьте блок и признак видимости", 422)
        with self.write() as cx:
            config = self.display_config(cx)
            if config[key] != visible:
                config[key] = visible
                config["seq"] += 1
                self.set_setting(cx, "display", config)
            return config

    @staticmethod
    def active_id(cx):
        return int(Database.get_setting(cx, "active_session", 1))

    @staticmethod
    def ppe_codes(cx, selected_meta=None):
        def code(meta):
            return str(meta.get("ppe_code") or "").strip()
        active=cx.execute("SELECT meta_json FROM sessions WHERE id=?",(Database.active_id(cx),)).fetchone()
        active_code=code(json.loads(active["meta_json"])) if active else ""
        display_code=active_code or code(selected_meta or {})
        if not display_code:
            for row in cx.execute("SELECT meta_json FROM sessions ORDER BY id DESC"):
                display_code=code(json.loads(row["meta_json"]))
                if display_code: break
        return active_code,display_code

    def header_ppe_code(self):
        with self.read() as cx:
            return self.ppe_codes(cx)[1]

    @staticmethod
    def bump(cx):
        revision = Database.get_setting(cx,"revision",0) + 1
        Database.set_setting(cx,"revision",revision)
        return revision

    @staticmethod
    def check_revision(cx, expected):
        if expected is not None and expected != Database.get_setting(cx,"revision",1):
            raise DomainError("Настройки уже изменены в другом окне. Загрузите актуальные данные перед сохранением.",409)

    def initialize(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        for category in ["instructions", "sounds"]:
            (self.data_dir/"media"/category).mkdir(parents=True, exist_ok=True)
        cx = self.connect()
        try:
            cx.execute("PRAGMA journal_mode=WAL")
            cx.executescript('''
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,exam_date TEXT NOT NULL DEFAULT '',meta_json TEXT NOT NULL DEFAULT '{}',values_json TEXT NOT NULL DEFAULT '{}',created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS subjects(id TEXT PRIMARY KEY,full_name TEXT NOT NULL,short_name TEXT NOT NULL DEFAULT '',code TEXT NOT NULL DEFAULT '',audio_file TEXT NOT NULL DEFAULT '',profile TEXT NOT NULL DEFAULT 'standard',status_codes TEXT);
            CREATE TABLE IF NOT EXISTS room_registry(number TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS rooms(session_id INTEGER NOT NULL REFERENCES sessions(id),number TEXT NOT NULL,subject_id TEXT REFERENCES subjects(id),PRIMARY KEY(session_id,number));
            CREATE TABLE IF NOT EXISTS event_types(code TEXT PRIMARY KEY,label TEXT NOT NULL,kind TEXT NOT NULL CHECK(kind IN ('status','request','service')),panel_group TEXT NOT NULL CHECK(panel_group IN ('normal','special')),severity TEXT NOT NULL,color TEXT NOT NULL,sound_file TEXT NOT NULL DEFAULT '',volume REAL NOT NULL DEFAULT .7,enabled INTEGER NOT NULL DEFAULT 1,show_in_table INTEGER NOT NULL DEFAULT 0,sort_order INTEGER NOT NULL DEFAULT 100,built_in INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,external_id TEXT UNIQUE,session_id INTEGER NOT NULL REFERENCES sessions(id),room TEXT NOT NULL,type_code TEXT NOT NULL REFERENCES event_types(code),kind TEXT NOT NULL,label TEXT NOT NULL,severity TEXT NOT NULL,color TEXT NOT NULL,occurred_at TEXT NOT NULL,imported INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS events_session ON events(session_id,id);
            CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,event_id INTEGER UNIQUE NOT NULL REFERENCES events(id),state TEXT NOT NULL CHECK(state IN ('new','in_progress','done','cancelled')),updated_at TEXT NOT NULL,actor TEXT NOT NULL DEFAULT '',accepted_at TEXT,done_at TEXT,revision INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS room_status(session_id INTEGER NOT NULL REFERENCES sessions(id),room TEXT NOT NULL,type_code TEXT NOT NULL REFERENCES event_types(code),event_id INTEGER NOT NULL REFERENCES events(id),PRIMARY KEY(session_id,room,type_code));
            CREATE TABLE IF NOT EXISTS hq_marks(
                session_id INTEGER NOT NULL,
                room TEXT NOT NULL,
                type_code TEXT NOT NULL REFERENCES event_types(code),
                PRIMARY KEY(session_id,room,type_code),
                FOREIGN KEY(session_id,room) REFERENCES rooms(session_id,number)
                    ON DELETE CASCADE ON UPDATE CASCADE
            );
            CREATE TRIGGER IF NOT EXISTS reset_hq_marks_on_subject_change
            AFTER UPDATE OF subject_id ON rooms WHEN OLD.subject_id IS NOT NEW.subject_id
            BEGIN
                DELETE FROM hq_marks WHERE session_id=NEW.session_id AND room=NEW.number;
            END;
            CREATE TABLE IF NOT EXISTS receipts(message_id TEXT PRIMARY KEY,session_id INTEGER NOT NULL,room TEXT NOT NULL,type_code TEXT NOT NULL,response_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT,request_id TEXT,action TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL,detail TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS media(category TEXT NOT NULL,name TEXT NOT NULL,sha256 TEXT NOT NULL,size INTEGER NOT NULL,mime TEXT NOT NULL,PRIMARY KEY(category,name));
            CREATE TABLE IF NOT EXISTS admins(username TEXT PRIMARY KEY,password_hash TEXT NOT NULL,salt TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS event_ack(event_id INTEGER PRIMARY KEY REFERENCES events(id),actor TEXT NOT NULL,at TEXT NOT NULL);
            ''')
        finally:
            cx.close()
        with self.read() as cx:
            backup_needed=self.get_setting(cx,"initialized",False) and not self.get_setting(cx,"ux_201_applied",False)
        if backup_needed:
            folder=self.data_dir/"backups"
            folder.mkdir(exist_ok=True)
            self.backup_to(folder/("before_2_0_1_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3"))
        with self.read() as cx:
            backup_202=self.get_setting(cx,"initialized",False) and not self.get_setting(cx,"catalog_202_applied",False)
        if backup_202:
            folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
            self.backup_to(folder/("before_2_0_2_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3"))
        with self.read() as cx:
            backup_203=self.get_setting(cx,"initialized",False) and not self.get_setting(cx,"workflow_203_applied",False)
        if backup_203:
            folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
            self.backup_to(folder/("before_2_0_3_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3"))
        with self.read() as cx:
            backup_205=self.get_setting(cx,"initialized",False) and not self.get_setting(cx,"room_registry_205_applied",False)
        if backup_205:
            folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
            self.backup_to(folder/("before_2_0_5_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3"))
        with self.read() as cx:
            backup_206=self.get_setting(cx,"initialized",False) and self.get_setting(cx,"schema_version",0)<6
        if backup_206:
            folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
            self.backup_to(folder/("before_2_0_6_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3"))
        with self.read() as cx:
            upgrade_import=self.get_setting(cx,"initialized",False) and not self.get_setting(cx,"pdf_import_2010_applied",False)
        if upgrade_import:
            folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
            self.backup_to(folder/("before_2_0_10_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3"))
        with self.write() as cx:
            if not self.get_setting(cx,"initialized",False):
                self._migrate(cx)
                self.set_setting(cx,"initialized",True)
                self.set_setting(cx,"schema_version",1)
            if "repeat_of" not in {row[1] for row in cx.execute("PRAGMA table_info(events)")}:
                cx.execute("ALTER TABLE events ADD COLUMN repeat_of INTEGER REFERENCES events(id)")
            if not self.get_setting(cx,"ux_201_applied",False):
                stamp=now()
                for row in cx.execute("SELECT id FROM requests WHERE state='in_progress'").fetchall():
                    cx.execute("UPDATE requests SET state='new',updated_at=?,revision=revision+1 WHERE id=?",(stamp,row["id"]))
                    cx.execute("INSERT INTO audit(request_id,action,actor,at,detail) VALUES(?,?,?,?,?)",(row["id"],"request.new","Обновление 2.0.1",stamp,dumps({"previous":"in_progress","reason":"Упрощение состояний заявок"})))
                notifications=self.get_setting(cx,"notifications",{})
                self.set_setting(cx,"notifications",{**notifications,"hold_seconds":5})
                self.set_setting(cx,"ux_201_applied",True)
                self.set_setting(cx,"schema_version",2)
                self.bump(cx)
            columns={row[1] for row in cx.execute("PRAGMA table_info(subjects)")}
            for name,default in [("exam_kind","custom"),("room_role","standard"),("preset_key",""),("audio_group","")]:
                if name not in columns: cx.execute(f"ALTER TABLE subjects ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'")
            if "default_status_codes" not in columns: cx.execute("ALTER TABLE subjects ADD COLUMN default_status_codes TEXT")
            if "audio_group_label" not in columns: cx.execute("ALTER TABLE subjects ADD COLUMN audio_group_label TEXT NOT NULL DEFAULT ''")
            if "placement" not in {row[1] for row in cx.execute("PRAGMA table_info(event_types)")}:
                cx.execute("ALTER TABLE event_types ADD COLUMN placement TEXT NOT NULL DEFAULT ''")
            if not self.get_setting(cx,"catalog_202_applied",False):
                cx.execute("UPDATE event_types SET placement=CASE WHEN panel_group='special' THEN 'special' WHEN kind='request' THEN 'call' ELSE 'control' END WHERE placement=''")
                for old in cx.execute("SELECT * FROM subjects").fetchall():
                    preset=match_legacy(old)
                    if not preset: continue
                    name=preset["full_name"] if old["full_name"].lower() in {"устный","подготовка"} else old["full_name"]
                    statuses=old["status_codes"] if old["status_codes"] is not None else dumps(preset["status_codes"])
                    cx.execute("UPDATE subjects SET exam_kind=?,room_role=?,preset_key=?,audio_group=?,full_name=?,status_codes=?,default_status_codes=?,audio_group_label=? WHERE id=?",(preset["exam_kind"],preset["room_role"],preset["preset_key"],preset["audio_group"],name,statuses,dumps(preset["status_codes"]),preset["audio_group_label"],old["id"]))
                present={r[0] for r in cx.execute("SELECT preset_key FROM subjects")}
                for row in BUILTIN["items"]:
                    if row["preset_key"] not in present:
                        recordings={r[0] for r in cx.execute("SELECT DISTINCT audio_file FROM subjects WHERE audio_group=? AND audio_file!=''",(row["audio_group"],))}
                        recording=next(iter(recordings)) if len(recordings)==1 else ""
                        cx.execute("INSERT INTO subjects(id,full_name,short_name,code,audio_file,profile,status_codes,exam_kind,room_role,preset_key,audio_group,default_status_codes,audio_group_label) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",(row["id"],row["full_name"],row["short_name"],row["code"],recording,row["profile"],dumps(row["status_codes"]),row["exam_kind"],row["room_role"],row["preset_key"],row["audio_group"],dumps(row["status_codes"]),row["audio_group_label"]))
                self.set_setting(cx,"catalog_202_applied",True)
                self.set_setting(cx,"catalog_version",BUILTIN["version"])
                self.set_setting(cx,"schema_version",3)
                self.bump(cx)
            if "organization_ids_json" not in {r[1] for r in cx.execute("PRAGMA table_info(rooms)")}:
                cx.execute("ALTER TABLE rooms ADD COLUMN organization_ids_json TEXT")
            if "system_event" not in {r[1] for r in cx.execute("PRAGMA table_info(event_types)")}:
                cx.execute("ALTER TABLE event_types ADD COLUMN system_event INTEGER NOT NULL DEFAULT 0")
            event_columns={r[1] for r in cx.execute("PRAGMA table_info(events)")}
            if "action" not in event_columns: cx.execute("ALTER TABLE events ADD COLUMN action TEXT NOT NULL DEFAULT 'submitted'")
            if "related_request_id" not in event_columns: cx.execute("ALTER TABLE events ADD COLUMN related_request_id TEXT")
            if not self.get_setting(cx,"workflow_203_applied",False):
                definition=next(x for x in EVENT_PRESET["items"] if x["code"]=="board_request_cancelled")
                cx.execute("INSERT OR IGNORE INTO event_types(code,label,kind,panel_group,severity,color,sound_file,volume,enabled,show_in_table,sort_order,built_in,placement,system_event) VALUES(?,?,'service','special','info','blue',?,.65,1,0,95,1,'special',1)",(definition["code"],definition["label"],definition["sound_file"]))
                cx.execute("UPDATE event_types SET system_event=1 WHERE code='board_request_cancelled'")
                for session in cx.execute("SELECT id,meta_json FROM sessions").fetchall():
                    meta=json.loads(session["meta_json"]);meta["organizations"]=normalize_organizations(meta)
                    # Keep the old exact text until an explicit save. Room output is structured.
                    cx.execute("UPDATE sessions SET meta_json=? WHERE id=?",(dumps(meta),session["id"]))
                    ids=[row["id"] for row in meta["organizations"]]
                    cx.execute("UPDATE rooms SET organization_ids_json=? WHERE session_id=? AND organization_ids_json IS NULL",(dumps(ids),session["id"]))
                self.set_setting(cx,"workflow_203_applied",True)
                self.set_setting(cx,"schema_version",4)
                self.bump(cx)
            if not self.get_setting(cx,"room_registry_205_applied",False):
                cx.execute("INSERT OR IGNORE INTO room_registry(number) SELECT DISTINCT number FROM rooms")
                self.set_setting(cx,"room_registry_205_applied",True)
                self.set_setting(cx,"schema_version",5)
                self.bump(cx)
        with self.write() as cx:
            room_columns={r[1] for r in cx.execute("PRAGMA table_info(rooms)")}
            for name,definition in [("class_code","TEXT"),("class_category","TEXT NOT NULL DEFAULT ''"),("class_values_json","TEXT NOT NULL DEFAULT '[]'"),("import_sources_json","TEXT NOT NULL DEFAULT '[]'"),("import_details_json","TEXT NOT NULL DEFAULT '{}'")]:
                if name not in room_columns: cx.execute(f"ALTER TABLE rooms ADD COLUMN {name} {definition}")
            if "board_epoch" not in {r[1] for r in cx.execute("PRAGMA table_info(sessions)")}:
                cx.execute("ALTER TABLE sessions ADD COLUMN board_epoch INTEGER NOT NULL DEFAULT 0")
            cx.execute("CREATE TABLE IF NOT EXISTS import_drafts(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,draft_key TEXT NOT NULL,packet_json TEXT NOT NULL,PRIMARY KEY(session_id,draft_key))")
            cx.execute("CREATE INDEX IF NOT EXISTS events_session_room ON events(session_id,room)")
            if not self.get_setting(cx,"pdf_import_2010_applied",False):
                self.set_setting(cx,"pdf_import_2010_applied",True)
                self.bump(cx)
            self.set_setting(cx,"schema_version",7)
        with self.write() as cx:
            if not self.get_setting(cx,"organization_codes_2015_applied",False):
                changes=[]
                for session in cx.execute("SELECT id,meta_json FROM sessions").fetchall():
                    meta=json.loads(session["meta_json"])
                    organizations=normalize_organizations(meta)
                    if organizations!=meta.get("organizations"):
                        meta["organizations"]=organizations
                        meta["org_text"]=render_organizations(organizations,[row["id"] for row in organizations])
                        changes.append((dumps(meta),session["id"]))
                if changes:
                    folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
                    self.backup_to(folder/("before_organization_codes_2015_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3"))
                    cx.executemany("UPDATE sessions SET meta_json=? WHERE id=?",changes)
                    self.bump(cx)
                self.set_setting(cx,"organization_codes_2015_applied",True)
        with self.write() as cx:
            if not self.get_setting(cx,"organization_grid_2015_applied",False):
                template=self.get_setting(cx,"template",{})
                fields=template.get("fields",[])
                if (template.get("image")==DEFAULT_TEMPLATE["image"]
                        and not any(f.get("id")=="organization_code" for f in fields)):
                    folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
                    self.backup_to(folder/("before_organization_grid_2015_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3"))
                    field=dict(next(f for f in DEFAULT_TEMPLATE["fields"] if f["id"]=="organization_code"))
                    position=next((i+1 for i,f in enumerate(fields) if f.get("id")=="region_code"),0)
                    template["fields"]=[*fields[:position],field,*fields[position:]]
                    self.set_setting(cx,"template",template)
                    self.bump(cx)
                self.set_setting(cx,"organization_grid_2015_applied",True)
        with self.write() as cx:
            if 'duration_minutes' not in {r[1] for r in cx.execute('PRAGMA table_info(subjects)')}:
                cx.execute("ALTER TABLE subjects ADD COLUMN duration_minutes INTEGER")
                self.bump(cx)
            defaults = [(s["duration_minutes"], s["preset_key"]) for s in BUILTIN["items"] if s.get("duration_minutes")]
            if defaults and not self.get_setting(cx, "duration_defaults_applied", False):
                cx.executemany("UPDATE subjects SET duration_minutes=? WHERE preset_key=? AND duration_minutes IS NULL",defaults)
                self.set_setting(cx, "duration_defaults_applied", True)
                self.bump(cx)
            if 'extra_minutes' not in room_columns:
                cx.execute("ALTER TABLE rooms ADD COLUMN extra_minutes INTEGER NOT NULL DEFAULT 0")
            if 'timing_json' not in room_columns:
                cx.execute("ALTER TABLE rooms ADD COLUMN timing_json TEXT NOT NULL DEFAULT '{}'")
            # A new assignment must never inherit a running clock or its automatic status.
            for operation, condition, suffix in [
                ("DELETE", "", "delete"),
                ("UPDATE OF subject_id", "WHEN OLD.subject_id IS NOT NEW.subject_id", "change")
            ]:
                reset = """UPDATE rooms SET timing_json='{}',extra_minutes=0
                           WHERE session_id=NEW.session_id AND number=NEW.number;""" if suffix == "change" else ""
                cx.execute(f"""CREATE TRIGGER IF NOT EXISTS timing_{suffix} AFTER {operation} ON rooms {condition}
                    BEGIN
                        DELETE FROM room_status WHERE session_id=OLD.session_id AND room=OLD.number
                            AND type_code='exam_started' AND event_id=json_extract(OLD.timing_json,'$.event_id');
                        {reset}
                    END""")
        self.scan_media()
        instruction_names.migrate_names(self)

    def _legacy(self, name, default):
        path = self.data_dir / name
        if not path.exists():
            return default
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError,ValueError) as exc:
            raise RuntimeError(f"Миграция остановлена: не удалось прочитать {name}. Исходный файл сохранён. {exc}") from exc
        if not isinstance(value,dict):
            raise RuntimeError(f"Миграция остановлена: {name} должен содержать объект JSON")
        return value

    def _migrate(self,cx):
        legacy = {name:self._legacy(name,{}) for name in LEGACY_FILES}
        present = [self.data_dir/name for name in LEGACY_FILES if (self.data_dir/name).exists()]
        if present:
            backup = self.data_dir/"backups"/("legacy_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
            backup.mkdir(parents=True)
            for path in present:
                shutil.copy2(path,backup/path.name)
        sounds = {}
        for key,folder in [("status","alerts_status"),("requests","alerts_requests"),("special","alerts_king")]:
            bank = self.static_dir/"audio"/folder
            for path in sorted(bank.glob("*")) if bank.exists() else []:
                if path.is_file() and path.suffix.lower() in {".mp3",".wav",".ogg",".m4a"}:
                    name = key+"__"+path.name
                    target=self.data_dir/"media/sounds"/name
                    if not target.exists(): shutil.copy2(path,target)
                    sounds.setdefault(key,name)
        old_instructions=self.data_dir/"instructions"
        if old_instructions.exists():
            for path in old_instructions.iterdir():
                if path.is_file():
                    target=self.data_dir/"media/instructions"/path.name
                    if not target.exists(): shutil.copy2(path,target)
        for definition in EVENT_PRESET["items"]:
            group="special" if definition["placement"]=="special" else "normal"
            sound=definition.get("sound_file") or sounds.get(definition.get("sound_group"),"")
            cx.execute("INSERT INTO event_types(code,label,kind,panel_group,severity,color,sound_file,sort_order,show_in_table,built_in,enabled,volume) VALUES(?,?,?,?,?,?,?,?,?,1,?,?)",(definition["code"],definition["label"],definition["kind"],group,definition["severity"],definition["color"],sound,definition["sort_order"],int(definition["show_in_table"]),int(definition["enabled"]),definition["volume"]))
        meta = legacy["data.json"].get("meta",{})
        values = legacy["data.json"].get("values",{})
        day = str(meta.get("exam_date",datetime.now(MOSCOW).strftime("%d.%m.%Y")))
        session_id=cx.execute("INSERT INTO sessions(name,exam_date,meta_json,values_json,created_at) VALUES(?,?,?,?,?)",("Экзамен "+day,day,dumps(meta),dumps(values),now())).lastrowid
        self.set_setting(cx,"active_session",session_id)
        self.set_setting(cx,"revision",1)
        self.set_setting(cx,"template",legacy["template.json"] or DEFAULT_TEMPLATE)
        self.set_setting(cx,"ui",{**UI_DEFAULTS,**legacy["ui_config.json"]})
        self.set_setting(cx,"notifications",{"hold_seconds":5,"default_volume":0.7})
        for item in legacy["subjects.json"].get("items",[]):
            name=str(item.get("full_name","")).strip()
            profile="listening" if name.lower()=="устный" else "preparation" if name.lower()=="подготовка" else "standard"
            cx.execute("INSERT INTO subjects(id,full_name,short_name,code,audio_file,profile) VALUES(?,?,?,?,?,?)",(str(item["id"]),name,str(item.get("short_name","")),str(item.get("code","")),str(item.get("audio_file","")),profile))
        for item in legacy["room_subjects.json"].get("items",[]):
            room=str(item.get("room","")).strip()
            subject=str(item.get("subject_id","")).strip() or None
            if room: cx.execute("INSERT INTO rooms(session_id,number,subject_id) VALUES(?,?,?)",(session_id,room,subject))
        known={x[0] for x in cx.execute("SELECT code FROM event_types")}
        def event(room,code,stamp,external_id=None):
            if code=="king_call": code="super_specialist"
            if code not in known:
                cx.execute("INSERT INTO event_types(code,label,kind,panel_group,severity,color,enabled) VALUES(?,?,'request','special','info','blue',0)",(code,code))
                known.add(code)
            definition=cx.execute("SELECT * FROM event_types WHERE code=?",(code,)).fetchone()
            return cx.execute("INSERT INTO events(external_id,session_id,room,type_code,kind,label,severity,color,occurred_at,imported) VALUES(?,?,?,?,?,?,?,?,?,1)",(external_id,session_id,room,code,definition["kind"],definition["label"],definition["severity"],definition["color"],legacy_time(stamp))).lastrowid
        for item in legacy["status_events.json"].get("items",[]):
            event(str(item["auditory"]),str(item["event_type"]),str(item["event_at"]),"legacy-status-"+str(item.get("id",uuid.uuid4().hex)))
        for item in legacy["stats.json"].get("items",[]):
            room=str(item["auditory"])
            for code in ["print_started","print_finished","exam_finished","listening_finished"]:
                if not item.get(code): continue
                stamp=legacy_time(item[code])
                matching=cx.execute("SELECT id FROM events WHERE session_id=? AND room=? AND type_code=? AND occurred_at=? ORDER BY id DESC LIMIT 1",(session_id,room,code,stamp)).fetchone()
                eid=matching[0] if matching else event(room,code,item[code])
                cx.execute("INSERT INTO room_status VALUES(?,?,?,?)",(session_id,room,code,eid))
        for item in legacy["requests.json"].get("items",[]):
            eid=event(str(item["auditory"]),str(item["request_type"]),str(item["requested_at"]),"legacy-request-"+str(item.get("id",uuid.uuid4().hex)))
            state="done" if item.get("processed") else "new"
            cx.execute("INSERT INTO requests(id,event_id,state,updated_at,actor,done_at) VALUES(?,?,?,?,?,?)",(str(item.get("id") or uuid.uuid4().hex),eid,state,legacy_time(item["requested_at"]),"Импорт",legacy_time(item["requested_at"]) if state=="done" else None))
        self.set_setting(cx,"migration",{"at":now(),"source_files":[p.name for p in present],"version":VERSION})

    def scan_media(self):
        with self.write() as cx:
            for category in ["instructions","sounds"]:
                for path in (self.data_dir/"media"/category).iterdir():
                    if path.is_file() and not path.name.startswith("."):
                        if cx.execute("SELECT 1 FROM media WHERE category=? AND name=?",(category,path.name)).fetchone():
                            continue
                        with path.open("rb") as source:
                            sha=hashlib.file_digest(source,"sha256").hexdigest()
                        cx.execute("INSERT INTO media VALUES(?,?,?,?,?) ON CONFLICT(category,name) DO UPDATE SET sha256=excluded.sha256,size=excluded.size,mime=excluded.mime",(category,path.name,sha,path.stat().st_size,mimetypes.guess_type(path.name)[0] or "application/octet-stream"))

    @staticmethod
    def media_item(row):
        d=dict(row)
        d["url"]="/media/"+d["category"]+"/"+quote(d["name"])+"?v="+d["sha256"]
        return d

    def media_list(self):
        with self.read() as cx:
            return [self.media_item(r) for r in cx.execute("SELECT * FROM media ORDER BY category,name COLLATE NOCASE")]

    @staticmethod
    def definition(row):
        d=dict(row)
        for key in ["enabled","show_in_table","built_in","system_event"]: d[key]=bool(d[key])
        d["placement"]=d.get("placement") or ("special" if d["panel_group"]=="special" else "call" if d["kind"]=="request" else "control")
        return d

    def definitions(self):
        with self.read() as cx:
            return [self.definition(r) for r in cx.execute("SELECT * FROM event_types ORDER BY sort_order,code")]

    @staticmethod
    def subject(row):
        d=dict(row)
        d["status_codes"]=json.loads(d["status_codes"]) if d["status_codes"] is not None else None
        d["default_status_codes"]=json.loads(d["default_status_codes"]) if d.get("default_status_codes") is not None else None
        return d

    def subjects(self):
        with self.read() as cx:
            return [self.subject(r) for r in cx.execute("SELECT * FROM subjects ORDER BY rowid")]

    def preview_preset(self,value,reset=False):
        try:
            preset=validate_preset(value)
            with self.read() as cx:
                current=[self.subject(r) for r in cx.execute("SELECT * FROM subjects ORDER BY rowid")]
                items,counts=merge_preset(current,preset,reset)
                valid={r[0] for r in cx.execute("SELECT code FROM event_types WHERE kind IN ('status','service')")}
                if any(not set(r["status_codes"])<=valid for r in preset["items"]): raise DomainError("В пресете указан неизвестный статус",422)
                revision=self.get_setting(cx,"revision",1)
        except ValueError as exc: raise DomainError(str(exc),422) from exc
        return {"ok":True,"items":items,"counts":counts,"revision":revision}

    @staticmethod
    def definitions_for_table(cx,rooms):
        used={code for room in rooms for code in room["allowed_codes"]}
        historical={code for room in rooms for code in room["statuses"]}
        return [dict(row) for row in cx.execute("SELECT * FROM event_types WHERE show_in_table=1 ORDER BY sort_order,code") if row["code"] in used or row["code"] in historical]

    @staticmethod
    def event_item(row):
        return dict(row)

    @staticmethod
    def request_rows(cx,session_id):
        return [dict(r) for r in cx.execute("SELECT r.*,e.session_id,e.room,e.type_code,e.label,e.severity,e.color,e.occurred_at FROM requests r JOIN events e ON e.id=r.event_id WHERE e.session_id=? ORDER BY CASE r.state WHEN 'new' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END,e.id DESC",(session_id,))]

    @staticmethod
    def allowed_codes(cx, subject):
        if not subject or not subject["subject_id"]: return []
        data=dict(subject)
        selected=set(json.loads(data["status_codes"]) if data["status_codes"] is not None else default_statuses(data))
        result=[]
        for row in cx.execute("SELECT * FROM event_types WHERE enabled=1 AND system_event=0 ORDER BY sort_order,code"):
            if row["code"]=="extra_print" and not selected.intersection({"print_started","print_finished"}): continue
            if row["placement"]=="special" or row["kind"]!="status" or row["code"] in selected: result.append(row["code"])
        return result

    def snapshot(self, session_id=None):
        with self.read() as cx:
            sid=int(session_id or self.active_id(cx))
            session=cx.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone()
            if not session: raise DomainError("День экзамена не найден",404)
            session=dict(session)
            session["meta"]=json.loads(session.pop("meta_json"));session["values"]=json.loads(session.pop("values_json"))
            active_ppe_code,header_ppe_code=self.ppe_codes(cx,session["meta"])
            marks = {}
            for number, code in cx.execute("SELECT room,type_code FROM hq_marks WHERE session_id=?", (sid,)):
                marks.setdefault(number, []).append(code)
            mark_seq = self.get_setting(cx, "hq_mark_seq", 0)
            rooms=[]
            for r in cx.execute("SELECT r.number,r.subject_id,r.extra_minutes,r.timing_json,s.duration_minutes,s.full_name,s.short_name,s.code,s.audio_file,s.profile,s.status_codes,s.exam_kind,s.room_role,s.preset_key,s.audio_group,s.default_status_codes,r.organization_ids_json,r.class_code,r.class_category,r.class_values_json,r.import_sources_json,r.import_details_json,EXISTS(SELECT 1 FROM events e WHERE e.session_id=r.session_id AND e.room=r.number) AS has_history FROM rooms r LEFT JOIN subjects s ON s.id=r.subject_id WHERE r.session_id=?",(sid,)):
                item=dict(r)
                item["timing"]=json.loads(item.pop("timing_json"))
                selected=item.pop("organization_ids_json")
                item["class_values"]=json.loads(item.pop("class_values_json"))
                item["import_sources"]=json.loads(item.pop("import_sources_json"))
                item["import_details"]=json.loads(item.pop("import_details_json"))
                item["has_history"]=bool(item["has_history"])
                item["organization_ids"]=json.loads(selected) if selected is not None else [o["id"] for o in session["meta"].get("organizations",[])]
                item["allowed_codes"]=self.allowed_codes(cx,r)
                item["hq_marks"] = marks.get(item["number"], [])
                item["hq_mark_seq"] = mark_seq
                item["statuses"]={r["type_code"]:dict(r) for r in cx.execute("SELECT e.id,e.type_code,e.label,e.occurred_at FROM room_status st JOIN events e ON e.id=st.event_id WHERE st.session_id=? AND st.room=?",(sid,item["number"]))}
                rooms.append(item)
            rooms.sort(key=lambda r:room_key(r["number"]))
            import_drafts=[{"key":r["draft_key"],"packet":json.loads(r["packet_json"])} for r in cx.execute("SELECT draft_key,packet_json FROM import_drafts WHERE session_id=? ORDER BY draft_key",(sid,))]
            return {"ok":True,"version":VERSION,"revision":self.get_setting(cx,"revision",1),"active_session_id":self.active_id(cx),"active_ppe_code":active_ppe_code,"header_ppe_code":header_ppe_code,"session":session,"import_drafts":import_drafts,"sessions":[dict(r) for r in cx.execute("SELECT id,name,exam_date,created_at FROM sessions ORDER BY id DESC")],"rooms":rooms,"room_registry":self.registry_rows(cx),"subjects":[self.subject(r) for r in cx.execute("SELECT * FROM subjects ORDER BY rowid")],"event_types":[self.definition(r) for r in cx.execute("SELECT * FROM event_types ORDER BY sort_order,code")],"requests":self.request_rows(cx,sid),"events":[dict(r) for r in cx.execute("SELECT * FROM events WHERE session_id=? ORDER BY id DESC LIMIT 200",(sid,))],"cursor":cx.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0],"media":[self.media_item(r) for r in cx.execute("SELECT * FROM media ORDER BY category,name")],"template":self.get_setting(cx,"template",{}),"ui":self.get_setting(cx,"ui",UI_DEFAULTS),"display":self.display_config(cx),"notifications":self.get_setting(cx,"notifications",{}),"migration":self.get_setting(cx,"migration",{}),"server_time":now(),"catalog":BUILTIN,"table_columns":[d["code"] for d in self.definitions_for_table(cx,rooms)],"unseen_events":[dict(r) for r in cx.execute("SELECT e.* FROM events e LEFT JOIN event_ack a ON a.event_id=e.id WHERE e.session_id=? AND e.imported=0 AND e.kind != 'request' AND a.event_id IS NULL ORDER BY e.id DESC LIMIT 100",(sid,))]}

    @staticmethod
    def registry_rows(cx):
        rows=[dict(r) for r in cx.execute("SELECT g.number,COUNT(r.session_id) AS assignments FROM room_registry g LEFT JOIN rooms r ON r.number=g.number GROUP BY g.number")]
        return sorted(rows,key=lambda r:room_key(r["number"]))

    def room_registry(self):
        with self.read() as cx: return self.registry_rows(cx)

    def save_room_registry(self,items,expected_revision=None,actor="admin"):
        if not isinstance(items,list) or len(items)>1000 or any(not isinstance(x,dict) for x in items):
            raise DomainError("Некорректный реестр кабинетов",422)
        numbers=[]
        for i,item in enumerate(items):
            number=str(item.get("number","")).strip()
            if not number or len(number)>40 or number in {".",".."} or any(ord(c)<32 or c in '/\\?#&<>:"|*' for c in number):
                raise DomainError(f"Строка {i+1}: укажите допустимый номер кабинета",422)
            if number in numbers: raise DomainError(f"Кабинет {number} указан повторно",422)
            numbers.append(number)
        with self.write() as cx:
            self.check_revision(cx,expected_revision)
            existing={r[0] for r in cx.execute("SELECT number FROM room_registry")}
            sources=set();renames=[]
            for item,number in zip(items,numbers):
                source=item.get("original_number",number if number in existing else None)
                if "original_number" in item and (not isinstance(source,str) or source not in existing):
                    raise DomainError("Исходный кабинет не найден. Обновите реестр и повторите изменение.",409)
                if source is not None:
                    if source in sources: raise DomainError(f"Кабинет {source} изменён несколько раз",422)
                    sources.add(source)
                    if source!=number:
                        if number in existing: raise DomainError(f"Кабинет {number} уже есть в реестре",409)
                        for table,column in [("rooms","number"),("events","room"),("room_status","room"),("receipts","room")]:
                            if cx.execute(f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1",(number,)).fetchone():
                                raise DomainError(f"Номер {number} уже используется в назначениях или истории. Выберите другой номер.",409)
                        renames.append((source,number))
            removed=existing-sources
            for number in removed:
                if cx.execute("SELECT 1 FROM rooms WHERE number=? LIMIT 1",(number,)).fetchone():
                    raise DomainError(f"Кабинет {number} назначен на экзамен. Сначала уберите его назначения.",409)
            if renames:
                folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
                backup=folder/("before_rename_rooms_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3")
                self.backup_to(backup)
                for source,number in renames:
                    receipts=cx.execute("SELECT message_id,response_json FROM receipts WHERE room=?",(source,)).fetchall()
                    for receipt in receipts:
                        try:
                            response=json.loads(receipt["response_json"])
                            if not isinstance(response,dict): raise ValueError("Receipt is not an object")
                        except (ValueError,TypeError):
                            raise DomainError("История подтверждений повреждена. Переименование отменено.",409)
                        for value in [response,response.get("event"),response.get("request")]:
                            if isinstance(value,dict) and value.get("room")==source: value["room"]=number
                        cx.execute("UPDATE receipts SET room=?,response_json=? WHERE message_id=?",(number,dumps(response),receipt["message_id"]))
                    cx.execute("UPDATE rooms SET number=? WHERE number=?",(number,source))
                    cx.execute("UPDATE events SET room=? WHERE room=?",(number,source))
                    cx.execute("UPDATE room_status SET room=? WHERE room=?",(number,source))
                    cx.execute("UPDATE room_registry SET number=? WHERE number=?",(number,source))
                cx.execute("INSERT INTO audit(action,actor,at,detail) VALUES(?,?,?,?)",("registry.renamed",actor,now(),dumps({"renames":[{"from":old,"to":new} for old,new in renames],"backup":backup.name})))
            cx.executemany("DELETE FROM room_registry WHERE number=?",[(n,) for n in removed])
            cx.executemany("INSERT OR IGNORE INTO room_registry(number) VALUES(?)",[(n,) for n in numbers])
            return self.bump(cx)

    def viewer(self,room):
        snapshot=self.snapshot()
        room=room.strip()
        assigned=next((r for r in snapshot["rooms"] if r["number"]==room),None)
        subject=next((s for s in snapshot["subjects"] if assigned and s["id"]==assigned["subject_id"]),None)
        if not room or not assigned or not subject:
            return {"ok":True,"assigned":False,"room":room,"reason":"Не указан кабинет в ссылке" if not room else "Кабинет или предмет не назначен на выбранный день экзамена","server_time":now()}
        meta=dict(snapshot["session"]["meta"])
        if assigned["class_code"] is not None: meta["class_code"]=assigned["class_code"]
        if "results_dates" in meta:
            meta["results_date"]=meta["results_dates"].get(results_date_key(subject),"")
        role=subject["room_role"]
        preparation=role=="preparation" or (role in {"","standard"} and subject["profile"]=="preparation")
        visible_room="" if preparation else room
        parts=str(meta.get("exam_date","")).split(".")
        organization=organization_display(meta.get("organizations",[]),assigned["organization_ids"],snapshot["template"],
                                          needs_review=assigned["import_details"].get("school_review",False))
        system={"region_code":meta.get("region_code",""),"ppe_code":meta.get("ppe_code",""),"class_code":meta.get("class_code",""),"room_number":visible_room,"subject_code":subject["code"],"subject_short_name":subject["short_name"],"exam_date_dd":parts[0] if len(parts)==3 else "","exam_date_mm":parts[1] if len(parts)==3 else "","exam_date_yy":parts[2][-2:] if len(parts)==3 else ""}
        system["organization_code"]=organization["organization_code"]
        definitions=[d for d in snapshot["event_types"] if d["code"] in assigned["allowed_codes"]]
        audio=next((m for m in snapshot["media"] if m["category"]=="instructions" and m["name"]==subject["audio_file"]),None)
        return {"ok":True,"assigned":True,"room":room,"subject_id":assigned["subject_id"],"timing":assigned["timing"],"duration_minutes":assigned["duration_minutes"],"extra_minutes":assigned["extra_minutes"],"session_id":snapshot["session"]["id"],"board_epoch":snapshot["session"]["board_epoch"],"revision":snapshot["revision"],"meta":{**meta,**organization,"room_number":visible_room,"subject_code":subject["code"],"subject_short_name":subject["short_name"],"subject_full_name":subject["full_name"],"active_audio":subject["audio_file"]},"values":snapshot["session"]["values"],"system_values":system,"template":snapshot["template"],"ui":snapshot["ui"],"display":snapshot["display"],"event_types":definitions,"notifications":snapshot["notifications"],"audio":audio,"statuses":assigned["statuses"],"requests":[r for r in snapshot["requests"] if r["room"]==room and r["state"] in {"new","in_progress"}],"server_time":now()}

    def exam_time(self, sid, room, epoch, subject_id, action, seq, start_text=None, *, reset_by=None):
        """Use the server clock and serialize changes from all devices in this room."""
        if (type(sid) is not int or type(epoch) is not int or not isinstance(room, str)
                or not isinstance(subject_id, str) or (reset_by is not None and action != "reset")):
            raise DomainError("Проверьте день экзамена и назначение аудитории.", 422)
        actor = reset_by or "board"
        with self.write() as cx:
            row = cx.execute("""SELECT r.*, s.*, s.id AS subject_id, d.board_epoch
                    FROM rooms r JOIN subjects s ON r.subject_id=s.id JOIN sessions d ON r.session_id=d.id
                    WHERE r.session_id=? AND r.number=?""", (sid,room)).fetchone()
            if (sid != self.active_id(cx) or not row or epoch != row["board_epoch"]
                    or row["subject_id"] != subject_id or (not reset_by and not self.display_config(cx)["auto_time"])):
                raise DomainError("Назначение или режим изменились. Обновите панель.", 409)
            before = json.loads(row["timing_json"])
            running = bool(before.get("start"))
            if action not in ("start", "correct", "reset") or type(seq) is not int:
                raise DomainError("Некорректное действие со временем.", 422)
            if seq != before.get("seq", 0) or (action == "start" and running) or (action != "start" and not running):
                raise DomainError("Время уже изменено на другой панели. Проверьте показания.", 409)
            stamp = now()
            local = datetime.fromisoformat(stamp).astimezone(MOSCOW).replace(second=0, microsecond=0)
            current = {"seq": self.get_setting(cx, "timing_seq", 0)+1}
            self.set_setting(cx, "timing_seq", current["seq"])
            event = None
            if action == "reset":
                if before.get("event_id"):
                    cx.execute("DELETE FROM room_status WHERE session_id=? AND room=? AND type_code='exam_started' AND event_id=?",
                               (sid, room, before["event_id"]))
                    cx.execute("INSERT OR IGNORE INTO event_ack VALUES(?,?,?)", (before["event_id"], actor, stamp))
            else:
                duration = before.get("duration_minutes", row["duration_minutes"])
                extra = before.get("extra_minutes", row["extra_minutes"])
                if not duration or duration+extra >= 1440:
                    raise DomainError("Уточните продолжительность экзамена в штабе.", 422)
                if action == "correct":
                    if not isinstance(start_text,str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",start_text):
                        raise DomainError("Укажите начало в формате ЧЧ:ММ.", 422)
                    hour, minute = map(int,start_text.split(":"))
                    local = datetime.fromisoformat(before["start"]).replace(hour=hour,minute=minute)
                    if before.get("event_id"):
                        current["event_id"] = before["event_id"]
                elif "exam_started" in self.allowed_codes(cx, row):
                    definition = cx.execute("SELECT * FROM event_types WHERE code='exam_started' AND kind='status'").fetchone()
                    exists = cx.execute("SELECT 1 FROM room_status WHERE session_id=? AND room=? AND type_code='exam_started'",
                                        (sid, room)).fetchone()
                    if definition and not exists:
                        eid = cx.execute("""INSERT INTO events(session_id,room,type_code,kind,label,severity,color,occurred_at)
                            VALUES(?,?,'exam_started','status',?,?,?,?)""",
                            (sid,room,definition["label"],definition["severity"],definition["color"],stamp)).lastrowid
                        cx.execute("INSERT INTO room_status VALUES(?,?,'exam_started',?)", (sid,room,eid))
                        cx.execute("DELETE FROM hq_marks WHERE session_id=? AND room=? AND type_code='exam_started'",(sid,room))
                        current["event_id"] = eid
                        event = dict(cx.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone())
                end = local + timedelta(minutes=duration+extra)
                current.update(start=local.isoformat(), end=end.isoformat(), duration_minutes=duration, extra_minutes=extra)
            cx.execute("UPDATE rooms SET timing_json=? WHERE session_id=? AND number=?", (dumps(current),sid,room))
            cx.execute("INSERT INTO audit(action,actor,at,detail) VALUES(?,?,?,?)",
                       ("time."+action, actor, stamp, dumps(dict(session_id=sid,room=room,before=before,after=current))))
            return dict(session_id=sid, room=room, subject_id=subject_id, board_epoch=epoch, timing=current,
                        reset_event=before.get("event_id") if action=="reset" else None, event=event, server_time=stamp)

    def set_hq_mark(self, sid, room, code, checked, expected_revision):
        """A desk check is never a submitted event. Write the requested state, not a toggle."""
        if (type(sid) is not int or type(checked) is not bool or type(expected_revision) is not int
                or not isinstance(room, str) or not isinstance(code, str)):
            raise DomainError("Некорректная отметка.", 422)
        with self.write() as cx:
            if sid != self.active_id(cx):
                raise DomainError("Активный день изменился.", 409)
            self.check_revision(cx, expected_revision)
            subject = cx.execute("""SELECT s.*,s.id AS subject_id FROM rooms r
                                    JOIN subjects s ON s.id=r.subject_id
                                    WHERE r.session_id=? AND r.number=?""", (sid,room)).fetchone()
            visible = cx.execute("""SELECT 1 FROM event_types WHERE code=? AND show_in_table=1
                                    AND kind IN ('status','service')""", (code,)).fetchone()
            if not visible or code not in self.allowed_codes(cx,subject):
                raise DomainError("Эта отметка для аудитории недоступна.", 422)
            key = (sid,room,code)
            if cx.execute("SELECT 1 FROM room_status WHERE session_id=? AND room=? AND type_code=?",key).fetchone():
                raise DomainError("Статус уже передан из аудитории.", 409)
            if checked:
                cx.execute("INSERT OR IGNORE INTO hq_marks(session_id,room,type_code) VALUES(?,?,?)",key)
            else:
                cx.execute("DELETE FROM hq_marks WHERE session_id=? AND room=? AND type_code=?",key)
            # Independent of the configuration revision so open preparation forms stay valid.
            seq = self.get_setting(cx, "hq_mark_seq", 0) + 1
            self.set_setting(cx, "hq_mark_seq", seq)
            marks = [r[0] for r in cx.execute("SELECT type_code FROM hq_marks WHERE session_id=? AND room=?",
                                             (sid,room))]
            return dict(session_id=sid, room=room, revision=expected_revision, marks=marks, seq=seq)

    def submit(self,room,code,message_id,session_id,repeat_notice=False):
        if not re.fullmatch(r"[A-Za-z0-9_-]{12,120}",message_id or ""):
            raise DomainError("Некорректный идентификатор отправки",422)
        with self.write() as cx:
            active=self.active_id(cx)
            if int(session_id)!=active: raise DomainError("День экзамена изменён. Дождитесь обновления панели и повторите отправку.",409)
            assigned=cx.execute("SELECT s.*,s.id AS subject_id FROM rooms r JOIN subjects s ON s.id=r.subject_id WHERE r.session_id=? AND r.number=?",(active,room)).fetchone()
            if not assigned: raise DomainError("Аудитория не назначена на экзамен",403)
            definition=cx.execute("SELECT * FROM event_types WHERE code=? AND enabled=1",(code,)).fetchone()
            if not definition or code not in self.allowed_codes(cx,assigned): raise DomainError("Это событие недоступно для данной аудитории",403)
            receipt=cx.execute("SELECT * FROM receipts WHERE message_id=?",(message_id,)).fetchone()
            if receipt:
                if receipt["room"]!=room or receipt["type_code"]!=code or receipt["session_id"]!=active:
                    raise DomainError("Идентификатор уже использован для другого сообщения",409)
                response=json.loads(receipt["response_json"])
                if response.get("action","submit")!="submit": raise DomainError("Идентификатор уже использован для другого действия",409)
                request_id=response.get("request",{}).get("id") if response.get("request") else None
                current=cx.execute("SELECT r.*,e.session_id,e.room,e.type_code,e.label,e.severity,e.color,e.occurred_at FROM requests r JOIN events e ON e.id=r.event_id WHERE r.id=?",(request_id,)).fetchone()
                response["request"]=dict(current) if current else None
                return {**response,"duplicate":True}
            existing=None
            if definition["kind"]=="request":
                existing=cx.execute("SELECT e.id FROM events e JOIN requests r ON r.event_id=e.id WHERE e.session_id=? AND e.room=? AND e.type_code=? AND r.state IN ('new','in_progress') ORDER BY e.id DESC LIMIT 1",(active,room,code)).fetchone()
            else:
                existing=cx.execute("SELECT event_id AS id FROM room_status WHERE session_id=? AND room=? AND type_code=?",(active,room,code)).fetchone()
            repeated=bool(existing and repeat_notice)
            duplicate=bool(existing and not repeated)
            original_id=existing[0] if existing else None
            if existing and not repeated:
                eid=existing[0]
            else:
                stamp=now()
                eid=cx.execute("INSERT INTO events(session_id,room,type_code,kind,label,severity,color,occurred_at,repeat_of) VALUES(?,?,?,?,?,?,?,?,?)",(active,room,code,definition["kind"],definition["label"],definition["severity"],definition["color"],stamp,original_id if repeated else None)).lastrowid
                if definition["kind"]=="request" and not repeated:
                    cx.execute("INSERT INTO requests(id,event_id,state,updated_at) VALUES(?,?,'new',?)",(uuid.uuid4().hex,eid,stamp))
                elif not repeated:
                    cx.execute("INSERT INTO room_status VALUES(?,?,?,?)",(active,room,code,eid))
                    cx.execute("DELETE FROM hq_marks WHERE session_id=? AND room=? AND type_code=?",
                               (active,room,code))
            event=dict(cx.execute("SELECT * FROM events WHERE id=?",(eid,)).fetchone())
            req=cx.execute("SELECT r.*,e.room,e.type_code,e.label,e.severity,e.color,e.occurred_at,e.session_id FROM requests r JOIN events e ON e.id=r.event_id WHERE r.event_id=?",(original_id if repeated else eid,)).fetchone()
            response={"ok":True,"accepted":True,"duplicate":duplicate,"repeated":repeated,"event":event,"request":dict(req) if req else None,"message":"Оповещение повторено" if repeated else "Заявка уже отправлена" if duplicate and req else "Статус уже передан" if duplicate else "Заявка отправлена" if req else "Статус передан"}
            cx.execute("INSERT INTO receipts VALUES(?,?,?,?,?)",(message_id,active,room,code,dumps(response)))
        return response

    def cancel_board_request(self,room,request_id,message_id,session_id,expected_revision=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{12,120}",message_id or ""): raise DomainError("Некорректный идентификатор отмены",422)
        with self.write() as cx:
            active=self.active_id(cx)
            if int(session_id)!=active: raise DomainError("День экзамена изменён. Дождитесь обновления панели.",409)
            if not cx.execute("SELECT 1 FROM rooms WHERE session_id=? AND number=? AND subject_id IS NOT NULL",(active,room)).fetchone(): raise DomainError("Аудитория не назначена на экзамен",403)
            row=cx.execute("SELECT r.*,e.session_id,e.room,e.type_code,e.label,e.severity,e.color,e.occurred_at FROM requests r JOIN events e ON e.id=r.event_id WHERE r.id=?",(request_id,)).fetchone()
            if not row or row["room"]!=room or row["session_id"]!=active: raise DomainError("Заявка этой аудитории не найдена",404)
            receipt=cx.execute("SELECT * FROM receipts WHERE message_id=?",(message_id,)).fetchone()
            if receipt:
                value=json.loads(receipt["response_json"])
                if receipt["room"]!=room or receipt["session_id"]!=active or value.get("action")!="cancel_request" or value.get("request",{}).get("id")!=request_id:
                    raise DomainError("Идентификатор уже использован для другого действия",409)
                return {**value,"duplicate":True,"request":dict(row)}
            if row["state"]!="new":
                label="уже выполнена" if row["state"]=="done" else "уже отменена"
                raise DomainError("Заявка "+label+". Состояние панели обновится.",409)
            if expected_revision is not None and expected_revision!=row["revision"]: raise DomainError("Состояние заявки изменилось. Проверьте панель.",409)
            stamp=now();actor="Панель "+room
            label={"extra_print":"Отмена дополнительной печати","tech_spec":"Отмена вызова технического специалиста","head_ppe_gek":"Отмена вызова руководителя ППЭ / ГЭК","super_specialist":"Отмена вызова старшего технического специалиста"}.get(row["type_code"],"Отмена вызова: "+row["label"])
            cx.execute("UPDATE requests SET state='cancelled',updated_at=?,done_at=?,actor=?,revision=revision+1 WHERE id=?",(stamp,stamp,actor,request_id))
            cx.execute("INSERT INTO audit(request_id,action,actor,at,detail) VALUES(?,'request.cancelled',?,?,?)",(request_id,actor,stamp,dumps({"previous":"new","source":"board"})))
            eid=cx.execute("INSERT INTO events(session_id,room,type_code,kind,label,severity,color,occurred_at,action,related_request_id) VALUES(?,?,'board_request_cancelled','service',?,'info','blue',?,'cancelled',?)",(active,room,label,stamp,request_id)).lastrowid
            event=dict(cx.execute("SELECT * FROM events WHERE id=?",(eid,)).fetchone())
            request=dict(row);request.update(state="cancelled",updated_at=stamp,done_at=stamp,actor=actor,revision=row["revision"]+1)
            response={"ok":True,"accepted":True,"action":"cancel_request","duplicate":False,"event":event,"request":request,"message":"Допечать отменена" if row["type_code"]=="extra_print" else "Вызов отменён"}
            cx.execute("INSERT INTO receipts VALUES(?,?,?,?,?)",(message_id,active,room,"board_request_cancelled",dumps(response)))
        return response

    def update_request(self,request_id,state,actor,expected_revision=None):
        if state not in {"new","done","cancelled"}: raise DomainError("Доступны состояния: новая, выполнена, отменена",422)
        with self.write() as cx:
            old=cx.execute("SELECT * FROM requests WHERE id=?",(request_id,)).fetchone()
            if not old: raise DomainError("Заявка не найдена",404)
            if expected_revision is not None and old["revision"]!=expected_revision: raise DomainError("Заявку уже изменил другой оператор. Данные обновлены — проверьте состояние.",409)
            if state=="new":
                event=cx.execute("SELECT * FROM events WHERE id=?",(old["event_id"],)).fetchone()
                conflict=cx.execute("SELECT 1 FROM requests r JOIN events e ON e.id=r.event_id WHERE e.session_id=? AND e.room=? AND e.type_code=? AND r.id!=? AND r.state IN ('new','in_progress')",(event["session_id"],event["room"],event["type_code"],request_id)).fetchone()
                if conflict: raise DomainError("По этому вызову уже есть другая активная заявка",409)
            stamp=now()
            accepted=old["accepted_at"]
            cx.execute("UPDATE requests SET state=?,updated_at=?,actor=?,accepted_at=?,done_at=?,revision=revision+1 WHERE id=?",(state,stamp,actor,accepted,stamp if state in {"done","cancelled"} else None,request_id))
            cx.execute("INSERT INTO audit(request_id,action,actor,at,detail) VALUES(?,?,?,?,?)",(request_id,"request."+state,actor,stamp,dumps({"previous":old["state"]})))
            return dict(cx.execute("SELECT r.*,e.session_id,e.room,e.type_code,e.label,e.severity,e.color,e.occurred_at FROM requests r JOIN events e ON e.id=r.event_id WHERE r.id=?",(request_id,)).fetchone())

    def save_config(self,key,value,expected_revision=None):
        with self.write() as cx:
            self.check_revision(cx,expected_revision)
            self.set_setting(cx,key,value)
            return self.bump(cx)

    def save_subjects(self,items,expected_revision=None):
        if not isinstance(items,list) or len(items)>5000 or any(not isinstance(x,dict) for x in items): raise DomainError("Некорректный список предметов",422)
        ids=set()
        clean=[]
        for item in items:
            ident=str(item.get("id") or "subject_"+uuid.uuid4().hex[:12]).strip()
            name=str(item.get("full_name","")).strip()
            if not name or len(name)>200 or ident in ids: raise DomainError("Укажите уникальные ID и названия предметов",422)
            ids.add(ident)
            profile=item.get("profile","standard")
            if profile not in {"standard","listening","preparation"}: raise DomainError("Неизвестный режим предмета",422)
            status_codes=item.get("status_codes")
            if status_codes is not None and (not isinstance(status_codes,list) or any(not isinstance(x,str) for x in status_codes)): raise DomainError("Некорректный набор статусов",422)
            kind=item.get("exam_kind","custom");role=item.get("room_role","standard")
            if not isinstance(kind,str) or not isinstance(role,str) or kind not in KINDS or role not in ROLES: raise DomainError("Некорректный экзамен или тип аудитории",422)
            key=str(item.get("preset_key","") or "")
            if key and not re.fullmatch(r"[a-z0-9_]{3,100}",key): raise DomainError("Некорректный ключ пресета",422)
            defaults=item.get("default_status_codes")
            if defaults is not None and (not isinstance(defaults,list) or any(not isinstance(x,str) for x in defaults)): raise DomainError("Некорректные исходные статусы пресета",422)
            clean.append((ident,name,str(item.get("short_name",""))[:20],str(item.get("code",""))[:20],str(item.get("audio_file",""))[:240],profile,dumps(status_codes) if status_codes is not None else None,kind,role,key,str(item.get("audio_group","") or "")[:100],dumps(defaults) if defaults is not None else None,str(item.get("audio_group_label","") or "")[:200],minutes(item.get("duration_minutes")), "duration_minutes" in item))
        with self.write() as cx:
            self.check_revision(cx,expected_revision)
            if ids:
                in_use={r[0] for r in cx.execute("SELECT DISTINCT subject_id FROM rooms WHERE subject_id IS NOT NULL")} - ids
            else:
                in_use={r[0] for r in cx.execute("SELECT DISTINCT subject_id FROM rooms WHERE subject_id IS NOT NULL")}
            if in_use: raise DomainError("Нельзя удалить предмет, назначенный кабинету, в том числе в архиве",409)
            valid={r[0] for r in cx.execute("SELECT code FROM event_types WHERE kind IN ('status','service')")}
            for row in clean:
                if any(row[i] is not None and not set(json.loads(row[i]))<=valid for i in (6,11)): raise DomainError("В наборе предмета указан неизвестный статус",422)
                cx.execute("INSERT INTO subjects(id,full_name,short_name,code,audio_file,profile,status_codes,exam_kind,room_role,preset_key,audio_group,default_status_codes,audio_group_label,duration_minutes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET full_name=excluded.full_name,short_name=excluded.short_name,code=excluded.code,audio_file=excluded.audio_file,profile=excluded.profile,status_codes=excluded.status_codes,exam_kind=excluded.exam_kind,room_role=excluded.room_role,preset_key=excluded.preset_key,audio_group=excluded.audio_group,default_status_codes=excluded.default_status_codes,audio_group_label=excluded.audio_group_label,duration_minutes=CASE WHEN ? THEN excluded.duration_minutes ELSE subjects.duration_minutes END",row)
            if cx.execute("""SELECT 1 FROM rooms r JOIN subjects s ON r.subject_id=s.id
                    WHERE s.duration_minutes + r.extra_minutes >= 1440""").fetchone():
                raise DomainError("Проверьте длительность с учётом дополнительного времени. Общая продолжительность должна быть меньше суток.",422)
            for row in cx.execute("SELECT id FROM subjects").fetchall():
                if row[0] not in ids: cx.execute("DELETE FROM subjects WHERE id=?",(row[0],))
            managed = self.get_setting(cx, instruction_names.MANAGED, {})
            if managed:
                self.set_setting(cx, instruction_names.MANAGED, {
                    row[0]: managed[row[0]] for row in clean
                    if row[0] in managed and managed[row[0]][0] == row[4]
                })
            return self.bump(cx)

    def save_rooms(self,items,meta=None,values=None,session_id=None,expected_revision=None):
        if not isinstance(items,list) or len(items)>1000 or any(not isinstance(x,dict) for x in items): raise DomainError("Некорректный список кабинетов",422)
        cleaned=[];seen=set()
        for index,item in enumerate(items):
            room=str(item.get("room",item.get("number",""))).strip()
            subject=str(item.get("subject_id","") or "").strip() or None
            if not room: raise DomainError(f"Строка {index+1}: введите номер аудитории",422)
            if len(room)>40 or any(c in room for c in "\r\n/\\?#&"): raise DomainError(f"Строка {index+1}: недопустимый номер аудитории",422)
            if room in seen: raise DomainError(f"Аудитория {room} указана повторно. Уберите дублирующую строку.",422)
            seen.add(room);cleaned.append((room,subject,item.get("organization_ids")))
        if meta is not None:
            for field in ["exam_date","results_date"]:
                if meta.get(field):
                    try: datetime.strptime(str(meta[field]),"%d.%m.%Y")
                    except ValueError: raise DomainError("Укажите существующую дату в формате ДД.ММ.ГГГГ",422)
            if "results_dates" in meta:
                dates=meta["results_dates"]
                if not isinstance(dates,dict) or len(dates)>5000:
                    raise DomainError("Даты ознакомления должны быть заданы отдельно для предметов",422)
                for key,value in dates.items():
                    if not isinstance(key,str) or not key or len(key)>240 or any(c in key for c in "\r\n"):
                        raise DomainError("Некорректный предмет для даты ознакомления",422)
                    if not isinstance(value,str) or value and not re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}",value):
                        raise DomainError("Укажите дату ознакомления в формате ДД.ММ.ГГГГ",422)
                    if value:
                        try: datetime.strptime(value,"%d.%m.%Y")
                        except ValueError: raise DomainError("Укажите существующую дату ознакомления с результатами",422)
        with self.write() as cx:
            self.check_revision(cx,expected_revision)
            sid=int(session_id or self.active_id(cx))
            current=cx.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone()
            if not current: raise DomainError("День экзамена не найден",404)
            new_meta=dict(meta) if meta is not None else json.loads(current["meta_json"])
            try: organizations=normalize_organizations(new_meta)
            except ValueError as error: raise DomainError(str(error),422) from error
            new_meta["organizations"]=organizations
            all_ids=[row["id"] for row in organizations];known=set(all_ids)
            new_meta["org_text"]=render_organizations(organizations,all_ids)
            previous={r["number"]:json.loads(r["organization_ids_json"]) if r["organization_ids_json"] is not None else all_ids for r in cx.execute("SELECT * FROM rooms WHERE session_id=?",(sid,))}
            previous_rows={r["number"]:dict(r) for r in cx.execute("SELECT * FROM rooms WHERE session_id=?",(sid,))}
            rows=[]
            durations = dict(cx.execute("SELECT id,duration_minutes FROM subjects"))
            for index,(room,subject,selected) in enumerate(cleaned):
                if not cx.execute("SELECT 1 FROM room_registry WHERE number=?",(room,)).fetchone(): raise DomainError(f"Добавьте кабинет {room} в реестр кабинетов перед назначением.",422)
                if subject and subject not in durations: raise DomainError(f"Аудитория {room}: выбран неизвестный предмет",422)
                if selected is None: selected=[key for key in previous.get(room,all_ids) if key in known]
                if not isinstance(selected,list) or any(not isinstance(key,str) for key in selected) or not set(selected)<=known:
                    raise DomainError(f"Аудитория {room}: выбрана школа, которой нет в списке дня",422)
                old=previous_rows.get(room,{})
                class_code=items[index].get("class_code",old.get("class_code"))
                if class_code is not None and (not isinstance(class_code,str) or len(class_code)>3 or any(c in class_code for c in "\r\n")):
                    raise DomainError(f"Аудитория {room}: класс должен содержать до трёх символов",422)
                details=json.loads(old.get("import_details_json","{}"))
                if class_code!=old.get("class_code"): details["class_missing"]=False
                if details.get("school_review") and items[index].get("schools_checked") is True and selected:
                    details["school_review"]=False
                rows.append((sid,room,subject,dumps(list(dict.fromkeys(selected))),class_code,old.get("class_category",""),old.get("class_values_json","[]"),old.get("import_sources_json","[]"),dumps(details)))
            cx.executemany("DELETE FROM rooms WHERE session_id=? AND number=?",
                           [(sid, number) for number in previous_rows.keys() - seen])
            cx.executemany(ROOM_UPSERT,rows)
            for item, (room, subject, _) in zip(items, cleaned):
                old = previous_rows.get(room)
                same = old and old["subject_id"] == subject
                previous_extra = old["extra_minutes"] if same else 0
                extra = minutes(item.get("extra_minutes",previous_extra), extra=True)
                if same and old["extra_minutes"] != extra and json.loads(old["timing_json"]).get("start"):
                    raise DomainError(f"Аудитория {room}: сначала сбросьте время на панели, затем измените параметры расчёта.", 409)
                duration = durations.get(subject)
                if duration and duration+extra >= 1440:
                    raise DomainError(f"Аудитория {room}: общая продолжительность должна быть меньше суток.", 422)
                cx.execute("UPDATE rooms SET extra_minutes=? WHERE session_id=? AND number=?", (extra,sid,room))
            new_values=values if values is not None else json.loads(current["values_json"])
            cx.execute("UPDATE sessions SET meta_json=?,values_json=?,exam_date=? WHERE id=?",(dumps(new_meta),dumps(new_values),new_meta.get("exam_date",current["exam_date"]),sid))
            return self.bump(cx)

    def save_event_type(self,item,expected_revision=None):
        return self.save_event_settings([item],None,expected_revision)

    def save_event_settings(self,items,notifications=None,expected_revision=None):
        if not isinstance(items,list) or len(items)>1000 or any(not isinstance(x,dict) for x in items): raise DomainError("Нужен список событий",422)
        if len({str(x.get("code","")) for x in items})!=len(items): raise DomainError("Коды событий не должны повторяться",422)
        if notifications is not None:
            try: hold=float(notifications.get("hold_seconds",5));volume=float(notifications.get("default_volume",.7))
            except (ValueError,TypeError,AttributeError): raise DomainError("Некорректные настройки звука",422)
            if not 3<=hold<=15 or not 0<=volume<=1: raise DomainError("Удержание: 3–15 секунд, громкость: 0–100%",422)
        with self.write() as cx:
            self.check_revision(cx,expected_revision)
            for item in items: self._save_event_type(cx,item)
            if notifications is not None: self.set_setting(cx,"notifications",{"hold_seconds":hold,"default_volume":volume})
            return self.bump(cx)

    @staticmethod
    def _save_event_type(cx,item):
        code=str(item.get("code","")).strip()
        label=str(item.get("label","")).strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}",code) or not label or len(label)>120: raise DomainError("Укажите код латиницей и название события",422)
        kind=item.get("kind","service");group=item.get("panel_group","special")
        placement=item.get("placement") or ("special" if group=="special" else "call" if kind=="request" else "control")
        if placement not in {"control","call","special"}: raise DomainError("Выберите расположение: управление, вызов или специальное меню",422)
        group="special" if placement=="special" else "normal"
        if kind not in {"status","request","service"} or group not in {"normal","special"}: raise DomainError("Неизвестный тип события",422)
        if item.get("severity","info") not in {"info","warning","critical"} or item.get("color","blue") not in {"blue","green","amber","red","purple"}: raise DomainError("Некорректный цвет или приоритет",422)
        try: volume=float(item.get("volume",.7));order=int(item.get("sort_order",100))
        except (ValueError,TypeError): raise DomainError("Некорректная громкость или порядок",422)
        if not 0<=volume<=1: raise DomainError("Громкость должна быть от 0 до 100%",422)
        old=cx.execute("SELECT * FROM event_types WHERE code=?",(code,)).fetchone()
        if old and old["system_event"]:
            kind=old["kind"];placement="special";group="special"
            item={**item,"enabled":True,"show_in_table":False}
        if old and old["kind"]!=kind: raise DomainError("Тип существующего события менять нельзя; создайте другое событие",409)
        sound=str(item.get("sound_file","") or "")
        if sound and sound!="@tone" and not cx.execute("SELECT 1 FROM media WHERE category='sounds' AND name=?",(sound,)).fetchone(): raise DomainError("Звуковой файл не найден",422)
        cx.execute("INSERT INTO event_types(code,label,kind,panel_group,severity,color,sound_file,volume,enabled,show_in_table,sort_order,placement) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET label=excluded.label,panel_group=excluded.panel_group,severity=excluded.severity,color=excluded.color,sound_file=excluded.sound_file,volume=excluded.volume,enabled=excluded.enabled,show_in_table=excluded.show_in_table,sort_order=excluded.sort_order,placement=excluded.placement",(code,label,kind,group,item.get("severity","info"),item.get("color","blue"),sound,volume,int(bool(item.get("enabled",True))),int(bool(item.get("show_in_table",kind!="request"))),order,placement))

    def create_session(self,name,date,clone=False,*,activate=False):
        try: datetime.strptime(date,"%d.%m.%Y")
        except ValueError: raise DomainError("Укажите дату ДД.ММ.ГГГГ",422)
        with self.write() as cx:
            old=cx.execute("SELECT * FROM sessions WHERE id=?",(self.active_id(cx),)).fetchone()
            meta=json.loads(old["meta_json"]);meta["exam_date"]=date
            if not clone:
                meta.update(class_code="",results_date="",results_dates={},org_text="",organizations=[])
            values=json.loads(old["values_json"]) if clone else {}
            sid=cx.execute("INSERT INTO sessions(name,exam_date,meta_json,values_json,created_at) VALUES(?,?,?,?,?)",(name.strip() or "Экзамен "+date,date,dumps(meta),dumps(values),now())).lastrowid
            if clone: cx.execute("INSERT INTO rooms(session_id,number,subject_id,organization_ids_json,class_code,class_category,class_values_json,import_sources_json,import_details_json) SELECT ?,number,subject_id,organization_ids_json,class_code,class_category,class_values_json,import_sources_json,import_details_json FROM rooms WHERE session_id=?",(sid,old["id"]))
            if activate:
                self.set_setting(cx,"active_session",sid)
            return {"id":sid,"activated":activate,"revision":self.bump(cx)}

    def activate_session(self,sid):
        with self.write() as cx:
            if not cx.execute("SELECT 1 FROM sessions WHERE id=?",(sid,)).fetchone(): raise DomainError("День не найден",404)
            self.set_setting(cx,"active_session",sid)
            return self.bump(cx)

    @staticmethod
    def write_import_row(cx,sid,row):
        if not row["room"]:
            for key in row["draft_keys"]:
                if key!=row["key"]: cx.execute("DELETE FROM import_drafts WHERE session_id=? AND draft_key=?",(sid,key))
            cx.execute("INSERT INTO import_drafts(session_id,draft_key,packet_json) VALUES(?,?,?) ON CONFLICT(session_id,draft_key) DO UPDATE SET packet_json=excluded.packet_json",(sid,row["key"],dumps(row["draft_packet"])))
            return
        cx.execute("INSERT OR IGNORE INTO room_registry(number) VALUES(?)",(row["room"],))
        if row["existing_number"] and row["existing_number"]!=row["room"]:
            cx.execute("DELETE FROM rooms WHERE session_id=? AND number=?",(sid,row["existing_number"]))
        cx.execute(ROOM_UPSERT,
                   (sid,row["room"],row["subject_id"],dumps(row["organization_ids"]),row["class_code"],row["class_category"],dumps(row["class_values"]),dumps(row["import_sources"]),dumps(row["import_details"])))
        for key in row["draft_keys"]:
            cx.execute("DELETE FROM import_drafts WHERE session_id=? AND draft_key=?",(sid,key))

    @staticmethod
    def import_outcome(cx,sid,rows,plan):
        for row in rows:
            if row["room"]:
                saved=cx.execute("SELECT subject_id,class_code,organization_ids_json FROM rooms WHERE session_id=? AND number=?",(sid,row["room"])).fetchone()
                valid=bool(saved and saved["subject_id"]==row["subject_id"] and saved["class_code"]==row["class_code"] and set(json.loads(saved["organization_ids_json"]))==set(row["organization_ids"]))
            else:
                valid=cx.execute("SELECT 1 FROM import_drafts WHERE session_id=? AND draft_key=?",(sid,row["key"])).fetchone()
            if not valid: raise DomainError("Не удалось сохранить все выбранные данные. Импорт отменён.",500)
        return {"imported":sum(bool(r["room"]) for r in rows),"partial":sum(bool(r["room"]) and r["partial"] for r in rows),
                "drafts":sum(not r["room"] for r in rows),"skipped":len(plan["rows"])-len(rows),
                "metadata_only":plan["metadata_only"],"counts":plan["counts"]}

    def create_imported_session(self,name,date,packets,decisions,expected_revision,actor,selected_ppe=None,*,activate=False):
        from .day_import import build_plan,selected_rows,new_day_snapshot
        with self.write() as cx:
            self.check_revision(cx,expected_revision)
            snapshot=new_day_snapshot(self.snapshot())
            plan=build_plan(snapshot,packets,selected_ppe)
            if date and date!=plan["meta"]["exam_date"]:
                if plan["meta"]["exam_date"]: raise DomainError("Дата нового дня должна совпадать с датой в PDF: "+plan["meta"]["exam_date"],422)
                plan["meta"]["exam_date"]=date
            try: datetime.strptime(plan["meta"]["exam_date"],"%d.%m.%Y")
            except ValueError: raise DomainError("Укажите дату нового дня в формате ДД.ММ.ГГГГ",422)
            rows=selected_rows(plan,decisions,snapshot["subjects"])
            sid=cx.execute("INSERT INTO sessions(name,exam_date,meta_json,values_json,created_at) VALUES(?,?,?,?,?)",
                           (name.strip() or "Экзамен "+plan["meta"]["exam_date"],plan["meta"]["exam_date"],dumps(plan["meta"]),"{}",now())).lastrowid
            for row in rows: self.write_import_row(cx,sid,row)
            result=self.import_outcome(cx,sid,rows,plan)
            if activate:
                self.set_setting(cx,"active_session",sid)
            cx.execute("INSERT INTO audit(action,actor,at,detail) VALUES(?,?,?,?)",("session.imported",actor,now(),dumps({"session_id":sid,"created_from_pdf":True,"activated":activate,"files":[p["filename"] for p in plan["accepted_files"]],"rooms":len(rows)})))
            return {"id":sid,"revision":self.bump(cx),"activated":activate,**result}

    def apply_day_import(self,sid,packets,decisions,expected_revision,actor,selected_ppe=None,confirm_ppe_change=False):
        from .day_import import build_plan,selected_rows
        with self.write() as cx:
            self.check_revision(cx,expected_revision)
            snapshot=self.snapshot(sid)
            plan=build_plan(snapshot,packets,selected_ppe)
            if plan["ppe_change"] and confirm_ppe_change is not True:
                raise DomainError("Подтвердите импорт со сменой кода ППЭ: "+plan["ppe_change"]["from"]+" → "+plan["ppe_change"]["to"],409)
            rows=selected_rows(plan,decisions,snapshot["subjects"])
            resulting={r["number"] for r in snapshot["rooms"]}
            for row in rows:
                if not row["room"]: continue
                if row["existing_number"]: resulting.discard(row["existing_number"])
                resulting.add(row["room"])
            if len(resulting)>1000: raise DomainError("В одном дне допустимо до 1000 аудиторий",422)
            for row in rows: self.write_import_row(cx,sid,row)
            result=self.import_outcome(cx,sid,rows,plan)
            day=snapshot["session"]
            name="Экзамен "+plan["meta"]["exam_date"] if day["name"]=="Экзамен "+day["exam_date"] else day["name"]
            cx.execute("UPDATE sessions SET meta_json=?,exam_date=?,name=? WHERE id=?",(dumps(plan["meta"]),plan["meta"]["exam_date"],name,sid))
            cx.execute("INSERT INTO audit(action,actor,at,detail) VALUES(?,?,?,?)",("session.imported",actor,now(),dumps({"session_id":sid,"files":[p["filename"] for p in plan["accepted_files"]],"rooms":len(rows),"ppe_change":plan["ppe_change"]})))
            return {"revision":self.bump(cx),**result,"ppe_change":plan["ppe_change"]}

    def verify_board_epoch(self,sid,epoch):
        with self.read() as cx:
            row=cx.execute("SELECT board_epoch FROM sessions WHERE id=?",(sid,)).fetchone()
            if not row or row[0]!=epoch:
                raise DomainError("Данные дня очищены или день удалён. Дождитесь обновления панели.",409)

    def session_action(self,sid,action,expected_revision,actor):
        if action not in {"clear","delete"}: raise DomainError("Неизвестное действие с днём",422)
        with self.write() as cx:
            self.check_revision(cx,expected_revision)
            session=cx.execute("SELECT * FROM sessions WHERE id=?",(sid,)).fetchone()
            if not session: raise DomainError("День экзамена не найден",404)
            if action=="delete" and sid==self.active_id(cx):
                raise DomainError("Активный день нельзя удалить. Сначала сделайте активным другой день.",409)
            # The writer lock prevents changes between the consistent backup and
            # deletion. The separate backup reader is safe in SQLite WAL mode.
            folder=self.data_dir/"backups";folder.mkdir(exist_ok=True)
            backup=folder/(f"before_{action}_day_{sid}_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".sqlite3")
            self.backup_to(backup)
            cx.execute("DELETE FROM audit WHERE request_id IN (SELECT r.id FROM requests r JOIN events e ON e.id=r.event_id WHERE e.session_id=?)",(sid,))
            cx.execute("DELETE FROM event_ack WHERE event_id IN (SELECT id FROM events WHERE session_id=?)",(sid,))
            cx.execute("DELETE FROM room_status WHERE session_id=?",(sid,))
            cx.execute("DELETE FROM receipts WHERE session_id=?",(sid,))
            cx.execute("DELETE FROM requests WHERE event_id IN (SELECT id FROM events WHERE session_id=?)",(sid,))
            cx.execute("DELETE FROM events WHERE session_id=?",(sid,))
            cx.execute("DELETE FROM rooms WHERE session_id=?",(sid,))
            cx.execute("DELETE FROM import_drafts WHERE session_id=?",(sid,))
            if action=="delete": cx.execute("DELETE FROM sessions WHERE id=?",(sid,))
            else:
                meta=json.loads(session["meta_json"])
                meta.update(organizations=[],org_text="",results_date="",results_dates={})
                cx.execute("UPDATE sessions SET meta_json=?,board_epoch=board_epoch+1 WHERE id=?",(dumps(meta),sid))
            cx.execute("INSERT INTO audit(action,actor,at,detail) VALUES(?,?,?,?)",("session."+("deleted" if action=="delete" else "cleared"),actor,now(),dumps({"session_id":sid,"name":session["name"],"backup":backup.name})))
            return {"revision":self.bump(cx),"active_session_id":self.active_id(cx)}

    def events_after(self,after,session_id=None,limit=500):
        with self.read() as cx:
            sid=session_id or self.active_id(cx)
            return [dict(r) for r in cx.execute("SELECT e.*,r.id AS request_id,r.state AS request_state FROM events e LEFT JOIN requests r ON r.event_id=e.id WHERE e.session_id=? AND e.id>? ORDER BY e.id LIMIT ?",(sid,after,limit))]

    def backup_to(self,path):
        source=self.connect();dest=sqlite3.connect(path)
        try: source.backup(dest)
        finally: dest.close();source.close()
