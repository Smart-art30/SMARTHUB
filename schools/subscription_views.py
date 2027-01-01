# schools/subscription_views.py
from functools import wraps
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import get_user_school

from .models import (
    School,
    SubscriptionPlan,
    SchoolSubscription,
    SubscriptionPayment,
)
from .mpesa_helpers import normalize_mpesa_phone
from .mpesa_services import initiate_stk_push, MpesaError
from .subscription_services import create_pending_subscription


# =====================================================
# SUPER ADMIN ACCESS CONTROL
# =====================================================

def is_super_admin(user):
    return user.is_authenticated and (
        user.is_superuser or user.role == "superadmin"
    )


def super_admin_required(view_func):
    @wraps(view_func)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not is_super_admin(request.user):
            messages.error(
                request,
                "You are not authorised to access subscription management.",
            )
            return redirect("dashboard:dashboard_redirect")
        return view_func(request, *args, **kwargs)
    return wrapper


# =====================================================
# SUBSCRIPTION MANAGEMENT DASHBOARD
# =====================================================

@super_admin_required
def subscription_management(request):
    now = timezone.now()

    schools = (
        School.objects
        .select_related("subscription")
        .prefetch_related(
            "subscriptions",
            "subscriptions__plan",
        )
        .order_by("name")
    )

    # Search
    search = request.GET.get("q", "").strip()
    if search:
        schools = schools.filter(
            Q(name__icontains=search)
            | Q(code__icontains=search)
            | Q(email__icontains=search)
            | Q(phone__icontains=search)
        )

    # Status filter
    selected_status = request.GET.get("status", "").strip().upper()
    if selected_status == "ACTIVE":
        schools = schools.filter(
            subscriptions__status=SchoolSubscription.Status.ACTIVE,
            subscriptions__starts_at__lte=now,
            subscriptions__expires_at__gt=now,
        )
    elif selected_status == "PENDING":
        schools = schools.filter(
            subscriptions__status=SchoolSubscription.Status.PENDING
        )
    elif selected_status == "EXPIRED":
        schools = schools.filter(
            Q(subscriptions__status=SchoolSubscription.Status.EXPIRED)
            | Q(
                subscriptions__status=SchoolSubscription.Status.ACTIVE,
                subscriptions__expires_at__lte=now,
            )
        )
    elif selected_status == "NONE":
        schools = schools.exclude(
            subscriptions__status=SchoolSubscription.Status.ACTIVE,
            subscriptions__starts_at__lte=now,
            subscriptions__expires_at__gt=now,
        )

    schools = schools.distinct()

    # Summary counts
    active = SchoolSubscription.objects.filter(
        status=SchoolSubscription.Status.ACTIVE,
        starts_at__lte=now,
        expires_at__gt=now,
    ).count()

    pending = SchoolSubscription.objects.filter(
        status=SchoolSubscription.Status.PENDING
    ).count()

    expired = SchoolSubscription.objects.filter(
        Q(status=SchoolSubscription.Status.EXPIRED)
        | Q(
            status=SchoolSubscription.Status.ACTIVE,
            expires_at__lte=now,
        )
    ).count()

    total_schools = School.objects.count()

    # Active plans
    plans = SubscriptionPlan.objects.filter(
        is_active=True
    ).order_by("price_per_month")

    # Pagination
    paginator = Paginator(schools, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "schools": page_obj,
        "page_obj": page_obj,
        "plans": plans,
        "now": now,
        "total_schools": total_schools,
        "active_subscriptions": active,
        "pending_subscriptions": pending,
        "expired_subscriptions": expired,
        "search": search,
        "selected_status": selected_status,
    }

    return render(
        request,
        "schools/subscription_management.html",
        context,
    )


# =====================================================
# SCHOOL SUBSCRIPTION HISTORY (super admin)
# =====================================================

@super_admin_required
def school_subscription_detail(request, school_id):
    school = get_object_or_404(School, pk=school_id)
    now = timezone.now()

    subscriptions = (
        SchoolSubscription.objects
        .filter(school=school)
        .select_related("plan", "school")
        .order_by("-created_at")
    )

    active_subscription = subscriptions.filter(
        status=SchoolSubscription.Status.ACTIVE,
        starts_at__lte=now,
        expires_at__gt=now,
    ).first()

    plans = SubscriptionPlan.objects.filter(
        is_active=True
    ).order_by("price_per_month")

    context = {
        "school": school,
        "subscriptions": subscriptions,
        "active_subscription": active_subscription,
        "plans": plans,
        "now": now,
    }

    return render(
        request,
        "schools/school_subscription_detail.html",
        context,
    )


# =====================================================
# CREATE PENDING SUBSCRIPTION (super admin)
# =====================================================

@super_admin_required
@require_POST
def create_school_subscription(request, school_id=None):
    if school_id is None:
        school_id = request.POST.get("school_id")

    if not school_id:
        messages.error(request, "Please select a school.")
        return redirect("subscriptions:subscription_management")

    school = get_object_or_404(School, pk=school_id)

    plan_id = request.POST.get("plan_id")
    if not plan_id:
        messages.error(request, "Please select a subscription plan.")
        return redirect(
            "subscriptions:school_subscription_detail",
            school_id=school.id,
        )

    plan = get_object_or_404(SubscriptionPlan, pk=plan_id, is_active=True)

    try:
        subscription = create_pending_subscription(school=school, plan=plan)
        messages.success(
            request,
            f"Pending subscription created for {school.name}. "
            f"Reference ID: {subscription.pk}. "
            "It will become active after verified payment.",
        )
    except (ValidationError, ValueError) as error:
        messages.error(request, f"Could not create subscription: {error}")

    return redirect(
        "subscriptions:school_subscription_detail",
        school_id=school.id,
    )


# =====================================================
# SCHOOL ADMIN SUBSCRIPTION RENEWAL (history page)
# =====================================================

@login_required
def subscription_renewal(request):
    user = request.user

    if user.role != "schooladmin":
        return redirect("dashboard:dashboard_redirect")

    school = get_user_school(user)
    if not school:
        messages.error(
            request,
            "Your account is not currently assigned to a school.",
        )
        return redirect("dashboard:dashboard_redirect")

    now = timezone.now()

    active_subscription = (
        SchoolSubscription.objects.filter(
            school=school,
            status=SchoolSubscription.Status.ACTIVE,
            starts_at__lte=now,
            expires_at__gt=now,
        )
        .select_related("plan")
        .order_by("-expires_at")
        .first()
    )

    payment_queryset = SubscriptionPayment.objects.order_by(
        "-created_at", "-pk"
    )

    subscriptions = list(
        SchoolSubscription.objects.filter(school=school)
        .select_related("plan")
        .prefetch_related(
            Prefetch(
                "payments",
                queryset=payment_queryset,
                to_attr="payment_attempts",
            )
        )
        .order_by("-created_at")
    )

    unresolved_statuses = {
        SubscriptionPayment.Status.INITIATED,
        SubscriptionPayment.Status.PENDING,
    }

    for subscription in subscriptions:
        attempts = subscription.payment_attempts
        subscription.latest_payment = attempts[0] if attempts else None
        subscription.has_unresolved_payment = any(
            payment.status in unresolved_statuses
            for payment in attempts
        )
        subscription.has_successful_payment = any(
            payment.status == SubscriptionPayment.Status.SUCCESSFUL
            for payment in attempts
        )
        subscription.can_retry_payment = (
            subscription.status == SchoolSubscription.Status.PENDING
            and not subscription.has_unresolved_payment
            and not subscription.has_successful_payment
        )

    plans = SubscriptionPlan.objects.filter(
        is_active=True
    ).order_by("price_per_month")

    context = {
        "school": school,
        "active_subscription": active_subscription,
        "subscriptions": subscriptions,
        "plans": plans,
        "now": now,
    }

    return render(
        request,
        "schools/subscription_renewal.html",
        context,
    )


# =====================================================
# SCHOOL ADMIN: CHECK M-PESA PAYMENT STATUS (polling)
# =====================================================

@login_required
@require_GET
def check_subscription_payment_status(request, payment_id):
    if request.user.role != "schooladmin":
        return JsonResponse({"error": "Unauthorised access."}, status=403)

    school = get_user_school(request.user)
    if not school:
        return JsonResponse({"error": "School not found."}, status=403)

    payment = get_object_or_404(
        SubscriptionPayment.objects.select_related("subscription"),
        pk=payment_id,
        school=school,
    )

    subscription = payment.subscription
    now = timezone.now()
    is_active = (
        subscription.status == SchoolSubscription.Status.ACTIVE
        and subscription.starts_at <= now
        and subscription.expires_at > now
    )

    return JsonResponse({
        "payment_status": payment.status,
        "subscription_status": subscription.status,
        "active": is_active,
        "receipt": payment.mpesa_receipt_number or "",
        "result_description": payment.result_description or "",
    })


# =====================================================
# SUBSCRIPTION EXPIRED / RESTRICTED PAGE
# =====================================================

@login_required
def subscription_expired(request):
    user = request.user

    if user.is_superuser or user.role in [
        "superadmin",
        "chiefexercutiveofficer",
    ]:
        return redirect("dashboard:dashboard_redirect")

    school = get_user_school(user)
    active_subscription = None

    if school:
        now = timezone.now()
        active_subscription = SchoolSubscription.objects.filter(
            school=school,
            status=SchoolSubscription.Status.ACTIVE,
            starts_at__lte=now,
            expires_at__gt=now,
        ).select_related("plan").first()

    if active_subscription:
        return redirect("dashboard:dashboard_redirect")

    context = {
        "school": school,
        "user": user,
    }

    return render(
        request,
        "schools/subscription_expired.html",
        context,
    )


# =====================================================
# SCHOOL ADMIN: REQUEST SUBSCRIPTION RENEWAL
# =====================================================

@login_required
@require_POST
def request_subscription_renewal(request):
    if request.user.role != "schooladmin":
        messages.error(request, "You are not authorised to request renewal.")
        return redirect("dashboard:dashboard_redirect")

    school = get_user_school(request.user)
    if not school:
        messages.error(request, "Your account is not assigned to a school.")
        return redirect("dashboard:dashboard_redirect")

    plan_id = request.POST.get("plan_id")
    if not plan_id:
        messages.error(request, "Please select a subscription plan.")
        return redirect("subscriptions:renewal")

    plan = get_object_or_404(SubscriptionPlan, pk=plan_id, is_active=True)

    # Avoid creating duplicate pending requests for the same school.
    existing_pending = SchoolSubscription.objects.filter(
        school=school,
        status=SchoolSubscription.Status.PENDING,
    ).exists()

    if existing_pending:
        messages.warning(
            request,
            "Your school already has a pending subscription request. "
            "Please complete its payment or contact the Super Admin.",
        )
        return redirect("subscriptions:renewal")

    try:
        subscription = create_pending_subscription(school=school, plan=plan)
        messages.success(
            request,
            f"Renewal request created successfully. "
            f"Reference: {subscription.pk}. "
            "Proceed with the payment instructions provided by your administrator.",
        )
    except (ValidationError, ValueError) as error:
        messages.error(request, f"Could not create renewal request: {error}")

    return redirect("subscriptions:renewal")


# =====================================================
# SCHOOL ADMIN: INITIATE SUBSCRIPTION M-PESA PAYMENT
# =====================================================

@login_required
@require_POST
def initiate_subscription_payment(request):
    """
    Plan is chosen by the user on the pricing page (plan_id POST field).
    This is the ONLY place plan is chosen. Everything downstream
    (subscription, payment, activation) is bound to this plan.
    """
    # --- 0. Validate callback config FIRST, before any DB writes ---
    callback_base = getattr(settings, "MPESA_CALLBACK_BASE_URL", "").rstrip("/")
    if not callback_base:
        return JsonResponse(
            {"error": "Payment service is not configured. Contact support."},
            status=500,
        )

    # --- 1. Validate school ---
    school = getattr(request.user, "school", None)
    if school is None:
        return JsonResponse({"error": "No school assigned."}, status=403)

    # --- 2. Resolve plan ---
    plan_id = request.POST.get("plan_id")
    if not plan_id:
        return JsonResponse({"error": "No plan selected."}, status=400)
    try:
        plan = SubscriptionPlan.objects.get(pk=plan_id, is_active=True)
    except SubscriptionPlan.DoesNotExist:
        return JsonResponse({"error": "Selected plan is not available."}, status=404)

    # --- 3. Normalize phone ---
    phone = normalize_mpesa_phone(request.POST.get("phone_number"))
    if not phone:
        return JsonResponse({"error": "Invalid phone number."}, status=400)

    # --- 4. Create PENDING subscription bound to THIS plan ---
    subscription = create_pending_subscription(school=school, plan=plan)

    # --- 5. Create payment row BEFORE STK push ---
    amount = Decimal(str(plan.price_per_month)).quantize(Decimal("0.01"))
    payment = SubscriptionPayment.objects.create(
        school=school,
        subscription=subscription,
        phone_number=phone,
        amount=amount,
        status=SubscriptionPayment.Status.INITIATED,
        payment_reference=f"SUB-{subscription.pk}-{int(timezone.now().timestamp())}",
    )

    # --- 6. Send STK push ---
    callback_url = f"{callback_base}{reverse('subscriptions:mpesa_callback')}"
    try:
        stk = initiate_stk_push(
            phone_number=phone,
            amount=amount,
            account_reference=str(payment.payment_reference)[:12],
            description=f"Subscription {plan.name}"[:13],
            callback_url=callback_url,
        )
    except MpesaError as error:
        payment.status = SubscriptionPayment.Status.FAILED
        payment.result_description = f"STK push failed: {error}"
        payment.save(update_fields=["status", "result_description", "updated_at"])
        # Cancel the orphaned pending subscription so the user isn't
        # stuck on a "processing" page for a payment that never happened.
        subscription.status = SchoolSubscription.Status.CANCELLED
        subscription.save(update_fields=["status", "updated_at"])
        return JsonResponse({"error": "Could not initiate payment."}, status=502)

    payment.checkout_request_id = stk.get("CheckoutRequestID")
    payment.merchant_request_id = stk.get("MerchantRequestID")
    payment.status = SubscriptionPayment.Status.PENDING
    payment.result_description = stk.get("CustomerMessage", "STK push sent.")
    payment.save(update_fields=[
        "checkout_request_id",
        "merchant_request_id",
        "status",
        "result_description",
        "updated_at",
    ])

    return JsonResponse({
        "subscription_id": subscription.pk,
        "payment_id": payment.pk,
        "plan_id": plan.pk,
        "checkout_request_id": payment.checkout_request_id,
        "status": payment.status,
    }, status=202)