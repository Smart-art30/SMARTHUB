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
    """
    Activate a pending subscription after the M-Pesa payment has been
    independently verified. Never call this merely because a browser
    redirects to a success page.
    """
    receipt = str(mpesa_receipt_number).strip()
    if not receipt:
        raise InvalidPaymentError("An M-Pesa receipt number is required.")

    amount = _parse_amount(amount_paid)

    subscription = _lock_subscription(subscription_id)

    # Idempotency / duplicate-receipt check.
    existing_payment = SchoolSubscription.objects.filter(
        payment_reference=receipt
    ).first()
    if existing_payment:
        if existing_payment.pk == subscription.pk:
            return subscription
        raise DuplicatePaymentError("This M-Pesa receipt has already been used.")

    if subscription.status != SchoolSubscription.Status.PENDING:
        raise SubscriptionError("Only pending subscriptions can be activated.")

    plan = subscription.plan
    if not plan.is_active:
        raise SubscriptionError("This subscription plan is no longer available.")

    expected_amount = Decimal(str(plan.price_per_month)).quantize(Decimal("0.01"))
    if amount != expected_amount:
        raise InvalidPaymentError(
            f"Incorrect payment amount. Expected {expected_amount}, received {amount}."
        )

    now = timezone.now()
    school = School.objects.select_for_update().get(pk=subscription.school_id)

    # Renewals begin after the current subscription ends.
    latest_active = (
        SchoolSubscription.objects
        .filter(
            school=school,
            status=SchoolSubscription.Status.ACTIVE,
            expires_at__gt=now,
        )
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

    # Keep legacy School.subscription field synchronized.
    school.subscription = plan
    school.save(update_fields=["subscription"])

    return subscription


# ============================================================
# CANCEL PENDING SUBSCRIPTION
# ============================================================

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

    if subscription is None:
        return {
            "is_active": False,
            "subscription": None,
            "plan": None,
            "expires_at": None,
            "days_remaining": 0,
        }

    remaining_seconds = (subscription.expires_at - now).total_seconds()
    days_remaining = max(0, int((remaining_seconds + 86399) // 86400))

    return {
        "is_active": True,
        "subscription": subscription,
        "plan": subscription.plan,
        "expires_at": subscription.expires_at,
        "days_remaining": days_remaining,
    }


def expire_old_pending_subscriptions():
    """
    Automatically cancel pending subscription requests
    after 10 minutes.

    Requests with unresolved or successful M-Pesa payments
    are protected.
    """

    cutoff_time = timezone.now() - timedelta(minutes=10)

    expired_subscriptions = (
        SchoolSubscription.objects
        .filter(
            status=SchoolSubscription.Status.PENDING,
            created_at__lte=cutoff_time,
        )
        .values_list("id", flat=True)
    )

    cancelled_count = 0
    skipped_count = 0

    for subscription_id in expired_subscriptions:
        try:
            cancel_pending_subscription(subscription_id)
            cancelled_count += 1

        except SubscriptionError:
            skipped_count += 1

    return cancelled_count, skipped_count
