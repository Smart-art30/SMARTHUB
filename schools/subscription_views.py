
from functools import wraps
from decimal import Decimal
from django.db.models import Prefetch
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.decorators.http import require_GET, require_POST
from accounts.decorators import get_user_school
from django.urls import reverse
from .models import (
    School,
    SubscriptionPlan,
    SchoolSubscription,
    SubscriptionPayment,
)

from .subscription_services import create_pending_subscription
from .mpesa_services import initiate_stk_push, MpesaError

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

    # -------------------------------------------------
    # SCHOOL LIST
    # -------------------------------------------------

    schools = (
        School.objects
        .select_related("subscription")
        .prefetch_related(
            "subscriptions",
            "subscriptions__plan",
        )
        .order_by("name")
    )

    # -------------------------------------------------
    # SEARCH
    # -------------------------------------------------

    search = request.GET.get("q", "").strip()

    if search:
        schools = schools.filter(
            Q(name__icontains=search)
            | Q(code__icontains=search)
            | Q(email__icontains=search)
            | Q(phone__icontains=search)
        )

    # -------------------------------------------------
    # SUBSCRIPTION STATUS FILTER
    # -------------------------------------------------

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
            Q(
                subscriptions__status=SchoolSubscription.Status.EXPIRED
            )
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

    # -------------------------------------------------
    # SUBSCRIPTION SUMMARY
    # -------------------------------------------------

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

    # -------------------------------------------------
    # ACTIVE PLANS
    # -------------------------------------------------

    plans = SubscriptionPlan.objects.filter(
        is_active=True
    ).order_by("price_per_month")

    # -------------------------------------------------
    # PAGINATION
    # -------------------------------------------------

    paginator = Paginator(schools, 20)

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    # -------------------------------------------------
    # CONTEXT
    # -------------------------------------------------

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
# SCHOOL SUBSCRIPTION HISTORY
# =====================================================
@super_admin_required
def school_subscription_detail(request, school_id):

    school = get_object_or_404(
        School,
        pk=school_id,
    )

    # Retrieve all subscription records for this school
    subscriptions = (
        SchoolSubscription.objects
        .filter(school=school)
        .select_related("plan", "school")
        .order_by("-created_at")
    )

    # Get the current date and time
    now = timezone.now()

    # Find the currently valid subscription
    active_subscription = subscriptions.filter(
        status=SchoolSubscription.Status.ACTIVE,
        starts_at__lte=now,
        expires_at__gt=now,
    ).first()

    # Retrieve available subscription plans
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
# CREATE PENDING SUBSCRIPTION
# =====================================================

@super_admin_required
@require_POST
def create_school_subscription(request, school_id=None):

    # If school_id comes from the URL, use it.
    # Otherwise, get the selected school from the dashboard form.

    if school_id is None:
        school_id = request.POST.get("school_id")

    if not school_id:
        messages.error(
            request,
            "Please select a school.",
        )
        return redirect("subscriptions:subscription_management")

    school = get_object_or_404(
        School,
        pk=school_id,
    )

    plan_id = request.POST.get("plan_id")

    if not plan_id:
        messages.error(
            request,
            "Please select a subscription plan.",
        )

        return redirect(
            "subscriptions:school_subscription_detail",
            school_id=school.id,
        )

    plan = get_object_or_404(
        SubscriptionPlan,
        pk=plan_id,
        is_active=True,
    )

    try:

        subscription = create_pending_subscription(
            school=school,
            plan=plan,
        )

        messages.success(
            request,
            f"Pending subscription created for {school.name}. "
            f"Reference ID: {subscription.pk}. "
            "It will become active after verified payment.",
        )

    except (ValidationError, ValueError) as error:

        messages.error(
            request,
            f"Could not create subscription: {error}",
        )

    return redirect(
        "subscriptions:school_subscription_detail",
        school_id=school.id,
    )


# =====================================================
# SCHOOL ADMIN SUBSCRIPTION RENEWAL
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
            "Your account is not currently assigned to a school."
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

        subscription.latest_payment = (
            attempts[0] if attempts else None
        )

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
# SCHOOL ADMIN: CHECK M-PESA PAYMENT STATUS
# =====================================================

@login_required
@require_GET
def check_subscription_payment_status(request, payment_id):

    if request.user.role != "schooladmin":
        return JsonResponse(
            {"error": "Unauthorised access."},
            status=403,
        )

    school = get_user_school(request.user)

    if not school:
        return JsonResponse(
            {"error": "School not found."},
            status=403,
        )

    payment = get_object_or_404(
        SubscriptionPayment.objects.select_related("subscription"),
        pk=payment_id,
        school=school,
    )

    subscription = payment.subscription

    is_active = (
        subscription.status == SchoolSubscription.Status.ACTIVE
        and subscription.starts_at <= timezone.now()
        and subscription.expires_at > timezone.now()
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

    # Unrestricted roles should never be blocked here.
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

    # If access has already been restored, return to dashboard.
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

    plan = get_object_or_404(
        SubscriptionPlan,
        pk=plan_id,
        is_active=True,
    )

    # Avoid creating duplicate pending requests for the same school.
    existing_pending = SchoolSubscription.objects.filter(
        school=school,
        status=SchoolSubscription.Status.PENDING,
    ).exists()

    if existing_pending:
        messages.warning(
            request,
            "Your school already has a pending subscription request. "
            "Please complete its payment or contact the Super Admin."
        )
        return redirect("subscriptions:renewal")

    try:
        subscription = create_pending_subscription(
            school=school,
            plan=plan,
        )

        messages.success(
            request,
            f"Renewal request created successfully. "
            f"Reference: {subscription.pk}. "
            "Proceed with the payment instructions provided by your administrator."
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

    user = request.user

    if user.role != "schooladmin":
        messages.error(
            request,
            "You are not authorised to initiate subscription payments."
        )
        return redirect("dashboard:dashboard_redirect")

    school = get_user_school(user)

    if not school:
        messages.error(
            request,
            "Your account is not assigned to a school."
        )
        return redirect("dashboard:dashboard_redirect")

    subscription_id = request.POST.get("subscription_id")
    phone_number = request.POST.get("phone_number", "").strip()

    if not subscription_id:
        messages.error(request, "Please select a subscription.")
        return redirect("subscriptions:renewal")

    if not phone_number:
        messages.error(
            request,
            "Please enter the M-Pesa phone number."
        )
        return redirect("subscriptions:renewal")

    subscription = get_object_or_404(
        SchoolSubscription.objects.select_related("plan", "school"),
        pk=subscription_id,
        school=school,
        status=SchoolSubscription.Status.PENDING,
    )

    # Check for an existing unresolved payment.
    existing_payment = (
        SubscriptionPayment.objects
        .filter(
            subscription=subscription,
            status__in=[
                SubscriptionPayment.Status.INITIATED,
                SubscriptionPayment.Status.PENDING,
            ],
        )
        .order_by("-created_at")
        .first()
    )

    if existing_payment:
        messages.warning(
            request,
            "A payment request already exists. "
            "SmartHub will continue checking its status."
        )

        return redirect(
            f"{reverse('subscriptions:renewal')}?payment_id={existing_payment.pk}"
        )

    amount = Decimal(str(subscription.plan.price_per_month))

    if amount != amount.to_integral_value():
        messages.error(
            request,
            "This plan's price must be a whole number of Kenyan shillings "
            "for M-Pesa STK Push."
        )
        return redirect("subscriptions:renewal")

    if amount <= 0:
        messages.error(
            request,
            "The subscription plan has an invalid payment amount."
        )
        return redirect("subscriptions:renewal")

    # Create payment record before contacting Safaricom.
    payment = SubscriptionPayment.objects.create(
        school=school,
        subscription=subscription,
        phone_number=phone_number,
        amount=amount,
        status=SubscriptionPayment.Status.INITIATED,
    )

    try:

        response = initiate_stk_push(
            phone_number=phone_number,
            amount=amount,
            account_reference=payment.payment_reference,
            transaction_desc="SmartHub Subscription",
        )

        payment.merchant_request_id = response.get(
            "MerchantRequestID"
        )

        payment.checkout_request_id = response.get(
            "CheckoutRequestID"
        )

        payment.result_code = response.get("ResponseCode")

        payment.result_description = response.get(
            "CustomerMessage",
            response.get("ResponseDescription", "")
        )

        payment.raw_response = response
        payment.status = SubscriptionPayment.Status.PENDING

        payment.save(update_fields=[
            "merchant_request_id",
            "checkout_request_id",
            "result_code",
            "result_description",
            "raw_response",
            "status",
            "updated_at",
        ])

        messages.success(
            request,
            "M-Pesa payment request sent. "
            "Check your phone and enter your M-Pesa PIN."
        )

    except MpesaError as error:

        # Keep the record unresolved because a timeout or
        # communication error does not prove Safaricom rejected it.
        payment.result_description = str(error)

        payment.save(update_fields=[
            "result_description",
            "updated_at",
        ])

        messages.error(
            request,
            "We could not confirm whether the M-Pesa request was submitted. "
            "Please wait while its status is checked."
        )

    return redirect(
        f"{reverse('subscriptions:renewal')}?payment_id={payment.pk}"
    )
