from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import logging
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import unicodedata
import uuid
import zipfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import VERSION
from .catalog import DEFAULT_TEMPLATE
from .config import AUDIO_EXTENSIONS, BASE, DATA_DIR, MAX_AUDIO_BYTES, STATIC_DIR, TEMPLATE_DIR, get_secret
from .db import Database, DomainError, UI_DEFAULTS, dumps, now
from .updates import register_updates
from .media_import import MAX_ZIP_BYTES, import_instruction_zip
from .day_import import MAX_PDF_BYTES, MAX_BATCH_BYTES, MAX_FILES, parse_files, build_plan, new_day_snapshot, draft_packets

log = logging.getLogger("ppe")


def same_origin(connection):
    origin = connection.headers.get("origin")
    if not origin:
        return True
    return urlparse(origin).scheme in {"http","https"} and urlparse(origin).netloc.lower() == connection.headers.get("host","").lower()


class PersistentAdminSessionMiddleware(SessionMiddleware):
    """No server timeout; keep the cookie across browser restarts until logout."""
    def __init__(self,app,**kwargs):
        async def keep_cookie(scope,receive,send):
            session=scope.get("session",{})
            if scope["type"]=="http" and session.get("admin"):
                # Refresh the persistent cookie during use, including versions
                # of Starlette which only send cookies for modified sessions.
                session["admin"]=session["admin"]
            await app(scope,receive,send)
        kwargs["max_age"]=None
        super().__init__(keep_cookie,**kwargs)

    async def __call__(self,scope,receive,send):
        async def persistent_cookie(message):
            if message["type"]=="http.response.start":
                headers=[]
                prefix=(self.session_cookie+"=").encode("latin-1")
                for name,value in message.get("headers",[]):
                    if name.lower()==b"set-cookie" and value.startswith(prefix):
                        cleared=value.split(b";",1)[0]==prefix+b"null"
                        value+=b"; Max-Age=0" if cleared else b"; expires=Fri, 31 Dec 9999 23:59:59 GMT"
                    headers.append((name,value))
                message={**message,"headers":headers}
            await send(message)
        await super().__call__(scope,receive,persistent_cookie)


async def require_admin(request: Request):
    username=request.session.get("admin")
    if not username:
        raise HTTPException(401,"Сеанс администратора завершён. Войдите снова.")
    if request.method not in {"GET","HEAD","OPTIONS"}:
        if not same_origin(request) or not hmac.compare_digest(request.headers.get("x-csrf-token",""),str(request.session.get("csrf","!"))):
            raise HTTPException(403,"Проверка запроса не пройдена. Обновите страницу.")
    return username


class Hub:
    def __init__(self):
        self.clients={}
        self.boards={}

    def add(self,ws,role,room=""):
        queue=asyncio.Queue(maxsize=256)
        self.clients[ws]=(queue,role,room)
        if role=="board":
            self.boards[ws]={"room":room,"connected_at":now(),"last_seen":now(),"audio_state":"loading","audio_name":""}
        return queue

    def remove(self,ws):
        self.clients.pop(ws,None)
        self.boards.pop(ws,None)

    def presence(self):
        rooms={}
        for item in self.boards.values():
            current=rooms.setdefault(item["room"],{**item,"connections":0})
            current["connections"]+=1
            if item["last_seen"]>=current["last_seen"]: current.update({k:v for k,v in item.items() if k!="connections"})
        return rooms

    def publish(self,message,roles=None,room=None):
        for ws,(queue,role,target) in list(self.clients.items()):
            if roles and role not in roles: continue
            if room and role=="board" and room!=target: continue
            try: queue.put_nowait(message)
            except asyncio.QueueFull:
                # Disconnect a slow consumer rather than silently drop events.
                asyncio.create_task(ws.close(code=1013))


def password_hash(password,salt):
    return hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(salt),600_000).hex()


def create_app(data_dir: Path | None = None):
    admin_password=os.getenv("PPE_ADMIN_PASSWORD", "")
    if not admin_password.strip():
        raise RuntimeError("Задайте PPE_ADMIN_PASSWORD в .env перед запуском приложения.")
    storage=Path(data_dir or DATA_DIR)
    storage.mkdir(parents=True,exist_ok=True)
    db=Database(storage,STATIC_DIR)
    secret=get_secret(storage)
    signer=URLSafeTimedSerializer(secret,salt="ppe-board-v2")
    import_signer=URLSafeTimedSerializer(secret,salt="ppe-day-import-206")
    import_lock=asyncio.Lock()
    hub=Hub()
    templates=Jinja2Templates(directory=TEMPLATE_DIR)
    login_attempts={}
    event_lock=asyncio.Lock()

    def ensure_admin():
        username=os.getenv("PPE_ADMIN_LOGIN","admin").strip() or "admin"
        password=admin_password
        with db.write() as cx:
            cx.execute("DELETE FROM admins WHERE username<>?",(username,))
            old=cx.execute("SELECT * FROM admins WHERE username=?",(username,)).fetchone()
            if password:
                if not old or not hmac.compare_digest(old["password_hash"],password_hash(password,old["salt"])):
                    salt=secrets.token_hex(16)
                    cx.execute("INSERT INTO admins VALUES(?,?,?) ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash,salt=excluded.salt",(username,password_hash(password,salt),salt))
        (storage/"first-login.txt").unlink(missing_ok=True)

    @asynccontextmanager
    async def lifespan(app):
        await run_in_threadpool(db.initialize)
        await run_in_threadpool(ensure_admin)
        yield
        for ws in list(hub.clients):
            with suppress(Exception): await ws.close(code=1001)

    app=FastAPI(title="ППЭ ИП",version=VERSION,lifespan=lifespan,docs_url=None,redoc_url=None)
    # Cookies are shared across ports on the same host.
    panel_name = os.getenv("PPE_PANEL_NAME", "")
    cookie = "ppe_admin_v2" + ("_" + hashlib.sha256(panel_name.encode()).hexdigest()[:16] if panel_name else "")
    admin_secret = hmac.new(secret.encode(), admin_password.encode(), hashlib.sha256).hexdigest()
    app.add_middleware(PersistentAdminSessionMiddleware,secret_key=admin_secret,session_cookie=cookie,max_age=None,same_site="lax",https_only=os.getenv("PPE_COOKIE_SECURE","0")=="1")
    app.state.db=db;app.state.hub=hub;app.state.signer=signer

    @app.exception_handler(DomainError)
    async def domain_error(request,exc): return JSONResponse({"ok":False,"error":exc.message},status_code=exc.status)

    @app.exception_handler(HTTPException)
    async def http_error(request,exc): return JSONResponse({"ok":False,"error":str(exc.detail)},status_code=exc.status_code,headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request,exc): return JSONResponse({"ok":False,"error":"Некорректные данные запроса. Проверьте заполнение полей."},status_code=422)

    @app.exception_handler(sqlite3.Error)
    async def database_error(request,exc):
        log.exception("Database operation failed")
        return JSONResponse({"ok":False,"error":"Сервер не смог сохранить данные. Повторите отправку через 10 секунд."},status_code=503)

    @app.middleware("http")
    async def response_headers(request,call_next):
        response=await call_next(request)
        if request.url.path.startswith(("/api/","/admin")):
            response.headers["Cache-Control"]="no-store"
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Referrer-Policy"]="same-origin"
        return response

    def csrf(request):
        if "csrf" not in request.session: request.session["csrf"]=secrets.token_urlsafe(32)
        return request.session["csrf"]

    @app.get("/health")
    async def health():
        try:
            def check():
                with db.read() as cx: return cx.execute("SELECT 1").fetchone()[0]
            await run_in_threadpool(check)
            return {"ok":True,"version":VERSION,"database":"ready"}
        except sqlite3.Error:
            return JSONResponse({"ok":False,"database":"unavailable"},status_code=503)

    @app.get("/api/version")
    async def version(): return {"version":VERSION,"framework":"FastAPI","storage":"SQLite","realtime":"WebSocket"}

    @app.get("/admin",response_class=HTMLResponse)
    async def admin_login(request:Request):
        if request.session.get("admin"): return RedirectResponse("/admin/dashboard",303)
        return templates.TemplateResponse(request=request,name="admin/login.html",context={"csrf":csrf(request),"error":"","version":VERSION})

    @app.post("/admin",response_class=HTMLResponse)
    async def login(request:Request):
        form=await request.form()
        if not same_origin(request) or not hmac.compare_digest(str(form.get("csrf","")),str(request.session.get("csrf","!"))):
            return templates.TemplateResponse(request=request,name="admin/login.html",context={"csrf":csrf(request),"error":"Обновите страницу и повторите вход","version":VERSION},status_code=403)
        ip=request.client.host if request.client else "unknown"
        window,count=login_attempts.get(ip,(time.monotonic(),0))
        if time.monotonic()-window>900: window,count=time.monotonic(),0
        if count>=10:
            return templates.TemplateResponse(request=request,name="admin/login.html",context={"csrf":csrf(request),"error":"Слишком много попыток. Повторите вход через 15 минут.","version":VERSION},status_code=429)
        username=str(form.get("login",""))[:120].strip();password=str(form.get("password",""))
        def verify():
            with db.read() as cx: row=cx.execute("SELECT * FROM admins WHERE username=?",(username,)).fetchone()
            salt=row["salt"] if row else "00"*16
            digest=password_hash(password,salt)
            return row is not None and hmac.compare_digest(digest,row["password_hash"])
        if not await run_in_threadpool(verify):
            login_attempts[ip]=(window,count+1)
            if len(login_attempts)>1000:
                for key,(start,_) in list(login_attempts.items()):
                    if time.monotonic()-start>900: login_attempts.pop(key,None)
            return templates.TemplateResponse(request=request,name="admin/login.html",context={"csrf":csrf(request),"error":"Неверный логин или пароль","version":VERSION},status_code=401)
        login_attempts.pop(ip,None)
        request.session.clear();request.session.update({"admin":username,"csrf":secrets.token_urlsafe(32)})
        return RedirectResponse("/admin/dashboard",303)

    @app.post("/admin/logout")
    async def logout(request:Request,user=Depends(require_admin)):
        request.session.clear()
        return {"ok":True}

    pages={"dashboard":"Штаб экзамена","rooms":"Кабинеты и день экзамена","room-registry":"Реестр кабинетов","subjects":"Предметы и инструкции","events":"События и специальные действия","sounds":"Звуки и оповещения","appearance":"Настройки панели","journal":"Журнал событий","updates":"Обновление","template-editor":"Редактор бланка"}

    @app.get("/admin/{page}",response_class=HTMLResponse)
    async def admin_page(page:str,request:Request):
        if not request.session.get("admin"): return RedirectResponse("/admin",303)
        aliases={"fill":"rooms","stats":"dashboard","ui-tune":"appearance","sounds":"events"}
        if page in aliases: return RedirectResponse("/admin/"+aliases[page],303)
        if page not in pages: raise HTTPException(404,"Страница не найдена")
        header_ppe_code=await run_in_threadpool(db.header_ppe_code)
        return templates.TemplateResponse(request=request,name="admin/editor.html" if page=="template-editor" else "admin/app.html",context={"page":page,"page_title":pages[page],"pages":pages,"csrf":csrf(request),"username":request.session["admin"],"version":VERSION,"header_ppe_code":header_ppe_code})

    @app.get("/",response_class=HTMLResponse)
    async def viewer_page(request:Request):
        return templates.TemplateResponse(request=request,name="viewer.html",context={"version":VERSION})

    @app.get("/api/admin/bootstrap")
    async def bootstrap(request:Request,session_id:int|None=None,user=Depends(require_admin)):
        snapshot=await run_in_threadpool(db.snapshot,session_id)
        return {**snapshot,"presence":hub.presence(),"csrf":csrf(request),"username":user}

    @app.get("/api/viewer-data")
    async def viewer_data(room:str=""):
        data=await run_in_threadpool(db.viewer,room)
        if data["assigned"]: data["board_token"]=signer.dumps({"room":room,"session_id":data["session_id"],"board_epoch":data.get("board_epoch",0)})
        return {**data,"version":VERSION}

    def check_board(room,token,session_id):
        try: value=signer.loads(token,max_age=172800)
        except (BadSignature,SignatureExpired): raise DomainError("Обновляется подключение панели. Повторите отправку через 10 секунд.",401)
        if value.get("room")!=room or value.get("session_id")!=session_id: raise DomainError("Неверное назначение панели",403)
        return value

    async def submit(payload):
        room=str(payload.get("room","")).strip()
        try: sid=int(payload.get("session_id",0))
        except (TypeError,ValueError): raise DomainError("Не выбран день экзамена",422)
        claims=check_board(room,str(payload.get("board_token","")),sid)
        async with event_lock:
            await run_in_threadpool(db.verify_board_epoch,sid,claims.get("board_epoch",0))
            repeat=payload.get("repeat_notice",False)
            if not isinstance(repeat,bool): raise DomainError("Некорректный признак повтора",422)
            result=await run_in_threadpool(db.submit,room,str(payload.get("event_type",payload.get("request_type",""))),str(payload.get("message_id","")),sid,repeat)
            if not result["duplicate"]:
                hub.publish({"type":"event","event":result["event"],"request":result["request"]},roles={"admin"})
                hub.publish({"type":"board.state","event":result["event"],"request":result["request"],"message_id":payload.get("message_id")},roles={"board"},room=room)
        return result

    @app.post("/api/board/exam-time")
    async def board_exam_time(payload:dict=Body(...)):
        sid = payload.get("session_id")
        room = str(payload.get("room","")).strip()
        if type(sid) is not int:
            raise DomainError("Не выбран день экзамена", 422)
        claims = check_board(room, str(payload.get("board_token","")), sid)
        async with event_lock:
            result = await run_in_threadpool(db.exam_time, sid, room, claims.get("board_epoch",0),
                payload.get("subject_id"), payload.get("action"), payload.get("seq"), payload.get("start"))
            if result["event"]:
                hub.publish({"type":"event", "event":result["event"], "request":None}, roles={"admin"})
            hub.publish({"type":"exam.time", **result}, roles={"admin","board"}, room=room)
        return {"ok":True, **result}

    @app.post("/api/board/events")
    @app.post("/api/stats/event")
    @app.post("/api/requests/event")
    async def board_event(payload:dict=Body(...)):
        result=await submit(payload)
        return JSONResponse(result,status_code=200 if result["duplicate"] else 201)

    @app.post("/api/board/requests/cancel")
    async def cancel_board_request(payload:dict=Body(...)):
        room=str(payload.get("room","")).strip()
        try: sid=int(payload.get("session_id",0))
        except (TypeError,ValueError): raise DomainError("Не выбран день экзамена",422)
        claims=check_board(room,str(payload.get("board_token","")),sid)
        async with event_lock:
            await run_in_threadpool(db.verify_board_epoch,sid,claims.get("board_epoch",0))
            result=await run_in_threadpool(db.cancel_board_request,room,str(payload.get("request_id","")),str(payload.get("message_id","")),sid,payload.get("revision"))
            if not result["duplicate"]:
                hub.publish({"type":"event","event":result["event"],"request":result["request"]},roles={"admin"})
                hub.publish({"type":"board.state","event":result["event"],"request":result["request"],"message_id":payload.get("message_id")},roles={"board"},room=room)
        return JSONResponse(result,status_code=200 if result["duplicate"] else 201)

    async def changed(revision,scope):
        hub.publish({"type":"config.changed","revision":revision,"scope":scope})

    @app.post("/api/display-config")
    async def display_config(payload: dict = Body(...), user=Depends(require_admin)):
        config = await run_in_threadpool(db.set_display, payload.get("key"), payload.get("visible"))
        hub.publish({"type": "display.changed", "display": config}, roles={"admin", "board"})
        return {"ok": True, "display": config}

    register_updates(app, db, require_admin, changed)

    @app.get("/api/template")
    async def get_template():
        def read():
            with db.read() as cx: return {**db.get_setting(cx,"template",{}),"revision":db.get_setting(cx,"revision",1)}
        return await run_in_threadpool(read)

    @app.get("/api/template/defaults")
    async def get_template_defaults():
        return DEFAULT_TEMPLATE

    def validate_template(payload):
        fields=payload.get("fields")
        if not isinstance(fields,list) or len(fields)>200: raise DomainError("Шаблон должен содержать список областей",422)
        image=str(payload.get("image","main.png"))
        if Path(image).name!=image or not (STATIC_DIR/"img"/image).is_file(): raise DomainError("Изображение бланка не найдено",422)
        ids=set()
        for field in fields:
            if not isinstance(field,dict): raise DomainError("Некорректная область",422)
            ident=str(field.get("id","")).strip()
            if not ident or ident in ids or len(ident)>80: raise DomainError("ID областей должны быть заполнены и не повторяться",422)
            ids.add(ident)
            if field.get("type") not in {"grid","draw"}: raise DomainError("Неизвестный тип области",422)
            try:
                if any(not 0<=float(field.get(k,0))<=1 for k in ["x1","x2","y1","y2"]): raise ValueError()
                if float(field.get("x1",0))>float(field.get("x2",0)) or float(field.get("y1",0))>float(field.get("y2",0)): raise ValueError()
                if field["type"]=="grid" and not 1<=int(field.get("cols",1))<=80: raise ValueError()
            except (ValueError,TypeError): raise DomainError("Некорректный размер области или число клеток",422)
        return payload

    @app.post("/api/template")
    async def save_template(payload:dict=Body(...),user=Depends(require_admin)):
        expected=payload.pop("expected_revision",payload.pop("revision",None))
        revision=await run_in_threadpool(db.save_config,"template",validate_template(payload),expected)
        await changed(revision,"template")
        return {"ok":True,"revision":revision}

    @app.get("/api/data")
    async def get_data(user=Depends(require_admin)):
        s=await run_in_threadpool(db.snapshot)
        return {"values":s["session"]["values"],"meta":s["session"]["meta"]}

    @app.get("/api/room-registry")
    async def room_registry(user=Depends(require_admin)):
        return {"ok":True,"items":await run_in_threadpool(db.room_registry)}

    @app.post("/api/room-registry")
    async def save_room_registry(payload:dict=Body(...),user=Depends(require_admin)):
        revision=await run_in_threadpool(db.save_room_registry,payload.get("items",[]),payload.get("expected_revision"),user)
        await changed(revision,"room-registry")
        return {"ok":True,"revision":revision,"items":await run_in_threadpool(db.room_registry)}

    @app.post("/api/rooms")
    async def save_rooms(payload:dict=Body(...),user=Depends(require_admin)):
        items=payload.get("items")
        if not isinstance(items,list) or not isinstance(payload.get("meta",{}),dict) or not isinstance(payload.get("values",{}),dict): raise DomainError("Некорректные данные кабинетов",422)
        revision=await run_in_threadpool(db.save_rooms,items,payload.get("meta"),payload.get("values"),payload.get("session_id"),payload.get("expected_revision"))
        await changed(revision,"rooms")
        return {"ok":True,"revision":revision}

    @app.get("/api/room-subjects")
    async def get_rooms(user=Depends(require_admin)):
        s=await run_in_threadpool(db.snapshot)
        return {"ok":True,"items":[{"room":r["number"],"subject_id":r["subject_id"]} for r in s["rooms"]]}

    @app.get("/api/subjects")
    async def get_subjects(user=Depends(require_admin)): return {"ok":True,"items":await run_in_threadpool(db.subjects)}

    @app.get("/api/subject-presets")
    async def get_subject_presets(user=Depends(require_admin)):
        from .catalog import BUILTIN
        return {"ok":True,**BUILTIN}

    @app.post("/api/subject-presets/preview")
    async def preview_subject_preset(payload:dict=Body(...),user=Depends(require_admin)):
        return await run_in_threadpool(db.preview_preset,payload.get("preset",{}),payload.get("reset_defaults") is True)

    @app.post("/api/subjects")
    async def save_subjects(payload:dict=Body(...),user=Depends(require_admin)):
        if not isinstance(payload.get("items"),list): raise DomainError("Нужен список предметов",422)
        revision=await run_in_threadpool(db.save_subjects,payload["items"],payload.get("expected_revision"))
        await changed(revision,"subjects")
        return {"ok":True,"revision":revision,"items":await run_in_threadpool(db.subjects)}

    @app.post("/api/event-types")
    async def save_event_type(payload:dict=Body(...),user=Depends(require_admin)):
        revision=await run_in_threadpool(db.save_event_type,payload,payload.get("expected_revision"))
        await changed(revision,"events")
        return {"ok":True,"revision":revision}

    @app.post("/api/event-settings")
    async def save_event_settings(payload:dict=Body(...),user=Depends(require_admin)):
        revision=await run_in_threadpool(db.save_event_settings,payload.get("items"),payload.get("notifications"),payload.get("expected_revision"))
        await changed(revision,"events")
        return {"ok":True,"revision":revision}

    @app.get("/api/ui-config")
    async def get_ui(user=Depends(require_admin)):
        s=await run_in_threadpool(db.snapshot)
        return {"ok":True,"config":s["ui"]}

    @app.post("/api/ui-config")
    async def save_ui(payload:dict=Body(...),user=Depends(require_admin)):
        cfg={}
        for key,default in UI_DEFAULTS.items():
            value=str(payload.get(key,default))
            if not re.fullmatch(r"\d+(?:\.\d+)?px",value) or not 1<=float(value[:-2])<=2000: raise DomainError("Размеры задаются положительным числом пикселей",422)
            cfg[key]=value
        revision=await run_in_threadpool(db.save_config,"ui",cfg,payload.get("expected_revision"))
        await changed(revision,"ui")
        return {"ok":True,"revision":revision,"config":cfg}

    @app.post("/api/ui-config/reset")
    async def reset_ui(user=Depends(require_admin)):
        revision=await run_in_threadpool(db.save_config,"ui",UI_DEFAULTS)
        await changed(revision,"ui")
        return {"ok":True,"config":UI_DEFAULTS}

    @app.post("/api/notification-settings")
    async def notification_settings(payload:dict=Body(...),user=Depends(require_admin)):
        try: hold=float(payload.get("hold_seconds",5));volume=float(payload.get("default_volume",.7))
        except (ValueError,TypeError): raise DomainError("Некорректные настройки",422)
        if not 3<=hold<=15 or not 0<=volume<=1: raise DomainError("Удержание: от 3 до 15 секунд; громкость: от 0 до 100%",422)
        def save():
            with db.write() as cx:
                db.check_revision(cx,payload.get("expected_revision"))
                if not isinstance(payload.get("items",[]),list) or any(not isinstance(x,dict) for x in payload.get("items",[])): raise DomainError("Некорректный список звуков",422)
                for item in payload.get("items",[]):
                    code=str(item.get("code",""));sound=str(item.get("sound_file","") or "")
                    try: gain=float(item.get("volume",.7))
                    except (ValueError,TypeError): raise DomainError("Некорректная громкость события",422)
                    if not 0<=gain<=1 or not cx.execute("SELECT 1 FROM event_types WHERE code=?",(code,)).fetchone(): raise DomainError("Некорректная настройка события",422)
                    if sound and sound!="@tone" and not cx.execute("SELECT 1 FROM media WHERE category='sounds' AND name=?",(sound,)).fetchone(): raise DomainError("Звуковой файл отсутствует",422)
                    cx.execute("UPDATE event_types SET sound_file=?,volume=? WHERE code=?",(sound,gain,code))
                db.set_setting(cx,"notifications",{"hold_seconds":hold,"default_volume":volume})
                return db.bump(cx)
        revision=await run_in_threadpool(save)
        await changed(revision,"notifications")
        return {"ok":True,"revision":revision}

    @app.post("/api/admin/exam-time/reset")
    async def reset_exam_time(payload:dict=Body(...), user=Depends(require_admin)):
        async with event_lock:
            result = await run_in_threadpool(db.exam_time, payload.get("session_id"), payload.get("room"),
                payload.get("board_epoch"), payload.get("subject_id"), "reset", payload.get("seq"), reset_by=user)
            hub.publish({"type":"exam.time", **result}, roles={"admin","board"}, room=result["room"])
        return {"ok":True, **result}

    @app.post("/api/admin/hq-mark")
    async def hq_mark(payload:dict=Body(...),user=Depends(require_admin)):
        async with event_lock:
            item = await run_in_threadpool(db.set_hq_mark, payload.get("session_id"), payload.get("room"),
                                           payload.get("code"), payload.get("checked"), payload.get("revision"))
            hub.publish({"type":"hq.mark","item":item},roles={"admin"})
        return {"ok":True,"item":item}

    @app.post("/api/requests/update")
    async def update_request(payload:dict=Body(...),user=Depends(require_admin)):
        item=await run_in_threadpool(db.update_request,str(payload.get("id","")),str(payload.get("state","")),user,payload.get("revision"))
        hub.publish({"type":"request.updated","request":item},roles={"admin","board"},room=item["room"])
        return {"ok":True,"item":item}

    @app.get("/api/events")
    async def event_history(after:int=0,session_id:int|None=None,limit:int=500,user=Depends(require_admin)):
        items=await run_in_threadpool(db.events_after,max(0,after),session_id,min(1000,max(1,limit)))
        return {"ok":True,"items":items,"next_cursor":items[-1]["id"] if items else after,"has_more":len(items)==min(1000,max(1,limit))}

    @app.get("/api/audit/{request_id}")
    async def audit(request_id:str,user=Depends(require_admin)):
        def read():
            with db.read() as cx: return [dict(r) for r in cx.execute("SELECT * FROM audit WHERE request_id=? ORDER BY id",(request_id,))]
        return {"ok":True,"items":await run_in_threadpool(read)}

    @app.post("/api/events/{event_id}/seen")
    async def seen_event(event_id:int,user=Depends(require_admin)):
        def mark():
            with db.write() as cx:
                if not cx.execute("SELECT 1 FROM events WHERE id=?",(event_id,)).fetchone(): raise DomainError("Событие не найдено",404)
                cx.execute("INSERT OR IGNORE INTO event_ack VALUES(?,?,?)",(event_id,user,now()))
        await run_in_threadpool(mark)
        hub.publish({"type":"event.seen","event_id":event_id},roles={"admin"})
        return {"ok":True}

    def activation_requested(payload):
        # Older clients did not send this option. Never switch panels implicitly.
        activate=payload.get("activate",False)
        if not isinstance(activate,bool):
            raise DomainError("Укажите, нужно ли сделать новый день активным.",422)
        return activate

    @app.post("/api/sessions")
    async def new_session(payload:dict=Body(...),user=Depends(require_admin)):
        activate=activation_requested(payload)
        clone=payload.get("clone",False)
        if not isinstance(clone,bool):
            raise DomainError("Укажите, нужно ли копировать данные текущего дня.",422)
        async with event_lock:
            result=await run_in_threadpool(
                db.create_session,str(payload.get("name",""))[:120],str(payload.get("exam_date","")),
                clone,activate=activate)
            await changed(result["revision"],"session" if activate else "sessions")
        return {"ok":True,**result}

    @app.post("/api/sessions/{session_id}/activate")
    async def activate_session(session_id:int,user=Depends(require_admin)):
        revision=await run_in_threadpool(db.activate_session,session_id)
        await changed(revision,"session")
        return {"ok":True}

    async def read_pdf_uploads(files):
        try:
            if not 1<=len(files)<=MAX_FILES: raise DomainError(f"Выберите от 1 до {MAX_FILES} PDF-файлов",422)
            async with import_lock:
                with tempfile.TemporaryDirectory(prefix="ppe-pdf-") as temporary:
                    manifest=[];total=0
                    for index,upload in enumerate(files):
                        name=str(upload.filename or "").replace("\\","/").split("/")[-1].strip()[:180]
                        if not name.lower().endswith(".pdf"): raise DomainError("Выберите файлы в формате PDF",422)
                        path=Path(temporary)/f"source-{index}.pdf"
                        size=0
                        with path.open("wb") as target:
                            while chunk:=await upload.read(1024*1024):
                                size+=len(chunk);total+=len(chunk)
                                if size>MAX_PDF_BYTES or total>MAX_BATCH_BYTES:
                                    raise DomainError("PDF: до 60 МБ на файл и до 200 МБ за одну загрузку",413)
                                target.write(chunk)
                        manifest.append({"path":str(path),"filename":name})
                    return await run_in_threadpool(parse_files,manifest)
        finally:
            for upload in files: await upload.close()

    async def import_preview_response(packets,user,session_id=None,selected_ppe=None):
        snapshot=await run_in_threadpool(db.snapshot,session_id)
        if session_id is None: snapshot=new_day_snapshot(snapshot)
        plan=await run_in_threadpool(build_plan,snapshot,packets,selected_ppe)
        target={"kind":"new-session"} if session_id is None else {"session_id":session_id}
        token=import_signer.dumps({**target,"username":user,"revision":snapshot["revision"],"packets":packets,"ppe_code":plan["meta"]["ppe_code"]})
        return {"ok":True,**({"new_session":True} if session_id is None else target),"revision":snapshot["revision"],"token":token,**plan}

    @app.post("/api/sessions/import/preview")
    async def preview_new_day(files:list[UploadFile]=File(...),user=Depends(require_admin)):
        return await import_preview_response(await read_pdf_uploads(files),user)

    @app.post("/api/sessions/import/review")
    async def review_import_ppe(payload:dict=Body(...),user=Depends(require_admin)):
        token=payload.get("token","")
        if not isinstance(token,str) or len(token)>12*1024*1024: raise DomainError("Некорректный предпросмотр",422)
        try: preview=import_signer.loads(token,max_age=1800)
        except (BadSignature,SignatureExpired): raise DomainError("Предпросмотр устарел. Загрузите PDF заново.",409)
        if preview.get("username")!=user: raise DomainError("Этот предпросмотр относится к другому администратору",403)
        if preview.get("kind")=="new-session": sid=None
        elif isinstance(preview.get("session_id"),int): sid=preview["session_id"]
        else: raise DomainError("Некорректный предпросмотр",422)
        return await import_preview_response(preview["packets"],user,sid,str(payload.get("ppe_code", "")))

    @app.post("/api/sessions/import/create")
    async def create_new_day_from_pdf(payload:dict=Body(...),user=Depends(require_admin)):
        token=payload.get("token","")
        if not isinstance(token,str) or len(token)>12*1024*1024: raise DomainError("Некорректный предпросмотр",422)
        try: preview=import_signer.loads(token,max_age=1800)
        except (BadSignature,SignatureExpired): raise DomainError("Предпросмотр устарел. Загрузите PDF заново.",409)
        if preview.get("kind")!="new-session" or preview.get("username")!=user:
            raise DomainError("Этот предпросмотр не предназначен для создания нового дня",403)
        activate=activation_requested(payload)
        async with event_lock:
            result=await run_in_threadpool(db.create_imported_session,str(payload.get("name", ""))[:120],str(payload.get("exam_date", "")),preview["packets"],payload.get("decisions",{}),preview["revision"],user,preview.get("ppe_code"),activate=activate)
            await changed(result["revision"],"session" if activate else "sessions")
        return {"ok":True,**result}

    @app.post("/api/sessions/{session_id}/import/preview")
    async def preview_day_import(session_id:int,files:list[UploadFile]=File(...),user=Depends(require_admin)):
        return await import_preview_response(await read_pdf_uploads(files),user,session_id)

    @app.get("/api/sessions/{session_id}/import/drafts/preview")
    async def preview_import_drafts(session_id:int,user=Depends(require_admin)):
        snapshot=await run_in_threadpool(db.snapshot,session_id)
        packets=draft_packets(snapshot)
        if not packets: raise DomainError("Все данные импорта уже уточнены",404)
        return await import_preview_response(packets,user,session_id)

    @app.post("/api/sessions/{session_id}/import/apply")
    async def apply_day_import(session_id:int,payload:dict=Body(...),user=Depends(require_admin)):
        token=payload.get("token","")
        if not isinstance(token,str) or len(token)>12*1024*1024: raise DomainError("Некорректный предпросмотр",422)
        try: preview=import_signer.loads(token,max_age=1800)
        except (BadSignature,SignatureExpired): raise DomainError("Предпросмотр устарел. Загрузите PDF заново.",409)
        if preview.get("session_id")!=session_id or preview.get("username")!=user:
            raise DomainError("Этот предпросмотр относится к другому дню или администратору",403)
        async with event_lock:
            result=await run_in_threadpool(db.apply_day_import,session_id,preview["packets"],payload.get("decisions",{}),preview["revision"],user,preview.get("ppe_code"),payload.get("confirm_ppe_change",False))
            await changed(result["revision"],"day.imported")
        return {"ok":True,**result}

    @app.post("/api/sessions/{session_id}/{action}")
    async def day_action(session_id:int,action:str,payload:dict=Body(...),user=Depends(require_admin)):
        if action not in {"clear","delete"}: raise DomainError("Неизвестное действие с днём",404)
        if payload.get("confirm") is not True or not isinstance(payload.get("expected_revision"),int):
            raise DomainError("Подтвердите действие с выбранным днём",422)
        async with event_lock:
            result=await run_in_threadpool(db.session_action,session_id,action,payload["expected_revision"],user)
            hub.publish({"type":"session.changed","session_id":session_id,"action":action,"active_session_id":result["active_session_id"],"revision":result["revision"]},roles={"admin"})
            await changed(result["revision"],"day."+action)
        return {"ok":True,**result}

    @app.get("/api/media")
    async def media_list(user=Depends(require_admin)): return {"ok":True,"files":await run_in_threadpool(db.media_list)}

    @app.get("/api/instructions")
    async def instructions(user=Depends(require_admin)): return {"ok":True,"files":[x for x in await run_in_threadpool(db.media_list) if x["category"]=="instructions"]}

    def filename_safe(value):
        name=unicodedata.normalize("NFC",value.replace("\\","/").rsplit("/",1)[-1]).strip()
        if not name or len(name)>220 or name.startswith(".") or any(ord(c)<32 or c in '<>:"|?*' for c in name): raise DomainError("Недопустимое имя файла",422)
        if Path(name).suffix.lower() not in AUDIO_EXTENSIONS: raise DomainError("Допустимы MP3, WAV, OGG, M4A, AAC, FLAC",422)
        return name

    @app.post("/api/media/instructions/zip")
    async def upload_instruction_zip(file:UploadFile=File(...),expected_revision:int|None=Form(None),replace_existing:bool=Form(False),user=Depends(require_admin)):
        if Path(file.filename or "").suffix.lower()!=".zip":
            await file.close()
            raise DomainError("Выберите ZIP-архив",422)
        uploads=storage/"media"/".uploads"
        uploads.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(prefix="instructions-",dir=uploads) as temporary:
                folder=Path(temporary);archive=folder/"upload.zip";size=0
                with archive.open("wb") as output:
                    while chunk:=await file.read(1024*1024):
                        size+=len(chunk)
                        if size>MAX_ZIP_BYTES: raise DomainError("ZIP больше 512 МБ",413)
                        await run_in_threadpool(output.write,chunk)
                if not size: raise DomainError("ZIP-архив пуст",422)
                result=await run_in_threadpool(import_instruction_zip,archive,folder,db,expected_revision,replace_existing)
        finally:
            await file.close()
        await changed(result["revision"],"media")
        return {"ok":True,**result,"files":await run_in_threadpool(db.media_list)}

    @app.post("/api/media/{category}")
    async def upload_media(category:str,file:UploadFile=File(...),expected_revision:int|None=Form(None),user=Depends(require_admin)):
        if category not in {"instructions","sounds"}: raise DomainError("Неизвестный раздел файлов",404)
        name=filename_safe(file.filename or "")
        folder=storage/"media"/category
        objects=folder/"objects"
        objects.mkdir(exist_ok=True)
        temporary=folder/(".upload-"+uuid.uuid4().hex)
        size=0;sha=hashlib.sha256()
        try:
            with temporary.open("wb") as f:
                while chunk:=await file.read(1024*1024):
                    size+=len(chunk)
                    if size>MAX_AUDIO_BYTES: raise DomainError("Файл больше 256 МБ",413)
                    sha.update(chunk)
                    await run_in_threadpool(f.write,chunk)
            if not size: raise DomainError("Пустой файл",422)
            def commit():
                # One process owns media publication; DB and file revision are published together.
                with db.write() as cx:
                    db.check_revision(cx,expected_revision)
                    if category == 'instructions':
                        from .instruction_names import release_manual
                        release_manual(db, cx, {name})
                    os.replace(temporary,objects/(sha.hexdigest()+Path(name).suffix.lower()))
                    cx.execute("INSERT INTO media VALUES(?,?,?,?,?) ON CONFLICT(category,name) DO UPDATE SET sha256=excluded.sha256,size=excluded.size,mime=excluded.mime",(category,name,sha.hexdigest(),size,mimetypes.guess_type(name)[0] or "application/octet-stream"))
                    return db.bump(cx)
            revision=await run_in_threadpool(commit)
        finally:
            temporary.unlink(missing_ok=True)
            await file.close()
        await changed(revision,"media")
        return {"ok":True,"revision":revision,"files":await run_in_threadpool(db.media_list)}

    @app.post("/api/media/{category}/delete")
    async def delete_media(category:str,payload:dict=Body(...),user=Depends(require_admin)):
        if category not in {"instructions","sounds"}: raise DomainError("Раздел не найден",404)
        name=filename_safe(str(payload.get("name","")))
        def delete():
            with db.write() as cx:
                if category=="instructions" and cx.execute("SELECT 1 FROM subjects WHERE audio_file=?",(name,)).fetchone(): raise DomainError("Файл используется предметом. Сначала измените назначение.",409)
                if category=="sounds" and cx.execute("SELECT 1 FROM event_types WHERE sound_file=?",(name,)).fetchone(): raise DomainError("Звук назначен событию. Сначала измените настройку события.",409)
                (storage/"media"/category/name).unlink(missing_ok=True)
                cx.execute("DELETE FROM media WHERE category=? AND name=?",(category,name))
                return db.bump(cx)
        revision=await run_in_threadpool(delete)
        await changed(revision,"media")
        return {"ok":True}

    @app.get("/media/{category}/{filename}")
    async def serve_media(category:str,filename:str,v:str=""):
        if category not in {"instructions","sounds"} or Path(filename).name!=filename: raise HTTPException(404,"Файл не найден")
        def read():
            with db.read() as cx:
                row=cx.execute("SELECT * FROM media WHERE category=? AND name=?",(category,filename)).fetchone()
                return dict(row) if row else None
        info=await run_in_threadpool(read)
        path=storage/"media"/category/filename
        if info:
            immutable=storage/"media"/category/"objects"/(info["sha256"]+Path(filename).suffix.lower())
            if immutable.is_file(): path=immutable
        if not info or not path.is_file(): raise HTTPException(404,"Аудиофайл не найден")
        if v and v!=info["sha256"]: raise HTTPException(410,"Версия файла изменилась. Обновляется инструкция.")
        return FileResponse(path,media_type=info["mime"],headers={"ETag":'"'+info["sha256"]+'"',"Cache-Control":"public,max-age=31536000,immutable" if v else "no-cache"})

    @app.get("/instructions/{filename}")
    async def old_instruction(filename:str): return await serve_media("instructions",filename)

    @app.get("/api/panel-links")
    async def links(request:Request,session_id:int|None=None,user=Depends(require_admin)):
        snapshot=await run_in_threadpool(db.snapshot,session_id)
        rooms=snapshot["rooms"] if session_id is not None else snapshot["room_registry"]
        if not rooms: raise DomainError("Добавьте кабинеты в реестр кабинетов перед выгрузкой ярлыков.",409)
        ppe_code=str((snapshot["session"]["meta"].get("ppe_code") if session_id is not None else snapshot["header_ppe_code"]) or "").strip()
        if not ppe_code: raise DomainError("Укажите код ППЭ в параметрах экзамена перед выгрузкой ярлыков.",409)
        root=str(request.base_url).rstrip("/")
        out=io.BytesIO()
        with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:
            for r in rooms:
                room=r["number"];url=root+"/?room="+quote(room,safe="")
                label=re.sub(r'[<>:"/\\|?*\x00-\x1f]',"_",ppe_code+"-"+room).strip(". ")
                z.writestr(f"{label}.desktop","[Desktop Entry]\nType=Link\nName="+label+"\nURL="+url+"\nIcon=text-html\n")
        return Response(out.getvalue(),media_type="application/zip",headers={"Content-Disposition":"attachment; filename=panel_links.zip"})

    @app.get("/api/backup")
    async def backup(user=Depends(require_admin)):
        def make():
            folder=Path(tempfile.mkdtemp(prefix="ppe-backup-"))
            db.backup_to(folder/"ppe.sqlite3")
            path=folder/"ppe_backup.zip"
            with zipfile.ZipFile(path,"w",zipfile.ZIP_DEFLATED) as z:
                z.write(folder/"ppe.sqlite3","data/ppe.sqlite3")
                for f in (storage/"media").rglob("*"):
                    if f.is_file() and not f.name.startswith("."): z.write(f,"data/"+f.relative_to(storage).as_posix())
                z.writestr("RESTORE.txt","Остановите приложение. Сохраните текущую папку data отдельно. Распакуйте data из этой копии в папку проекта. Сохраните свой .env. Запустите приложение. В копии есть БД и аудиофайлы; .env и ключ подписи в неё не включены.\n")
            return folder,path
        folder,path=await run_in_threadpool(make)
        return FileResponse(path,filename="ppe_backup_"+now()[:10]+".zip",media_type="application/zip",background=BackgroundTask(shutil.rmtree,folder,ignore_errors=True))

    async def pump(ws,queue):
        while True: await ws.send_json(await queue.get())

    @app.websocket("/ws/watch")
    async def watch_socket(ws:WebSocket):
        if not same_origin(ws):
            await ws.close(code=4403);return
        await ws.accept()
        queue=hub.add(ws,"watch")
        sender=None
        try:
            await ws.send_json({"type":"watch.connected","server_time":now()})
            sender=asyncio.create_task(pump(ws,queue))
            while True:
                data=await asyncio.wait_for(ws.receive_json(),timeout=50)
                if data.get("type")=="ping": queue.put_nowait({"type":"pong","server_time":now()})
        except (WebSocketDisconnect,asyncio.TimeoutError,RuntimeError,ValueError): pass
        finally:
            hub.remove(ws)
            if sender:
                sender.cancel()
                with suppress(asyncio.CancelledError,Exception): await sender

    @app.websocket("/ws/admin")
    async def admin_socket(ws:WebSocket):
        if not same_origin(ws) or not ws.session.get("admin"):
            await ws.close(code=4401);return
        await ws.accept()
        queue=hub.add(ws,"admin")
        sender=None;started=time.monotonic()
        try:
            snapshot=await run_in_threadpool(db.snapshot)
            await ws.send_json({"type":"snapshot","data":{**snapshot,"presence":hub.presence()}})
            sender=asyncio.create_task(pump(ws,queue))
            while True:
                data=await asyncio.wait_for(ws.receive_json(),timeout=50)
                if time.monotonic()-started>43200: await ws.close(code=4401);break
                if data.get("type")=="ping": queue.put_nowait({"type":"pong","server_time":now(),"presence":hub.presence()})
        except (WebSocketDisconnect,asyncio.TimeoutError,RuntimeError,ValueError): pass
        finally:
            hub.remove(ws)
            if sender:
                sender.cancel()
                with suppress(asyncio.CancelledError,Exception): await sender

    @app.websocket("/ws/board")
    async def board_socket(ws:WebSocket):
        room=str(ws.query_params.get("room","")).strip()
        try:
            sid=int(ws.query_params.get("session_id","0"))
            claims=check_board(room,ws.query_params.get("token",""),sid)
            await run_in_threadpool(db.verify_board_epoch,sid,claims.get("board_epoch",0))
            initial=await run_in_threadpool(db.viewer,room)
            if not same_origin(ws) or not initial["assigned"] or initial["session_id"]!=sid or initial.get("board_epoch",0)!=claims.get("board_epoch",0): raise DomainError("Панель не назначена",403)
        except (DomainError,ValueError):
            await ws.close(code=4403);return
        await ws.accept()
        queue=hub.add(ws,"board",room)
        sender=None
        try:
            await ws.send_json({"type":"board.connected","server_time":now()})
            hub.publish({"type":"presence","presence":hub.presence()},roles={"admin"})
            sender=asyncio.create_task(pump(ws,queue))
            while True:
                data=await asyncio.wait_for(ws.receive_json(),timeout=50)
                if data.get("type")=="ping":
                    status=data.get("audio_state","unknown")
                    if status not in {"ready","loading","error","missing","none","unknown"}: status="unknown"
                    hub.boards[ws].update({"last_seen":now(),"audio_state":status,"audio_name":str(data.get("audio_name",""))[:240],"audio_version":str(data.get("audio_version",""))[:64],"audio_details":str(data.get("audio_details",""))[:300]})
                    queue.put_nowait({"type":"pong","server_time":now()})
                    hub.publish({"type":"presence","presence":hub.presence()},roles={"admin"})
                elif data.get("type")=="submit":
                    try:
                        result=await submit({**data,"room":room,"session_id":sid,"board_token":ws.query_params.get("token","")})
                        queue.put_nowait({"type":"ack","message_id":data.get("message_id"),**result})
                    except DomainError as exc: queue.put_nowait({"type":"ack","ok":False,"message_id":data.get("message_id"),"error":exc.message})
        except (WebSocketDisconnect,asyncio.TimeoutError,RuntimeError,ValueError): pass
        finally:
            hub.remove(ws)
            hub.publish({"type":"presence","presence":hub.presence()},roles={"admin"})
            if sender:
                sender.cancel()
                with suppress(asyncio.CancelledError,Exception): await sender

    app.mount("/static",StaticFiles(directory=STATIC_DIR),name="static")
    return app
