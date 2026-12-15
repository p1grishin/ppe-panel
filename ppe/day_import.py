"""Build additive imports from independent, non-personal PDF observations."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from copy import deepcopy

from .config import BASE
from .db import DomainError
from .organizations import normalize_organization_code, normalize_organizations, render_organizations
from .pdf_parser import class_for_room, normalized, numeric_key

MAX_PDF_BYTES = 60 * 1024 * 1024
MAX_BATCH_BYTES = 200 * 1024 * 1024
MAX_FILES = 12


def parse_files(manifest):
    # MuPDF is confined to this short-lived process, never the server's threads.
    try:
        result = subprocess.run([sys.executable, "-m", "ppe.pdf_parser"], cwd=BASE,
                                input=json.dumps(manifest, ensure_ascii=False), text=True,
                                encoding="utf-8", capture_output=True, timeout=240)
    except subprocess.TimeoutExpired as exc:
        raise DomainError("Обработка PDF заняла слишком много времени. Загрузите меньше файлов за один раз.", 422) from exc
    if result.returncode or len(result.stdout) > 12 * 1024 * 1024:
        raise DomainError("Не удалось обработать PDF. Проверьте файлы или загрузите их по одному.", 422)
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise DomainError("Не удалось прочитать результат обработки PDF", 422) from exc


def match_registry_room(number, registry):
    matches = [value for value in registry if number and numeric_key(value) == numeric_key(number)]
    return max(matches, key=len) if matches else number


def new_day_snapshot(snapshot):
    return {**snapshot, "rooms": [], "import_drafts": [],
            "session": {"id": None, "name": "", "exam_date": "", "values": {},
                        "meta": {"region_code": "", "ppe_code": "", "exam_date": "", "class_code": "",
                                 "results_date": "", "results_dates": {}, "organizations": [], "org_text": ""}}}


def school_number(name):
    match = re.search(r"(?:школ[аы]|гимнази[яи]|лицей|лицея)\s*(?:№\s*)?([0-9]+)\b", name, re.I)
    return match[1] if match else ""


def build_plan(snapshot, packets, selected_ppe=None):
    meta = dict(snapshot["session"]["meta"])
    date, ppe = meta.get("exam_date", ""), str(meta.get("ppe_code", "") or "").strip()
    eligible, rejected, warnings = [], [], []
    for packet in packets:
        reason = packet.get("error", "")
        if packet.get("ok"):
            packet_date = packet.get("exam_date", "")
            if date and packet_date and packet_date != date:
                reason = f"Дата экзамена: ожидалась {date}, в файле {packet_date}"
            if not reason:
                date = date or packet_date
                eligible.append(packet)
                continue
        rejected.append({"filename": packet["filename"], "reason": reason or "Не удалось разобрать PDF"})
    if not eligible:
        raise DomainError("Ни один файл не подходит для этого дня. " +
                          "; ".join(f'{r["filename"]}: {r["reason"]}' for r in rejected), 422)
    ppe_groups = {}
    for packet in eligible:
        if packet.get("ppe_code"):
            ppe_groups.setdefault(numeric_key(packet["ppe_code"]), []).append(packet)
    if ppe_groups:
        target = numeric_key(selected_ppe) if selected_ppe else numeric_key(ppe) if ppe and numeric_key(ppe) in ppe_groups else next(iter(ppe_groups))
        if target not in ppe_groups:
            raise DomainError("Выберите код ППЭ из загруженных файлов", 422)
        target_code = max((p["ppe_code"] for p in ppe_groups[target]), key=len)
        if ppe and numeric_key(ppe) == target:
            target_code = max([ppe, target_code], key=len)
    else:
        target, target_code = numeric_key(ppe), ppe
    accepted = [p for p in eligible if not p.get("ppe_code") or numeric_key(p["ppe_code"]) == target]
    options = [{"code": target_code if key == target else max((p["ppe_code"] for p in items), key=len),
                "files": len(items)} for key, items in ppe_groups.items()]
    other_ppe_files = [{"filename": p["filename"], "ppe_code": p["ppe_code"]} for p in eligible
                       if p.get("ppe_code") and numeric_key(p["ppe_code"]) != target]
    ppe_change = {"from": ppe, "to": target_code} if ppe and target_code and numeric_key(ppe) != target else None
    regions = {v for packet in accepted for v in packet.get("region_codes", []) if v}
    if len(regions) > 1 or (meta.get("region_code") and any(v != meta["region_code"] for v in regions)):
        warnings.append("Коды региона различаются. Сохранён код из параметров дня; проверьте его.")
    meta.update(exam_date=date, ppe_code=target_code)
    if not meta.get("region_code") and len(regions) == 1:
        meta["region_code"] = next(iter(regions))
    for field, label in (("exam_date", "Дата экзамена"), ("ppe_code", "Код ППЭ"), ("region_code", "Код региона")):
        if not meta.get(field):
            warnings.append(label + " не найдена в PDF. Заполните параметр дня вручную.")
    organizations = normalize_organizations(meta)
    by_code, name_codes, number_codes = {}, {}, {}

    def remember_name(code, name):
        if not code or not name:
            return
        name_codes.setdefault(normalized(name), set()).add(code)
        number = school_number(name)
        if number:
            number_codes.setdefault(number, set()).add(code)

    def add_organization(code="", name=""):
        code=normalize_organization_code(code)
        if code and code in by_code:
            organization = by_code[code]
            if name and not organization["name"]:
                organization["name"] = name
            remember_name(code, name)
            return organization
        if not code:
            same = [o for o in organizations if normalized(o["name"]) == normalized(name)]
            if len(same) == 1:
                return same[0]
        elif name:
            # Complete a name-only school in place so existing room selections
            # keep the same ID and do not acquire a duplicate school tag.
            same = [o for o in organizations if not o["code"] and
                    (normalized(o["name"]) == normalized(name) or
                     school_number(name) and school_number(o["name"]) == school_number(name))]
            if len(same) == 1:
                same[0]["code"] = code
                by_code[code] = same[0]
                remember_name(code, same[0]["name"])
                remember_name(code, name)
                return same[0]
        key = "pdf_org_" + hashlib.sha256((code or "name:" + normalized(name)).encode()).hexdigest()[:20]
        if any(o["id"] == key for o in organizations):
            key += "_new"
        organization = {"id": key, "name": name, "code": code}
        organizations.append(organization)
        if code:
            by_code[code] = organization
            remember_name(code, name)
        return organization

    for organization in organizations:
        code = organization["code"]
        if code and code in by_code:
            raise DomainError(f"В списке дня повторяется код школы {code}. Уберите повтор перед импортом.", 409)
        if code:
            by_code[code] = organization
            remember_name(code, organization["name"])
    for packet in accepted:
        warnings.extend(packet.get("issues", []))
        for reference in packet.get("organizations", []):
            code, name = normalize_organization_code(reference["code"]), reference.get("name", "")
            organization = add_organization(code, name)
            for alias in [name, *reference.get("aliases", [])]:
                remember_name(code, alias)
            numbers = {school_number(n) for n in [organization["name"], name, *reference.get("aliases", [])]} - {""}
            if len(numbers) > 1:
                warnings.append(f"Код школы {code}: в источниках различаются номера школ. Сохранено название из справочника дня; проверьте его.")
    registry = [r["number"] for r in snapshot["room_registry"]]
    groups = {}
    for packet in accepted:
        for item in packet.get("rooms", []):
            number = match_registry_room(item.get("room", ""), registry)
            identity = str(numeric_key(number)) if number else json.dumps(item.get("sources", []), ensure_ascii=False, sort_keys=True)
            key = (identity, item.get("exam_kind", ""), item.get("subject_code", ""))
            row = groups.setdefault(key, {**item, "room": number, "class_values": [], "school_names": [],
                                          "direct_codes": [], "sources": [], "room_roles": [], "draft_keys": []})
            if item.get("school_review"):
                row["school_review"] = True
            if number and not any(numeric_key(number) == numeric_key(v) for v in registry) and len(number) > len(row["room"]):
                row["room"] = number
            for role in [item.get("room_role", ""), *item.get("room_roles", [])]:
                if role and role not in row["room_roles"]:
                    row["room_roles"].append(role)
            for field in ("class_values", "school_names", "direct_codes", "draft_keys"):
                row[field] = sorted(set(row[field]) | set(item.get(field, [])))
            if item.get("subject_name") and not row.get("subject_name"):
                row["subject_name"] = item["subject_name"]
            for source in item.get("sources", []):
                if source not in row["sources"]:
                    row["sources"].append(source)
    if len(groups) > 1000:
        raise DomainError("Допустимо до 1000 назначений в одной загрузке", 422)
    if not groups and not any(p.get("organizations") for p in accepted):
        raise DomainError("Нет найденных аудиторий или школ для сохранения. День не изменён.", 422)
    rows = []
    for (identity, kind, code), item in groups.items():
        number, issues, blockers = item["room"], [], []
        codes = {normalize_organization_code(code) for code in item["direct_codes"] if code}
        selected, matched_names = [], set()
        for school_code in codes:
            organization = add_organization(school_code)
            selected.append(organization["id"])
        for name in item["school_names"]:
            candidates = name_codes.get(normalized(name), set())
            if not candidates and school_number(name):
                candidates = number_codes.get(school_number(name), set())
            if len(candidates) > 1 and len(candidates & codes) == 1:
                candidates = candidates & codes
            if len(candidates) == 1:
                school_code = next(iter(candidates))
                matched_names.add(school_code)
                selected.append(by_code[school_code]["id"])
            else:
                selected.append(add_organization(name=name)["id"])
        school_review = bool(item.get("school_review"))
        if codes and matched_names - codes:
            issues.append("В списках участников различаются школы аудитории; сохранены все найденные связи. Проверьте выбор.")
            if "conduct" in item["room_roles"]:
                school_review = True
        if school_review:
            issues.append("Не удалось полностью сверить школы по ведомости перемещения. Проверьте выбор в назначениях аудиторий.")
        existing_matches = [r for r in snapshot["rooms"] if number and numeric_key(r["number"]) == numeric_key(number)]
        if len(existing_matches) > 1:
            blockers.append("В дне есть несколько вариантов этого номера. Уберите повтор вручную.")
        existing = existing_matches[0] if len(existing_matches) == 1 else None
        candidates = [s for s in snapshot["subjects"] if (not kind or s["exam_kind"] == kind)
                      and code and numeric_key(s["code"]) == numeric_key(code)]
        roles = item["room_roles"]
        if len(roles) == 1:
            matched = [s for s in candidates if s["room_role"] == roles[0]]
            if matched:
                candidates = matched
        choices = candidates or [s for s in snapshot["subjects"] if not kind or s["exam_kind"] == kind]
        subject_id = candidates[0]["id"] if len(candidates) == 1 else ""
        if not subject_id and existing and any(s["id"] == existing["subject_id"] for s in candidates):
            subject_id = existing["subject_id"]
        if len(roles) > 1:
            subject_id = ""
            issues.append("В источниках указаны разные типы аудитории. Выберите подготовку или проведение.")
        if item.get("manual_subject_id") and any(s["id"] == item["manual_subject_id"] for s in choices):
            subject_id = item["manual_subject_id"]
        extend_existing = bool(existing and (not subject_id or not existing["subject_id"] or subject_id == existing["subject_id"]))
        if not subject_id and extend_existing and not code:
            subject_id = existing["subject_id"] or ""
        class_values = sorted(set(item["class_values"]) | set(existing.get("class_values", []) if extend_existing else []))
        classification = class_for_room(class_values)
        class_missing = classification["class_code"] is None
        if "manual_class_code" in item:
            classification["class_code"] = item["manual_class_code"]
            class_missing = False
        if extend_existing and existing.get("class_code") is not None and not existing.get("import_details", {}).get("class_missing"):
            old_values = existing.get("class_values", [])
            if not old_values or existing["class_code"] != class_for_room(old_values)["class_code"]:
                classification["class_code"] = existing["class_code"]
                class_missing = False
        if classification["class_code"] is None:
            classification["class_code"] = ""
        if class_missing:
            issues.append("Класс не найден. На бланке поле останется пустым; его можно заполнить вручную.")
        selected = list(dict.fromkeys((existing["organization_ids"] if extend_existing else []) + selected))
        schools = [o for o in organizations if o["id"] in selected]
        if not schools:
            issues.append("Школы аудитории не найдены. Их можно выбрать в параметрах дня.")
        for organization in schools:
            if not organization["code"] or not organization["name"]:
                issues.append("Школа " + (organization["code"] or organization["name"]) + ": дополните " +
                              ("название." if not organization["name"] else "код организации."))
        if not subject_id:
            issues.append("Предмет или тип аудитории нужно выбрать. Остальные данные будут сохранены.")
        sources = list(existing.get("import_sources", []) if existing else [])
        sources += [s for s in item["sources"] if s not in sources]
        conflict = bool(existing and subject_id and existing["subject_id"] and subject_id != existing["subject_id"])
        reasons = ["В дне уже назначен другой предмет."] if conflict else []
        if number and sum(bool(r["room"]) and numeric_key(r["room"]) == numeric_key(number) for r in groups.values()) > 1:
            conflict = True
            reasons.append("В файлах несколько предметов для одной аудитории; выберите одно назначение.")
        if existing and existing["number"] != number and existing.get("has_history"):
            blockers.append("Другой вариант номера уже имеет историю. Сначала очистите день.")
        key = hashlib.sha256((identity + "\0" + kind + "\0" + code).encode()).hexdigest()[:24]
        old_subject = next((s for s in snapshot["subjects"] if existing and s["id"] == existing["subject_id"]), None)
        unchanged = bool(existing and existing["number"] == number and subject_id == existing["subject_id"] and
                         school_review == bool(existing.get("import_details", {}).get("school_review")) and
                         set(selected) == set(existing["organization_ids"]) and classification["class_code"] == existing.get("class_code") and
                         set(class_values) == set(existing.get("class_values", [])))
        if not number:
            issues.append("Номер аудитории не найден. Укажите его или сохраните данные для уточнения.")
        details = {"subject_code": code, "subject_name": item.get("subject_name", ""),
                   "exam_kind": kind, "room_roles": roles, "class_missing": class_missing,
                   "school_review": school_review,
                   "issues": list(dict.fromkeys(issues))}
        draft_packet = {"ok": True, "filename": (item["sources"][0]["file"] if item["sources"] else "Данные PDF"),
                        "page_count": 0, "exam_date": date, "ppe_code": target_code,
                        "region_codes": sorted(regions), "organizations": schools,
                        "rooms": [{**item, "draft_keys": list(dict.fromkeys([key, *item["draft_keys"]]))}],
                        "sources": {}, "issues": []}
        rows.append({"key": key, "room": number, "source_room": item.get("room", ""),
                     "subject_code": code, "subject_name": item.get("subject_name", ""), "exam_kind": kind,
                     "subject_id": subject_id, "subject_choices": [{"id": s["id"], "label": s["full_name"], "role": s["room_role"]} for s in choices],
                     "old_subject": old_subject["full_name"] if old_subject else "", "old_subject_id": existing["subject_id"] if existing else None,
                     "class_values": class_values, **classification, "organization_ids": selected, "schools": schools,
                     "import_sources": sources, "import_details": details, "draft_packet": draft_packet,
                     "draft_keys": list(dict.fromkeys([key, *item["draft_keys"]])),
                     "existing_number": existing["number"] if existing else None,
                     "has_history": bool(existing and existing.get("has_history")),
                     "conflict": conflict, "conflict_reasons": reasons, "issues": details["issues"], "blockers": blockers,
                     "partial": bool(issues), "is_draft": not bool(number),
                     "status": "conflict" if conflict else "unchanged" if unchanged else "update" if existing else "new"})
    try:
        organizations = normalize_organizations({"organizations": organizations})
    except ValueError as exc:
        raise DomainError(str(exc), 422) from exc
    meta["organizations"] = organizations
    meta["org_text"] = render_organizations(organizations, [o["id"] for o in organizations])
    levels = {r["class_code"] for r in rows}
    if not meta.get("class_code") and len(levels) == 1 and "" not in levels:
        meta["class_code"] = next(iter(levels))
    metadata_only = not rows and bool(organizations)
    return {"meta": meta, "rows": rows, "ppe_change": ppe_change, "ppe_options": options,
            "other_ppe_files": other_ppe_files, "metadata_only": metadata_only,
            "room_registry": registry, "target_rooms": snapshot["rooms"],
            "accepted_files": [{"filename": p["filename"], "pages": p["page_count"], "rooms": len(p["rooms"]),
                                "subjects": sorted({r.get("subject_code", "") for r in p["rooms"]} - {""})} for p in accepted],
            "rejected_files": rejected, "warnings": sorted(set(warnings)),
            "counts": {"new": sum(r["status"] == "new" for r in rows),
                       "update": sum(r["status"] == "update" for r in rows),
                       "unchanged": sum(r["status"] == "unchanged" for r in rows),
                       "conflict": sum(r["conflict"] or bool(r["blockers"]) for r in rows),
                       "partial": sum(r["partial"] and not r["is_draft"] for r in rows),
                       "drafts": sum(r["is_draft"] for r in rows),
                       "ready": sum(not r["partial"] and not r["conflict"] and not r["blockers"] for r in rows),
                       "organizations_added": len(organizations) - len(snapshot["session"]["meta"].get("organizations", []))}}


def selected_rows(plan, decisions, subjects):
    if not isinstance(decisions, dict) or len(decisions) > 1000:
        raise DomainError("Некорректный выбор аудиторий", 422)
    if not set(decisions) <= {r["key"] for r in plan["rows"]}:
        raise DomainError("Предпросмотр изменился. Откройте импорт заново.", 409)
    selected, seen = [], set()
    for original in plan["rows"]:
        row = deepcopy(original)
        decision = decisions.get(row["key"], {})
        if not isinstance(decision, dict):
            raise DomainError("Некорректный выбор аудитории", 422)
        include = decision.get("include", not row["conflict"] and not row["blockers"])
        if not isinstance(include, bool):
            raise DomainError("Некорректный выбор аудитории", 422)
        if not include:
            continue
        if row["blockers"]:
            raise DomainError("Аудитория " + row["room"] + ": " + "; ".join(row["blockers"]), 422)
        number = decision.get("room", row["room"])
        if not isinstance(number, str) or len(number.strip()) > 40 or any(c in number for c in "\r\n/\\?#&"):
            raise DomainError("Недопустимый номер аудитории", 422)
        number = match_registry_room(number.strip(), plan["room_registry"])
        subject_id = decision.get("subject_id", row["subject_id"]) or None
        if subject_id is not None and (not isinstance(subject_id, str) or not any(s["id"] == subject_id for s in row["subject_choices"])):
            raise DomainError("Выберите предмет из списка предпросмотра", 422)
        class_code = decision.get("class_code", row["class_code"])
        if not isinstance(class_code, str) or len(class_code) > 3 or any(c in class_code for c in "\r\n"):
            raise DomainError("Класс должен содержать до трёх символов", 422)
        if class_code != row["class_code"] or decision.get("class_reviewed") is True:
            row["import_details"]["class_missing"] = False
        row.update(room=number, subject_id=subject_id, class_code=class_code, is_draft=not bool(number))
        if number:
            targets = [r for r in plan["target_rooms"] if numeric_key(r["number"]) == numeric_key(number)]
            if len(targets) > 1:
                raise DomainError("В дне повторяется номер аудитории " + number, 409)
            existing = targets[0] if targets else None
            changed = bool(existing and existing["subject_id"] and subject_id and subject_id != existing["subject_id"])
            if changed and decision.get("replace") is not True:
                raise DomainError(f"Аудитория {number}: подтвердите замену назначения или пропустите строку", 409)
            if changed and existing["has_history"]:
                raise DomainError(f"Аудитория {number} уже имеет события. Для замены предмета сначала очистите день.", 409)
            if existing and existing["number"] != number and existing["has_history"]:
                raise DomainError(f"Аудитория {number} уже имеет историю под другим номером. Сначала очистите день.", 409)
            if numeric_key(number) in seen:
                raise DomainError(f"Для аудитории {number} выбрано несколько предметов", 409)
            seen.add(numeric_key(number))
            if existing and (not changed or not subject_id):
                if not subject_id:
                    row["subject_id"] = existing["subject_id"]
                row["organization_ids"] = list(dict.fromkeys(existing["organization_ids"] + row["organization_ids"]))
                row["import_sources"] = list(existing.get("import_sources", [])) + [s for s in row["import_sources"] if s not in existing.get("import_sources", [])]
                if row["import_details"]["class_missing"] and existing.get("class_code") is not None:
                    row["class_code"] = existing["class_code"]
                    row["import_details"]["class_missing"] = existing.get("import_details", {}).get("class_missing", False)
            row["existing_number"] = existing["number"] if existing else None
        row["partial"] = bool(not row["subject_id"] or row["import_details"]["class_missing"] or row["import_details"].get("school_review") or not row["organization_ids"]
                              or any(not o["name"] or not o["code"] for o in row["schools"]))
        # A saved draft retains manual choices too.
        draft_item = row["draft_packet"]["rooms"][0]
        if subject_id:
            draft_item["manual_subject_id"] = subject_id
        else:
            draft_item.pop("manual_subject_id", None)
        if not row["import_details"]["class_missing"]:
            draft_item["manual_class_code"] = class_code
        selected.append(row)
    if plan["rows"] and not selected:
        raise DomainError("Не выбрано ни одной строки. Выберите аудитории или данные для уточнения.", 422)
    return selected


def draft_packets(snapshot):
    packets = []
    for entry in snapshot.get("import_drafts", []):
        packet = {**entry["packet"], "exam_date": snapshot["session"]["meta"].get("exam_date", ""),
                  "ppe_code": snapshot["session"]["meta"].get("ppe_code", "")}
        packets.append(packet)
    return packets
