def normalize_kenyan_phone(raw: str) -> str:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if digits.startswith("254") and len(digits) == 12:
        return digits
    if digits.startswith("0") and len(digits) == 10:
        return f"254{digits[1:]}"
    if (digits.startswith("7") or digits.startswith("1")) and len(digits) == 9:
        return f"254{digits}"
    raise ValueError("Invalid Kenyan phone number. Use 07XXXXXXXX or 2547XXXXXXXX.")
