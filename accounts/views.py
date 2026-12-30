from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.views.decorators.http import require_POST
from django.db.models import Q
from django.core.paginator import Paginator
from .forms import (
    UserRegistrationForm,
    SuperAdminUserCreateForm,
    SuperAdminUserEditForm,
)
from academics.models import StudentMark
from attendance.models import StudentAttendance
from .forms import UserRegistrationForm
from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404


# =========================================================
# LOGIN
# =========================================================

def login_view(request):

    # Already logged in
    if request.user.is_authenticated:
        return redirect("dashboard:dashboard_redirect")

    if request.method == "POST":

        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        if not username or not password:

            messages.error(
                request,
                "Please enter both username and password."
            )

            return render(
                request,
                "accounts/login.html",
                {
                    "username": username,
                }
            )

        try:

            user = authenticate(
                request,
                username=username,
                password=password
            )

            if user is not None:

                login(request, user)

                return redirect(
                    "dashboard:dashboard_redirect"
                )

            messages.error(
                request,
                "Invalid username or password. Please check your details and try again."
            )

        except Exception as e:

            print("LOGIN ERROR:", type(e).__name__, str(e))

            messages.error(
                request,
                "A system error occurred during login. Please try again."
            )

    return render(
        request,
        "accounts/login.html"
    )


# =========================================================
# REGISTER
# =========================================================

def register_view(request):

    # Don't allow an already logged-in user to register
    if request.user.is_authenticated:
        return redirect("dashboard:dashboard_redirect")

    if request.method == "POST":

        form = UserRegistrationForm(request.POST, request.FILES)

        if form.is_valid():

            try:

                user = form.save()

                # Automatically log the new user in
                login(request, user)

                messages.success(
                    request,
                    "Account created successfully. Welcome to SmartHub!"
                )

                return redirect(
                    "dashboard:dashboard_redirect"
                )

            except Exception as e:

                print("REGISTRATION ERROR:")
                print(type(e).__name__)
                print(str(e))

                messages.error(
                    request,
                    "Unable to create the account. Please check your details and try again."
                )

        else:

            messages.error(
                request,
                "Please correct the errors below."
            )

    else:

        form = UserRegistrationForm()

    return render(
        request,
        "accounts/register.html",
        {
            "form": form
        }
    )


# =========================================================
# LOGOUT
# =========================================================

@require_POST
def logout_view(request):

    logout(request)

    messages.success(
        request,
        "You have been logged out successfully."
    )

    return redirect(
        "accounts:login"
    )


# =========================================================
# DASHBOARD REDIRECT
# =========================================================

@login_required
def dashboard_redirect(request):

    user = request.user

    if user.role == "superadmin":
        return redirect("superadmin_dashboard")

    elif user.role == "schooladmin":
        return redirect("schooladmin_dashboard")

    elif user.role == "teacher":
        return redirect("teacher_dashboard")

    elif user.role == "student":
        return redirect("student_dashboard")

    elif user.role == "parent":
        return redirect("parent_dashboard")

    else:
        raise PermissionDenied(
            "Your account does not have a valid role."
        )


# =========================================================
# STUDENT REPORT
# =========================================================

def student_report(student, exam):

    marks = StudentMark.objects.filter(
        student=student,
        exam_subject__exam=exam
    )

    total = sum(m.marks for m in marks)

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


# =========================================================
# STUDENT ATTENDANCE
# =========================================================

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
# =========================================================
# USER PROFILE
# =========================================================
# =========================================================
# USER PROFILE
# =========================================================

from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404


@login_required
def user_profile(request, username):

    User = get_user_model()

    profile_user = get_object_or_404(
        User,
        username=username
    )

    context = {
        "profile_user": profile_user,
        "is_own_profile": request.user == profile_user,
    }

    return render(
        request,
        "user_profile.html",
        context
    )

# =========================================================
# SUPER ADMIN USER MANAGEMENT
# =========================================================

User = get_user_model()


def superadmin_only(view_func):
    """
    Allow only Super Admin users and Django superusers.
    """
    from functools import wraps

    @login_required
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):

        if not (
            request.user.is_superuser
            or request.user.role == "superadmin"
        ):
            raise PermissionDenied(
                "You do not have permission to access this page."
            )

        return view_func(request, *args, **kwargs)

    return wrapper


# =========================================================
# USER LIST
# =========================================================

@superadmin_only
def superadmin_user_list(request):

    search = request.GET.get("search", "").strip()
    role = request.GET.get("role", "").strip()
    status = request.GET.get("status", "").strip()

    users = User.objects.select_related("school").all().order_by(
        "-date_joined"
    )

    # Search users
    if search:
        users = users.filter(
            Q(username__icontains=search)
            | Q(email__icontains=search)
            | Q(first_name__icontains=search)
            | Q(last_name__icontains=search)
            | Q(phone__icontains=search)
            | Q(school__name__icontains=search)
        )

    # Filter by role
    if role:
        users = users.filter(role=role)

    # Filter by account status
    if status == "active":
        users = users.filter(is_active=True)

    elif status == "inactive":
        users = users.filter(is_active=False)

    paginator = Paginator(users, 20)

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    context = {
        "users": page_obj,
        "page_obj": page_obj,
        "search": search,
        "selected_role": role,
        "selected_status": status,
        "total_users": User.objects.count(),
        "active_users": User.objects.filter(
            is_active=True
        ).count(),
        "inactive_users": User.objects.filter(
            is_active=False
        ).count(),
        "roles": User._meta.get_field("role").choices,
    }

    return render(
        request,
        "accounts/superadmin_user_list.html",
        context
    )


# =========================================================
# ADD USER
# =========================================================

@superadmin_only
def superadmin_user_add(request):

    if request.method == "POST":

        form = SuperAdminUserCreateForm(
            request.POST,
            request.FILES
        )

        if form.is_valid():

            user = form.save()

            messages.success(
                request,
                f"User {user.username} was created successfully."
            )

            return redirect(
                "accounts:superadmin_user_list"
            )

        messages.error(
            request,
            "Please correct the errors in the form."
        )

    else:
        form = SuperAdminUserCreateForm()

    return render(
        request,
        "accounts/superadmin_user_form.html",
        {
            "form": form,
            "page_title": "Register New User",
        }
    )


# =========================================================
# EDIT USER
# =========================================================

@superadmin_only
def superadmin_user_edit(request, user_id):

    target_user = get_object_or_404(
        User,
        pk=user_id
    )

    # Protect Django superuser accounts
    if target_user.is_superuser:
        messages.error(
            request,
            "Django superuser accounts cannot be edited here."
        )
        return redirect("accounts:superadmin_user_list")

    if request.method == "POST":

        form = SuperAdminUserEditForm(
            request.POST,
            request.FILES,
            instance=target_user
        )

        # Protect Super Admin role and account status
        if (
            target_user.role == "superadmin"
            or target_user.pk == request.user.pk
        ):
            form.fields["role"].disabled = True
            form.fields["is_active"].disabled = True

        if form.is_valid():

            form.save()

            messages.success(
                request,
                f"User {target_user.username} was updated successfully."
            )

            return redirect(
                "accounts:superadmin_user_list"
            )

        messages.error(
            request,
            "Please correct the errors in the form."
        )

    else:

        form = SuperAdminUserEditForm(
            instance=target_user
        )

        if (
            target_user.role == "superadmin"
            or target_user.pk == request.user.pk
        ):
            form.fields["role"].disabled = True
            form.fields["is_active"].disabled = True

    return render(
        request,
        "accounts/superadmin_user_form.html",
        {
            "form": form,
            "target_user": target_user,
            "page_title": "Edit User",
        }
    )


# =========================================================
# ACTIVATE / DEACTIVATE USER
# =========================================================

@superadmin_only
@require_POST
def superadmin_user_toggle_status(request, user_id):

    target_user = get_object_or_404(
        User,
        pk=user_id
    )

    if target_user.pk == request.user.pk:

        messages.error(
            request,
            "You cannot deactivate your own account."
        )

    elif target_user.is_superuser:

        messages.error(
            request,
            "Django superuser accounts are protected."
        )

    elif target_user.role == "superadmin":

        messages.error(
            request,
            "Super Admin accounts cannot be deactivated here."
        )

    else:

        target_user.is_active = not target_user.is_active

        target_user.save(update_fields=["is_active"])

        if target_user.is_active:
            messages.success(
                request,
                f"{target_user.username} has been activated."
            )
        else:
            messages.warning(
                request,
                f"{target_user.username} has been deactivated."
            )

    return redirect(
        "accounts:superadmin_user_list"
    )
