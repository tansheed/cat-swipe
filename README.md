# Cat swipe V1.0

Swipe on cats. A match happens when two users each like one of the other’s cats.

V0.1 : Simple cat adding, Swiping and Match. No authentication of any kind. Cant Delete your Cats yet. (Note: This version if mostly AI generated via claudeAI, please see other projects pinned for assessing the authors coding skills, which were not fully made with AI.)  
V0.2 : Added- Password Based Authentication, Switched to SQLAlchemy ORM + SQLite DB.(Note: This version if mostly AI generated via claudeAI.)
V1.0 : Deployed for forward users. Records are held at Turso and images are stored in cloudinary.
v1.1 : Cards loading speedup. Pre-loads about 10 cards so swiping is instant. Editing cats is enabled.


## Run

```
pip install -r requirements.txt
uvicorn main:app --reload --env-file .env
```

Open http://localhost:8000.

## Use

- Pick a user (Asha, Ben or Chitra) in the dropdown.
- Add cats in **My cats**.
- Switch users to swipe on them.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/users` | List users |
| GET | `/api/me` | Current user |
| GET | `/api/cats/feed` | Cats to swipe |
| GET | `/api/cats/mine` | Your cats |
| GET | `/api/cats/{id}` | Cat detail |
| POST | `/api/cats` | Add a cat (multipart) |
| POST | `/api/swipe` | Like or pass |
| GET | `/api/matches` | Your matches |

## Limits


- Cats can’t be edited but can be deleted.