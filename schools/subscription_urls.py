
from django.urls import path
from . import subscription_views, mpesa_views

app_name = "subscriptions"

urlpatterns = [
    path(
        "",
        subscription_views.subscription_management,
        name="subscription_management",
    ),

    path(
        "renewal/",
        subscription_views.subscription_renewal,
        name="renewal",
    ),

    path(
        "expired/",
        subscription_views.subscription_expired,
        name="expired",
    ),

    path(
        "create/",
        subscription_views.create_school_subscription,
        name="create_school_subscription",
    ),

    path(
        "school/<int:school_id>/",
        subscription_views.school_subscription_detail,
        name="school_subscription_detail",
    ),

    path(
        "school/<int:school_id>/create/",
        subscription_views.create_school_subscription,
        name="create_school_subscription_for_school",
    ),

    path(
        "renewal/request/",
        subscription_views.request_subscription_renewal,
        name="request_subscription_renewal",
    ),

    path(
        "initiate-payment/",
        subscription_views.initiate_subscription_payment,
        name="initiate_subscription_payment",
    ),

    path(
        "payment/callback/",
        mpesa_views.mpesa_stk_callback,
        name="mpesa_callback",
    ),

    path(
        "payment-status/<int:payment_id>/",
        subscription_views.check_subscription_payment_status,
        name="check_payment_status",
    ),
]
