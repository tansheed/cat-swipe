import hashlib, hmac, io, os, secrets, uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import cloudinary
import cloudinary.uploader
from fastapi import Cookie, Depends, FastAPI, File, Form, HTTPException, Response, UploadFile, Query
from fastapi.responses import FileResponse, RedirectResponse
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from sqlalchemy import (CheckConstraint, ForeignKey, String, Text, UniqueConstraint, create_engine,
                        delete, event, func, or_, select, inspect)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

from urllib.parse import urlparse

app = FastAPI()

BASE = Path(__file__).parent
# Set CAT_DEV=1 on your own machine to use a local SQLite file
DEVELOPMENT = os.environ.get("CAT_DEV") == "1"
MAX_UPLOAD = 4 * 1024 * 1024  # Vercel rejects request bodies over 4.5 MB

cloudinary.config(
    cloud_name=os.environ["CLOUDINARY_CLOUD_NAME"],
    api_key=os.environ["CLOUDINARY_API_KEY"],
    api_secret=os.environ["CLOUDINARY_API_SECRET"],
    secure=True,
)

def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "user"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(30, collation="NOCASE"), unique=True)
    salt: Mapped[str]     # hex text: the Turso driver can't bind binary columns
    pw_hash: Mapped[str]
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
    photo_path: Mapped[str]       # full Cloudinary https URL
    photo_public_id: Mapped[str]  # needed to delete the image from Cloudinary

    def as_dict(self):                                  # Look at this once
        return {c.name: getattr(self, c.name) for c in self.__table__.columns
                if c.name != "photo_public_id"}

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

if DEVELOPMENT:
    engine = create_engine(f"sqlite:///{BASE / 'catswipe.db'}")
else:
    host = os.environ["CAT_DATABASE_URL"].removeprefix("libsql://")
    engine = create_engine(
        f"sqlite+libsql://{host}?secure=true",
        connect_args={"auth_token": os.environ["CAT_AUTH_TOKEN"]},
        poolclass=NullPool,  # serverless: don't reuse connections that may have expired
    )

@event.listens_for(engine, "connect")
def on_connect(conn, _):
    conn.execute("PRAGMA foreign_keys=ON")

Base.metadata.create_all(engine)
db = sessionmaker(engine, expire_on_commit=False)

@contextmanager
def locked():
    """Transaction that takes the write lock first, so check-then-insert can't race."""
    with db.begin() as s:
        s.connection().exec_driver_sql("BEGIN IMMEDIATE")
        yield s



def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def hash_pw(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()

def me(session: str = Cookie("")):
    with db() as s:
        user = s.scalar(select(User).join(LoginSession, LoginSession.user_id == User.id).where(
            LoginSession.token == digest(session), LoginSession.expires_at > utcnow()))
        if not user:
            raise HTTPException(401, "Please log in")
        return {"id": user.id, "name": user.name}
# def require_admin(user=Depends(me)):
#     admin_ids = {
#         int(uid.strip())
#         for uid in os.environ.get("ADMIN_USER_IDS", "").split(",")
#         if uid.strip().isdigit()
#     }

#     if not admin_ids:
#         raise HTTPException(503, "Admin access is not configured")

#     if user["id"] not in admin_ids:
#         raise HTTPException(403, "Admin access required")

#     return user

class Credentials(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    password: str = Field(min_length=8, max_length=128)

def start_session(s: Session, response: Response, user_id: int):
    token = secrets.token_urlsafe(32)
    s.add(LoginSession(token=digest(token), user_id=user_id, expires_at=utcnow() + timedelta(days=7)))
    response.set_cookie("session", token, max_age=7 * 86400, httponly=True, samesite="strict",
                        secure=not DEVELOPMENT)
    return {"ok": True}

@app.post("/api/register", status_code=201)
def register(c: Credentials, response: Response):
    name = c.name.strip()
    if not name:
        raise HTTPException(400, "Name can't be blank")
    salt = secrets.token_hex(16)
    pw_hash = hash_pw(c.password, salt)
    with locked() as s:
        if s.scalar(select(User.id).where(User.name == name)):
            raise HTTPException(409, "That name is taken")
        user = User(name=name, salt=salt, pw_hash=pw_hash)
        s.add(user)
        s.flush()
        return start_session(s, response, user.id)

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

@app.get("/api/cats/feed")   # added loading by chunks, Loads about 10 cards prior, skips multiple fetch after every swipe.
def feed(limit : int = Query(10,ge = 0, le = 30), after_id : int = Query(0,ge = 0),user=Depends(me)):
    
    swiped = select(Swipe.cat_id).where(Swipe.swiper_id == user["id"])
    query = select(Cat).where(Cat.owner_id != user["id"], Cat.id.not_in(swiped), Cat.id > after_id).order_by(Cat.id).limit(limit)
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

def upload_photo(photo: UploadFile):
    data = photo.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Photo must be under 4 MB")
    out = io.BytesIO()
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        img.thumbnail((900, 900))
        img.save(out, "JPEG", quality=85)  # re-encoding drops GPS metadata
    except (OSError, Image.DecompressionBombError):
        raise HTTPException(400, "That file isn't a readable image")
    try:
     result = cloudinary.uploader.upload(
        out.getvalue(),
        public_id=f"cats/{uuid.uuid4().hex}",
        resource_type="image"
    )
    except Exception as e:
        print("CLOUDINARY ERROR:", repr(e), flush=True)
        raise HTTPException(502, "Photo upload failed")
    # f_auto,q_auto: Cloudinary picks the best format and quality for each browser
    url = result["secure_url"].replace("/upload/","/upload/w_320,h_400,c_fill,g_auto/f_auto/q_auto/",1)
    return url, result["public_id"]

@app.post("/api/cats", status_code=201)
def create_cat(name: str = Form(..., min_length=1, max_length=50), age: int = Form(..., ge=0, le=100),
               bio: str = Form("", max_length=500), photo: UploadFile = File(...), user=Depends(me)):
    url, public_id = upload_photo(photo)
    cat = Cat(owner_id=user["id"], name=name, age=age, bio=bio,
              photo_path=url, photo_public_id=public_id)
    try:
        with db.begin() as s:
            s.add(cat)
    except Exception:
        cloudinary.uploader.destroy(public_id)  # don't leave an orphaned image
        raise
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
    try:
        cloudinary.uploader.destroy(cat.photo_public_id, invalidate=True)
    except Exception as e:
        print(f"Cloudinary delete failed for {cat.photo_public_id}: {e}")
    return {"ok": True}

class SwipeIn(BaseModel):
    cat_id: int
    direction: Literal["like", "pass"]

@app.post("/api/swipe")
def swipe(body: SwipeIn, user=Depends(me)):
    uid = user["id"]
    with locked() as s:  # so simultaneous mutual likes aren't missed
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
    # cat_a is the cat user_a liked, so it belongs to the other person
    query = (select(Match.id, User.name, Cat.name, Cat.photo_path)
             .join(Cat, or_((Match.user_a_id == uid) & (Cat.id == Match.cat_a_id),
                            (Match.user_b_id == uid) & (Cat.id == Match.cat_b_id)))
             .join(User, User.id == Cat.owner_id)
             .order_by(Match.id.desc()))
    with db() as s:  # one query instead of several round trips per match
        return [{"id": i, "owner": o, "name": n, "photo_path": p} for i, o, n, p in s.execute(query)]

@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")




@app.patch("/api/cats/{cat_id}")
def edit_cat(
    cat_id: int,
    name: str | None = Form(None, max_length=50),
    age: int | None = Form(None),
    bio: str | None = Form(None, max_length=500),
    photo: UploadFile | None = File(None),
    user=Depends(me)
):
    if name is not None:
        name = name.strip()
        if not name:
            raise HTTPException(400, "Name can't be blank")

    if age is not None and not 0 <= age <= 40:
        raise HTTPException(400, "Age must be between 0 and 40")

    new_photo = None

    if photo is not None and photo.filename:
        new_photo = upload_photo(photo)

    try:
        with db.begin() as s:
            cat = s.get(Cat, cat_id)

            if not cat or cat.owner_id != user["id"]:
                raise HTTPException(404, "No such cat of yours")

            if name is not None:
                cat.name = name

            if age is not None:
                cat.age = age

            if bio is not None:
                cat.bio = bio

            if new_photo:
                old_public_id = cat.photo_public_id
                cat.photo_path, cat.photo_public_id = new_photo

    except Exception:
        if new_photo:
            cloudinary.uploader.destroy(new_photo[1])
        raise

    if new_photo:
        try:
            cloudinary.uploader.destroy(old_public_id, invalidate=True)
        except Exception as e:
            print("Old photo deletion failed:", repr(e))

    return cat.as_dict()




# @app.get("/admin")
# def adminhome():
#     return FileResponse("static/admindash")

# @app.get("/admin/tableinstpect")
# def howdoes(tablename : str):
#     if (tablename not in )
#         return {"message":"No Table Found"}

