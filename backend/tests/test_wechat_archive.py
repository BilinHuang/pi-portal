import importlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app import database
from backend.app.models import ActivationCode, Service
from backend.app.routers import auth, native, services

wx = importlib.import_module("backend.app.apps.wechat_archive.router")


def fixture(root, size=6):
    engine = create_engine("sqlite:///" + str(root / "portal.db"), connect_args={"check_same_thread": False})
    database.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)
    with session() as db:
        db.add(Service(slug=wx.SLUG, name="微信聊天记录", tier="18+", icon="💬", description="测试",
                       status="active", target_url="/apps/"+wx.SLUG))
        db.add(ActivationCode(code="ARCHIVE-TEST", grant_service_slug=wx.SLUG, max_uses=-1, is_active=True))
        db.add(ActivationCode(code="TIER-TEST", grant_tier="18+", max_uses=-1, is_active=True))
        db.commit()
    (root / "media").mkdir()
    (root / "media/p.jpg").write_bytes(b"test")
    with sqlite3.connect(root / "archive.db") as db:
        db.executescript("""
            CREATE TABLE meta(key,value);
            INSERT INTO meta VALUES ('fts_tokenizer','trigram');
            CREATE TABLE chats(chat_id,name,chat_type,message_count,first_time,last_time);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,chat_id,create_time,sort_seq,content,
                sender_name DEFAULT '小林',quote_sender DEFAULT '',quote_content DEFAULT '',
                msg_type DEFAULT 'text',media_type DEFAULT '',media_status DEFAULT '',
                media_relpath DEFAULT '',thumb_relpath DEFAULT '',extra_json DEFAULT '',
                duration_s DEFAULT 0,is_self DEFAULT 0);
            CREATE INDEX idx ON messages(chat_id,create_time,sort_seq);
        """)
        db.execute("INSERT INTO chats VALUES ('c','周末徒步小组','group',?,1700000000,?)", (size, 1700000000+size//3))
        db.executemany("INSERT INTO messages(id,chat_id,create_time,sort_seq,content,is_self) VALUES (?,'c',?,1,?,?)",
                       ((i, 1700000000+(i-1)//3, "周末去海边走走吗？" if i%2 else "好啊，几点出发？", i%2)
                        for i in range(1, size+1)))
        db.execute("UPDATE messages SET media_relpath='media/p.jpg',media_type='image' WHERE id=1")
        db.execute("UPDATE messages SET media_relpath='media/../secret.jpg' WHERE id=2")
        try:
            db.execute("CREATE VIRTUAL TABLE messages_fts USING fts5(content,sender_name,quote_content,content='messages',content_rowid='id',tokenize='trigram')")
            db.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
        except sqlite3.OperationalError:
            db.execute("DELETE FROM meta")

    def get_db():
        with session() as db:
            yield db
    app = FastAPI()
    for module in (auth, services, native, wx):
        app.include_router(module.router)
    app.dependency_overrides[database.get_db] = get_db
    return app, engine


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        paths = patch.multiple(wx, ROOT=self.root, LINKS=self.root / "links.db")
        paths.start()
        self.addCleanup(paths.stop)
        self.app, engine = fixture(self.root)
        self.addCleanup(engine.dispose)
        self.client = TestClient(self.app)
        self.client.post("/api/auth/activate", json={"code": "ARCHIVE-TEST"})

    def test_grant(self):
        other = TestClient(self.app)
        other.post("/api/auth/activate", json={"code": "TIER-TEST"})
        for url in ("/api/wechat/chats", "/apps/wechat-archive", "/api/native/descriptor/wechat-archive"):
            self.assertEqual(other.get(url).status_code, 404)
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_order_search(self):
        def ids(s):
            return [m["id"] for m in self.client.get("/api/wechat/messages?chat=c&"+s).json()]
        self.assertEqual(ids("cursor=5&limit=3"), [4,3,2])
        self.assertEqual(ids("cursor=2&forward=true&end=1700000001"), [3])
        self.assertEqual(ids("q=海边"), [5,3,1])
        self.assertEqual(ids("q=周末去海边"), [5,3,1])
        (self.root / "secret.jpg").write_bytes(b"private")
        self.assertEqual(self.client.get("/api/wechat/media/2").status_code, 404)

    def test_share(self):
        public = TestClient(self.app)
        rows = self.client.get("/api/wechat/messages?chat=c").json()
        revisions = {m["id"]:m["revision"] for m in rows}
        link = self.client.post("/api/wechat/links", json={"chat":"c","ids":[3,1],"views":1,
                               "revisions":[revisions[3],revisions[1]],
                               "password":"abcd","anonymous":True}).json()["path"]
        base = "/api/wechat/s/" + link.split("/")[-1]
        self.assertEqual(public.get(base+"/media/1").status_code,404)
        self.assertEqual(public.post(base+"/open",json={"password":"bad"}).status_code,403)
        self.assertEqual(public.post(base+"/open",json={"password":"abcd"}).status_code,200)
        self.assertEqual(public.post(base+"/open",json={"password":"abcd"}).status_code,404)
        items = public.get(base+"/items").json()
        self.assertEqual([m["id"] for m in items], [1,3])
        self.assertNotIn("小林",str(items))
        self.assertEqual(public.get(base+"/media/1").content,b"test")
        self.assertEqual(public.get(base+"/media/2").status_code,404)
        with sqlite3.connect(self.root/"archive.db") as db:
            db.execute("UPDATE messages SET content='other' WHERE id=1")
        self.assertEqual(public.get(base+"/items").status_code,404)
        key = self.client.get("/api/wechat/links").json()[0]["key"]
        self.client.delete("/api/wechat/links/"+key)
        self.assertEqual(public.get(link).status_code,404)
