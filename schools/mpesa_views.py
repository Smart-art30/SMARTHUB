# views.py  (M-Pesa payments file)
import json
import logging
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta
from .mpesa_helpers import normalize_mpesa_phone
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_GET

from .models import SubscriptionPayment, SchoolSubscription, SubscriptionPlan
from .mpesa_services import initiate_stk_push, query_stk_push, MpesaError
from .subscription_services import (
    activate_subscription_after_verified_payment,
    create_pending_subscription,
    get_school_subscription_status,
    SubscriptionError,
    DuplicatePaymentError,
    InvalidPaymentError,
)

logger = logging.getLogger(__name__)


# ============================================================
# HELPERS
# ============================================================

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
    metadata = callback.get("CallbackMetadata", {}) or {}
    items = metadata.get("Item", []) or []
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


def _ack(desc="Callback received."):
    """200 to Safaricom — we have terminally handled the callback."""
    return JsonResponse({"ResultCode": 0, "ResultDesc": desc})


def _retry(desc="Temporary processing error, please retry."):
    """500 so Safaricom retries the callback."""
    return JsonResponse({"ResultCode": 1, "ResultDesc": desc}, status=500)


# ============================================================
# PAYMENT INITIATION
# ============================================================

@require_POST
def initiate_subscription_payment(request):
    """
    Called when the user clicks "Pay". Creates:
      1. A PENDING SchoolSubscription
      2. A SubscriptionPayment row (status=INITIATED) BEFORE the STK push
      3. Sends the STK push, then sets payment PENDING with CheckoutRequestID

    Creating the payment row before the STK push means the 10/30-minute
    auto-cancel sees payment activity and will NOT cancel the subscription.
    """
    school = request.user.school
    plan_id = request.POST.get("plan_id")
    phone_raw = request.POST.get("phone_number")

    phone = normalize_mpesa_phone(phone_raw)
    if not phone:
        return JsonResponse({"error": "Invalid phone number."}, status=400)

    try:
        plan = SubscriptionPlan.objects.get(pk=plan_id, is_active=True)
    except SubscriptionPlan.DoesNotExist:
        return JsonResponse({"error": "Plan not available."}, status=404)

    subscription = create_pending_subscription(school=school, plan=plan)

    amount = Decimal(str(plan.price_per_month)).quantize(Decimal("0.01"))
    payment = SubscriptionPayment.objects.create(
        school=school,
        subscription=subscription,
        #plan=plan,
        phone_number=phone,
        amount=amount,
        status=SubscriptionPayment.Status.INITIATED,
        payment_reference=f"SUB-{subscription.pk}-{int(timezone.now().timestamp())}",
    )

    try:
        stk = initiate_stk_push(
            phone_number=phone,
            amount=amount,
            account_reference=str(payment.payment_reference)[:12],
            description=f"Subscription {plan.name}"[:13],
            callback_url=request.build_absolute_uri(reverse("mpesa_stk_callback")),
        )
    except MpesaError as error:
        payment.status = SubscriptionPayment.Status.FAILED
        payment.result_description = f"STK push failed: {error}"
        payment.save(update_fields=["status", "result_description", "updated_at"])
        return JsonResponse({"error": "Could not initiate payment."}, status=502)

    payment.checkout_request_id = stk.get("CheckoutRequestID")
    payment.merchant_request_id = stk.get("MerchantRequestID")
    payment.status = SubscriptionPayment.Status.PENDING
    payment.result_description = stk.get("CustomerMessage", "STK push sent.")
    payment.save(update_fields=[
        "checkout_request_id", "merchant_request_id",
        "status", "result_description", "updated_at",
    ])

    return JsonResponse({
        "subscription_id": subscription.pk,
        "payment_id": payment.pk,
        "checkout_request_id": payment.checkout_request_id,
        "status": payment.status,
    }, status=202)


# ============================================================
# M-PESA CALLBACK  — THE VALIDATOR
# ============================================================
# This is the ONLY place that validates payment and opens the dashboard.
# It trusts the callback payload (ResultCode + CallbackMetadata) and does
# NOT call query_stk_push. That query is unreliable right after a callback
# and was the cause of payments sticking at "processing".

@csrf_exempt
@require_POST
def mpesa_stk_callback(request):
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"ResultCode": 1, "ResultDesc": "Invalid callback data."}, status=400
        )

    callback = payload.get("Body", {}).get("stkCallback", {}) or {}
    checkout_request_id = callback.get("CheckoutRequestID")
    if not checkout_request_id:
        return JsonResponse(
            {"ResultCode": 1, "ResultDesc": "Missing Checkout Request ID."}, status=400
        )

    payment_pk = (
        SubscriptionPayment.objects
        .filter(checkout_request_id=checkout_request_id)
        .values_list("pk", flat=True)
        .first()
    )
    if not payment_pk:
        logger.warning("Unknown CheckoutRequestID: %s", checkout_request_id)
        return _ack("Unknown checkout ID acknowledged.")

    try:
        with transaction.atomic():
            payment = (
                SubscriptionPayment.objects
                .select_for_update()
                .select_related("subscription", "plan", "school")
                .get(pk=payment_pk)
            )

            if payment.status == SubscriptionPayment.Status.SUCCESSFUL:
                return _ack("Payment already processed.")
            if payment.status == SubscriptionPayment.Status.FAILED:
                payment.raw_callback = payload
                payment.save(update_fields=["raw_callback", "updated_at"])
                return _ack("Payment previously failed.")

            payment.raw_callback = payload
            payment.save(update_fields=["raw_callback", "updated_at"])

            callback_result_code = str(callback.get("ResultCode", ""))
            if callback_result_code != "0":
                payment.status = SubscriptionPayment.Status.FAILED
                payment.result_code = callback_result_code
                payment.result_description = callback.get("ResultDesc", "Payment failed.")
                payment.save(update_fields=[
                    "status", "result_code", "result_description", "updated_at",
                ])
                return _ack("Failed payment recorded.")

            metadata = get_callback_metadata(callback)
            receipt = str(metadata.get("MpesaReceiptNumber") or "").strip()
            callback_amount = metadata.get("Amount")
            callback_phone = metadata.get("PhoneNumber")
            transaction_date = metadata.get("TransactionDate")

            if not receipt or callback_amount is None:
                payment.status = SubscriptionPayment.Status.FAILED
                payment.result_description = "Callback missing receipt or amount."
                payment.save(update_fields=["status", "result_description", "updated_at"])
                return _ack("Incomplete callback recorded.")

            try:
                received_amount = Decimal(str(callback_amount)).quantize(Decimal("0.01"))
            except (InvalidOperation, TypeError, ValueError):
                payment.status = SubscriptionPayment.Status.FAILED
                payment.result_description = "Invalid callback amount."
                payment.save(update_fields=["status", "result_description", "updated_at"])
                return _ack("Invalid amount recorded.")

            cb_phone = normalize_mpesa_phone(callback_phone)
            expected_phone = normalize_mpesa_phone(payment.phone_number)
            if not cb_phone or cb_phone != expected_phone:
                payment.status = SubscriptionPayment.Status.FAILED
                payment.result_description = "Phone number mismatch."
                payment.save(update_fields=["status", "result_description", "updated_at"])
                return _ack("Phone mismatch recorded.")

            if received_amount != payment.amount:
                payment.status = SubscriptionPayment.Status.FAILED
                payment.result_description = (
                    f"Amount mismatch: expected {payment.amount}, got {received_amount}."
                )
                payment.save(update_fields=["status", "result_description", "updated_at"])
                return _ack("Amount mismatch recorded.")

            duplicate = (
                SubscriptionPayment.objects
                .filter(mpesa_receipt_number=receipt)
                .exclude(pk=payment.pk)
                .exists()
            )
            if duplicate:
                payment.status = SubscriptionPayment.Status.FAILED
                payment.result_description = "Receipt already used."
                payment.save(update_fields=["status", "result_description", "updated_at"])
                return _ack("Duplicate receipt recorded.")

            # ---- ACTIVATE using the plan bound to this payment ----
            # NOTE: do NOT pass a plan in — activation reads it from
            # payment.subscription.plan, which was set at initiation.
            try:
                activate_subscription_after_verified_payment(
                    subscription_id=payment.subscription_id,
                    mpesa_receipt_number=receipt,
                    amount_paid=received_amount,
                )
            except (DuplicatePaymentError, InvalidPaymentError, SubscriptionError) as error:
                logger.exception("Activation failed for %s: %s",
                                 payment.payment_reference, error)
                payment.status = SubscriptionPayment.Status.FAILED
                payment.result_description = f"Activation failed: {error}"
                payment.save(update_fields=["status", "result_description", "updated_at"])
                return _ack("Activation failed, recorded for review.")

            payment.status = SubscriptionPayment.Status.SUCCESSFUL
            payment.mpesa_receipt_number = receipt
            payment.transaction_date = parse_mpesa_transaction_date(transaction_date)
            payment.result_code = "0"
            payment.result_description = "Payment successfully verified."
            payment.save(update_fields=[
                "status", "mpesa_receipt_number", "transaction_date",
                "result_code", "result_description", "updated_at",
            ])

            return _ack("Payment successfully processed.")

    except Exception:
        logger.exception("Transient error processing callback %s",
                         checkout_request_id)
        return _retry()
# ============================================================
# PAYMENT STATUS POLLING (frontend "processing" page)
# ============================================================

@require_GET
def payment_status(request, payment_id):
    """
    Frontend polls this every 2 seconds. As soon as the callback commits,
    this returns payment_status=SUCCESSFUL and a redirect_url.
    """
    try:
        payment = SubscriptionPayment.objects.select_related(
            "subscription", "subscription__plan"
        ).get(pk=payment_id)
    except SubscriptionPayment.DoesNotExist:
        return JsonResponse({"error": "Not found."}, status=404)

    subscription = payment.subscription
    data = {
        "payment_status": payment.status,
        "result_description": payment.result_description,
        "subscription_id": subscription.pk if subscription else None,
        "subscription_status": subscription.status if subscription else None,
    }
    if payment.status == SubscriptionPayment.Status.SUCCESSFUL and subscription:
        data["redirect_url"] = reverse("school_dashboard")
    return JsonResponse(data)


# ============================================================
# DASHBOARD GATE
# ============================================================

def school_dashboard(request):
    school = request.user.school
    status = get_school_subscription_status(school)

    if status["is_active"]:
        return render(request, "schools/dashboard.html", {
            "subscription_status": status,
            "is_active": True,
        })

    if status.get("is_processing"):
        return render(request, "schools/subscription_processing.html", {
            "subscription_status": status,
        })

    plans = SubscriptionPlan.objects.filter(is_active=True)
    return render(request, "schools/subscription_required.html", {
        "subscription_status": status,
        "plans": plans,
    })


# ============================================================
# RECONCILIATION JOB (safety net for missed callbacks)
# ============================================================

def reconcile_pending_payments(max_age_minutes=2, max_lookback_hours=24):
    """
    Run every 1-2 minutes (cron / Celery beat). Polls Safaricom for PENDING
    payments whose callback never arrived, and activates/expires them.
    This is the ONLY place query_stk_push is used.
    """
    now = timezone.now()
    cutoff = now - timedelta(minutes=max_age_minutes)
    lookback = now - timedelta(hours=max_lookback_hours)

    pending_ids = list(
        SubscriptionPayment.objects
        .filter(
            status=SubscriptionPayment.Status.PENDING,
            created_at__lte=cutoff,
            created_at__gte=lookback,
        )
        .values_list("pk", flat=True)
    )

    processed = still_pending = failed = 0

    for payment_id in pending_ids:
        try:
            payment = SubscriptionPayment.objects.select_related(
                "subscription", "plan"
            ).get(pk=payment_id)
        except SubscriptionPayment.DoesNotExist:
            continue

        if not payment.checkout_request_id:
            payment.status = SubscriptionPayment.Status.FAILED
            payment.result_description = "No checkout ID to reconcile."
            payment.save(update_fields=["status", "result_description", "updated_at"])
            failed += 1
            continue

        try:
            result = query_stk_push(payment.checkout_request_id)
        except MpesaError as error:
            logger.warning("Reconcile query failed for %s: %s",
                           payment.payment_reference, error)
            still_pending += 1
            continue

        result_code = str(result.get("ResultCode", ""))

        if result_code in {"1032", "1037", "1", ""}:
            still_pending += 1
            continue

        if result_code != "0":
            with transaction.atomic():
                p = SubscriptionPayment.objects.select_for_update().get(pk=payment.pk)
                if p.status != SubscriptionPayment.Status.PENDING:
                    continue
                p.status = SubscriptionPayment.Status.FAILED
                p.result_code = result_code
                p.result_description = result.get("ResultDesc", "STK query reports failure.")
                p.save(update_fields=[
                    "status", "result_code", "result_description", "updated_at",
                ])
            failed += 1
            continue

        # Success — extract receipt from query response.
        metadata = result.get("CallbackMetadata") or {}
        items = metadata.get("Item", []) if isinstance(metadata, dict) else []
        values = {i.get("Name"): i.get("Value") for i in items if i.get("Name")}
        receipt = values.get("MpesaReceiptNumber")

        if not receipt:
            logger.warning(
                "STK query succeeded but no receipt for %s; manual review needed.",
                payment.payment_reference,
            )
            still_pending += 1
            continue

        try:
            with transaction.atomic():
                p = (
                    SubscriptionPayment.objects
                    .select_for_update()
                    .select_related("subscription")
                    .get(pk=payment.pk)
                )
                if p.status != SubscriptionPayment.Status.PENDING:
                    continue
                activate_subscription_after_verified_payment(
                    subscription_id=p.subscription_id,
                    mpesa_receipt_number=receipt,
                    amount_paid=p.amount,
                )
                p.status = SubscriptionPayment.Status.SUCCESSFUL
                p.mpesa_receipt_number = receipt
                p.result_code = "0"
                p.result_description = "Reconciled from STK query."
                p.save(update_fields=[
                    "status", "mpesa_receipt_number",
                    "result_code", "result_description", "updated_at",
                ])
            processed += 1
        except Exception:
            logger.exception("Reconcile activation failed for %s",
                             payment.payment_reference)
            failed += 1

    return {"processed": processed, "still_pending": still_pending, "failed": failed}