import hashlib, hmac, secrets, uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import Cookie, Depends, FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from sqlalchemy import (CheckConstraint, ForeignKey, String, Text, UniqueConstraint, create_engine,
                        delete, event, func, or_, select)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

BASE = Path(__file__).parent
UPLOADS = BASE / "uploads"
UPLOADS.mkdir(exist_ok=True)

def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "user"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(30, collation="NOCASE"), unique=True)
    salt: Mapped[bytes]
    pw_hash: Mapped[bytes]
    created_at: Mapped[datetime] = mapped_column(server_default=func.current_timestamp())

class LoginSession(Base):
    __tablename__ = "session"
    token: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    expires_at: Mapped[datetime]

class Cat(Base):
    __tablename__ = "cat"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    name: Mapped[str]
    age: Mapped[int]
    bio: Mapped[str] = mapped_column(Text)
    photo_path: Mapped[str]

    def as_dict(self):
        return {c.name: getattr(self, c.name) for c in self.__table__.columns}

class Swipe(Base):
    __tablename__ = "swipe"
    __table_args__ = (UniqueConstraint("swiper_id", "cat_id"),
                      CheckConstraint("direction IN ('like','pass')"))
    id: Mapped[int] = mapped_column(primary_key=True)
    swiper_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    cat_id: Mapped[int] = mapped_column(ForeignKey("cat.id"))
    direction: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.current_timestamp())

class Match(Base):
    __tablename__ = "match"
    __table_args__ = (UniqueConstraint("user_a_id", "user_b_id"),
                      CheckConstraint("user_a_id < user_b_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    user_a_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    user_b_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    cat_a_id: Mapped[int] = mapped_column(ForeignKey("cat.id"))
    cat_b_id: Mapped[int] = mapped_column(ForeignKey("cat.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.current_timestamp())

Development = False 

if Development:
    engine = create_engine(f"sqlite:///{BASE / 'catswipe.db'}")

else:
    DATABASE_URL = os.environ["CAT_DATABASE_URL"]
    AUTH_TOKEN = os.environ["CAT_AUTH_TOKEN"]

    engine = create_engine(
        f"sqlite+libsql://{DATABASE_URL.removeprefix('libsql://')}?secure=true",
        connect_args={
            "auth_token": AUTH_TOKEN
        }
    )


@event.listens_for(engine, "connect")
def on_connect(conn, _):
    conn.isolation_level = None  # let SQLAlchemy control BEGIN
    conn.execute("PRAGMA foreign_keys=ON")

@event.listens_for(engine, "begin")
def on_begin(conn):
    conn.exec_driver_sql("BEGIN IMMEDIATE")  # serialises writers, so mutual likes aren't missed

Base.metadata.create_all(engine)
db = sessionmaker(engine, expire_on_commit=False)

app = FastAPI()

def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def hash_pw(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)

def me(session: str = Cookie("")):
    with db() as s:
        user = s.scalar(select(User).join(LoginSession, LoginSession.user_id == User.id).where(
            LoginSession.token == digest(session), LoginSession.expires_at > utcnow()))
        if not user:
            raise HTTPException(401, "Please log in")
        return {"id": user.id, "name": user.name}

class Credentials(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    password: str = Field(min_length=8, max_length=128)

def start_session(s: Session, response: Response, user_id: int):
    token = secrets.token_urlsafe(32)
    s.add(LoginSession(token=digest(token), user_id=user_id, expires_at=utcnow() + timedelta(days=7)))
    response.set_cookie("session", token, max_age=7 * 86400, httponly=True, samesite="strict")
    return {"ok": True}

@app.post("/api/register", status_code=201)
def register(c: Credentials, response: Response):
    salt = secrets.token_bytes(16)
    user = User(name=c.name.strip(), salt=salt, pw_hash=hash_pw(c.password, salt))
    try:
        with db.begin() as s:
            s.add(user)
            s.flush()
            return start_session(s, response, user.id)
    except IntegrityError:
        raise HTTPException(409, "That name is taken")

@app.post("/api/login")
def login(c: Credentials, response: Response):
    with db.begin() as s:
        u = s.scalar(select(User).where(User.name == c.name.strip()))
        if not u or not hmac.compare_digest(u.pw_hash, hash_pw(c.password, u.salt)):
            raise HTTPException(401, "Wrong name or password")
        return start_session(s, response, u.id)

@app.post("/api/logout")
def logout(response: Response, session: str = Cookie("")):
    with db.begin() as s:
        s.execute(delete(LoginSession).where(LoginSession.token == digest(session)))
    response.delete_cookie("session")
    return {"ok": True}

@app.get("/api/me")
def get_me(user=Depends(me)):
    return user

@app.get("/api/cats/feed")
def feed(user=Depends(me)):
    swiped = select(Swipe.cat_id).where(Swipe.swiper_id == user["id"])
    query = select(Cat).where(Cat.owner_id != user["id"], Cat.id.not_in(swiped)).order_by(Cat.id).limit(50)
    with db() as s:
        return [c.as_dict() for c in s.scalars(query)]

@app.get("/api/cats/mine")  # must stay above /api/cats/{cat_id}
def mine(user=Depends(me)):
    with db() as s:
        return [c.as_dict() for c in s.scalars(select(Cat).where(Cat.owner_id == user["id"]))]

@app.get("/api/cats/{cat_id}")
def cat_detail(cat_id: int, user=Depends(me)):
    with db() as s:
        cat = s.get(Cat, cat_id)
        if not cat:
            raise HTTPException(404, "No such cat")
        return cat.as_dict()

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
    cat = Cat(owner_id=user["id"], name=name, age=age, bio=bio, photo_path=f"uploads/{filename}")
    with db.begin() as s:
        s.add(cat)
    return cat.as_dict()

@app.delete("/api/cats/{cat_id}")
def delete_cat(cat_id: int, user=Depends(me)):
    with db.begin() as s:
        cat = s.get(Cat, cat_id)
        if not cat or cat.owner_id != user["id"]:
            raise HTTPException(404, "No such cat of yours")
        s.execute(delete(Match).where(or_(Match.cat_a_id == cat_id, Match.cat_b_id == cat_id)))
        s.execute(delete(Swipe).where(Swipe.cat_id == cat_id))
        s.delete(cat)
    (BASE / cat.photo_path).unlink(missing_ok=True)
    return {"ok": True}

class SwipeIn(BaseModel):
    cat_id: int
    direction: Literal["like", "pass"]

@app.post("/api/swipe")
def swipe(body: SwipeIn, user=Depends(me)):
    uid = user["id"]
    with db.begin() as s:
        cat = s.get(Cat, body.cat_id)
        if not cat or cat.owner_id == uid:
            raise HTTPException(400, "You can't swipe on that cat")
        other = cat.owner_id
        if s.scalar(select(Swipe.id).where(Swipe.swiper_id == uid, Swipe.cat_id == cat.id)):
            raise HTTPException(409, "Already swiped")
        s.add(Swipe(swiper_id=uid, cat_id=cat.id, direction=body.direction))
        if body.direction != "like":
            return {"match": False}
        back = s.scalar(select(Swipe.cat_id).join(Cat, Cat.id == Swipe.cat_id).where(
            Swipe.swiper_id == other, Cat.owner_id == uid, Swipe.direction == "like").limit(1))
        a, b = sorted([uid, other])
        if not back or s.scalar(select(Match.id).where(Match.user_a_id == a, Match.user_b_id == b)):
            return {"match": False}
        cat_a, cat_b = (cat.id, back) if a == uid else (back, cat.id)
        match = Match(user_a_id=a, user_b_id=b, cat_a_id=cat_a, cat_b_id=cat_b)
        s.add(match)
        s.flush()
        return {"match": True, "match_id": match.id}

@app.get("/api/matches")
def matches(user=Depends(me)):
    uid = user["id"]
    out = []
    with db() as s:
        query = select(Match).where(or_(Match.user_a_id == uid, Match.user_b_id == uid))
        for m in s.scalars(query.order_by(Match.id.desc())):
            # cat_a is the cat user_a liked, so it belongs to the other person
            cat = s.get(Cat, m.cat_a_id if m.user_a_id == uid else m.cat_b_id)
            out.append({"id": m.id, "owner": s.get(User, cat.owner_id).name,
                        "name": cat.name, "photo_path": cat.photo_path})
    return out

app.mount("/uploads", StaticFiles(directory=UPLOADS), name="uploads")

@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")
