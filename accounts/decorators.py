
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.shortcuts import render, redirect
from django.utils import timezone

from schools.models import SchoolSubscription


# ==========================================================
# ROLE-BASED ACCESS CONTROL
# ==========================================================

def role_required(*allowed_roles):
    """
    Allows access to specified roles or superusers.
    Checks teacher, student and parent profiles.
    """

    def decorator(view_func):

        @wraps(view_func)
        def wrapper(request, *args, **kwargs):

            user = request.user

            if not user.is_authenticated:
                raise PermissionDenied

            if not (
                user.is_superuser
                or user.role in allowed_roles
            ):
                raise PermissionDenied

            # Teacher approval check
            if 'teacher' in allowed_roles:

                teacher = getattr(user, 'teacher', None)

                if teacher is None:
                    return render(
                        request,
                        'dashboard/profile_pending.html',
                        {
                            'message': (
                                'Teacher profile not created. '
                                'Contact admin.'
                            )
                        }
                    )

                if not teacher.is_approved:
                    return render(
                        request,
                        'dashboard/profile_pending.html',
                        {
                            'message': (
                                'Your teacher profile is pending '
                                'admin approval.'
                            )
                        }
                    )

            # Student profile check
            if 'student' in allowed_roles:

                student = getattr(user, 'student', None)

                if student is None:
                    return render(
                        request,
                        'dashboard/profile_pending.html',
                        {
                            'message': 'Student profile not created.'
                        }
                    )

            # Parent profile check
            if 'parent' in allowed_roles:

                parent = getattr(user, 'parent', None)

                if parent is None:
                    return render(
                        request,
                        'dashboard/profile_pending.html',
                        {
                            'message': 'Parent profile not created.'
                        }
                    )

            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator


# ==========================================================
# GET USER'S SCHOOL
# ==========================================================

def get_user_school(user):
    """
    Retrieves the school associated with the user.
    Supports school admins, teachers, students and parents.
    """

    # Direct school assignment
    if user.school_id:
        return user.school

    # Teacher profile
    teacher = getattr(user, 'teacher', None)

    if teacher:
        return teacher.school

    # Student profile
    student = getattr(user, 'student', None)

    if student:
        return student.school

    # Parent profile
    parent = getattr(user, 'parent', None)

    if parent:
        return parent.school

    return None


# ==========================================================
# CHECK SCHOOL SUBSCRIPTION
# ==========================================================

def school_has_active_subscription(school):
    """
    Checks whether a school has an active and unexpired
    subscription.
    """

    if not school:
        return False

    now = timezone.now()

    return SchoolSubscription.objects.filter(
        school=school,
        status=SchoolSubscription.Status.ACTIVE,
        starts_at__lte=now,
        expires_at__gt=now,
    ).exists()


# ==========================================================
# PARENT SUBSCRIPTION CHECK
# ==========================================================

def parent_has_active_school(user):
    """
    Allows a parent access if at least one linked child's
    school has an active subscription.
    """

    parent = getattr(user, 'parent', None)

    if not parent:
        return False

    now = timezone.now()

    linked_students = parent.students.all()

    # If the parent has no linked students, check the
    # school assigned directly to the parent.
    if not linked_students.exists():
        return school_has_active_subscription(parent.school)

    # At least one child's school must have an active
    # subscription.
    return linked_students.filter(
        school__subscriptions__status=SchoolSubscription.Status.ACTIVE,
        school__subscriptions__starts_at__lte=now,
        school__subscriptions__expires_at__gt=now,
    ).exists()


# ==========================================================
# SUBSCRIPTION ACCESS CONTROL
# ==========================================================

def subscription_required(view_func):
    """
    Controls access according to school subscription status.

    Super Admin and C.E.O always have unrestricted access.
    """

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):

        user = request.user

        if not user.is_authenticated:
            raise PermissionDenied

        # --------------------------------------------------
        # UNRESTRICTED ROLES
        # --------------------------------------------------

        unrestricted_roles = [
            'superadmin',
            'chiefexercutiveofficer',
        ]

        if user.is_superuser or user.role in unrestricted_roles:
            return view_func(request, *args, **kwargs)

        # --------------------------------------------------
        # PARENT ACCESS
        # --------------------------------------------------

        if user.role == 'parent':

            if parent_has_active_school(user):
                return view_func(request, *args, **kwargs)

            return redirect('subscriptions:expired')

        # --------------------------------------------------
        # ROLES THAT REQUIRE SCHOOL SUBSCRIPTION
        # --------------------------------------------------

        restricted_roles = [
            'schooladmin',
            'teacher',
            'student',
            'bursar',
            'accountant',
        ]

        if user.role not in restricted_roles:
            return view_func(request, *args, **kwargs)

        school = get_user_school(user)

        # Do not lock out an account that has not yet
        # been assigned a school.
        if not school:
            return view_func(request, *args, **kwargs)

        # --------------------------------------------------
        # ACTIVE SUBSCRIPTION
        # --------------------------------------------------

        if school_has_active_subscription(school):
            return view_func(request, *args, **kwargs)

        # --------------------------------------------------
        # EXPIRED SUBSCRIPTION REDIRECTS
        # --------------------------------------------------

        if user.role == 'schooladmin':
            return redirect('subscriptions:renewal')

        if user.role in ['teacher', 'student']:
            return redirect('dashboard:learning_arcade')

        if user.role in ['bursar', 'accountant']:
            return redirect('subscriptions:expired')

        return view_func(request, *args, **kwargs)

    return wrapper
