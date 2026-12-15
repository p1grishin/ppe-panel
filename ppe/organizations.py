"""Per-day school directory and explicit per-room selections, stored in SQLite."""
import re


def normalize_organization_code(value):
    code=str(value if value is not None else "").strip()
    return code.zfill(6) if re.fullmatch(r"[0-9]{1,5}",code) else code


def normalize_organizations(meta):
    rows=meta.get("organizations")
    if rows is None:
        rows=[]
        for index,line in enumerate(str(meta.get("org_text","")).splitlines()):
            line=line.strip()
            if not line: continue
            pair=re.match(r"^(.*?)\s*[-—–:;|]\s*([A-Za-zА-Яа-я0-9][A-Za-zА-Яа-я0-9 -]*)$",line)
            rows.append({"id":"legacy_org_"+str(index),"name":pair.group(1).strip() if pair else line,"code":pair.group(2).strip() if pair else ""})
    if not isinstance(rows,list) or len(rows)>300: raise ValueError("Допустимо до 300 школ в списке")
    result=[];seen=set()
    for index,row in enumerate(rows):
        if not isinstance(row,dict): raise ValueError("Некорректная строка списка школ")
        key=str(row.get("id","")).strip();name=str(row.get("name","")).strip();code=normalize_organization_code(row.get("code",""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",key) or key in seen: raise ValueError("У каждой школы должен быть уникальный идентификатор")
        if not name and not code: raise ValueError(f"Школа, строка {index+1}: укажите название или номер школы")
        if len(name)>240 or len(code)>80 or any(c in name+code for c in "\r\n"):
            raise ValueError("Слишком длинное название или код школы")
        seen.add(key);result.append({"id":key,"name":name,"code":code})
    return result


def render_organizations(rows,selected):
    keys=set(selected)
    lines=[]
    for row in rows:
        if row["id"] not in keys: continue
        name,code=row["name"],normalize_organization_code(row["code"])
        lines.append(name+" — "+code if name and code else name or code)
    return "\n".join(lines)


def organization_display(rows,selected,template,*,needs_review=False):
    """Use the form only for one complete code and a usable six-cell area."""
    keys=set(selected)
    chosen=[row for row in rows if row["id"] in keys]
    codes={normalize_organization_code(row["code"]) for row in chosen}
    field=next((f for f in template.get("fields",[]) if f.get("id")=="organization_code"),{})
    try:
        usable=(field.get("type")=="grid" and int(field.get("cols",0))==6
                and 0<=float(field.get("x1",0))<float(field.get("x2",0))<=1
                and 0<=float(field.get("y1",0))<float(field.get("y2",0))<=1)
    except (TypeError,ValueError,OverflowError):
        usable=False
    code=next(iter(codes)) if len(codes)==1 else ""
    in_grid=bool(not needs_review and usable and re.fullmatch(r"[0-9]{6}",code)
                 and keys=={row["id"] for row in chosen})
    return {"organization_code":code if in_grid else "",
            "org_text":"" if in_grid else render_organizations(rows,selected),
            "organization_in_grid":in_grid}
