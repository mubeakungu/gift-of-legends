# Deploying Gift of Legends to Vercel

## 1. Create a hosted PostgreSQL database
Use Neon (neon.tech) or Supabase. Copy the connection string. It must end with `?sslmode=require`.

## 2. Import the project
In Vercel: **Add New → Project**, import this repository (or upload the folder). Leave the build settings at their defaults. Vercel detects FastAPI from `api/index.py` and `requirements.txt`.

## 3. Set environment variables
Under **Settings → Environment Variables**:

| Name | Required | Value |
|---|---|---|
| `DATABASE_URL` | yes | Postgres connection string |
| `JWT_SECRET` | yes | Long random string |
| `ADMIN_KEY` | for deposit confirmation | Another long random string |

Generate secrets with:
```
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

## 4. Deploy
Click **Deploy**. Changes to environment variables apply only to new deployments, so after editing them use **Deployments → Redeploy**.

## 5. Verify
- `https://YOUR-DOMAIN/health` returns `{"status":"ok"}`
- `https://YOUR-DOMAIN/register` creates the first account (it becomes Legend #1)

## Deposit confirmation
Deposits are recorded as pending. After payment is received, confirm it with the admin endpoints, sending your `ADMIN_KEY` in the `X-Admin-Key` header:
- `GET /api/admin/gifts` lists pending deposits
- `POST /api/admin/gifts/{gift_id}/confirm` confirms one

## Local development
```
python -m venv .venv
.venv\Scripts\activate          (Windows)
pip install -r requirements.txt
set DATABASE_URL=postgresql://...
set JWT_SECRET=...
uvicorn app.main:app --reload
```
Then open http://127.0.0.1:8000/register.
