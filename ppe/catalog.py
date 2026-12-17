"""Versioned subject presets are code; assignments and uploaded audio are user data."""
from copy import deepcopy
import json
from pathlib import Path
import re

ROLES = {"standard", "written", "preparation", "conduct", "computer"}
KINDS = {"ege", "oge", "custom"}
CORE_STATUSES = {"print_started", "print_finished", "listening_finished", "exam_started", "exam_finished"}


def validate_preset(value):
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ValueError("Нужен пресет формата schema_version: 1")
    rows=value.get("items")
    if not isinstance(rows,list) or not rows or len(rows)>5000:
        raise ValueError("В пресете нужен непустой список items, до 5000 записей")
    keys=set()
    for row in rows:
        if not isinstance(row,dict): raise ValueError("Некорректная строка пресета")
        key=row.get("preset_key","")
        if not isinstance(key,str) or not re.fullmatch(r"[a-z0-9_]{3,100}",key) or key in keys:
            raise ValueError("Ключи preset_key должны быть уникальными, латиницей")
        keys.add(key)
        if not isinstance(row.get("exam_kind"),str) or not isinstance(row.get("room_role"),str) or row["exam_kind"] not in KINDS or row["room_role"] not in ROLES:
            raise ValueError("Укажите exam_kind и room_role для каждого предмета")
        if not isinstance(row.get("full_name"),str) or not row["full_name"].strip() or len(row["full_name"])>200:
            raise ValueError("Не заполнено название предмета")
        minutes = row.get("duration_minutes")
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 1439):
            raise ValueError("Продолжительность должна быть целым числом минут или null")
        codes=row.get("status_codes")
        if not isinstance(codes,list) or any(not isinstance(x,str) for x in codes):
            raise ValueError("Статусы пресета задаются явным списком status_codes")
    if not isinstance(value.get("audio_groups",{}),dict) or any(not isinstance(k,str) or not isinstance(v,str) or len(k)>100 or len(v)>200 for k,v in value.get("audio_groups",{}).items()):
        raise ValueError("Некорректные группы аудиоинструкций")
    result=deepcopy(value)
    for row in result["items"]:
        row["default_status_codes"]=list(row["status_codes"])
        row["audio_group_label"]=result.get("audio_groups",{}).get(row.get("audio_group",""),"")
    return result


BUILTIN=validate_preset(json.loads((Path(__file__).resolve().parent.parent/"presets/exams-2026.json").read_text(encoding="utf-8")))
DEFAULT_TEMPLATE=json.loads((Path(__file__).resolve().parent.parent/"presets/blank-template.json").read_text(encoding="utf-8"))
BY_KEY={row["preset_key"]:row for row in BUILTIN["items"]}


def results_date_key(subject):
    """Preparation and conduct rooms of one oral exam share a results date."""
    if subject.get("preset_key") and subject.get("room_role") in {"preparation","conduct"}:
        return f"oral_{subject['exam_kind']}_{subject['code']}"
    return str(subject["id"])


def match_legacy(row):
    text=(row["full_name"]+" "+row["audio_file"]).lower()
    kind="oge" if "огэ" in text or "гиа-9" in text else "ege" if "егэ" in text or "гиа-11" in text else "custom"
    code=row["code"].zfill(2)
    if row["profile"]=="preparation" or "подготовк" in text: role="preparation"
    elif "проведени" in text: role="conduct"
    elif kind=="ege" and code in {"09","10","11","13","14"}: role="written"
    elif kind=="ege" and code=="25" or kind=="oge" and code in {"03","05","06","07","08","09","10","11","13"}: role="computer"
    else: role="standard"
    return BY_KEY.get(f"{kind}_{code}_{role}")


def default_statuses(subject):
    stored=subject.get("default_status_codes")
    if stored is not None: return json.loads(stored) if isinstance(stored,str) else list(stored)
    preset=BY_KEY.get(subject.get("preset_key",""))
    if preset: return list(preset["status_codes"])
    return ["print_started","print_finished","exam_started","exam_finished"]+(["listening_finished"] if subject.get("profile")=="listening" else [])


def merge_preset(current,preset,reset=False):
    """Preview only: retain IDs, assigned recordings and explicitly customized statuses."""
    result=deepcopy(current);created=updated=0
    for row in preset["items"]:
        existing=next((r for r in result if r.get("preset_key")==row["preset_key"]),None)
        if existing is None:
            new=deepcopy(row);new["id"]="preset_"+row["preset_key"]
            recordings={r.get("audio_file","") for r in result if r.get("audio_group")==row.get("audio_group") and r.get("audio_file")}
            if not new.get("audio_file") and len(recordings)==1: new["audio_file"]=next(iter(recordings))
            if any(r["id"]==new["id"] for r in result): raise ValueError("ID нового предмета уже занят")
            result.append(new);created+=1
        elif reset:
            before=deepcopy(existing)
            existing.update({k:deepcopy(v) for k,v in row.items() if k not in {"id","audio_file"}})
            updated+=before!=existing
    return result,{"created":created,"updated":updated,"unchanged":len(current)-updated}
