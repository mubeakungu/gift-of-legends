import base64
from datetime import datetime
from zoneinfo import ZoneInfo
import httpx
from app.config import (
    DARAJA_CALLBACK_URL,
    DARAJA_CONSUMER_KEY,
    DARAJA_CONSUMER_SECRET,
    DARAJA_ENV,
    DARAJA_PASSKEY,
    DARAJA_SHORTCODE,
)

BASE_URL = (
    "https://api.safaricom.co.ke"
    if DARAJA_ENV == "production"
    else "https://sandbox.safaricom.co.ke"
)

# Daraja requires the timestamp in East Africa Time. Vercel runs in UTC.
EAT = ZoneInfo("Africa/Nairobi")


def normalize_kenyan_phone(raw: str) -> str:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if digits.startswith("254") and len(digits) == 12:
        return digits
    if digits.startswith("0") and len(digits) == 10:
        return f"254{digits[1:]}"
    if (digits.startswith("7") or digits.startswith("1")) and len(digits) == 9:
        return f"254{digits}"
    raise ValueError("Invalid Kenyan phone number. Use 07XXXXXXXX or 2547XXXXXXXX.")


async def get_access_token(client: httpx.AsyncClient) -> str:
    raw = f"{DARAJA_CONSUMER_KEY}:{DARAJA_CONSUMER_SECRET}".encode("utf-8")
    encoded = base64.b64encode(raw).decode("utf-8")
    resp = await client.get(
        f"{BASE_URL}/oauth/v1/generate?grant_type=client_credentials",
        headers={"Authorization": f"Basic {encoded}"},
        timeout=15.0,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


async def initiate_stk_push(
    *, phone: str, amount_kes: int, account_ref: str, description: str
) -> dict:
    timestamp = datetime.now(EAT).strftime("%Y%m%d%H%M%S")
    password_raw = f"{DARAJA_SHORTCODE}{DARAJA_PASSKEY}{timestamp}".encode("utf-8")
    password = base64.b64encode(password_raw).decode("utf-8")

    payload = {
        "BusinessShortCode": DARAJA_SHORTCODE,
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": "CustomerPayBillOnline",
        "Amount": amount_kes,
        "PartyA": phone,
        "PartyB": DARAJA_SHORTCODE,
        "PhoneNumber": phone,
        "CallBackURL": DARAJA_CALLBACK_URL,
        "AccountReference": account_ref[:12],
        "TransactionDesc": description[:13],
    }

    async with httpx.AsyncClient() as client:
        token = await get_access_token(client)
        resp = await client.post(
            f"{BASE_URL}/mpesa/stkpush/v1/processrequest",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=20.0,
        )
        resp.raise_for_status()
        return resp.json()
