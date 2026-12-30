from django.db import models
from django.db.models import Q
from django.utils import timezone
import uuid


class SubscriptionPlan(models.Model):
    name = models.CharField(max_length=50)
    max_students = models.PositiveIntegerField()
    max_teachers = models.PositiveIntegerField()
    price_per_month = models.DecimalField(max_digits=10, decimal_places=2)
    duration_days = models.PositiveIntegerField(default=30)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class School(models.Model):
    name = models.CharField(max_length=255)
    code = models.CharField(max_length=50, unique=True)
    address = models.TextField(blank=True, null=True)
    phone = models.CharField(max_length=20, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)
    logo = models.ImageField(upload_to='school_logos/', blank=True, null=True)
    motto = models.CharField(max_length=255, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    subscription = models.ForeignKey(SubscriptionPlan, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        return self.name

    @property
    def current_subscription(self):
        return self.subscriptions.filter(
            status=SchoolSubscription.Status.ACTIVE,
            starts_at__lte=timezone.now(),
            expires_at__gt=timezone.now()
        ).select_related('plan').order_by('-expires_at').first()

    @property
    def has_active_subscription(self):
        return self.current_subscription is not None


class SchoolSubscription(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ACTIVE = 'active', 'Active'
        EXPIRED = 'expired', 'Expired'
        CANCELLED = 'cancelled', 'Cancelled'

    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name='subscriptions')
    plan = models.ForeignKey(SubscriptionPlan, on_delete=models.PROTECT, related_name='school_subscriptions')
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    payment_reference = models.CharField(max_length=150, blank=True, null=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['school', 'status']),
            models.Index(fields=['expires_at']),
        ]

    def __str__(self):
        return f'{self.school.name} - {self.plan.name} ({self.status})'

    @property
    def is_valid(self):
        now = timezone.now()
        return self.status == self.Status.ACTIVE and self.starts_at <= now < self.expires_at


def generate_subscription_payment_reference():
    return f"SH{uuid.uuid4().hex[:12].upper()}"


class SubscriptionPayment(models.Model):
    class Status(models.TextChoices):
        INITIATED = "initiated", "Initiated"
        PENDING = "pending", "Pending"
        SUCCESSFUL = "successful", "Successful"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    school = models.ForeignKey(School, on_delete=models.PROTECT, related_name="subscription_payments")
    subscription = models.ForeignKey(SchoolSubscription, on_delete=models.PROTECT, related_name="payments")
    payment_reference = models.CharField(max_length=50, unique=True, default=generate_subscription_payment_reference)
    phone_number = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.INITIATED, db_index=True)
    merchant_request_id = models.CharField(max_length=100, blank=True, null=True, unique=True)
    checkout_request_id = models.CharField(max_length=100, blank=True, null=True, unique=True)
    mpesa_receipt_number = models.CharField(max_length=50, blank=True, null=True, unique=True)
    transaction_date = models.DateTimeField(blank=True, null=True)
    result_code = models.CharField(max_length=20, blank=True, null=True)
    result_description = models.TextField(blank=True, null=True)
    raw_response = models.JSONField(default=dict, blank=True)
    raw_callback = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["school", "status"]),
            models.Index(fields=["subscription", "status"]),
            models.Index(fields=["created_at"]),
        ]

    def __str__(self):
        return f"{self.school.name} - {self.payment_reference} - {self.status}"


class SchoolClass(models.Model):
    school = models.ForeignKey('School', on_delete=models.CASCADE, related_name='classes')
    name = models.CharField(max_length=50)
    stream = models.CharField(max_length=100)
    section = models.CharField(max_length=10, blank=True, null=True)
    class_teacher = models.ForeignKey('teachers.Teacher', on_delete=models.PROTECT, related_name='classes_led', null=True, blank=True)
    subjects = models.ManyToManyField('academics.Subject', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['school', 'name', 'stream', 'section']
        constraints = [
            models.UniqueConstraint(fields=['school', 'name', 'stream', 'section'], name='unique_class_per_school'),
            models.UniqueConstraint(fields=['class_teacher'], condition=Q(class_teacher__isnull=False), name='one_main_class_per_teacher'),
        ]

    def __str__(self):
        section = self.section or ''
        return f'{self.name}{section} {self.stream} ({self.school.name})'.strip()