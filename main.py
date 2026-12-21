import sqlite3, uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

BASE = Path(__file__).parent
UPLOADS = BASE / "uploads"
UPLOADS.mkdir(exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS user(id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS cat(id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES user(id),
  name TEXT NOT NULL, age INTEGER NOT NULL, bio TEXT NOT NULL, photo_path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS swipe(id INTEGER PRIMARY KEY, swiper_id INTEGER NOT NULL REFERENCES user(id),
  cat_id INTEGER NOT NULL REFERENCES cat(id), direction TEXT NOT NULL CHECK(direction IN ('like','pass')),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(swiper_id, cat_id));
CREATE TABLE IF NOT EXISTS match(id INTEGER PRIMARY KEY, user_a_id INTEGER NOT NULL REFERENCES user(id),
  user_b_id INTEGER NOT NULL REFERENCES user(id), cat_a_id INTEGER NOT NULL REFERENCES cat(id),
  cat_b_id INTEGER NOT NULL REFERENCES cat(id), created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_a_id, user_b_id), CHECK(user_a_id < user_b_id));
"""

@contextmanager
def db():
    con = sqlite3.connect(BASE / "cats.db")
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        with con:
            yield con
    finally:
        con.close()

with db() as con:
    con.executescript(SCHEMA)
    if not con.execute("SELECT 1 FROM user").fetchone():
        con.executemany("INSERT INTO user(name) VALUES(?)", [("Asha",), ("Ben",), ("Chitra",)])

app = FastAPI()

def me(x_user_id: int = Header(1)):
    with db() as con:
        row = con.execute("SELECT * FROM user WHERE id=?", (x_user_id,)).fetchone()
    if not row:
        raise HTTPException(401, "Unknown user")
    return dict(row)

def rows(sql, *args):
    with db() as con:
        return [dict(r) for r in con.execute(sql, args)]

@app.get("/api/users")
def users():
    return rows("SELECT id, name FROM user")

@app.get("/api/me")
def get_me(user=Depends(me)):
    return user

@app.get("/api/cats/feed")
def feed(user=Depends(me)):
    return rows("""SELECT * FROM cat WHERE owner_id != ? AND id NOT IN
        (SELECT cat_id FROM swipe WHERE swiper_id=?) ORDER BY id LIMIT 50""", user["id"], user["id"])

@app.get("/api/cats/mine")  # must stay above /api/cats/{cat_id}
def mine(user=Depends(me)):
    return rows("SELECT * FROM cat WHERE owner_id=?", user["id"])

@app.get("/api/cats/{cat_id}")
def cat_detail(cat_id: int):
    found = rows("SELECT * FROM cat WHERE id=?", cat_id)
    if not found:
        raise HTTPException(404, "No such cat")
    return found[0]

@app.post("/api/cats", status_code=201)
def create_cat(name: str = Form(..., min_length=1, max_length=50), age: int = Form(..., ge=0, le=40),
               bio: str = Form("", max_length=500), photo: UploadFile = File(...), user=Depends(me)):
    filename = f"{uuid.uuid4().hex}.jpg"
    try:
        img = ImageOps.exif_transpose(Image.open(photo.file)).convert("RGB")
        img.thumbnail((900, 900))
        img.save(UPLOADS / filename, "JPEG", quality=85)  # re-encoding drops GPS metadata
    except (OSError, Image.DecompressionBombError):
        raise HTTPException(400, "That file isn't a readable image")
    with db() as con:
        cur = con.execute("INSERT INTO cat(owner_id,name,age,bio,photo_path) VALUES(?,?,?,?,?)",
                          (user["id"], name, age, bio, f"uploads/{filename}"))
    return cat_detail(cur.lastrowid)

class SwipeIn(BaseModel):
    cat_id: int
    direction: Literal["like", "pass"]

@app.post("/api/swipe")
def swipe(s: SwipeIn, user=Depends(me)):
    uid = user["id"]
    with db() as con:
        con.execute("BEGIN IMMEDIATE")  # so two simultaneous likes can't miss each other
        cat = con.execute("SELECT owner_id FROM cat WHERE id=?", (s.cat_id,)).fetchone()
        if not cat or cat["owner_id"] == uid:
            raise HTTPException(400, "You can't swipe on that cat")
        other = cat["owner_id"]
        try:
            con.execute("INSERT INTO swipe(swiper_id,cat_id,direction) VALUES(?,?,?)",
                        (uid, s.cat_id, s.direction))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Already swiped")
        if s.direction != "like":
            return {"match": False}
        back = con.execute("""SELECT cat.id FROM swipe JOIN cat ON cat.id=swipe.cat_id
            WHERE swiper_id=? AND owner_id=? AND direction='like' LIMIT 1""", (other, uid)).fetchone()
        if not back:
            return {"match": False}
        a, b = sorted([uid, other])
        cat_a, cat_b = (s.cat_id, back["id"]) if a == uid else (back["id"], s.cat_id)
        cur = con.execute("INSERT OR IGNORE INTO match(user_a_id,user_b_id,cat_a_id,cat_b_id) VALUES(?,?,?,?)",
                          (a, b, cat_a, cat_b))
        if not cur.rowcount:  # these two users already matched
            return {"match": False}
        return {"match": True, "match_id": cur.lastrowid}

@app.get("/api/matches")
def matches(user=Depends(me)):
    # cat_a is the cat user_a liked, so it is the *other* person's cat for user_a
    return rows("""SELECT m.id, u.name AS owner, c.name, c.photo_path FROM match m
        JOIN cat c ON c.id = CASE WHEN m.user_a_id=? THEN m.cat_a_id ELSE m.cat_b_id END
        JOIN user u ON u.id = c.owner_id
        WHERE ? IN (m.user_a_id, m.user_b_id) ORDER BY m.id DESC""", user["id"], user["id"])

app.mount("/uploads", StaticFiles(directory=UPLOADS), name="uploads")

@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")
