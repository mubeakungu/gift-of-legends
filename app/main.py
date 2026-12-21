from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from app.database import Base, engine
from app.routes import router

Base.metadata.create_all(bind=engine)

# Adds columns that newer code expects. Safe to run on every start.
with engine.begin() as conn:
    conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS invite_expires_at TIMESTAMPTZ"))

PUBLIC_DIR = Path(__file__).resolve().parent.parent / "public"

app = FastAPI(title="Gift of Legends API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

from pathlib import Path
from fastapi.responses import HTMLResponse
from app.admin_routes import router as admin_router

app.include_router(admin_router)

@app.get("/admin", response_class=HTMLResponse)
def admin_page():
    # Put admin.html in the same folder as boards.html (the one your grep found)
    html_path = Path(__file__).parent / "templates" / "admin.html"  # adjust to your folder
    return HTMLResponse(html_path.read_text(encoding="utf-8"))
app.include_router(router)


@app.get("/health")
def health():
    return {"status": "ok"}


# On Vercel, public/ is served by the CDN and these routes are never reached.
# They exist so `uvicorn app.main:app` also serves the pages during local development.
app.mount("/css", StaticFiles(directory=PUBLIC_DIR / "css"), name="css")
app.mount("/js", StaticFiles(directory=PUBLIC_DIR / "js"), name="js")

PAGES = {
    "/": "landing.html",
    "/login": "login.html",
    "/register": "register.html",
    "/dashboard": "dashboard.html",
    "/deposit": "deposit.html",
    "/academy": "academy.html",
    "/boards": "boards.html",
    "/invite": "invite.html",
    "/invitees": "invitees.html",
    "/confirm": "confirm.html",
    "/invited-by": "invited-by.html",
    "/gift-levels": "gift-levels.html",
}


def _page_handler(filename: str):
    def handler():
        return FileResponse(PUBLIC_DIR / filename)

    return handler


for route, filename in PAGES.items():
    app.add_api_route(route, _page_handler(filename), methods=["GET"], include_in_schema=False)
