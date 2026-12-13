import os
import sys

# Make the `app` package importable from the function's working directory on Vercel.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.main import app  # noqa: E402,F401  (Vercel serves this ASGI app)
