from decimal import Decimal, InvalidOperation
from datetime import timedelta
from datetime import timedelta
from django.utils import timezone
from django.db import transaction
from django.db import transaction
from django.utils import timezone
from django.core.exceptions import ValidationError

from schools.models import School,SubscriptionPlan,SchoolSubscription,SubscriptionPayment


# ============================================================
# CUSTOM SUBSCRIPTION ERRORS
# ============================================================

class SubscriptionError(Exception):
    """Base exception for subscription operations."""


class DuplicatePaymentError(SubscriptionError):
    """Raised when a payment reference has already been used."""


class InvalidPaymentError(SubscriptionError):
    """Raised when payment information is invalid."""


# ============================================================
# HELPERS
# ============================================================

def _parse_amount(amount_paid):
    try:
        amount = Decimal(str(amount_paid)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise InvalidPaymentError("Invalid payment amount.")
    if amount <= 0:
        raise InvalidPaymentError("Payment amount must be greater than zero.")
    return amount


def _lock_subscription(subscription_id):
    return (
        SchoolSubscription.objects
        .select_for_update()
        .select_related("school", "plan")
        .get(pk=subscription_id)
    )


# ============================================================
# CREATE PENDING SUBSCRIPTION
# ============================================================

@transaction.atomic
def create_pending_subscription(school, plan):
    """Create a pending subscription before payment begins. Does NOT activate it."""
    school = School.objects.select_for_update().get(pk=school.pk)
    plan = SubscriptionPlan.objects.get(pk=plan.pk, is_active=True)

    if plan.duration_days <= 0:
        raise ValidationError("Subscription duration must be greater than zero.")

    now = timezone.now()
    return SchoolSubscription.objects.create(
        school=school,
        plan=plan,
        starts_at=now,
        expires_at=now + timedelta(days=plan.duration_days),
        status=SchoolSubscription.Status.PENDING,
        amount_paid=Decimal("0.00"),
    )


# ============================================================
# ACTIVATE AFTER VERIFIED PAYMENT
# ============================================================
@transaction.atomic
def activate_subscription_after_verified_payment(
    subscription_id,
    mpesa_receipt_number,
    amount_paid,
):
    receipt = str(mpesa_receipt_number).strip()
    if not receipt:
        raise InvalidPaymentError("An M-Pesa receipt number is required.")

    amount = _parse_amount(amount_paid)
    now = timezone.now()

    subscription = _lock_subscription(subscription_id)

    # Idempotency
    existing = SchoolSubscription.objects.filter(payment_reference=receipt).first()
    if existing:
        if existing.pk == subscription.pk:
            return subscription
        raise DuplicatePaymentError("This M-Pesa receipt has already been used.")

    # Allow PENDING (normal) or recently-CANCELLED (auto-cancel race)
    if subscription.status == SchoolSubscription.Status.PENDING:
        pass
    elif subscription.status == SchoolSubscription.Status.CANCELLED:
        if now - subscription.updated_at > timedelta(hours=1):
            raise SubscriptionError("Subscription was cancelled too long ago.")
    else:
        raise SubscriptionError("Only pending subscriptions can be activated.")

    # ---- THE PLAN IS subscription.plan — never re-selected ----
    plan = subscription.plan
    if not plan.is_active:
        raise SubscriptionError("Subscription plan is no longer available.")

    expected_amount = Decimal(str(plan.price_per_month)).quantize(Decimal("0.01"))
    if amount != expected_amount:
        raise InvalidPaymentError(
            f"Incorrect payment amount. Expected {expected_amount}, received {amount}."
        )

    school = School.objects.select_for_update().get(pk=subscription.school_id)

    # Renewal: start after any OTHER active subscription
    latest_active = (
        SchoolSubscription.objects
        .filter(
            school=school,
            status=SchoolSubscription.Status.ACTIVE,
            expires_at__gt=now,
        )
        .exclude(pk=subscription.pk)   # <-- don't count self
        .order_by("-expires_at")
        .first()
    )
    starts_at = max(now, latest_active.expires_at) if latest_active else now
    expires_at = starts_at + timedelta(days=plan.duration_days)

    subscription.starts_at = starts_at
    subscription.expires_at = expires_at
    subscription.status = SchoolSubscription.Status.ACTIVE
    subscription.amount_paid = amount
    subscription.payment_reference = receipt
    subscription.save(update_fields=[
        "starts_at", "expires_at", "status",
        "amount_paid", "payment_reference", "updated_at",
    ])

    # Keep legacy School.subscription in sync (this is the plan the user paid for)
    school.subscription = plan
    school.save(update_fields=["subscription"])

    return subscription
# ============================================================
# CANCEL PENDING SUBSCRIPTION SAFELY
# ============================================================

@transaction.atomic
def cancel_pending_subscription(subscription_id):
    """
    Cancel a pending subscription only when there is no successful
    or unresolved M-Pesa payment associated with it.

    Payment history is preserved.
    """

    # Lock payment records first, matching the callback's lock order.
    payments = list(
        SubscriptionPayment.objects
        .select_for_update()
        .filter(subscription_id=subscription_id)
        .order_by("pk")
    )

    # Lock the subscription.
    subscription = _lock_subscription(subscription_id)

    if subscription.status != SchoolSubscription.Status.PENDING:
        raise SubscriptionError(
            "Only pending subscriptions can be cancelled."
        )

    # Never cancel a subscription with a successful payment.
    if any(
        payment.status == SubscriptionPayment.Status.SUCCESSFUL
        for payment in payments
    ):
        raise SubscriptionError(
            "This subscription has a successful payment. "
            "It cannot be cancelled."
        )

    # Do not cancel while M-Pesa is still processing a payment.
    unresolved_statuses = {
        SubscriptionPayment.Status.INITIATED,
        SubscriptionPayment.Status.PENDING,
    }

    if any(payment.status in unresolved_statuses for payment in payments):
        raise SubscriptionError(
            "This subscription has an unresolved M-Pesa payment. "
            "Verify the transaction before cancelling it."
        )

    subscription.status = SchoolSubscription.Status.CANCELLED
    subscription.save(update_fields=["status", "updated_at"])

    return subscription


# ============================================================
# EXPIRE OLD SUBSCRIPTIONS
# ============================================================

def expire_old_subscriptions():
    """Mark active subscriptions as expired when their expiry date has passed."""
    now = timezone.now()
    return (
        SchoolSubscription.objects
        .filter(status=SchoolSubscription.Status.ACTIVE, expires_at__lte=now)
        .update(status=SchoolSubscription.Status.EXPIRED, updated_at=now)
    )


# ============================================================
# GET SCHOOL SUBSCRIPTION STATUS
# ============================================================
def get_school_subscription_status(school):
    """Return the school's current subscription information."""
    now = timezone.now()

    # 1. Active subscription?
    subscription = (
        SchoolSubscription.objects
        .filter(
            school=school,
            status=SchoolSubscription.Status.ACTIVE,
            starts_at__lte=now,
            expires_at__gt=now,
        )
        .select_related("plan")
        .order_by("-expires_at")
        .first()
    )

    if subscription is not None:
        remaining_seconds = (subscription.expires_at - now).total_seconds()
        days_remaining = max(0, int((remaining_seconds + 86399) // 86400))
        return {
            "is_active": True,
            "subscription": subscription,
            "plan": subscription.plan,
            "expires_at": subscription.expires_at,
            "days_remaining": days_remaining,
            "is_processing": False,
            "pending_subscription_id": None,
        }

    # 2. No active — check for pending (payment in flight).
    pending = (
        SchoolSubscription.objects
        .filter(
            school=school,
            status=SchoolSubscription.Status.PENDING,
        )
        .select_related("plan")
        .order_by("-created_at")
        .first()
    )

    if pending is not None:
        return {
            "is_active": False,
            "subscription": None,
            "plan": pending.plan,
            "expires_at": None,
            "days_remaining": 0,
            "is_processing": True,
            "pending_subscription_id": pending.pk,
        }

    # 3. Nothing — no subscription at all.
    return {
        "is_active": False,
        "subscription": None,
        "plan": None,
        "expires_at": None,
        "days_remaining": 0,
        "is_processing": False,
        "pending_subscription_id": None,
    }
def expire_old_pending_subscriptions(pending_minutes=30):
    """
    Auto-cancel pending subscriptions with no payment activity
    after `pending_minutes`.

    Subscriptions with any SubscriptionPayment row (INITIATED, PENDING,
    SUCCESSFUL, FAILED) are protected — the cancel_pending_subscription
    check handles this internally, but we filter here too for efficiency.
    """
    cutoff_time = timezone.now() - timedelta(minutes=pending_minutes)

    # Subscriptions that have at least one payment row are protected.
    protected_ids = set(
        SubscriptionPayment.objects
        .filter(subscription__status=SchoolSubscription.Status.PENDING)
        .values_list("subscription_id", flat=True)
        .distinct()
    )

    expired_ids = (
        SchoolSubscription.objects
        .filter(
            status=SchoolSubscription.Status.PENDING,
            created_at__lte=cutoff_time,
        )
        .exclude(pk__in=protected_ids)
        .values_list("id", flat=True)
    )

    cancelled_count = 0
    skipped_count = 0

    for subscription_id in expired_ids:
        try:
            cancel_pending_subscription(subscription_id)
            cancelled_count += 1
        except SubscriptionError:
            skipped_count += 1

    return cancelled_count, skipped_count