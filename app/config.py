import os
from dotenv import load_dotenv

load_dotenv()

REQUIRED_GIFTS_PER_BOARD = 10

LEVELS: dict[int, dict[str, int | str]] = {
    1: {"level": 1, "name": "Bronze Legend", "gift_amount_kes": 3000},
    2: {"level": 2, "name": "Silver Legend", "gift_amount_kes": 6000},
    3: {"level": 3, "name": "Gold Legend", "gift_amount_kes": 12000},
    4: {"level": 4, "name": "Crown Legend", "gift_amount_kes": 24000},
}


def _normalize_db_url(url: str) -> str:
    """Accept the postgres:// and postgresql:// forms that hosts like Neon and Supabase hand out."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Missing required environment variable {name}. "
            "Add it in Vercel under Settings → Environment Variables, then redeploy."
        )
    return value


DATABASE_URL: str = _normalize_db_url(_required("DATABASE_URL"))
JWT_SECRET: str = _required("JWT_SECRET")
JWT_ALGORITHM = "HS256"

# Protects the admin endpoints that confirm deposits. Set a long random value.
ADMIN_KEY: str = os.getenv("ADMIN_KEY", "")
