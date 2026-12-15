"""Extract exam metadata only; participant identities never leave this process."""
from __future__ import annotations

import io
import json
import re
import sys
import unicodedata
from collections import defaultdict
from contextlib import redirect_stdout
from datetime import datetime

MAX_PAGES = 1500


def clean(value):
    return re.sub(r"\s+", " ", value or "").strip()


def digits(value):
    return re.sub(r"\D", "", value or "")


def normalized(value):
    return re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", clean(value)).casefold())


def numeric_key(value):
    value = str(value).strip()
    return ("n", value.lstrip("0") or "0") if re.fullmatch(r"[0-9]+", value) else ("s", value)


def class_for_room(values):
    values = {re.sub(r"\s+", "", str(v)).upper() for v in values if str(v).strip()}
    if any(v.startswith("11") for v in values):
        return {"class_code": "11", "class_category": "11"}
    if "ВПЛ" in values:
        return {"class_code": "", "class_category": "ВПЛ"}
    previous = [int(m[1]) for v in values if (m := re.fullmatch(r"ВП([0-9]+)", v))]
    if previous:
        return {"class_code": "", "class_category": "ВП" + str(min(previous))}
    if values and all(v.startswith("9") for v in values):
        return {"class_code": "9", "class_category": "9"}
    return {"class_code": None, "class_category": ""}


def header(page, tables):
    """Read boxes aligned with their label, never a neighbouring PPE/room box."""
    top = [t for t in tables if t.row_count == 1 and t.bbox[1] < page.rect.height * .16]

    def text_digits(target, count, subject=False):
        # A damaged body table must not prevent reading the printed header.
        # Restrict words to the label's own cell band; never search the page
        # for the nearest sequence of digits.
        if not hasattr(page, "get_text"):
            return ""
        import pymupdf
        midpoint = (target.x0 + target.x1) / 2
        half = max(target.x1 - target.x0, count * 14.2) / 2 + 3
        x0, x1 = (target.x0 - 24, target.x1 + 20) if subject else (midpoint - half, midpoint + half)
        for y0, y1 in [(target.y1, target.y1 + 24), (max(0, target.y0 - 24), target.y0)]:
            words = [w for w in page.get_text("words", clip=pymupdf.Rect(x0, y0, x1, y1))
                     if re.fullmatch(r"[0-9]+", w[4])]
            if not words:
                continue
            baseline = min(words, key=lambda w: min(abs(w[1] - target.y1), abs(w[3] - target.y0)))[1]
            words = sorted((w for w in words if abs(w[1] - baseline) < 3), key=lambda w: w[0])
            value = "".join(w[4] for w in words)
            if 1 <= len(value) <= count:
                return value
        return ""

    def aligned(table, label):
        x0, y0, x1, y1 = table.bbox
        midpoint = (label.x0 + label.x1) / 2
        vertical_gap = max(y0 - label.y1, label.y0 - y1, 0)
        return x0 - 3 <= midpoint <= x1 + 3 and vertical_gap <= 24

    def field(label, count):
        labels = [r for r in page.search_for(label) if r.y0 < page.rect.height * .16]
        if not labels:
            return ""
        target = min(labels, key=lambda r: r.y0)
        choices = [t for t in top if t.col_count == count and aligned(t, target)]
        if len(choices) != 1:
            return text_digits(target, count)
        cells = choices[0].extract()[0]
        if any(clean(v) and not re.fullmatch(r"[0-9]+", clean(v)) for v in cells):
            return ""
        return "".join(clean(v) for v in cells)

    result = {"region_code": field("(регион)", 2), "ppe_code": field("(код ППЭ)", 4),
              "room": field("(номер аудитории)", 4)}
    labels = [r for r in page.search_for("(предмет)") if r.y0 < page.rect.height * .16]
    choices = [t for t in top if t.col_count == 9 and labels and aligned(t, labels[0])]
    if len(choices) == 1:
        cells = choices[0].extract()[0]
        code = "".join(clean(v) for v in cells[:2])
        if re.fullmatch(r"[0-9]{1,2}", code):
            result["subject_code"] = code
        result["subject_abbreviation"] = clean(cells[2])
        date = "".join(clean(v) for v in cells[-6:])
        if re.fullmatch(r"[0-9]{6}", date):
            try:
                result["exam_date"] = datetime.strptime(date, "%d%m%y").strftime("%d.%m.%Y")
            except ValueError:
                pass
    if not result.get("subject_code") and labels:
        result["subject_code"] = text_digits(labels[0], 2, subject=True)
    if not result.get("exam_date"):
        dates = page.search_for("(дата экз.: число-месяц-год)")
        if dates:
            value = text_digits(min(dates, key=lambda r: r.y0), 6)
            if len(value) == 6:
                try:
                    result["exam_date"] = datetime.strptime(value, "%d%m%y").strftime("%d.%m.%Y")
                except ValueError:
                    pass
    return result


def auditorium_role(page):
    import pymupdf
    labels = page.search_for("Тип аудитории")
    if not labels:
        return ""
    label = min(labels, key=lambda r: r.y0)
    band = page.get_text(clip=pymupdf.Rect(0, label.y0 - 3, page.rect.width, label.y1 + 3)).casefold()
    preparation = bool(re.search(r"\bподготовк\w*", band))
    conduct = bool(re.search(r"\bпроведен\w*", band))
    return "preparation" if preparation and not conduct else "conduct" if conduct and not preparation else ""


def exam_kind(text):
    text = text.casefold()
    oge = bool(re.search(r"\bогэ\b|гиа[-\s]*9\b|основного государственного экзамена", text))
    ege = bool(re.search(r"\bегэ\b|гиа[-\s]*11\b|единого государственного экзамена", text))
    return "oge" if oge and not ege else "ege" if ege and not oge else ""


def column_type(label, form):
    label = normalized(label)
    if form in {"05-01", "06-02", "05-04-У"}:
        if label.startswith(("фио", "фамилияимяотчество")):
            return "participant"
        if label in {"noпп", "пп", "номерпп"}:
            return "ordinal"
    if "класс" in label:
        return "class_values"
    if "аудитор" in label and ("номер" in label or label.startswith(("аудитор", "noаудитор"))):
        return "room"
    if label in {"кодоо", "кодорганизации", "кодобразовательнойорганизации", "кодшколы"}:
        return "code"
    if "наимен" in label and ("организац" in label or form == "16"):
        return "full_name" if "полно" in label else "school_names"
    return ""


def metadata_tables(tables, form, page_height):
    """Map semantic columns, including merged header cells and extra columns."""
    result = []
    for table in tables:
        if table.row_count < 2 or table.bbox[1] < page_height * .1:
            continue
        data, schema, labels = table.extract(), {}, {}
        header_rows = 1
        for header_index in range(min(2, len(data))):
            row_schema = {}
            previous = ""
            cells = table.rows[header_index].cells
            for index, label in enumerate(data[header_index]):
                semantic = column_type(label, form)
                if semantic:
                    row_schema.setdefault(semantic, []).append(index)
                    labels[semantic] = clean(label)
                    previous = semantic
                elif label is None and index < len(cells) and cells[index] is None and previous:
                    row_schema.setdefault(previous, []).append(index)
                else:
                    previous = ""
            if row_schema:
                for semantic, indices in row_schema.items():
                    schema.setdefault(semantic, indices)
                header_rows = header_index + 1
            if (form == "05-01" and {"class_values", "school_names"} <= schema.keys()
                    or form == "06-02" and {"code", "room"} <= schema.keys()
                    or form == "05-04-У" and {"participant", "room"} <= schema.keys()
                    or form == "16" and {"code", "school_names"} <= schema.keys()):
                break
        relevant = {"class_values", "school_names"} if form == "05-01" else {"code", "room", "school_names"}
        if form == "05-04-У":
            relevant = {"participant", "room"}
        if not relevant.intersection(schema):
            continue
        result.append((len(relevant.intersection(schema)), table.row_count, data[header_rows:], schema, labels))
    return sorted(result, key=lambda item: (item[0], item[1]), reverse=True)


def cell_value(row, schema, semantic):
    values = [clean(row[i]) for i in schema.get(semantic, []) if i < len(row) and clean(row[i])]
    # A merged header can cover four individual digit boxes, including repeated zeros.
    if semantic in {"room", "code"}:
        return "".join(values)
    return " ".join(dict.fromkeys(values))


def safe_number(value, max_length=40):
    value = re.sub(r"\s+", "", value or "")
    return value if re.fullmatch(r"[0-9]{1," + str(max_length) + r"}", value) else ""


def subject_title(page):
    import pymupdf
    top = page.get_text(clip=pymupdf.Rect(0, 0, page.rect.width, page.rect.height * .2))
    matches = re.findall(r"([^\n]+)\nПредмет\s*\n", top)
    return clean(matches[0]) if matches else ""


def oral_rows(rows, schema):
    """Private, per-page join data. Never put these rows into an import packet."""
    for row in rows:
        ordinal = cell_value(row, schema, "ordinal").rstrip(".")
        # Sorting captions and the second header line are not participants.
        if ordinal and not ordinal.isdigit():
            continue
        person = normalized(cell_value(row, schema, "participant"))
        room = safe_number(cell_value(row, schema, "room"))
        school = cell_value(row, schema, "school_names")
        code = safe_number(cell_value(row, schema, "code"), 80)
        if ordinal or person or room or school or code:
            yield person, room, school, code


def reconcile_oral_rooms(batches):
    """Join oral forms inside the PDF worker, even when supplied as separate files."""
    exams = defaultdict(list)
    for index, (packet, pages) in enumerate(batches):
        for room in packet["rooms"]:
            if room["room_role"] not in {"preparation", "conduct"} or not room["room"]:
                continue
            date, region, ppe = room["exam_date"], room["region_code"], room["ppe_code"]
            subject = room.get("subject_code", "")
            if not subject:
                if room["room_role"] == "conduct":
                    room["school_review"] = True
                continue
            scope = (date, region, numeric_key(ppe)) if date and region and ppe else ("file", index)
            exams[scope, room["exam_kind"], numeric_key(subject)].append((room, pages))

    for exam in exams.values():
        # Names alone are not unique. Key the lookup by the preparation room too.
        codes, schools, targets = defaultdict(set), defaultdict(set), defaultdict(set)
        rosters, routes = defaultdict(set), defaultdict(set)
        source_pages = defaultdict(list)
        for room, pages in exam:
            number = numeric_key(room["room"])
            for source in room["sources"]:
                form = source["form"]
                for person, prep, school, code in pages.get(source["page"], ()):
                    if room["room_role"] == "preparation":
                        if form == "ППЭ-06-02" and (not prep or numeric_key(prep) != number):
                            continue
                        if not person:
                            continue
                        key = number, person
                        if code:
                            codes[key].add(code.zfill(6))
                        if school:
                            schools[key].add(school)
                        if source not in source_pages[key]:
                            source_pages[key].append(source)
                    elif form == "ППЭ-05-04-У":
                        key = numeric_key(prep), person
                        routes[number].add(key)
                        targets[key].add(number)
                    elif form == "ППЭ-05-01":
                        rosters[number].add(person)

        for room, _ in exam:
            if room["room_role"] != "conduct":
                continue
            number = numeric_key(room["room"])
            records = routes[number]
            roster = rosters[number]
            linked_codes, linked_schools = set(room["direct_codes"]), set(room["school_names"])
            needs_review = not records or bool(roster and roster != {person for _, person in records})
            for key in sorted(records):
                prep, person = key
                if not person or not prep[1] or len(targets[key]) != 1 or len(codes[key]) > 1:
                    needs_review = True
                    continue
                if codes[key]:
                    linked_codes.update(codes[key])
                elif len(schools[key]) == 1:
                    linked_schools.update(schools[key])
                else:
                    needs_review = True
                    continue
                for source in source_pages[key]:
                    if source not in room["sources"]:
                        room["sources"].append(source)
            room["direct_codes"] = sorted(linked_codes)
            room["school_names"] = sorted(linked_schools)
            room["school_review"] = needs_review


def _read_packet(path, filename, private_pages):
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        document = pymupdf.open(path)
    except Exception as exc:
        raise ValueError("Не удалось открыть PDF: файл повреждён или имеет другой формат") from exc
    with document:
        if not document.is_pdf or document.needs_pass:
            raise ValueError("Нужен PDF без пароля")
        if not 1 <= len(document) <= MAX_PAGES:
            raise ValueError(f"Допустимо от 1 до {MAX_PAGES} страниц в PDF")
        observations, headers, sources = [], [], defaultdict(list)
        schools, issues, kind_evidence = {}, [], set()
        readable = 0

        def school(code, name="", aliases=(), source=None, preferred=False):
            code, name = safe_number(code, 80), clean(name)
            if not code:
                return
            value = schools.setdefault(code, {"code": code, "name": name, "aliases": [], "sources": []})
            if name and (preferred or not value["name"]):
                value["name"] = name
            for alias in [name, *aliases]:
                alias = clean(alias)
                if alias and alias not in value["aliases"]:
                    value["aliases"].append(alias)
            if source and source not in value["sources"]:
                value["sources"].append(source)

        for index, page in enumerate(document, 1):
            try:
                flat = clean(page.get_text())
                if flat:
                    readable += 1
                kind = exam_kind(flat)
                if kind:
                    kind_evidence.add(kind)
                lowered = flat.casefold()
                is_room = bool(re.search(r"список участников (?:экзамена|гиа-9) (?:в|по) аудитори[ию] ппэ", lowered))
                is_names = bool(re.search(r"список участников (?:экзамена|гиа-9) в ппэ по алфавиту", lowered))
                is_school = "расшифровка кодов образовательных организаций" in lowered
                printed = re.search(r"ППЭ\s*[-–]\s*(?:\(код формы\)\s*)?(05-0[123]|06-02|16)\b", flat, re.I)
                is_route = ("ведомость перемещения участников экзамена" in lowered[:450]
                            or re.search(r"ППЭ\s*[-–]\s*(?:\(код формы\)\s*)?05-04[-–]У\b", flat[:450], re.I))
                form = "05-01" if is_room else "06-02" if is_names else "16" if is_school else "05-04-У" if is_route else printed[1] if printed else ""
                if not form:
                    continue
                sources[form].append(index)
                source = {"file": filename, "page": index, "form": "ППЭ-" + form}
                try:
                    tables = page.find_tables().tables
                except Exception:
                    tables = []
                    issues.append(f"Страница {index}, ППЭ-{form}: таблица не прочитана; сохранены доступные параметры")
                h = header(page, tables)
                title = subject_title(page)
                headers.append(h)
                observation = {**h, "exam_kind": kind, "subject_name": title,
                               "class_values": [], "school_names": [], "direct_codes": [],
                               "room_role": auditorium_role(page), "sources": [source]}
                if form in {"05-01", "05-02", "05-03", "05-04-У"}:
                    if form == "05-04-У":
                        observation["room_role"] = "conduct"
                    if form == "05-02" and "протокол проведения егэ в аудитории подготовки" in lowered:
                        observation["room_role"] = "preparation"
                    if form == "05-03" and re.search(r"в аудитории проведения|аудитории проведения устн", lowered):
                        observation["room_role"] = observation["room_role"] or "conduct"
                    if form == "05-01" or h.get("room"):
                        observations.append(observation)
                    elif form == "05-04-У":
                        issues.append(f"Страница {index}, ППЭ-05-04-У: проверьте номер аудитории проведения")
                if form not in {"05-01", "05-04-У", "06-02", "16"}:
                    continue
                found = metadata_tables(tables, form, page.rect.height)
                if not found:
                    issues.append(f"Страница {index}, ППЭ-{form}: не все столбцы распознаны; данные можно уточнить вручную")
                    continue
                _, _, rows, schema, labels = found[0]
                if form == "05-04-У" or (form == "05-01" and observation["room_role"]):
                    private_pages[index] = list(oral_rows(rows, schema))
                if form == "05-04-У":
                    continue
                if form == "05-01":
                    observation["school_names"] = sorted({cell_value(row, schema, "school_names") for row in rows} - {""})
                    observation["class_values"] = sorted({cell_value(row, schema, "class_values") for row in rows} - {""})
                elif form == "06-02":
                    room_label = labels.get("room", "").casefold()
                    role = "preparation" if "подготов" in room_label else "conduct" if "проведен" in room_label else ""
                    if role == "preparation":
                        private_pages[index] = list(oral_rows(rows, schema))
                    for row in rows:
                        code = safe_number(cell_value(row, schema, "code"), 80)
                        name = cell_value(row, schema, "school_names")
                        number = safe_number(cell_value(row, schema, "room"))
                        school(code, name, source={**source, "field": "organization"})
                        if number:
                            observations.append({**observation, "room": number, "room_role": role,
                                                 "class_values": [], "school_names": [name] if name else [],
                                                 "direct_codes": [code] if code else []})
                else:
                    for row in rows:
                        school(cell_value(row, schema, "code"), cell_value(row, schema, "school_names"),
                               [cell_value(row, schema, "full_name")], {**source, "field": "organization"}, True)

            except Exception:
                issues.append(f"Страница {index}: часть данных не прочитана; остальные сведения сохранены для импорта")

        if not headers:
            raise ValueError("Не найдены формы с параметрами экзамена" if readable
                             else "PDF содержит сканы без текстового слоя. Нужен исходный PDF с текстом")
        dates = sorted({h["exam_date"] for h in headers if h.get("exam_date")})
        ppes = sorted({h["ppe_code"] for h in headers if h.get("ppe_code")})
        regions = sorted({h["region_code"] for h in headers if h.get("region_code")})
        if len(dates) > 1 or len({numeric_key(v) for v in ppes}) > 1:
            raise ValueError("В одном файле обнаружены разные даты экзамена или коды ППЭ")
        packet_date = dates[0] if dates else ""
        packet_ppe = max(ppes, key=len) if ppes else ""
        packet_kind = next(iter(kind_evidence)) if len(kind_evidence) == 1 else ""
        rooms = {}
        for observation in observations:
            observation["exam_date"] = observation.get("exam_date") or packet_date
            observation["ppe_code"] = observation.get("ppe_code") or packet_ppe
            observation["region_code"] = observation.get("region_code") or (regions[0] if len(regions) == 1 else "")
            observation["exam_kind"] = observation.get("exam_kind") or packet_kind
            # A standalone movement sheet has no ЕГЭ label in its header.
            if (not observation["exam_kind"] and observation.get("room_role") in {"preparation", "conduct"}
                    and observation.get("subject_code") in {"29", "30", "31", "33", "34"}):
                observation["exam_kind"] = "ege"
            number = observation.get("room", "")
            subject_code = observation.get("subject_code", "")
            identity = numeric_key(number) if number else ("missing", str(observation["sources"][0]["page"]))
            key = (identity, observation["exam_kind"], subject_code)
            previous = rooms.setdefault(key, {**observation, "school_names": [], "class_values": [],
                                               "direct_codes": [], "sources": [], "room_roles": []})
            if number and len(number) > len(previous.get("room", "")):
                previous["room"] = number
            if observation.get("subject_name") and not previous.get("subject_name"):
                previous["subject_name"] = observation["subject_name"]
            for field in ("class_values", "school_names", "direct_codes"):
                previous[field] = sorted(set(previous[field]) | set(observation[field]))
            role = observation.get("room_role")
            if role and role not in previous["room_roles"]:
                previous["room_roles"].append(role)
            for item in observation["sources"]:
                if item not in previous["sources"]:
                    previous["sources"].append(item)
        for room in rooms.values():
            room["room_role"] = room["room_roles"][0] if len(room["room_roles"]) == 1 else ""
        if not rooms and not schools:
            raise ValueError("Найдены параметры экзамена, но нет данных аудиторий или школ для импорта")
        return {"filename": filename, "page_count": len(document), "exam_date": packet_date,
                "ppe_code": packet_ppe, "region_codes": regions, "exam_kind": packet_kind,
                "rooms": list(rooms.values()), "organizations": list(schools.values()),
                "sources": dict(sources), "issues": sorted(set(issues)), "conflicting_codes": []}


def parse_packet(path, filename):
    private_pages = {}
    packet = _read_packet(path, filename, private_pages)
    reconcile_oral_rooms([(packet, private_pages)])
    return packet


def main():
    manifest = json.load(sys.stdin)
    results, batches, total = [], [], 0
    for item in manifest:
        try:
            private_pages = {}
            with redirect_stdout(io.StringIO()):
                result = _read_packet(item["path"], item["filename"], private_pages)
            total += result["page_count"]
            if total > MAX_PAGES:
                raise ValueError(f"В одной загрузке допустимо до {MAX_PAGES} страниц")
            results.append({"ok": True, **result})
            batches.append((result, private_pages))
        except Exception as exc:
            message = str(exc) if isinstance(exc, ValueError) else "Не удалось разобрать таблицы PDF"
            results.append({"ok": False, "filename": item["filename"], "error": message})
    reconcile_oral_rooms(batches)
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
