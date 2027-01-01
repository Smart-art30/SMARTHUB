# schools/mpesa_helpers.py

def normalize_mpesa_phone(phone):
    """
    Normalize a phone number to the 2547XXXXXXXX format Safaricom expects.

    Accepts: 0712345678, 712345678, +254712345678, 254712345678.
    Returns None if the input is invalid.
    """
    phone = str(phone or "").strip().replace(" ", "")
    if phone.startswith("+"):
        phone = phone[1:]
    if phone.startswith("0"):
        phone = "254" + phone[1:]
    elif phone.startswith("7") or phone.startswith("1"):
        phone = "254" + phone
    if not phone.isdigit() or not phone.startswith("254") or len(phone) != 12:
        return None
    return phone