from django.contrib import admin

from .models import (
    School,
    SchoolClass,
    SubscriptionPlan,
    SchoolSubscription,
)

from finance.models import SchoolPaymentMethod

from django.contrib import admin
from .models import SubscriptionPayment, SchoolSubscription

# =====================================================
# HELPERS
# =====================================================

def _get_user_school(request):
    return getattr(request.user, "school", None)


def _scope_to_user_school(queryset, request):
    """Superusers see everything; others see only their own school."""
    if request.user.is_superuser:
        return queryset
    school = _get_user_school(request)
    return queryset.filter(school=school) if school else queryset.none()


def _force_user_school(request, obj):
    """Non-superusers can only save records for their own school."""
    if not request.user.is_superuser:
        school = _get_user_school(request)
        if school:
            obj.school = school


def _strip_school_field(form, request):
    """Hide the `school` field from non-superusers."""
    if not request.user.is_superuser:
        form.base_fields.pop("school", None)


# =====================================================
# SCHOOL PAYMENT METHOD
# =====================================================

class SchoolPaymentMethodInline(admin.TabularInline):
    model = SchoolPaymentMethod
    extra = 1
    min_num = 1
    verbose_name = "Payment Method"
    verbose_name_plural = "Payment Methods"
    fields = ("method", "details", "notes")


@admin.register(SchoolPaymentMethod)
class SchoolPaymentMethodAdmin(admin.ModelAdmin):
    list_display = ("school", "method", "details", "notes")
    list_filter = ("method",)
    search_fields = ("details", "notes", "school__name")

    def get_queryset(self, request):
        return _scope_to_user_school(super().get_queryset(request), request)

    def save_model(self, request, obj, form, change):
        _force_user_school(request, obj)
        super().save_model(request, obj, form, change)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        _strip_school_field(form, request)
        return form

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


# =====================================================
# SCHOOL
# =====================================================

@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    list_display = (
        "name", "code", "phone", "email",
        "subscription", "subscription_status", "motto",
    )
    search_fields = ("name", "code", "email", "phone")
    list_filter = ("subscription",)
    inlines = [SchoolPaymentMethodInline]
    readonly_fields = ("created_at",)

    @admin.display(description="Subscription Status")
    def subscription_status(self, obj):
        return "Active" if obj.has_active_subscription else "Expired / No active subscription"


# =====================================================
# SCHOOL CLASS
# =====================================================

@admin.register(SchoolClass)
class SchoolClassAdmin(admin.ModelAdmin):
    list_display = ("name", "section", "stream", "school")
    list_filter = ("school",)
    search_fields = ("name", "stream", "section", "school__name")

    def save_model(self, request, obj, form, change):
        _force_user_school(request, obj)
        super().save_model(request, obj, form, change)


# =====================================================
# SUBSCRIPTION PLAN
# =====================================================

@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(admin.ModelAdmin):
    list_display = (
        "name", "max_students", "max_teachers",
        "price_per_month", "duration_days", "is_active",
    )
    list_filter = ("is_active",)
    search_fields = ("name",)
    list_editable = (
        "max_students", "max_teachers",
        "price_per_month", "duration_days", "is_active",
    )
    ordering = ("price_per_month",)


# =====================================================
# SCHOOL SUBSCRIPTION (audit trail — read-only)
# =====================================================

@admin.register(SchoolSubscription)
class SchoolSubscriptionAdmin(admin.ModelAdmin):
    list_display = (
        "school", "plan", "status", "starts_at", "expires_at",
        "amount_paid", "payment_reference", "created_at",
    )
    list_filter = ("status", "plan", "starts_at", "expires_at")
    search_fields = ("school__name", "school__code", "payment_reference")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    readonly_fields = (
        "school", "plan", "status", "starts_at", "expires_at",
        "amount_paid", "payment_reference", "created_at", "updated_at",
    )

    # Records are an audit trail; payments must be verified before activation.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SubscriptionPayment)
class SubscriptionPaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "school", "amount", "status", "mpesa_receipt_number", "created_at")
    list_filter = ("status",)
    actions = ["mark_as_failed"]

    @admin.action(description="Mark selected payments as FAILED")
    def mark_as_failed(self, request, queryset):
        updated = queryset.update(
            status=SubscriptionPayment.Status.FAILED,
            result_description="Manually marked as failed via admin.",
        )
        self.message_user(request, f"Marked {updated} payments as failed.")