from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import redirect, render
from django.utils import timezone
from accounts.decorators import subscription_required
from accounts.decorators import role_required
from academics.models import AcademicTerm, Exam, StudentMark, Subject
from attendance.models import StudentAttendance, TeacherAttendance
from finance.models import Invoice, Payment
from notifications.models import Notification, NotificationRecipient
from schools.models import School, SchoolClass, SchoolSubscription
from students.models import Parent, Student
from teachers.models import Teacher, TeacherSubjectAssignment

User = get_user_model()


# ============================================================
# DASHBOARD REDIRECT
# ============================================================

@login_required
def dashboard_redirect(request):
    """
    Send the authenticated user to the correct dashboard
    according to their role.
    """

    user = request.user

    # Superuser always gets Super Admin dashboard
    if user.is_superuser:
        return redirect("dashboard:superadmin_dashboard")

    role = getattr(user, "role", None)

    if role == "superadmin":
        return redirect("dashboard:superadmin_dashboard")

    elif role == "chiefexercutiveofficer":
        return redirect("dashboard:ceo_dashboard")

    elif role == "schooladmin":
        return redirect("dashboard:schooladmin_dashboard")

    elif role in ("bursar", "accountant"):
        return redirect("finance:finance_dashboard")

    elif role == "teacher":
        if hasattr(user, "teacher"):
            return redirect("dashboard:teacher_dashboard")

        return render(
            request,
            "dashboard/profile_pending.html",
            {
                "message": (
                    "Your teacher profile has not yet been created. "
                    "Please contact the school administrator."
                )
            },
        )

    elif role == "student":
        if hasattr(user, "student"):
            return redirect("dashboard:student_dashboard")

        return render(
            request,
            "dashboard/profile_pending.html",
            {
                "message": (
                    "Your student profile has not yet been created. "
                    "Please contact the school administrator."
                )
            },
        )

    elif role == "parent":
        if hasattr(user, "parent"):
            return redirect("dashboard:parent_dashboard")

        return render(
            request,
            "dashboard/profile_pending.html",
            {
                "message": (
                    "Your parent profile has not yet been created. "
                    "Please contact the school administrator."
                )
            },
        )

    # Unknown or missing role
    return render(
        request,
        "dashboard/profile_pending.html",
        {
            "message": (
                "Your account does not have a valid role assigned. "
                "Please contact the system administrator."
            )
        },
    )


# ============================================================
# SUPER ADMIN DASHBOARD
# ============================================================

@login_required
@role_required("superadmin")
def superadmin_dashboard(request):

    now = timezone.now()

    # ==========================================
    # GENERAL STATISTICS
    # ==========================================

    total_schools = School.objects.count()

    total_users = (
        User.objects
        .exclude(is_superuser=True)
        .count()
    )

    active_users = (
        User.objects
        .filter(is_active=True)
        .exclude(is_superuser=True)
        .count()
    )

    inactive_users = (
        User.objects
        .filter(is_active=False)
        .exclude(is_superuser=True)
        .count()
    )

    # ==========================================
    # SUBSCRIPTION STATISTICS
    # ==========================================

    subscriptions = SchoolSubscription.objects.all()

    active_subscriptions = subscriptions.filter(
        status=SchoolSubscription.Status.ACTIVE,
        starts_at__lte=now,
        expires_at__gt=now
    )

    pending_subscriptions = subscriptions.filter(
        status=SchoolSubscription.Status.PENDING
    )

    expired_subscriptions = subscriptions.filter(
        Q(status=SchoolSubscription.Status.EXPIRED)
        | Q(
            status=SchoolSubscription.Status.ACTIVE,
            expires_at__lte=now
        )
    )

    cancelled_subscriptions = subscriptions.filter(
        status=SchoolSubscription.Status.CANCELLED
    )

    total_active_subscriptions = active_subscriptions.count()
    total_pending_subscriptions = pending_subscriptions.count()
    total_expired_subscriptions = expired_subscriptions.count()
    total_cancelled_subscriptions = cancelled_subscriptions.count()

    active_schools = active_subscriptions.values(
        "school_id"
    ).distinct().count()

    # ==========================================
    # SUBSCRIPTION REVENUE
    # ==========================================

    total_subscription_revenue = (
        subscriptions.aggregate(
            total=Sum("amount_paid")
        )["total"] or 0
    )

    # ==========================================
    # SUBSCRIPTIONS EXPIRING WITHIN 30 DAYS
    # ==========================================

    expiry_limit = now + timedelta(days=30)

    expiring_subscriptions = (
        active_subscriptions
        .filter(
            expires_at__lte=expiry_limit
        )
        .select_related("school", "plan")
        .order_by("expires_at")
    )

    total_expiring_soon = expiring_subscriptions.count()

    # ==========================================
    # RECENTLY REGISTERED SCHOOLS
    # ==========================================

    recent_schools = (
        School.objects
        .order_by("-created_at")[:5]
    )

    # ==========================================
    # RECENTLY REGISTERED USERS
    # ==========================================

    recent_users = (
        User.objects
        .exclude(is_superuser=True)
        .select_related("school")
        .order_by("-date_joined")[:5]
    )

    # ==========================================
    # RECENT SUBSCRIPTION REQUESTS
    # ==========================================

    recent_subscriptions = (
        subscriptions
        .select_related("school", "plan")
        .order_by("-created_at")[:5]
    )

    # ==========================================
    # MONTHLY SUBSCRIPTION REVENUE
    # ==========================================

    six_months_ago = now - timedelta(days=180)

    monthly_revenue = (
        subscriptions
        .filter(
            created_at__gte=six_months_ago,
            amount_paid__gt=0
        )
        .annotate(
            month=TruncMonth("created_at")
        )
        .values("month")
        .annotate(
            total=Sum("amount_paid")
        )
        .order_by("month")
    )

    monthly_revenue_data = [
        {
            "month": item["month"].strftime("%b %Y"),
            "revenue": float(item["total"] or 0)
        }
        for item in monthly_revenue
    ]

    # ==========================================
    # DASHBOARD CONTEXT
    # ==========================================

    context = {
        # General statistics
        "total_schools": total_schools,
        "total_users": total_users,
        "active_users": active_users,
        "inactive_users": inactive_users,

        # Subscription statistics
        "active_schools": active_schools,
        "total_active_subscriptions": total_active_subscriptions,
        "total_pending_subscriptions": total_pending_subscriptions,
        "total_expired_subscriptions": total_expired_subscriptions,
        "total_cancelled_subscriptions": total_cancelled_subscriptions,

        # Revenue
        "total_subscription_revenue": total_subscription_revenue,
        "monthly_revenue_data": monthly_revenue_data,

        # Expiry information
        "expiring_subscriptions": expiring_subscriptions,
        "total_expiring_soon": total_expiring_soon,

        # Recent activity
        "recent_schools": recent_schools,
        "recent_users": recent_users,
        "recent_subscriptions": recent_subscriptions,
        "pending_subscriptions": pending_subscriptions.order_by(
            "-created_at"
        )[:5],
    }

    return render(
        request,
        "dashboard/superadmin.html",
        context
    )


# ============================================================
# CEO DASHBOARD
# ============================================================

@login_required
@role_required("chiefexercutiveofficer")
def ceo_dashboard(request):

    total_schools = School.objects.count()

    total_users = (
        User.objects
        .exclude(is_superuser=True)
        .count()
    )

    context = {
        "total_schools": total_schools,
        "total_users": total_users,
    }

    return render(
        request,
        "dashboard/ceo_dashboard.html",
        context,
    )


# ============================================================
# SCHOOL ADMIN DASHBOARD
# ============================================================

@login_required
# @subscription_required
@role_required("schooladmin")
def schooladmin_dashboard(request):

    user = request.user

    school = getattr(user, "school", None)

    if school is None:
        return render(
            request,
            "dashboard/error.html",
            {
                "error": (
                    "No school is assigned to your account. "
                    "Please contact the system administrator."
                )
            },
        )

    classes = (
        SchoolClass.objects
        .filter(school=school)
        .order_by("name", "stream")
    )

    total_students = (
        Student.objects
        .filter(school=school)
        .count()
    )

    total_teachers = (
        Teacher.objects
        .filter(school=school)
        .count()
    )

    total_invoices = (
        Invoice.objects
        .filter(fee_structure__school=school)
        .count()
    )

    total_payments = (
        Payment.objects
        .filter(invoice__fee_structure__school=school)
        .aggregate(total=Sum("amount"))
        ["total"]
        or 0
    )

    recent_payments = (
        Payment.objects
        .filter(invoice__fee_structure__school=school)
        .select_related("invoice")
        .order_by("-payment_date")[:5]
    )

    students = Student.objects.filter(school=school)

    exams = (
        Exam.objects
        .filter(school=school)
        .order_by("-created_at")
    )

    subject_count = (
        Subject.objects
        .filter(school=school)
        .count()
    )

    student = students.first()
    exam = exams.first()

    context = {
        "school": school,
        "classes": classes,
        "total_students": total_students,
        "total_teachers": total_teachers,
        "total_invoices": total_invoices,
        "total_payments": total_payments,
        "recent_payments": recent_payments,
        "students": students,
        "exams": exams,
        "student": student,
        "exam": exam,
        "subject_count": subject_count,
    }

    return render(
        request,
        "dashboard/schooladmin.html",
        context,
    )


# ============================================================
# TEACHER DASHBOARD
# ============================================================



@login_required
@role_required("teacher")
def teacher_dashboard(request):
    # --------------------------------------------------------
    # CHECK TEACHER PROFILE
    # --------------------------------------------------------
    teacher = getattr(request.user, "teacher", None)

    if teacher is None:
        return render(
            request,
            "dashboard/profile_pending.html",
            {
                "message": (
                    "Your teacher profile has not yet been created. "
                    "Please contact the school administrator."
                )
            },
        )

    now = timezone.now()

    # --------------------------------------------------------
    # LATEST ACADEMIC TERM
    # --------------------------------------------------------
    latest_exam = (
        Exam.objects
        .filter(school=teacher.school)
        .select_related("term")
        .order_by("-year", "-created_at")
        .first()
    )

    active_term = None

    if latest_exam and latest_exam.term:
        active_term = latest_exam.term
    else:
        term_qs = Term.objects.filter(school=teacher.school)

        active_term = (
            term_qs.filter(is_active=True)
            .order_by("-year", "-created_at")
            .first()
            or term_qs.order_by("-year", "-created_at").first()
        )

    # --------------------------------------------------------
    # SUBJECT ASSIGNMENTS
    # --------------------------------------------------------
    assignments = (
        TeacherSubjectAssignment.objects
        .filter(
            teacher=teacher,
            school_class__school=teacher.school,
            subject__school=teacher.school,
        )
        .select_related("school_class", "subject")
        .order_by(
            "school_class__name",
            "school_class__stream",
            "subject__name",
        )
    )

    # --------------------------------------------------------
    # GET ALL CLASSES
    # --------------------------------------------------------
    assigned_class_ids = assignments.values_list(
        "school_class_id",
        flat=True,
    )

    classes_queryset = (
        SchoolClass.objects
        .filter(school=teacher.school)
        .filter(
            Q(class_teacher=teacher)
            | Q(id__in=assigned_class_ids)
        )
        .annotate(
            student_count=Count("student", distinct=True)
        )
        .order_by("name", "section", "stream")
    )

    classes = [
        {
            "class": school_class,
            "student_count": school_class.student_count,
            "is_class_teacher": (
                school_class.class_teacher_id == teacher.id
            ),
        }
        for school_class in classes_queryset
    ]

    # --------------------------------------------------------
    # OVERALL TEACHER ROLE
    # --------------------------------------------------------
    is_class_teacher = SchoolClass.objects.filter(
        school=teacher.school,
        class_teacher=teacher,
    ).exists()

    # --------------------------------------------------------
    # DASHBOARD STATISTICS
    # --------------------------------------------------------
    total_classes = len(classes)

    total_subjects = (
        assignments.values("subject_id")
        .distinct()
        .count()
    )

    workload = assignments.count()

    # --------------------------------------------------------
    # NOTIFICATIONS
    # NotificationRecipient is the source of truth.
    #
    # read_at = None       -> Unread
    # read_at has a date   -> Read
    # --------------------------------------------------------
    notification_recipients = (
        NotificationRecipient.objects
        .filter(
            user=request.user,
            notification__school=teacher.school,
            notification__channel="in_app",
            notification__status="sent",
        )
        .filter(
            Q(notification__scheduled_for__isnull=True)
            | Q(notification__scheduled_for__lte=now)
        )
        .select_related("notification")
        .order_by(
            "-notification__sent_at",
            "-created_at",
        )
    )

    # Count unread notifications using read_at.
    unread_notifications_count = (
        notification_recipients
        .filter(read_at__isnull=True)
        .count()
    )

    # Latest six notifications for the navbar dropdown.
    recent_notifications = notification_recipients[:6]

    # --------------------------------------------------------
    # DASHBOARD CONTEXT
    # --------------------------------------------------------
    context = {
        "teacher": teacher,
        "assignments": assignments,
        "classes": classes,

        # Notification data
        "notifications": recent_notifications,
        "unread_notifications_count": unread_notifications_count,

        # Academic information
        "active_term": active_term,
        "latest_exam": latest_exam,

        # Statistics
        "total_classes": total_classes,
        "total_subjects": total_subjects,
        "workload": workload,

        # Permissions / role information
        "is_class_teacher": is_class_teacher,
    }

    return render(
        request,
        "dashboard/teacher.html",
        context,
    )


# ============================================================
# STUDENT DASHBOARD
# ============================================================

@login_required
@role_required("student")
def student_dashboard(request):

    student = getattr(request.user, "student", None)

    if student is None:
        return render(
            request,
            "dashboard/profile_pending.html",
            {
                "message": (
                    "Your student profile has not yet been created. "
                    "Please contact the school administrator."
                )
            },
        )

    return render(
        request,
        "dashboard/student.html",
        {
            "student": student,
        },
    )


# ============================================================
# PARENT DASHBOARD
# ============================================================

TERM_ORDER = {
    "Opener": 1,
    "Mid-term": 2,
    "End-term": 3,
}


@login_required
@role_required("parent")
def parent_dashboard(request):

    parent = getattr(request.user, "parent", None)

    if parent is None:
        return render(
            request,
            "dashboard/profile_pending.html",
            {
                "message": (
                    "Your parent profile has not yet been created. "
                    "Please contact the school administrator."
                )
            },
        )

    children = (
        parent.students
        .all()
        .select_related(
            "student_class",
            "school",
        )
    )

    children_data = []

    for child in children:

        exams = Exam.objects.filter(
            school=child.school
        )

        latest_exam = None

        if exams.exists():

            latest_exam = max(
                exams,
                key=lambda exam: (
                    exam.year,
                    TERM_ORDER.get(
                        exam.term,
                        0,
                    ),
                ),
            )

        # Marks
        if latest_exam:

            marks = StudentMark.objects.filter(
                student=child,
                exam=latest_exam,
            )

        else:

            marks = StudentMark.objects.none()

        # Attendance
        attendance = StudentAttendance.objects.filter(
            student=child
        )

        total_days = attendance.count()

        present_days = attendance.filter(
            status="present"
        ).count()

        absent_days = attendance.filter(
            status="absent"
        ).count()

        late_days = attendance.filter(
            status="late"
        ).count()

        attendance_percentage = (
            present_days / total_days * 100
            if total_days
            else 0
        )

        # Pending invoices
        pending_invoices = Invoice.objects.filter(
            student=child,
            is_paid=False,
        )

        children_data.append(
            {
                "student": child,
                "latest_exam": latest_exam,
                "marks": marks,
                "attendance": {
                    "total_days": total_days,
                    "present_days": present_days,
                    "absent_days": absent_days,
                    "late_days": late_days,
                    "percentage": attendance_percentage,
                },
                "pending_invoices": pending_invoices,
            }
        )

    return render(
        request,
        "dashboard/parent.html",
        {
            "children_data": children_data,
        },
    )


# ============================================================
# TEACHER PROFILE EDIT
# ============================================================

@login_required
@role_required("teacher")
def teacher_profile_edit(request):

    teacher = getattr(
        request.user,
        "teacher",
        None,
    )

    if teacher is None:
        return render(
            request,
            "dashboard/profile_pending.html",
            {
                "message": (
                    "Your teacher profile has not yet been created."
                )
            },
        )

    if request.method == "POST":

        teacher.phone = request.POST.get(
            "phone",
            ""
        )

        teacher.qualification = request.POST.get(
            "qualification",
            ""
        )

        teacher.specialization = request.POST.get(
            "specialization",
            ""
        )

        teacher.save()

        return redirect(
            "dashboard:teacher_dashboard"
        )

    return render(
        request,
        "dashboard/teacher_profile_edit.html",
        {
            "teacher": teacher,
        },
    )


# ============================================================
# HELPER: STUDENT REPORT
# ============================================================

def student_report(student, exam):

    marks = StudentMark.objects.filter(
        student=student,
        exam=exam,
    )

    total = sum(
        mark.marks
        for mark in marks
    )

    average = (
        total / marks.count()
        if marks.exists()
        else 0
    )

    return {
        "marks": marks,
        "total": total,
        "average": average,
    }


# ============================================================
# HELPER: STUDENT ATTENDANCE SUMMARY
# ============================================================

def student_attendance_summary(student):

    records = StudentAttendance.objects.filter(
        student=student
    )

    present = records.filter(
        status="present"
    ).count()

    absent = records.filter(
        status="absent"
    ).count()

    late = records.filter(
        status="late"
    ).count()

    return {
        "present": present,
        "absent": absent,
        "late": late,
    }


# ============================================================
# HELPER: STUDENT FEE STATEMENT
# ============================================================

def student_fee_statement(student):

    invoices = Invoice.objects.filter(
        student=student
    )

    total_billed = sum(
        invoice.total_amount()
        for invoice in invoices
    )

    total_paid = sum(
        invoice.total_paid()
        for invoice in invoices
    )

    return {
        "total_billed": total_billed,
        "total_paid": total_paid,
        "balance": total_billed - total_paid,
    }