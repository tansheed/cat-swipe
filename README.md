# Cat swipe V0.2

Swipe on cats. A match happens when two users each like one of the other’s cats.

V0.1 : Simple cat adding, Swiping and Match. No authentication of any kind. Cant Delete your Cats yet. (Note: This version if mostly AI generated via claudeAI, please see other projects pinned for assessing the authors coding skills, which were not fully made with AI.)  
V0.2 : Added- Password Based Authentication, Switched to SQLAlchemy ORM + SQLite DB.((Note: This version if mostly AI generated via claudeAI.)

## Run

```
pip install -r requirements.txt
uvicorn main:app --reload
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

- No login: the `X-User-Id` header is trusted, so run it locally only.
- Cats can’t be edited or deleted.