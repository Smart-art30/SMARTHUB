from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q

from accounts.decorators import role_required
from academics.models import ExamSubject
from students.models import Student

from .forms import (
    SchoolSignupForm, SchoolClassForm, AssignExamForm,
    SchoolManagementForm, SuperAdminSchoolCreateForm,
)
from .models import SubscriptionPlan, SchoolClass, School





User = get_user_model()
# schools/views.py
def school_signup(request):
    if request.method == 'POST':
        form = SchoolSignupForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                school = form.save(commit=False)
                # DO NOT assign a plan here — the user picks one after signup.
                school.subscription = None
                school.save()

                User.objects.create_user(
                    username=form.cleaned_data['admin_email'],
                    email=form.cleaned_data['admin_email'],
                    password=form.cleaned_data['admin_password'],
                    role='schooladmin',
                    school=school,
                )
                messages.success(
                    request,
                    "School registered. Please choose a subscription plan to continue."
                )
            return redirect('login')
    else:
        form = SchoolSignupForm()
    return render(request, 'schools/signup.html', {'form': form})
@login_required
@role_required('schooladmin')
def class_list(request):
    classes = SchoolClass.objects.filter(school=request.user.school)
    return render(request, 'schools/class_list.html', {'classes': classes})


@login_required
@role_required('schooladmin')
def add_class(request):
    if request.method == 'POST':
        form = SchoolClassForm(request.POST, user=request.user)  
        if form.is_valid():
            school_class = form.save(commit=False)
            school_class.school = request.user.school
            school_class.save()
            form.save_m2m() 
            messages.success(request, f"Class '{school_class}' added successfully.")
            return redirect('schools:class_list')
    else:
        form = SchoolClassForm(user=request.user)  
    return render(request, 'schools/add_class.html', {'form': form})


@login_required
@role_required('schooladmin')
def edit_class(request, class_id):
    cls = get_object_or_404(SchoolClass, id=class_id, school=request.user.school)
    if request.method == 'POST':
        form = SchoolClassForm(request.POST, instance=cls, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, f"Class '{cls}' updated successfully.")
            return redirect('schools:class_list')
    else:
        form = SchoolClassForm(instance=cls, user=request.user)
    return render(request, 'schools/add_class.html', {'form': form, 'edit': True})



@login_required
@role_required('schooladmin')
def delete_class(request, class_id):
    try:
        cls = SchoolClass.objects.get(id=class_id, school=request.user.school)
    except SchoolClass.DoesNotExist:
        messages.error(request, "This class does not exist or you don't have permission to delete it.")
        return redirect('schools:class_list')

    if request.method == 'POST':
        cls.delete()
        messages.success(request, f"Class '{cls.name}' deleted successfully.")
        return redirect('schools:class_list')

    return render(request, 'schools/confirm_delete.html', {'object': cls})





def assign_exam_view(request):
    if request.method == 'POST':
        form = AssignExamForm(request.POST, user=request.user)
        if form.is_valid():
            exam = form.cleaned_data['exam']
            classes = form.cleaned_data['classes']
            for school_class in classes:
                for subject in school_class.subjects.all():
                   
                    ExamSubject.objects.get_or_create(
                        exam=exam,
                        school_class=school_class,
                        subject=subject
                    )
            return redirect('exam_list') 
    else:
        form = AssignExamForm(user=request.user)
    return render(request, 'exams/assign_exam.html', {'form': form})



# ============================================================
# SUPER ADMIN SCHOOL MANAGEMENT
# ============================================================

@login_required
@role_required("superadmin")
def superadmin_school_list(request):

    search = request.GET.get("search", "").strip()

    schools = School.objects.all().order_by("name")

    if search:
        schools = schools.filter(
            Q(name__icontains=search)
            | Q(code__icontains=search)
            | Q(email__icontains=search)
            | Q(phone__icontains=search)
        )

    paginator = Paginator(schools, 15)

    page_number = request.GET.get("page")

    page_obj = paginator.get_page(page_number)

    return render(
        request,
        "schools/superadmin_school_list.html",
        {
            "schools": page_obj,
            "page_obj": page_obj,
            "search": search,
            "total_schools": School.objects.count(),
        }
    )


# ============================================================
# REGISTER SCHOOL AND FIRST SCHOOL ADMIN
# ============================================================

@login_required
@role_required("superadmin")
def superadmin_school_add(request):

    if request.method == "POST":

        form = SuperAdminSchoolCreateForm(
            request.POST,
            request.FILES
        )

        if form.is_valid():

            email = form.cleaned_data["admin_email"]
            password = form.cleaned_data["admin_password"]

            try:
                with transaction.atomic():

                    school = form.save()

                    admin = User.objects.create_user(
                        username=email,
                        email=email,
                        password=password,
                        role="schooladmin",
                        school=school,
                    )

                messages.success(
                    request,
                    f"{school.name} and its School Admin account "
                    "were registered successfully."
                )

                return redirect(
                    "schools:superadmin_school_detail",
                    school_id=school.id
                )

            except Exception as error:

                messages.error(
                    request,
                    f"School registration failed: {error}"
                )

    else:
        form = SuperAdminSchoolCreateForm()

    return render(
        request,
        "schools/superadmin_school_form.html",
        {
            "form": form,
            "page_title": "Register New School",
        }
    )


# ============================================================
# EDIT SCHOOL
# ============================================================

@login_required
@role_required("superadmin")
def superadmin_school_edit(request, school_id):

    school = get_object_or_404(
        School,
        id=school_id
    )

    if request.method == "POST":

        form = SchoolManagementForm(
            request.POST,
            request.FILES,
            instance=school
        )

        if form.is_valid():

            form.save()

            messages.success(
                request,
                "School information updated successfully."
            )

            return redirect(
                "schools:superadmin_school_detail",
                school_id=school.id
            )

    else:

        form = SchoolManagementForm(
            instance=school
        )

    return render(
        request,
        "schools/superadmin_school_form.html",
        {
            "form": form,
            "school": school,
            "page_title": "Edit School",
        }
    )


# ============================================================
# SCHOOL DETAILS
# ============================================================

@login_required
@role_required("superadmin")
def superadmin_school_detail(request, school_id):

    school = get_object_or_404(
        School,
        id=school_id
    )

    subscriptions = school.subscriptions.select_related(
        "plan"
    ).order_by("-created_at")

    school_admins = User.objects.filter(
        school=school,
        role="schooladmin"
    ).order_by("username")

    return render(
        request,
        "schools/superadmin_school_detail.html",
        {
            "school": school,
            "subscriptions": subscriptions,
            "school_admins": school_admins,
            "total_students": Student.objects.filter(
                school=school
            ).count(),
            "total_teachers": User.objects.filter(
                school=school,
                role="teacher"
            ).count(),
        }
    )
