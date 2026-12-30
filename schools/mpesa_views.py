import json
import logging
from decimal import Decimal, InvalidOperation
from datetime import datetime

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import SubscriptionPayment
from .mpesa_services import query_stk_push, MpesaError
from .subscription_services import (
    activate_subscription_after_verified_payment,
    SubscriptionError,
)

logger = logging.getLogger(__name__)


def normalize_mpesa_phone(phone):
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


def get_callback_metadata(callback):
    metadata = callback.get("CallbackMetadata", {})
    items = metadata.get("Item", [])

    values = {}

    for item in items:
        name = item.get("Name")
        value = item.get("Value")

        if name:
            values[name] = value

    return values


def parse_mpesa_transaction_date(value):
    if not value:
        return None

    try:
        date_value = datetime.strptime(str(value), "%Y%m%d%H%M%S")
        return timezone.make_aware(date_value, timezone.get_current_timezone())
    except (ValueError, TypeError):
        return None


@csrf_exempt
@require_POST
def mpesa_stk_callback(request):
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"ResultCode": 1, "ResultDesc": "Invalid callback data."},
            status=400,
        )

    callback = payload.get("Body", {}).get("stkCallback", {})
    checkout_request_id = callback.get("CheckoutRequestID")

    if not checkout_request_id:
        return JsonResponse(
            {"ResultCode": 1, "ResultDesc": "Missing Checkout Request ID."},
            status=400,
        )

    payment = SubscriptionPayment.objects.filter(
        checkout_request_id=checkout_request_id
    ).first()

    if not payment:
        logger.warning(
            "Unknown M-Pesa CheckoutRequestID received: %s",
            checkout_request_id,
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Callback received.",
        })

    with transaction.atomic():
        payment = SubscriptionPayment.objects.select_for_update().select_related("subscription", "school").get(pk=payment.pk)

        if payment.status == SubscriptionPayment.Status.SUCCESSFUL:
            return JsonResponse({
                "ResultCode": 0,
                "ResultDesc": "Payment already processed.",
            })

        payment.raw_callback = payload
        payment.save(update_fields=["raw_callback", "updated_at"])

    try:
        query_result = query_stk_push(checkout_request_id)
    except (MpesaError, Exception) as error:
        logger.exception(
            "M-Pesa verification failed for payment %s",
            payment.payment_reference,
        )
        SubscriptionPayment.objects.filter(pk=payment.pk).update(
            result_description=f"Callback received. Verification pending: {error}"
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Callback received. Verification pending.",
        })

    query_response_code = str(query_result.get("ResponseCode", ""))
    query_result_code = str(query_result.get("ResultCode", ""))

    if query_response_code != "0" or query_result_code == "":
        SubscriptionPayment.objects.filter(pk=payment.pk).update(
            result_description=query_result.get(
                "ResponseDescription",
                "M-Pesa verification is still pending.",
            )
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Payment verification pending.",
        })

    if query_result_code != "0":
        SubscriptionPayment.objects.filter(pk=payment.pk).update(
            status=SubscriptionPayment.Status.FAILED,
            result_code=query_result_code,
            result_description=query_result.get(
                "ResultDesc",
                "M-Pesa transaction was unsuccessful.",
            ),
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Unsuccessful payment recorded.",
        })

    if str(callback.get("ResultCode", "")) != "0":
        logger.warning(
            "Callback and STK query result mismatch for %s",
            payment.payment_reference,
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Payment requires further verification.",
        })

    metadata = get_callback_metadata(callback)

    receipt = metadata.get("MpesaReceiptNumber")
    callback_amount = metadata.get("Amount")
    callback_phone = metadata.get("PhoneNumber")
    transaction_date = metadata.get("TransactionDate")

    if not receipt or callback_amount is None:
        logger.warning(
            "Incomplete successful callback for payment %s",
            payment.payment_reference,
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Payment details require verification.",
        })

    try:
        received_amount = Decimal(str(callback_amount)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Invalid payment amount.",
        })

    callback_phone = normalize_mpesa_phone(callback_phone)
    expected_phone = normalize_mpesa_phone(payment.phone_number)

    if received_amount != payment.amount:
        logger.warning("Amount mismatch for payment %s", payment.payment_reference)
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Payment amount mismatch.",
        })

    if not callback_phone or callback_phone != expected_phone:
        logger.warning(
            "Phone number mismatch for payment %s",
            payment.payment_reference,
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Payment phone number mismatch.",
        })

    try:
        with transaction.atomic():
            payment = (
                SubscriptionPayment.objects
                .select_for_update()
                .select_related("subscription", "plan")
                .get(pk=payment.pk)
            )

            if payment.status == SubscriptionPayment.Status.SUCCESSFUL:
                return JsonResponse({
                    "ResultCode": 0,
                    "ResultDesc": "Payment already processed.",
                })

            duplicate_receipt = (
                SubscriptionPayment.objects
                .filter(mpesa_receipt_number=receipt)
                .exclude(pk=payment.pk)
                .exists()
            )

            if duplicate_receipt:
                raise SubscriptionError(
                    "This M-Pesa receipt has already been used."
                )

            subscription = payment.subscription

            activate_subscription_after_verified_payment(
                subscription_id=subscription.pk,
                mpesa_receipt_number=receipt,
                amount_paid=received_amount,
            )

            payment.status = SubscriptionPayment.Status.SUCCESSFUL
            payment.mpesa_receipt_number = receipt
            payment.transaction_date = parse_mpesa_transaction_date(transaction_date)
            payment.result_code = "0"
            payment.result_description = "Payment successfully verified."
            payment.save(
                update_fields=[
                    "status",
                    "mpesa_receipt_number",
                    "transaction_date",
                    "result_code",
                    "result_description",
                    "updated_at",
                ]
            )

    except SubscriptionError as error:
        logger.exception(
            "Could not activate subscription for payment %s",
            payment.payment_reference,
        )
        SubscriptionPayment.objects.filter(pk=payment.pk).update(
            result_description=str(error)
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Payment requires manual review.",
        })

    except Exception:
        logger.exception(
            "Unexpected error processing M-Pesa payment %s",
            payment.payment_reference,
        )
        return JsonResponse({
            "ResultCode": 0,
            "ResultDesc": "Payment processing requires review.",
        })

    return JsonResponse({
        "ResultCode": 0,
        "ResultDesc": "Payment successfully processed.",
    })