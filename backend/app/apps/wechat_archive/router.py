"""Read-only single-account archive. Only link metadata lives in Portal's data dir."""
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import AVAILABLE_SERVICE_STATUSES, DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, get_current_identity, require_service_access
from ...models import Service
from ...security import hash_password, verify_password

SLUG = "wechat-archive"
ROOT = Path(os.getenv("WX_ARCHIVE_DIR") or DATA_DIR / "wx_archive").resolve()
LINKS = DATA_DIR / "wx_links.sqlite"
HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
           "Referrer-Policy": "no-referrer"}


def private(response: Response):
    response.headers.update(HEADERS)


router = APIRouter(dependencies=[Depends(private)])
api = APIRouter(prefix="/api/wechat", dependencies=[Depends(require_service_access(SLUG))])


def render_page(service, identity):
    return HTMLResponse(Path(__file__).with_name("index.html").read_text("utf8"), headers=HEADERS)


def missing():
    raise HTTPException(404, "Not Found")


@contextmanager
def archive():
    try:
        with closing(sqlite3.connect((ROOT / "archive.db").as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            yield db
    except sqlite3.Error as error:
        raise HTTPException(503, "归档未挂载或数据库格式不兼容") from error


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def signature(row):
    return digest(json.dumps(dict(row), sort_keys=True))


def message(row, anonymous=False):
    data = {k: row[k] or "" for k in ("content", "sender_name", "quote_sender", "quote_content",
                                       "msg_type", "media_type", "media_status")}
    data.update(id=row["id"], sort_seq=row["sort_seq"], create_time=row["create_time"],
                is_self=bool(row["is_self"]),
                duration_s=row["duration_s"] or 0, thumb=bool(row["thumb_relpath"]))
    if not row["media_relpath"] or data["media_status"] not in ("", "ok"):
        data["media_type"] = ""
    try:
        card = json.loads(row["extra_json"] or "{}")
        if isinstance(card, dict):
            for k in ("title", "des", "url", "source"):
                data[k] = str(card.get(k) or "")
    except ValueError:
        pass
    if anonymous:
        data.update(sender_name="聊天成员", quote_sender="",
                    quote_content="", is_self=False)
    return data


@api.get("/chats")
def chats():
    with archive() as db:
        return [dict(r) for r in db.execute("""
            SELECT chat_id,name,chat_type,message_count,first_time,last_time,
              (SELECT substr(coalesce(nullif(content,''),'['||msg_type||']'),1,90)
               FROM messages m WHERE m.chat_id=c.chat_id
               ORDER BY create_time DESC,sort_seq DESC,id DESC LIMIT 1) preview
            FROM chats c ORDER BY last_time DESC
        """)]


@api.get("/messages")
def messages(chat: str, cursor: int = 0, forward: bool = False, start: int = 0,
             end: int = 32503680000, q: str = Query("", max_length=200),
             sender: str = "", kind: str = "", limit: int = Query(80, ge=1, le=500)):
    where = ["chat_id=?", "create_time>=?", "create_time<?"]
    args = [chat, start, end]
    order, op = ("ASC", ">") if forward else ("DESC", "<")
    with archive() as db:
        if cursor:
            key = db.execute("SELECT create_time,sort_seq,id FROM messages WHERE id=? AND chat_id=?",
                             (cursor, chat)).fetchone()
            if not key:
                missing()
            where.append(f"(create_time,sort_seq,id){op}(?,?,?)")
            args.extend(key)
        if sender:
            where.append("instr(sender_name,?)>0")
            args.append(sender)
        if kind:
            where.append("(media_type=? OR msg_type=?)")
            args.extend([kind, kind])
        if q:
            tokenizer = db.execute("SELECT value FROM meta WHERE key='fts_tokenizer'").fetchone()
            if len(q) >= 3 and tokenizer and tokenizer[0] == "trigram" and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='messages_fts'").fetchone():
                where.append("id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?)")
                args.append('"' + q.replace('"', '""') + '"')
            else:
                where.append("(" + " OR ".join(f"instr(lower({k}),lower(?))>0"
                             for k in ("content", "sender_name", "quote_content")) + ")")
                args.extend([q]*3)
        rows = db.execute(f"""SELECT * FROM messages WHERE {' AND '.join(where)}
            ORDER BY create_time {order},sort_seq {order},id {order} LIMIT ?""", [*args, limit])
        return [dict(message(r), revision=signature(r)) for r in rows]


def file(row, thumb):
    rel = (row["thumb_relpath" if thumb else "media_relpath"] or "").replace(chr(92), "/")
    if rel and not rel.startswith("media/"):
        rel = "media/" + rel
    path = (ROOT / rel).resolve()
    if not path.is_relative_to(ROOT / "media") or not path.is_file():
        missing()
    if path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp4", ".wav", ".mp3", ".m4a", ".mov"):
        missing()
    return FileResponse(path, headers={**HEADERS, "Content-Security-Policy": "default-src 'none'; sandbox"})


@api.get("/media/{mid}")
def media(mid: int, thumb: bool = False, revision: str = ""):
    with archive() as db:
        row = db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
        if not row or (revision and signature(row) != revision):
            missing()
        return file(row, thumb)


@contextmanager
def links():
    with closing(sqlite3.connect(LINKS)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("""CREATE TABLE IF NOT EXISTS links(
            key TEXT PRIMARY KEY, owner TEXT, created INTEGER, expires INTEGER, remaining INTEGER,
            password TEXT, anonymous INTEGER, total INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS refs(
            key TEXT REFERENCES links ON DELETE CASCADE, pos INTEGER, mid INTEGER, sig TEXT,
            PRIMARY KEY(key,pos), UNIQUE(key,mid))""")
        db.execute("""CREATE TABLE IF NOT EXISTS visits(
            ticket TEXT PRIMARY KEY, key TEXT REFERENCES links ON DELETE CASCADE, until INTEGER)""")
        yield db


def owner(identity):
    return "u"+str(identity.user.id) if identity.user else "g"+digest(identity.guest_token or "")


class Selection(BaseModel):
    chat: str
    ids: list[int] = Field(min_length=1, max_length=5000)
    revisions: list[str] = Field(min_length=1, max_length=5000)
    password: str = Field("", max_length=128)
    hours: int = Field(168, ge=0, le=87600)
    views: int = Field(0, ge=0)
    anonymous: bool = False


@api.post("/links")
def create(body: Selection, identity: CurrentIdentity = Depends(get_current_identity)):
    token = secrets.token_urlsafe(32)
    key, now = digest(token), int(time.time())
    with archive() as db:
        refs = [(r["id"], signature(r)) for r in db.execute("""
            SELECT * FROM messages WHERE chat_id=? AND id IN (SELECT value FROM json_each(?))
            ORDER BY create_time,sort_seq,id""", (body.chat, json.dumps(body.ids)))]
    if (len(refs) != len(body.ids) or len(body.ids) != len(body.revisions)
            or dict(refs) != dict(zip(body.ids, body.revisions))):
        missing()
    with links() as db:
        db.execute("INSERT INTO links VALUES (?,?,?,?,?,?,?,?)",
                   (key, owner(identity), now, now+body.hours*3600 if body.hours else 0,
                    body.views or -1, hash_password(body.password) if body.password else "",
                    body.anonymous, len(refs)))
        db.executemany("INSERT INTO refs VALUES (?,?,?,?)",
                       ((key, i, mid, sig) for i, (mid, sig) in enumerate(refs)))
    return {"path": "/wx-share/"+token}


@api.get("/links")
def listing(identity: CurrentIdentity = Depends(get_current_identity)):
    with links() as db:
        return [dict(r) for r in db.execute("""SELECT key,created,expires,remaining,total FROM links
            WHERE owner=? OR ? ORDER BY created DESC""", (owner(identity), identity.is_admin))]


@api.delete("/links/{key}")
def revoke(key: str, identity: CurrentIdentity = Depends(get_current_identity)):
    with links() as db:
        db.execute("DELETE FROM links WHERE key=? AND (owner=? OR ?)", (key, owner(identity), identity.is_admin))
    return {"ok": True}


def active(db: Session = Depends(get_db)):
    svc = db.query(Service).filter_by(slug=SLUG).first()
    if not svc or svc.status not in AVAILABLE_SERVICE_STATUSES:
        missing()


public = APIRouter(dependencies=[Depends(active)])


def check(db, token, request=None):
    key, now = digest(token), int(time.time())
    link = db.execute("SELECT * FROM links WHERE key=? AND (expires=0 OR expires>?)", (key, now)).fetchone()
    if not link:
        missing()
    if request and not db.execute("SELECT 1 FROM visits WHERE key=? AND ticket=? AND until>?",
            (key, digest(request.cookies.get("wxvisit", "")), now)).fetchone():
        missing()
    return link


@public.get("/wx-share/{token}")
def shared_page(token: str):
    with links() as db:
        check(db, token)
    return render_page(None, None)


class Unlock(BaseModel):
    password: str = Field("", max_length=128)


@public.post("/api/wechat/s/{token}/open")
def unlock(token: str, body: Unlock, response: Response, request: Request):
    with links() as db:
        link = check(db, token)
        if link["password"] and not verify_password(body.password, link["password"]):
            raise HTTPException(403, "请输入正确的访问密码")
        ticket, now = secrets.token_urlsafe(32), int(time.time())
        if not db.execute("""UPDATE links SET remaining=CASE WHEN remaining>0 THEN remaining-1 ELSE -1 END
                WHERE key=? AND remaining!=0""", (link["key"],)).rowcount:
            missing()
        db.execute("DELETE FROM visits WHERE until<=?", (now,))
        db.execute("INSERT INTO visits VALUES (?,?,?)", (digest(ticket), link["key"], now+3600))
        response.set_cookie("wxvisit", ticket, max_age=3600, httponly=True, samesite="strict",
                            secure=request.url.scheme=="https", path=f"/api/wechat/s/{token}/")
        return {"total": link["total"]}


def verified(db, ref):
    row = db.execute("SELECT * FROM messages WHERE id=?", (ref["mid"],)).fetchone()
    if not row or signature(row) != ref["sig"]:
        missing()
    return row


@public.get("/api/wechat/s/{token}/items")
def items(token: str, request: Request, offset: int = 0):
    with links() as db, archive() as src:
        link = check(db, token, request)
        return [message(verified(src, r), link["anonymous"]) for r in db.execute(
            "SELECT * FROM refs WHERE key=? AND pos>=? ORDER BY pos LIMIT 80", (link["key"], offset))]


@public.get("/api/wechat/s/{token}/media/{mid}")
def shared_media(token: str, mid: int, request: Request, thumb: bool = False):
    with links() as db, archive() as src:
        link = check(db, token, request)
        ref = db.execute("SELECT * FROM refs WHERE key=? AND mid=?", (link["key"], mid)).fetchone()
        if not ref:
            missing()
        return file(verified(src, ref), thumb)


router.include_router(api)
router.include_router(public)
