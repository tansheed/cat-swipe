# Cat swipe

Swipe on cats. A match happens when two users each like one of the other’s cats.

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
