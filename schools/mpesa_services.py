import base64
from datetime import datetime
import requests
from django.utils import timezone
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class MpesaError(Exception):
    """Raised when an M-Pesa operation fails."""


def get_mpesa_base_url():
    environment = settings.MPESA_ENVIRONMENT.lower()
    if environment == "sandbox":
        return "https://sandbox.safaricom.co.ke"
    if environment == "production":
        return "https://api.safaricom.co.ke"
    raise ImproperlyConfigured("MPESA_ENVIRONMENT must be sandbox or production.")


def get_access_token():
    consumer_key = settings.MPESA_CONSUMER_KEY
    consumer_secret = settings.MPESA_CONSUMER_SECRET
    if not consumer_key or not consumer_secret:
        raise ImproperlyConfigured("M-Pesa Consumer Key and Consumer Secret are required.")
    url = f"{get_mpesa_base_url()}/oauth/v1/generate?grant_type=client_credentials"
    try:
        response = requests.get(url, auth=(consumer_key, consumer_secret), timeout=30)
        response.raise_for_status()
        data = response.json()
        access_token = data.get("access_token")
        if not access_token:
            raise MpesaError("Safaricom did not return an access token.")
        return access_token
    except requests.RequestException as exc:
        raise MpesaError(f"Could not authenticate with Safaricom: {exc}") from exc


def generate_password(timestamp):
    shortcode = settings.MPESA_SHORTCODE
    passkey = settings.MPESA_PASSKEY
    if not shortcode or not passkey:
        raise ImproperlyConfigured("M-Pesa Shortcode and Passkey are required.")
    raw_password = f"{shortcode}{passkey}{timestamp}"
    return base64.b64encode(raw_password.encode("utf-8")).decode("utf-8")


def initiate_stk_push(phone_number, amount, account_reference, transaction_desc="SmartHub School Subscription"):
    if not settings.MPESA_CALLBACK_URL:
        raise ImproperlyConfigured("MPESA_CALLBACK_URL is required.")
    shortcode = settings.MPESA_SHORTCODE
    till_number = settings.MPESA_TILL_NUMBER
    if not shortcode or not till_number:
        raise ImproperlyConfigured("M-Pesa Store Number and Till Number are required.")

    phone_number = str(phone_number).strip().replace(" ", "")
    if phone_number.startswith("+"):
        phone_number = phone_number[1:]
    if phone_number.startswith("0"):
        phone_number = "254" + phone_number[1:]
    if phone_number.startswith("7") or phone_number.startswith("1"):
        phone_number = "254" + phone_number
    if not (phone_number.startswith("254") and len(phone_number) == 12 and phone_number.isdigit()):
        raise MpesaError("Enter a valid Kenyan M-Pesa phone number.")

    try:
        amount = int(amount)
    except (TypeError, ValueError):
        raise MpesaError("Invalid M-Pesa payment amount.")
    if amount <= 0:
        raise MpesaError("Payment amount must be greater than zero.")

    timestamp = timezone.localtime().strftime("%Y%m%d%H%M%S")
    password = generate_password(timestamp)

    payload = {
        "BusinessShortCode": shortcode,
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": "CustomerBuyGoodsOnline",
        "Amount": amount,
        "PartyA": phone_number,
        "PartyB": till_number,
        "PhoneNumber": phone_number,
        "CallBackURL": settings.MPESA_CALLBACK_URL,
        "AccountReference": str(account_reference)[:12],
        "TransactionDesc": transaction_desc[:13],
    }

    url = f"{get_mpesa_base_url()}/mpesa/stkpush/v1/processrequest"
    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {get_access_token()}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        if data.get("ResponseCode") != "0":
            raise MpesaError(data.get("errorMessage", "Safaricom rejected the STK Push request."))
        return data
    except requests.RequestException as exc:
        raise MpesaError(f"STK Push request failed: {exc}") from exc


def query_stk_push(checkout_request_id):
    if not checkout_request_id:
        raise MpesaError("Checkout Request ID is required.")

    shortcode = settings.MPESA_SHORTCODE
    passkey = settings.MPESA_PASSKEY

    if not shortcode or not passkey:
        raise ImproperlyConfigured("M-Pesa Shortcode and Passkey are required.")

    from django.utils import timezone

    timestamp = timezone.localtime().strftime("%Y%m%d%H%M%S")
    password = generate_password(timestamp)

    payload = {
        "BusinessShortCode": shortcode,
        "Password": password,
        "Timestamp": timestamp,
        "CheckoutRequestID": checkout_request_id,
    }

    url = f"{get_mpesa_base_url()}/mpesa/stkpushquery/v1/query"

    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {get_access_token()}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        raise MpesaError(f"Could not verify the M-Pesa transaction: {exc}") from exc
    except ValueError as exc:
        raise MpesaError("Safaricom returned an invalid query response.") from exc
