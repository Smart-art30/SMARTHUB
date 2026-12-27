from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.core.paginator import Paginator
from django.views.decorators.http import require_POST
import json
from .grading import get_grade_result, get_grade_code, get_grade_description
import traceback
from decimal import Decimal, InvalidOperation
from .models import SchoolGradingScale, GradeBand
from .forms import GradeBandForm
from accounts.decorators import role_required
from schools.forms import AssignExamForm
from students.models import Student
from teachers.models import Teacher, TeacherClass, TeacherSubjectAssignment
from .forms import AssignSubjectsToExamForm, ExamForm, SubjectForm
from .models import (
    AcademicTerm,
    Exam,
    ExamSubject,
    SchoolClass,
    StudentMark,
    Subject,
)

User = get_user_model()


# =============================================================================
# SHARED HELPERS
# =============================================================================

def get_school_for_user(user):
    """
    Return the School for a teacher or schooladmin.

    Raises PermissionDenied for other roles.
    Raises Http404 if the profile link is missing.
    """
    if user.role == "teacher":
        if not hasattr(user, "teacher"):
            raise Http404("Teacher profile required.")
        return user.teacher.school

    if user.role == "schooladmin":
        if not hasattr(user, "school"):
            raise Http404("School admin is not linked to a school.")
        return user.school

    raise PermissionDenied("Unauthorized role.")


def get_terms_for_school(school, year=None):
    """
    Return AcademicTerm queryset for a school.

    Note: AcademicTerm has no `school` or `year` field — school and year
    live on `Exam`. We reach them via `exam__school` and `exam__year`.

    The `.distinct()` is required because the join produces duplicates
    when a term has multiple exams.
    """
    qs = (
        AcademicTerm.objects
        .filter(exam__school=school)
        .distinct()
        .order_by("-exam__year", "term")
    )
    if year:
        qs = qs.filter(exam__year=year)
    return qs


def get_years_for_school(school):
    """Return distinct years that actually have exams for this school."""
    return (
        Exam.objects
        .filter(school=school)
        .values_list("year", flat=True)
        .distinct()
        .order_by("-year")
    )


def get_selected_term(request, school):
    """
    Resolve a term from request.GET.

    Priority:
      1. ?term=<id>
      2. ?term_name=<name>
      3. first term (by year desc, term asc) that has exams for this school
    """
    term_id = request.GET.get("term")
    if term_id:
        term = get_terms_for_school(school).filter(id=term_id).first()
        if term:
            return term

    term_name = request.GET.get("term_name")
    if term_name:
        term = (
            get_terms_for_school(school)
            .filter(term__iexact=term_name)
            .first()
        )
        if term:
            return term

    return get_terms_for_school(school).first()


def get_rubric(mark, exam=None, school=None, year=None, max_mark=None):
    return get_grade_code(mark, exam=exam, school=school, year=year, max_mark=max_mark)


# =============================================================================
# AJAX HELPERS
# =============================================================================

@login_required
def load_terms(request):
    """AJAX: return <option> HTML for terms in the given year."""
    year = request.GET.get("year")

    if not year:
        return JsonResponse({"options": '<option value="">Select Year First</option>'})

    try:
        year = int(year)
    except (TypeError, ValueError):
        return JsonResponse({"options": '<option value="">Invalid Year</option>'})

    try:
        school = get_school_for_user(request.user)
    except (Http404, PermissionDenied):
        return JsonResponse({"options": '<option value="">Unauthorized</option>'})

    terms = (
        AcademicTerm.objects
        .filter(exam__school=school, exam__year=year)
        .distinct()
        .order_by("term")
    )

    if not terms.exists():
        return JsonResponse({"options": f'<option value="">No terms found for {year}</option>'})

    options = '<option value="">Select Term</option>'
    for term in terms:
        options += f'<option value="{term.pk}">{term.term}</option>'

    return JsonResponse({"options": options})


@login_required
def load_classes(request):
    """AJAX: return <option> HTML for classes in the user's school."""
    try:
        school = get_school_for_user(request.user)
    except (Http404, PermissionDenied):
        return JsonResponse({"options": '<option value="">Unauthorized</option>'})

    classes = SchoolClass.objects.filter(school=school).order_by("name", "stream")

    options = '<option value="">Select Class</option>'
    for c in classes:
        options += f'<option value="{c.id}">{c.name} {c.stream}</option>'

    return JsonResponse({"options": options})


def get_term_exams(school, term, year=None):
    """Return Exam list for a term (optionally filtered by year)."""
    if not term:
        return []

    filters = {"school": school, "term": term}
    if year:
        filters["year"] = int(year)

    return list(
        Exam.objects
        .filter(**filters)
        .select_related("term")
        .order_by("year", "term__term", "exam_type")
    )


# =============================================================================
# SUBJECTS
# =============================================================================

@login_required
@role_required("schooladmin")
def subject_list(request):
    subjects = (
        Subject.objects
        .filter(school=request.user.school)
        .order_by("name")
    )
    return render(request, "academics/subjects_list.html", {"subjects": subjects})


@login_required
def subject_add(request):
    school = request.user.school

    if request.method == "POST":
        form = SubjectForm(request.POST, school=school)
        if form.is_valid():
            subject = form.save(commit=False)
            subject.school = school
            subject.save()
            return redirect("academics:subject_list")
    else:
        form = SubjectForm(school=school)

    return render(request, "academics/subjects_add.html", {"form": form})


@login_required
def subject_edit(request, pk):
    school = request.user.school
    subject = get_object_or_404(Subject, pk=pk, school=school)

    if request.method == "POST":
        form = SubjectForm(request.POST, instance=subject, school=school)
        if form.is_valid():
            form.save()
            return redirect("academics:subject_list")
    else:
        form = SubjectForm(instance=subject, school=school)

    return render(request, "academics/subjects_add.html", {"form": form, "edit": True})


@login_required
def subject_delete(request, pk):
    school = request.user.school
    subject = get_object_or_404(Subject, pk=pk, school=school)

    if request.method == "POST":
        subject.delete()
        return redirect("academics:subject_list")

    return render(
        request,
        "academics/subject_confirm_delete.html",
        {"subject": subject},
    )


# =============================================================================
# EXAMS
# =============================================================================

@login_required
@role_required("schooladmin")
def exam_list(request):
    school = request.user.school

    exams = (
        Exam.objects
        .filter(school=school)
        .select_related("term")
        .order_by("-year", "term__term", "exam_type")
    )

    for exam in exams:
        exam.assigned_classes = (
            SchoolClass.objects
            .filter(examsubject__exam=exam)
            .distinct()
        )

    if request.method == "POST":
        exam_id = request.POST.get("exam_id")
        exam = get_object_or_404(Exam, id=exam_id, school=school)

        form = AssignExamForm(request.POST, user=request.user)
        if form.is_valid():
            classes = form.cleaned_data["classes"]
            subjects = Subject.objects.filter(school=school)

            for school_class in classes:
                for subject in subjects:
                    ExamSubject.objects.get_or_create(
                        exam=exam,
                        school_class=school_class,
                        subject=subject,
                    )

            messages.success(request, "Exam assigned successfully.")
            return redirect("academics:exam_list")
    else:
        form = AssignExamForm(user=request.user)

    return render(
        request,
        "academics/exam_list.html",
        {"exams": exams, "form": form},
    )


@login_required
@role_required("schooladmin")
def exam_add(request):
    school = request.user.school

    if request.method == "POST":
        form = ExamForm(request.POST)

        if form.is_valid():
            year = int(form.cleaned_data["year"])
            term = form.cleaned_data["term"]
            exam_type = form.cleaned_data["exam_type"]

            duplicate = Exam.objects.filter(
                school=school,
                year=year,
                term=term,
                exam_type=exam_type,
            ).exists()

            if duplicate:
                messages.error(
                    request,
                    f"{exam_type} exam already exists for {term.term} - {year}.",
                )
            else:
                exam = form.save(commit=False)
                exam.school = school
                exam.year = year
                exam.save()
                messages.success(request, "Exam saved successfully!")
                return redirect("academics:exam_list")
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = ExamForm()

    return render(request, "academics/exam_add.html", {"form": form})


@login_required
@role_required("schooladmin")
def exam_edit(request, exam_id):
    school = request.user.school
    exam = get_object_or_404(Exam, id=exam_id, school=school)

    if request.method == "POST":
        form = ExamForm(request.POST, instance=exam)

        if form.is_valid():
            year = int(form.cleaned_data["year"])
            term = form.cleaned_data["term"]
            exam_type = form.cleaned_data["exam_type"]

            duplicate = (
                Exam.objects
                .filter(school=school, year=year, term=term, exam_type=exam_type)
                .exclude(id=exam.id)
                .exists()
            )

            if duplicate:
                messages.error(
                    request,
                    f"{exam_type} exam already exists for {term.term} - {year}.",
                )
            else:
                exam = form.save(commit=False)
                exam.school = school
                exam.year = year
                exam.save()
                messages.success(request, "Exam updated successfully!")
                return redirect("academics:exam_list")
    else:
        form = ExamForm(instance=exam)

    return render(
        request,
        "academics/exam_add.html",
        {"form": form, "exam": exam},
    )


def exam_delete(request, pk):
    exam = get_object_or_404(Exam, pk=pk, school=request.user.school)
    exam.delete()
    return redirect("academics:exam_list")


@login_required
@role_required("schooladmin")
def exam_subject_add(request, exam_id):
    exam = get_object_or_404(Exam, id=exam_id, school=request.user.school)
    classes = SchoolClass.objects.filter(school=request.user.school)
    subjects = Subject.objects.filter(school=request.user.school)

    if request.method == "POST":
        for cls in classes:
            subject_ids = request.POST.getlist(f"class_{cls.id}_subjects")
            for subj_id in subject_ids:
                subj = Subject.objects.get(id=subj_id, school=request.user.school)
                ExamSubject.objects.get_or_create(
                    exam=exam,
                    subject=subj,
                    school_class=cls,
                )

        messages.success(request, "ExamSubjects assigned successfully.")
        return redirect("academics:exam_list")

    return render(
        request,
        "academics/exam_subject_add.html",
        {"exam": exam, "classes": classes, "subjects": subjects},
    )


@login_required
@role_required("schooladmin")
def assign_subjects_to_exam(request):
    school = request.user.school
    assigned_subjects = ExamSubject.objects.none()
    exam = None
    school_class = None

    classes = (
        SchoolClass.objects
        .filter(school=school)
        .order_by("name", "stream")
    )

    if request.method == "POST":
        form = AssignSubjectsToExamForm(request.POST, school=school)

        if form.is_valid():
            year = int(form.cleaned_data["year"])
            term = form.cleaned_data["term"]
            exam = form.cleaned_data["exam"]
            school_classes = form.cleaned_data["school_class"]
            subjects = form.cleaned_data["subjects"]

            if exam.year != year or exam.term_id != term.id:
                form.add_error(
                    "exam",
                    "The selected exam does not match the academic year and term.",
                )
            else:
                for cls in school_classes:
                    for subject in subjects:
                        ExamSubject.objects.get_or_create(
                            exam=exam,
                            school_class=cls,
                            subject=subject,
                        )

                first_class = school_classes.first()
                messages.success(request, "Subjects assigned successfully.")
                return redirect(
                    f"{request.path}"
                    f"?exam={exam.id}"
                    f"&class={first_class.id if first_class else ''}"
                )
    else:
        form = AssignSubjectsToExamForm(school=school)

        exam_id = request.GET.get("exam")
        class_id = request.GET.get("class")

        if exam_id and class_id:
            exam = get_object_or_404(Exam, id=exam_id, school=school)
            school_class = get_object_or_404(SchoolClass, id=class_id, school=school)
            assigned_subjects = ExamSubject.objects.filter(
                exam=exam,
                school_class=school_class,
            )

    return render(
        request,
        "academics/assign_subjects_to_exam.html",
        {
            "form": form,
            "classes": classes,
            "assigned_subjects": assigned_subjects,
            "exam": exam,
            "school_class": school_class,
            "selected_class_ids": [],
            "assigned_ids": [],
        },
    )


@login_required
@role_required("schooladmin")
def remove_exam_subject(request, pk):
    exam_subject = get_object_or_404(
        ExamSubject,
        pk=pk,
        exam__school=request.user.school,
    )

    exam_id = exam_subject.exam.id
    class_id = exam_subject.school_class.id

    if request.method == "POST":
        exam_subject.delete()
        messages.success(request, "Subject removed successfully.")

    return redirect(
        f"/academics/exams/assign-subjects/?exam={exam_id}&class={class_id}"
    )


@login_required
@role_required("schooladmin")
def unassign_exam_class(request, exam_id, class_id):
    exam = get_object_or_404(Exam, id=exam_id, school=request.user.school)
    school_class = get_object_or_404(SchoolClass, id=class_id, school=request.user.school)

    if request.method == "POST":
        if StudentMark.objects.filter(exam=exam, school_class=school_class).exists():
            messages.error(
                request,
                "Marks have already been entered for this class. Delete the marks first.",
            )
            return redirect("academics:exam_list")

        ExamSubject.objects.filter(exam=exam, school_class=school_class).delete()
        messages.success(request, f"{school_class.name} has been removed from the exam.")

    return redirect("academics:exam_list")


# =============================================================================
# TEACHER – EXAM SELECTION & CLASS OVERVIEW
# =============================================================================


@login_required
@role_required("teacher")
def select_exam(request, class_id, subject_id):

    teacher = getattr(request.user, "teacher", None)

    # --------------------------------------------------------
    # 1. VERIFY TEACHER PROFILE
    # --------------------------------------------------------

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

    # --------------------------------------------------------
    # 2. GET CLASS AND SUBJECT WITH SCHOOL RESTRICTIONS
    # --------------------------------------------------------

    school_class = get_object_or_404(
        SchoolClass,
        id=class_id,
        school=teacher.school,
    )

    subject = get_object_or_404(
        Subject,
        id=subject_id,
        school=teacher.school,
    )

    # --------------------------------------------------------
    # 3. VERIFY TEACHER PERMISSIONS
    # --------------------------------------------------------

    # The main class teacher can access every subject in
    # their assigned class.
    is_class_teacher = (
        school_class.class_teacher_id == teacher.id
    )

    # Other teachers must have an explicit subject assignment.
    assignment_exists = TeacherSubjectAssignment.objects.filter(
        teacher=teacher,
        school_class=school_class,
        subject=subject,
    ).exists()

    # Allow access if the teacher is either:
    # - The main class teacher; OR
    # - Assigned to teach this subject in this class.
    if not is_class_teacher and not assignment_exists:
        raise PermissionDenied(
            "You are not assigned to teach this subject in this class."
        )

    # --------------------------------------------------------
    # 4. VERIFY SUBJECT BELONGS TO THE CLASS
    # --------------------------------------------------------

    subject_in_class = ExamSubject.objects.filter(
        school_class=school_class,
        subject=subject,
        exam__school=teacher.school,
    ).exists()

    if not subject_in_class:
        raise PermissionDenied(
            "This subject is not available for the selected class."
        )

    # --------------------------------------------------------
    # 5. GET EXAMINATIONS FOR THIS CLASS AND SUBJECT
    # --------------------------------------------------------

    exam_subjects = (
        ExamSubject.objects
        .filter(
            school_class=school_class,
            subject=subject,
            exam__school=teacher.school,
        )
        .select_related(
            "exam",
            "exam__term",
        )
        .order_by(
            "-exam__year",
            "exam__term__term",
            "exam__exam_type",
        )
    )

    # --------------------------------------------------------
    # 6. CONTEXT
    # --------------------------------------------------------

    context = {
        "school_class": school_class,
        "subject": subject,
        "exam_subjects": exam_subjects,
        "teacher": teacher,
        "is_class_teacher": is_class_teacher,
    }

    return render(
        request,
        "academics/select_exam.html",
        context,
    )


@login_required
@role_required("teacher")
def class_overview(request, class_id):
    teacher = get_object_or_404(Teacher, user=request.user)
    school_class = get_object_or_404(SchoolClass, id=class_id, school=teacher.school)

    students = Student.objects.filter(student_class=school_class)

    subjects = Subject.objects.filter(
        teachersubjectassignment__school_class=school_class,
        teachersubjectassignment__teacher=teacher,
    ).distinct()

    return render(
        request,
        "academics/class_overview.html",
        {
            "school_class": school_class,
            "students": students,
            "subjects": subjects,
        },
    )


@login_required
@role_required("teacher")
def select_marks_classes(request):
    teacher = request.user.teacher

    assignments = TeacherClass.objects.filter(teacher=teacher)
    classes = SchoolClass.objects.filter(
        id__in=assignments.values_list("school_class_id", flat=True)
    ).distinct()

    if request.method == "POST":
        class_ids = request.POST.getlist("classes")
        if class_ids:
            url = reverse("academics:enter_marks_multi")
            return redirect(f"{url}?classes={','.join(class_ids)}")

    return render(request, "academics/select_classes.html", {"classes": classes})


@login_required
@role_required("teacher")
def select_classes(request):
    teacher = request.user.teacher
    classes = SchoolClass.objects.filter(
        teachersubjectassignment__teacher=teacher
    ).distinct()

    return render(request, "academics/select_classes.html", {"classes": classes})


# =============================================================================
# MARKS ENTRY
# =============================================================================
def get_teacher_editable_subject_ids(teacher, school_class, subjects=None):
    """
    A class teacher can enter all subjects in their own class.
    Other teachers can enter only their assigned subjects.
    """
    if school_class.class_teacher_id == teacher.id:
        if subjects is not None:
            return set(subjects.values_list("id", flat=True))

        return set(
            ExamSubject.objects.filter(
                school_class=school_class
            ).values_list("subject_id", flat=True)
        )

    assignments = TeacherSubjectAssignment.objects.filter(
        teacher=teacher,
        school_class=school_class,
    )

    if subjects is not None:
        assignments = assignments.filter(subject__in=subjects)

    return set(assignments.values_list("subject_id", flat=True))
    

@login_required
@role_required("teacher", "schooladmin")
def enter_marks(request, class_id, exam_id):
    user = request.user
    teacher = None

    # =====================================================
    # 1. IDENTIFY SCHOOL
    # =====================================================

    if user.role == "teacher":
        if not hasattr(user, "teacher"):
            messages.error(request, "Teacher profile required.")
            return redirect(
                "academics:class_overview",
                class_id=class_id
            )

        teacher = user.teacher
        school = teacher.school

    elif user.role == "schooladmin":
        if not user.school:
            messages.error(
                request,
                "School administrator is not linked to a school."
            )
            return redirect("academics:exam_list")

        school = user.school

    else:
        raise PermissionDenied

    # =====================================================
    # 2. RETRIEVE CLASS AND EXAM
    # =====================================================

    school_class = get_object_or_404(
        SchoolClass,
        id=class_id,
        school=school
    )

    exam = get_object_or_404(
        Exam,
        id=exam_id,
        school=school
    )

    exam_subjects = ExamSubject.objects.filter(
        exam=exam,
        school_class=school_class
    ).select_related("subject")

    if not exam_subjects.exists():
        raise Http404(
            "This exam is not assigned to this class."
        )

    # =====================================================
    # 3. RETRIEVE SUBJECTS
    # =====================================================

    subjects = (
        Subject.objects
        .filter(
            examsubject__exam=exam,
            examsubject__school_class=school_class
        )
        .distinct()
        .order_by("name")
    )

    # =====================================================
    # 4. SUBJECT PERMISSIONS
    # =====================================================

       # =====================================================
    # 4. SUBJECT PERMISSIONS
    # =====================================================

    is_class_teacher = False

    if user.role == "teacher":

        is_class_teacher = (
            school_class.class_teacher_id == teacher.id
        )

        editable_subject_ids = get_teacher_editable_subject_ids(
            teacher,
            school_class,
            subjects,
        )

    elif user.role == "schooladmin":

        editable_subject_ids = set(
            subjects.values_list("id", flat=True)
        )

    else:
        raise PermissionDenied

    # =====================================================
    # 5. RETRIEVE SCHOOL GRADING SCALE
    # USE THE EXAM YEAR
    # =====================================================

    grading_scale = (
        SchoolGradingScale.objects
        .filter(
            school=school,
            year=exam.year
        )
        .prefetch_related("grade_bands")
        .first()
    )

    grade_bands = (
        list(
            grading_scale.grade_bands.all().order_by(
                "minimum_score"
            )
        )
        if grading_scale else []
    )

    max_band_points = max(
        (
            Decimal(str(band.points))
            for band in grade_bands
            if band.points is not None
        ),
        default=Decimal("0")
    )

    # =====================================================
    # 6. FIND MATCHING GRADE BAND
    # =====================================================

    def find_grade_band(percentage):

        if percentage is None:
            return None

        try:
            percentage = Decimal(str(percentage))

        except (InvalidOperation, TypeError, ValueError):
            return None

        for band in grade_bands:

            minimum = Decimal(str(band.minimum_score))
            maximum = Decimal(str(band.maximum_score))

            if minimum <= percentage <= maximum:
                return band

        return None

    # =====================================================
    # 7. CENTRAL GRADING CALCULATION
    # =====================================================

    def calculate_grade(mark):

        result = {
            "percentage": None,
            "grade": "",
            "description": "",
            "points": None,
        }

        if mark is None or exam.max_mark is None:
            return result

        try:
            maximum = Decimal(str(exam.max_mark))

            if maximum <= 0:
                return result

            percentage = (
                Decimal(str(mark))
                / maximum
                * Decimal("100")
            ).quantize(Decimal("0.01"))

            result["percentage"] = percentage

            band = find_grade_band(percentage)

            if band:

                result.update({
                    "grade": band.grade,
                    "description": (
                        band.description or band.grade
                    ),
                    "points": band.points,
                })

            elif grade_bands:

                result["description"] = (
                    "No matching grading range"
                )

            else:

                result["description"] = (
                    "Grading scale not configured"
                )

        except (InvalidOperation, TypeError, ValueError):
            pass

        return result

    # =====================================================
    # 8. RETRIEVE STUDENTS
    # =====================================================

    students = list(
        Student.objects
        .filter(
            school=school,
            student_class=school_class
        )
        .select_related("user")
        .order_by(
            "user__last_name",
            "user__first_name"
        )
    )

    # =====================================================
    # 9. EXISTING MARKS
    # =====================================================

    existing_marks = {}

    marks_queryset = StudentMark.objects.filter(
        exam=exam,
        school_class=school_class,
        student__in=students,
        subject__in=subjects
    )

    for mark in marks_queryset:

        existing_marks.setdefault(
            mark.student_id,
            {}
        )[mark.subject_id] = mark.marks

    # =====================================================
    # 10. SAVE MARKS
    # =====================================================

    if request.method == "POST":

        errors = []
        marks_to_save = []

        maximum_mark = Decimal(str(exam.max_mark))

        for student in students:

            for subject in subjects:

                # -----------------------------------------
                # SECURITY: TEACHERS CANNOT EDIT
                # UNASSIGNED SUBJECTS
                # -----------------------------------------

                if subject.id not in editable_subject_ids:
                    continue

                # IMPORTANT:
                # The template must use this exact field name.
                value = request.POST.get(
                    f"marks_{student.id}_{subject.id}",
                    ""
                ).strip()

                # Blank fields leave existing marks untouched.
                if value == "":
                    continue

                # -----------------------------------------
                # VALIDATE WHOLE NUMBER
                # -----------------------------------------

                try:
                    mark_value = Decimal(value)

                    if not mark_value.is_finite():
                        raise InvalidOperation

                    if mark_value != mark_value.to_integral_value():
                        raise InvalidOperation

                    if (
                        mark_value < 0
                        or mark_value > maximum_mark
                    ):
                        errors.append(
                            f"Marks for {student.user.get_full_name()} "
                            f"in {subject.name} must be between "
                            f"0 and {exam.max_mark}."
                        )
                        continue

                    mark_value = int(mark_value)

                except (
                    InvalidOperation,
                    TypeError,
                    ValueError
                ):
                    errors.append(
                        f"Invalid whole-number mark for "
                        f"{student.user.get_full_name()} "
                        f"in {subject.name}."
                    )
                    continue

                marks_to_save.append({
                    "student": student,
                    "subject": subject,
                    "mark": mark_value,
                })

        # -----------------------------------------
        # DO NOT SAVE PARTIAL RESULTS IF INVALID
        # MARKS WERE SUBMITTED
        # -----------------------------------------

        if errors:

            for error in errors[:10]:
                messages.error(request, error)

            return redirect(request.path)

        # -----------------------------------------
        # SAVE VALIDATED MARKS
        # -----------------------------------------

        with transaction.atomic():

            for item in marks_to_save:

                StudentMark.objects.update_or_create(
                    student=item["student"],
                    subject=item["subject"],
                    exam=exam,
                    defaults={
                        "marks": item["mark"],
                        "school_class": school_class,

                        # StudentMark.facilitator references
                        # the AUTH_USER_MODEL.
                        "facilitator": user,
                    }
                )

        messages.success(
            request,
            f"Successfully saved {len(marks_to_save)} marks."
        )

        return redirect(
            "academics:class_overview",
            class_id=class_id
        )

    # =====================================================
    # 11. BUILD STUDENT MARKS USING GRADING SCALE
    # =====================================================

    for student in students:

        student.marks_list = []
        total = Decimal("0")

        for subject in subjects:

            mark_value = existing_marks.get(
                student.id,
                {}
            ).get(subject.id, "")

            grade_info = calculate_grade(
                mark_value if mark_value != "" else None
            )

            if mark_value != "":
                total += Decimal(str(mark_value))

            student.marks_list.append({

                "subject": subject,

                "mark": mark_value,

                "grade": grade_info["grade"],

                "percentage": grade_info["percentage"],

                "description": grade_info["description"],

                "points": grade_info["points"],

                # NEW: TEMPLATE PERMISSION
                "editable": (
                    subject.id in editable_subject_ids
                ),

            })

        student.total = float(total)

        student.average = (
            round(float(total / len(subjects)), 2)
            if subjects else 0
        )

    # =====================================================
    # 12. SCHOOL BRANDING
    # =====================================================

    school_logo_url = None

    if getattr(school, "logo", None):

        try:
            school_logo_url = school.logo.url

        except (ValueError, AttributeError):
            school_logo_url = None

    school_motto = getattr(school, "motto", "") or ""

    # =====================================================
    # 13. GRADING SCALE STATUS
    # =====================================================

    if not grading_scale:

        messages.warning(
            request,
            f"No grading scale has been configured for "
            f"{school.name} for {exam.year}."
        )

    elif not grade_bands:

        messages.warning(
            request,
            "The selected grading scale has no grade ranges."
        )

    # =====================================================
    # 14. DEBUG INFORMATION
    # =====================================================

    print("========== MARKS ENTRY DEBUG ==========")
    print("School:", school)
    print("Teacher:", teacher)
    print("Exam:", exam)
    print("Exam year:", exam.year)
    print("Grading scale:", grading_scale)
    print("Grade bands:", len(grade_bands))
    print("Total subjects:", len(subjects))
    print("Editable subjects:", len(editable_subject_ids))

    for band in grade_bands:
        print(
            band.grade,
            band.minimum_score,
            band.maximum_score,
            band.points
        )

    print("Maximum band points:", max_band_points)
    print("=======================================")

    # =====================================================
    # 15. RENDER TEMPLATE
    # =====================================================

    return render(
        request,
        "academics/enter_marks.html",
        {
            "exam": exam,

            "school_class": school_class,

            "students": students,

            "subjects": subjects,

            "school": school,

            "school_logo_url": school_logo_url,

            "school_motto": school_motto,

            "subject_col_width": 4,

            "facilitator_name": (
                user.get_full_name() or user.username
            ),

            "class_teacher": getattr(
                school_class,
                "class_teacher",
                None
            ),

            # GRADING CONFIGURATION
            "grading_scale": grading_scale,

            "grade_bands": grade_bands,

            "max_band_points": max_band_points,

            # NEW PERMISSION DATA
            "editable_subject_ids": editable_subject_ids,

            "teacher": teacher,
        },
    )




@login_required
@role_required("teacher", "schooladmin")
@require_POST
def save_mark_ajax(request):

    try:
        user = request.user
        teacher = None

        # ==============================================
        # 1. IDENTIFY SCHOOL
        # ==============================================

        if user.role == "teacher":

            teacher = getattr(user, "teacher", None)

            if not teacher:
                return JsonResponse({
                    "status": "error",
                    "message": "Teacher profile not found"
                }, status=403)

            school = teacher.school

        elif user.role == "schooladmin":

            school = user.school

            if not school:
                return JsonResponse({
                    "status": "error",
                    "message": "School not linked"
                }, status=403)

        else:
            return JsonResponse({
                "status": "error",
                "message": "Permission denied"
            }, status=403)

        # ==============================================
        # 2. READ JSON REQUEST
        # ==============================================

        try:
            data = json.loads(request.body or "{}")

        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({
                "status": "error",
                "message": "Invalid JSON request"
            }, status=400)

        student_id = data.get("student_id")
        subject_id = data.get("subject_id")
        exam_id = data.get("exam_id")
        raw_mark = data.get("mark")

        if not all([
            student_id,
            subject_id,
            exam_id
        ]):
            return JsonResponse({
                "status": "error",
                "message": "Missing required fields"
            }, status=400)

        if raw_mark is None or str(raw_mark).strip() == "":
            return JsonResponse({
                "status": "error",
                "message": "Please enter a mark"
            }, status=400)

        # ==============================================
        # 3. RETRIEVE RECORDS WITH SCHOOL VALIDATION
        # ==============================================

        try:
            student = Student.objects.get(
                id=student_id,
                school=school
            )

            subject = Subject.objects.get(
                id=subject_id,
                school=school
            )

            exam = Exam.objects.get(
                id=exam_id,
                school=school
            )

        except Student.DoesNotExist:
            return JsonResponse({
                "status": "error",
                "message": "Student not found"
            }, status=404)

        except Subject.DoesNotExist:
            return JsonResponse({
                "status": "error",
                "message": "Subject not found"
            }, status=404)

        except Exam.DoesNotExist:
            return JsonResponse({
                "status": "error",
                "message": "Exam not found"
            }, status=404)

        school_class = student.student_class

        if not school_class or school_class.school_id != school.id:
            return JsonResponse({
                "status": "error",
                "message": "Invalid learner class"
            }, status=403)

        # ==============================================
        # 4. VERIFY SUBJECT BELONGS TO EXAM AND CLASS
        # ==============================================

        exam_subject_exists = ExamSubject.objects.filter(
            exam=exam,
            school_class=school_class,
            subject=subject
        ).exists()

        if not exam_subject_exists:
            return JsonResponse({
                "status": "error",
                "message": (
                    "This subject is not assigned to this "
                    "examination and class."
                )
            }, status=403)

        # ==============================================
        # 5. VERIFY TEACHER SUBJECT ASSIGNMENT
        # ==============================================

        if user.role == "teacher":

            is_class_teacher = (
                school_class.class_teacher_id == teacher.id
            )

            if not is_class_teacher:

                assigned = TeacherSubjectAssignment.objects.filter(
                    teacher=teacher,
                    school_class=school_class,
                    subject=subject
                ).exists()

                if not assigned:
                    return JsonResponse({
                        "status": "error",
                        "message": (
                            "You are not assigned to enter marks "
                            "for this subject in this class."
                        )
                    }, status=403)

        # ==============================================
        # 6. VALIDATE MARK
        # ==============================================

        try:
            mark = Decimal(str(raw_mark))

            if not mark.is_finite():
                raise InvalidOperation

            # Marks must be whole numbers.
            if mark != mark.to_integral_value():
                return JsonResponse({
                    "status": "error",
                    "message": "Marks must be whole numbers"
                }, status=400)

            maximum = Decimal(str(exam.max_mark))

            if mark < 0 or mark > maximum:
                return JsonResponse({
                    "status": "error",
                    "message": (
                        f"Marks must be between 0 and "
                        f"{exam.max_mark}"
                    )
                }, status=400)

            mark = int(mark)

        except (
            InvalidOperation,
            TypeError,
            ValueError
        ):
            return JsonResponse({
                "status": "error",
                "message": "Invalid mark"
            }, status=400)

        # ==============================================
        # 7. SAVE MARK
        # ==============================================

        with transaction.atomic():

            obj, created = StudentMark.objects.update_or_create(
                student=student,
                subject=subject,
                exam=exam,
                defaults={
                    "marks": mark,
                    "school_class": school_class,

                    # facilitator references AUTH_USER_MODEL
                    "facilitator": user,
                }
            )

        # ==============================================
        # 8. SUCCESS RESPONSE
        # ==============================================

        return JsonResponse({
            "status": "ok",
            "created": created,
            "mark": obj.marks,
            "message": "Mark saved successfully"
        })

    except Exception:
        print(traceback.format_exc())

        return JsonResponse({
            "status": "error",
            "message": "Internal server error"
        }, status=500)



# =============================================================================
# REPORTING
# =============================================================================

@login_required
def student_report(request, student_id):
    school = get_school_for_user(request.user)

    student = get_object_or_404(
        Student.objects.select_related("user", "school", "student_class"),
        id=student_id,
        student_class__school=school,
    )

    # 1. Subjects
    subjects = list(
        Subject.objects.filter(
            teachersubjectassignment__school_class=student.student_class,
            school=school,
        )
        .distinct()
        .order_by("name")
    )

    # 2. Filter params
    def int_param(name):
        raw = request.GET.get(name)
        if not raw or raw == "None":
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    term_id = int_param("term")
    year = int_param("year")

    # 3. Select term
    term_qs = get_terms_for_school(school)
    if term_id:
        term_qs = term_qs.filter(id=term_id)
    if year:
        term_qs = term_qs.filter(exam__year=year)

    term = term_qs.first()
    if not term:
        messages.error(request, "No academic term found for the selected period.")
        return redirect("academics:report_list")

    selected_year = year
    if selected_year is None:
        selected_year = (
            Exam.objects.filter(school=school, term=term)
            .order_by("-year")
            .values_list("year", flat=True)
            .first()
        )
    if selected_year is None:
        messages.error(request, "No exams found for this term.")
        return redirect("academics:report_list")

    # 4. Exams
    exams = list(
        Exam.objects.filter(
            school=school,
            year=selected_year,
            term=term,
            id__in=ExamSubject.objects.filter(
                school_class=student.student_class,
                exam__school=school,
            ).values_list("exam_id", flat=True),
        )
        .select_related("term")
        .order_by("exam_type")
    )

    if not exams:
        messages.warning(
            request,
            "No exams have been assigned to this class for the selected term.",
        )

    exam_ids = [e.id for e in exams]
    subject_ids = [s.id for s in subjects]

    # 5. Grading scale
    grading_scale = (
        SchoolGradingScale.objects
        .filter(school=school, year=selected_year)
        .prefetch_related("grade_bands")
        .first()
    )
    grade_bands = (
        list(grading_scale.grade_bands.all().order_by("-minimum_score"))
        if grading_scale else []
    )

    ordered_bands = sorted(
        grade_bands, key=lambda b: Decimal(str(b.minimum_score))
    )

    def find_grade_band(percentage):
        if percentage is None:
            return None
        try:
            pct = Decimal(str(percentage))
        except (InvalidOperation, TypeError, ValueError):
            return None
        for band in ordered_bands:
            lo = Decimal(str(band.minimum_score))
            hi = Decimal(str(band.maximum_score))
            if lo <= pct <= hi:
                return band
        return None

    def get_school_grade(percentage):
        empty = {"grade": "", "description": "No assessment data.", "points": None}
        if percentage is None:
            return empty
        if not grade_bands:
            return {"grade": "", "description": "Grading scale not configured.", "points": None}

        band = find_grade_band(percentage)
        if band:
            return {
                "grade": band.grade,
                "description": band.description or band.grade,
                "points": band.points,
            }

        result = get_grade_result(
            percentage, school=school, year=selected_year, max_mark=100
        )
        return {
            "grade": result.get("grade", ""),
            "description": result.get("description") or "No grade assigned.",
            "points": result.get("points"),
        }

    # 6. Marks
    all_student_marks = list(
        StudentMark.objects.filter(
            student__student_class=student.student_class,
            subject_id__in=subject_ids,
            exam_id__in=exam_ids,
        ).select_related("student", "facilitator", "exam", "subject")
    )

    marks_map = {
        (m.student_id, m.exam_id, m.subject_id): m
        for m in all_student_marks
    }

    # 7. Subject rows
    report_rows = []
    exam_percentage_totals = [Decimal("0") for _ in exams]
    exam_percentage_counts = [0 for _ in exams]
    exam_points_totals = [0 for _ in exams]
    exam_points_counts = [0 for _ in exams]
    facilitator = None

    for subject in subjects:
        subject_marks = []
        trends = []
        percentages = []
        previous_percentage = None

        for index, exam in enumerate(exams):
            mark_obj = marks_map.get((student.id, exam.id, subject.id))
            mark = (
                mark_obj.marks
                if mark_obj and mark_obj.marks is not None
                else None
            )

            percentage = None
            if mark is not None and exam.max_mark:
                percentage = (
                    Decimal(str(mark)) / Decimal(str(exam.max_mark))
                    * Decimal("100")
                ).quantize(Decimal("0.01"))

                percentages.append(percentage)
                exam_percentage_totals[index] += percentage
                exam_percentage_counts[index] += 1

                if facilitator is None and mark_obj.facilitator:
                    facilitator = mark_obj.facilitator

            if percentage is None or previous_percentage is None:
                trend = "same"
            elif percentage > previous_percentage:
                trend = "up"
            elif percentage < previous_percentage:
                trend = "down"
            else:
                trend = "same"

            grade_info = get_school_grade(percentage)
            points = grade_info.get("points")

            if points is not None:
                exam_points_totals[index] += points
                exam_points_counts[index] += 1

            subject_marks.append({
                "mark": mark if mark is not None else "",
                "percentage": float(percentage) if percentage is not None else None,
                "grade": grade_info["grade"],
                "description": grade_info["description"],
                "trend": trend,
                "points": points,
                "has_mark": mark is not None,
            })
            trends.append({
                "mark": mark if mark is not None else "",
                "trend": trend,
            })

            if percentage is not None:
                previous_percentage = percentage

        subject_average = (
            sum(percentages) / len(percentages) if percentages else None
        )
        subject_grade = get_school_grade(subject_average)

        report_rows.append({
            "subject": subject.name,
            "marks": subject_marks,
            "remarks": generate_subject_remark(
                subject_marks,
                subject_average,
            ),
            "grade": subject_grade["grade"],
            "average_percentage": (
                round(float(subject_average), 2)
                if subject_average is not None else None
            ),
        })

    # 8. Exam averages
    exam_averages = [
        round(
            float(exam_percentage_totals[i] / exam_percentage_counts[i]), 2
        ) if exam_percentage_counts[i] else 0
        for i in range(len(exams))
    ]

    # 8b. Exam points + max possible
    max_band_points = max((b.points for b in grade_bands), default=0)
    exam_points = [
        exam_points_totals[i] if exam_points_counts[i] else 0
        for i in range(len(exams))
    ]
    exam_max_points = [max_band_points * len(subjects) for _ in exams]
    exam_points_pairs = list(zip(exam_points, exam_max_points))
    total_points = sum(exam_points)
    total_max_points = sum(exam_max_points)

    # 9. Overall
    valid_exam_averages = [
        avg for i, avg in enumerate(exam_averages) if exam_percentage_counts[i]
    ]
    overall_average = (
        round(sum(valid_exam_averages) / len(valid_exam_averages), 2)
        if valid_exam_averages else 0
    )
    overall_grade = get_school_grade(Decimal(str(overall_average)))
    overall_remark = generate_overall_remark_with_trend(
        overall_average,
        report_rows,
    )

    # 10. Class ranking
    student_scores = {}
    for m in all_student_marks:
        if m.marks is None or not m.exam.max_mark:
            continue
        pct = Decimal(str(m.marks)) / Decimal(str(m.exam.max_mark)) * Decimal("100")
        student_scores.setdefault(m.student_id, []).append(pct)

    class_averages = {
        sid: sum(scores) / len(scores)
        for sid, scores in student_scores.items()
        if scores
    }

    sorted_scores = sorted(
        class_averages.items(), key=lambda item: item[1], reverse=True
    )

    student_rank = "—"
    previous_score = None
    current_rank = 0
    for index, (rank_student_id, score) in enumerate(sorted_scores):
        if previous_score is None or score < previous_score:
            current_rank = index + 1
        if rank_student_id == student.id:
            student_rank = current_rank
            break
        previous_score = score

    # 11. Warnings
    if not grade_bands:
        messages.warning(
            request,
            f"No grading ranges are configured for {school.name} for {selected_year}.",
        )

    # 12. Render
    return render(request, "academics/student_report.html", {
        "student": student,
        "school": school,
        "term": term,
        "year": selected_year,
        "exams": exams,
        "report_rows_with_trends": report_rows,
        "exam_averages": exam_averages,
        "student_rank": student_rank,
        "facilitator": facilitator,
        "overall_average": overall_average,
        "overall_grade": overall_grade["grade"],
        "overall_remark": overall_remark,
        "grading_scale": grading_scale,
        "grade_bands": grade_bands,
        "no_exams": not exams,
        "exam_points": exam_points,
        "exam_max_points": exam_max_points,
        "exam_points_pairs": exam_points_pairs,
        "total_points": total_points,
        "total_max_points": total_max_points,
        "max_band_points": max_band_points,
    })


@login_required
@role_required("schooladmin")
def report_list(request):
    school = request.user.school
    classes = SchoolClass.objects.filter(school=school)

    years = get_years_for_school(school)
    terms = get_terms_for_school(school)

    selected_year = request.GET.get("year")
    selected_term_id = request.GET.get("term")

    selected_term = None
    if selected_year and selected_term_id:
        selected_term = (
            AcademicTerm.objects
            .filter(
                id=selected_term_id,
                exam__school=school,
                exam__year=selected_year,
            )
            .first()
        )

    return render(
        request,
        "academics/report_list.html",
        {
            "classes": classes,
            "years": years,
            "terms": terms,
            "selected_year": selected_year,
            "selected_term": selected_term,
        },
    )


# =============================================================================
# TREND-AWARE REMARK GENERATORS
# =============================================================================

def generate_subject_remark(marks_list, average_percentage):
    """
    Analyze a subject's marks across exams and return a trend-aware remark.

    `marks_list` is the list of mark dicts built in class_report:
        {
            "exam": Exam,
            "mark": raw_mark | "",
            "grade": "A",
            "description": "...",
            "percentage": Decimal | None,
            "trend": "up" | "down" | "same",
            "has_mark": bool,
            "points": int | None,
        }

    `average_percentage` is the subject's mean percentage across exams.

    Returns a short human-readable remark combining:
      - overall performance level (from the average)
      - trend direction (improving / declining / stable / fluctuating)
    """
    # ---- Collect valid marks (those with has_mark=True) ----
    valid = [m for m in marks_list if m.get("has_mark")]

    if not valid:
        return "No assessment data available."

    # ---- Performance band from the average ----
    try:
        avg = float(average_percentage or 0)
    except (TypeError, ValueError):
        avg = 0.0

    if avg >= 80:
        level = "Excellent"
    elif avg >= 65:
        level = "Good"
    elif avg >= 50:
        level = "Fair"
    else:
        level = "Below expectation"

    # ---- Trend analysis ----
    trends = [
        m.get("trend")
        for m in valid
        if m.get("trend") in ("up", "down", "same")
    ]

    if len(valid) == 1:
        return f"{level} start — baseline established."

    up = trends.count("up")
    down = trends.count("down")
    same = trends.count("same")
    total = len(trends) or 1

    # ---- Classify the overall pattern ----
    if up / total >= 0.75:
        trend_text = "consistent improvement"
    elif up / total >= 0.5 and down <= 1:
        trend_text = "generally improving"
    elif down / total >= 0.75:
        trend_text = "consistent decline"
    elif down / total >= 0.5 and up <= 1:
        trend_text = "declining"
    elif same == total:
        trend_text = "steady performance"
    elif up > 0 and down > 0:
        trend_text = "fluctuating performance"
    else:
        trend_text = "stable performance"

    return f"{level} performance — {trend_text}."


def generate_overall_remark_with_trend(average_percentage, rows):
    """
    Overall remark that blends the average grade with a cross-subject trend view.
    """
    try:
        avg = float(average_percentage or 0)
    except (TypeError, ValueError):
        avg = 0.0

    if avg >= 80:
        level = "Excellent overall performance"
    elif avg >= 65:
        level = "Good overall performance"
    elif avg >= 50:
        level = "Fair overall performance"
    else:
        level = "Performance needs significant improvement"

    improving = declining = 0
    for row in rows:
        for m in row.get("marks", []):
            if not m.get("has_mark"):
                continue
            if m.get("trend") == "up":
                improving += 1
            elif m.get("trend") == "down":
                declining += 1

    if improving > declining * 2:
        trend_text = "Most subjects show improvement."
    elif declining > improving * 2:
        trend_text = "Several subjects show decline — attention needed."
    elif improving and declining:
        trend_text = "Mixed trends across subjects."
    else:
        trend_text = "Performance is steady across subjects."

    return f"{level}. {trend_text}"


# =============================================================================
# CLASS REPORT
# =============================================================================

@login_required
@role_required("schooladmin", "teacher")
def class_report(request, class_id=None):
    from decimal import Decimal, InvalidOperation

    # =====================================================
    # 1. IDENTIFY SCHOOL
    # =====================================================
    user = request.user

    if user.role == "teacher":
        if not hasattr(user, "teacher"):
            messages.error(request, "Teacher profile required.")
            return redirect("academics:report_list")

        school = user.teacher.school

    elif user.role == "schooladmin":
        if not hasattr(user, "school"):
            messages.error(request, "School admin not linked to a school.")
            return redirect("academics:report_list")

        school = user.school

    else:
        raise Http404("Unauthorized")

    # =====================================================
    # 2. CLEAN INPUTS
    # =====================================================
    def clean_int(value):
        try:
            if value is None:
                return None

            value = str(value).strip()

            if value.lower() in ("", "none", "null", "undefined"):
                return None

            return int(value)

        except (TypeError, ValueError):
            return None

    selected_class_id = clean_int(
        class_id or request.GET.get("class")
    )

    if selected_class_id is None:
        messages.error(request, "Please select a valid class.")
        return redirect("academics:report_list")

    selected_year = clean_int(request.GET.get("year"))
    selected_term_id = clean_int(request.GET.get("term"))

    # =====================================================
    # 3. CLASSES
    # =====================================================
    classes = list(
        SchoolClass.objects.filter(school=school)
        .only("id", "name", "stream")
        .order_by("name", "stream")
    )

    school_class = get_object_or_404(
        SchoolClass.objects.filter(school=school),
        pk=selected_class_id,
    )

    # =====================================================
    # 4. ACADEMIC YEAR AND TERM
    # =====================================================
    years = list(range(2020, 2091))

    if selected_year not in years:
        selected_year = timezone.now().year

    if selected_year not in years:
        selected_year = 2090

    terms = list(
        AcademicTerm.objects.filter(exam__school=school)
        .distinct()
        .order_by("-exam__year", "term")
    )

    selected_term = None

    if selected_term_id:
        selected_term = next(
            (t for t in terms if t.id == selected_term_id),
            None,
        )

        if selected_term:
            term_exists = Exam.objects.filter(
                school=school,
                year=selected_year,
                term=selected_term,
            ).exists()

            if not term_exists:
                selected_term = None

    if selected_term is None:
        selected_term = (
            AcademicTerm.objects.filter(
                exam__school=school,
                exam__year=selected_year,
            )
            .distinct()
            .order_by("term")
            .first()
        )

    selected_term_id = (
        selected_term.id if selected_term else None
    )

    # =====================================================
    # 5. SCHOOL GRADING SCALE
    # =====================================================
    grading_scale = (
        SchoolGradingScale.objects
        .filter(
            school=school,
            year=selected_year,
        )
        .prefetch_related("grade_bands")
        .first()
    )

    grade_bands = (
        list(
            grading_scale.grade_bands.all().order_by(
                "-minimum_score"
            )
        )
        if grading_scale else []
    )

    ordered_bands = sorted(
        grade_bands,
        key=lambda b: Decimal(str(b.minimum_score)),
    )

    def find_grade_band(percentage):
        if percentage is None:
            return None

        try:
            pct = Decimal(str(percentage))
        except (InvalidOperation, TypeError, ValueError):
            return None

        for band in ordered_bands:
            minimum = Decimal(str(band.minimum_score))
            maximum = Decimal(str(band.maximum_score))

            if minimum <= pct <= maximum:
                return band

        return None

    def calculate_grade(mark, exam):
        result = {
            "grade": "",
            "description": "",
            "percentage": None,
            "points": None,
        }

        if mark is None or not exam:
            return result

        try:
            maximum = Decimal(str(exam.max_mark))

            if maximum <= 0:
                return result

            raw_mark = Decimal(str(mark))

            percentage = (
                raw_mark / maximum * Decimal("100")
            ).quantize(Decimal("0.01"))

            band = find_grade_band(percentage)

            result["percentage"] = percentage

            if band:
                result["grade"] = band.grade
                result["description"] = band.description or band.grade
                result["points"] = band.points
            else:
                result["description"] = "No matching grading range"

        except (InvalidOperation, TypeError, ValueError):
            pass

        return result

    def performance_remark(average):
        band = find_grade_band(average)

        if band:
            return band.description or band.grade

        if not grade_bands:
            return "Grading scale not configured."

        return "No matching grading range."

    max_band_points = max(
        (b.points for b in grade_bands),
        default=0,
    )

    # =====================================================
    # 6. EXAMS
    # =====================================================
    exams = []

    if selected_term:

        exams_queryset = (
            Exam.objects.filter(
                school=school,
                year=selected_year,
                term=selected_term,
                examsubject__school_class=school_class,
            )
            .distinct()
            .only(
                "id",
                "exam_type",
                "max_mark",
                "year",
                "term_id",
            )
        )

        exam_order = {
            "Opener": 1,
            "Opening": 1,
            "Beginning": 1,
            "Mid-term": 2,
            "Midterm": 2,
            "End-term": 3,
            "End Term": 3,
        }

        exams = sorted(
            exams_queryset,
            key=lambda e: exam_order.get(e.exam_type, 99),
        )

    # =====================================================
    # 7. STUDENTS
    # =====================================================
    students = list(
        Student.objects.filter(
            student_class=school_class
        )
        .select_related("user")
        .order_by(
            "user__first_name",
            "user__last_name",
        )
    )

    student_ids = [student.id for student in students]

    # =====================================================
    # 8. SUBJECTS
    # =====================================================
    subjects = []

    if selected_term:

        subjects = list(
            Subject.objects.filter(
                examsubject__school_class=school_class,
                examsubject__exam__school=school,
                examsubject__exam__year=selected_year,
                examsubject__exam__term=selected_term,
            )
            .distinct()
            .only("id", "name")
            .order_by("name")
        )

    subject_ids = [subject.id for subject in subjects]
    exam_ids = [exam.id for exam in exams]

    # =====================================================
    # 9. FETCH STUDENT MARKS
    # =====================================================
    marks_map = {}
    facilitator_map = {}

    if student_ids and subject_ids and exam_ids:

        marks_queryset = (
            StudentMark.objects.filter(
                student_id__in=student_ids,
                subject_id__in=subject_ids,
                exam_id__in=exam_ids,
            )
            .select_related(
                "student",
                "subject",
                "exam",
                "facilitator",
            )
        )

        for record in marks_queryset:

            key = (
                record.student_id,
                record.subject_id,
                record.exam_id,
            )

            marks_map[key] = record

            if (
                record.facilitator_id
                and record.student_id not in facilitator_map
            ):
                facilitator_map[record.student_id] = (
                    record.facilitator
                )

    # =====================================================
    # 10. BUILD REPORTS
    # =====================================================
    filtered_reports = []

    for student in students:

        report_rows = []

        exam_totals = [
            Decimal("0") for _ in exams
        ]

        exam_percentage_totals = [
            Decimal("0") for _ in exams
        ]

        exam_counts = [
            0 for _ in exams
        ]

        exam_points_totals = [
            0 for _ in exams
        ]

        for subject in subjects:

            marks_list = []
            grade_results = []
            recorded_marks = []
            recorded_percentages = []

            previous_percentage = None

            # ---------------------------------------------
            # Process each exam for this subject
            # ---------------------------------------------
            for index, exam in enumerate(exams):

                record = marks_map.get(
                    (
                        student.id,
                        subject.id,
                        exam.id,
                    )
                )

                has_mark = (
                    record is not None
                    and record.marks is not None
                )

                raw_mark = (
                    record.marks if has_mark else None
                )

                grade_info = calculate_grade(
                    raw_mark,
                    exam,
                )

                percentage = grade_info["percentage"]

                # Trend based on percentage
                if not has_mark or percentage is None:
                    trend = "same"

                elif previous_percentage is None:
                    trend = "same"

                elif percentage > previous_percentage:
                    trend = "up"

                elif percentage < previous_percentage:
                    trend = "down"

                else:
                    trend = "same"

                points = grade_info.get("points")

                mark_data = {
                    "exam": exam,
                    "mark": raw_mark if has_mark else "",
                    "grade": grade_info["grade"],
                    "description": grade_info["description"],
                    "percentage": percentage,
                    "trend": trend,
                    "has_mark": has_mark,
                    "points": points,
                }

                marks_list.append(mark_data)
                grade_results.append(mark_data)

                if points is not None:
                    exam_points_totals[index] += points

                if has_mark:

                    numeric_mark = Decimal(str(raw_mark))

                    exam_totals[index] += numeric_mark

                    recorded_marks.append(numeric_mark)

                    if percentage is not None:

                        exam_percentage_totals[index] += percentage

                        exam_counts[index] += 1

                        recorded_percentages.append(
                            percentage
                        )

                        previous_percentage = percentage

            # ---------------------------------------------
            # SUBJECT AVERAGES
            # ---------------------------------------------
            subject_average = (
                (
                    sum(recorded_marks)
                    / Decimal(str(len(recorded_marks)))
                ).quantize(Decimal("0.01"))
                if recorded_marks else Decimal("0")
            )

            subject_percentage_average = (
                (
                    sum(recorded_percentages)
                    / Decimal(str(len(recorded_percentages)))
                ).quantize(Decimal("0.01"))
                if recorded_percentages else Decimal("0")
            )

            # ---------------------------------------------
            # SUBJECT REMARKS — trend-aware  <-- FIXED
            # ---------------------------------------------
            remarks = generate_subject_remark(
                marks_list,
                subject_percentage_average,
            )

            report_rows.append({
                "subject": subject.name,
                "marks": marks_list,
                "grades": grade_results,
                "average": float(subject_average),
                "average_percentage": float(
                    subject_percentage_average
                ),
                "remarks": remarks,
                "performance_grade": remarks,
            })

        # =================================================
        # 11. EXAM AVERAGES
        # =================================================
        exam_averages = []

        exam_averages_raw = []

        for index, exam in enumerate(exams):

            count = exam_counts[index]

            if count:

                percentage_average = (
                    exam_percentage_totals[index]
                    / Decimal(str(count))
                )

                raw_average = (
                    exam_totals[index]
                    / Decimal(str(count))
                )

                exam_averages.append(
                    round(float(percentage_average), 2)
                )

                exam_averages_raw.append(
                    round(float(raw_average), 2)
                )

            else:

                exam_averages.append(0)
                exam_averages_raw.append(0)

        # =================================================
        # 11b. EXAM POINTS + MAX POINTS
        # =================================================
        per_exam_max_points = [
            max_band_points * len(subjects)
            for _ in exams
        ]

        exam_points_pairs = list(
            zip(exam_points_totals, per_exam_max_points)
        )

        total_points = sum(exam_points_totals)

        total_max_points = sum(per_exam_max_points)

        # =================================================
        # 12. OVERALL AVERAGE
        # =================================================
        valid_averages = [
            average
            for index, average in enumerate(exam_averages)
            if exam_counts[index] > 0
        ]

        overall_avg = (
            round(
                sum(valid_averages) / len(valid_averages),
                2,
            )
            if valid_averages else 0
        )

        overall_remark = generate_overall_remark_with_trend(
            overall_avg,
            report_rows,
        )

        # =================================================
        # 13. STUDENT REPORT
        # =================================================
        filtered_reports.append({

            "student": student,

            "report_rows_with_trends": report_rows,

            "exam_totals": [
                round(float(total), 2)
                for total in exam_totals
            ],

            "exam_averages": exam_averages,

            "exam_averages_raw": exam_averages_raw,

            "exam_points": exam_points_totals,
            "exam_max_points": per_exam_max_points,
            "exam_points_pairs": exam_points_pairs,
            "total_points": total_points,
            "total_max_points": total_max_points,

            "overall_avg": overall_avg,

            "overall_remark": overall_remark,

            "overall_grade": overall_remark,

            "exam_year": selected_year,

            "exam_term": (
                selected_term.term
                if selected_term else ""
            ),

            "facilitator": facilitator_map.get(
                student.id
            ),
        })

    # =====================================================
    # 14. WARNINGS
    # =====================================================
    if selected_term and not exams:

        messages.warning(
            request,
            f"No exams found for {selected_term.term} "
            f"{selected_year} for {school_class.name} "
            f"{school_class.stream}.",
        )

    if not subjects:

        messages.warning(
            request,
            "No subjects have been assigned to this class "
            "for the selected term and academic year.",
        )

    if not grade_bands:

        messages.warning(
            request,
            f"No grading ranges have been configured for "
            f"{school.name} in {selected_year}.",
        )

    # =====================================================
    # 15. DEBUG INFORMATION
    # =====================================================
    print("========== CLASS REPORT DEBUG ==========")
    print("School:", school)
    print("Class:", school_class)
    print("Year:", selected_year)
    print("Term:", selected_term)
    print("Students:", len(student_ids))
    print("Subjects:", len(subject_ids))
    print("Exams:", len(exam_ids))
    print("Mark records:", len(marks_map))
    print("Grade bands:", len(grade_bands))
    print("Reports:", len(filtered_reports))
    print(
        "Band points:",
        [(b.grade, b.points) for b in ordered_bands],
    )
    print("Max band points:", max_band_points)

    if filtered_reports:
        first = filtered_reports[0]
        print("First student:",
              first["student"].user.get_full_name())
        print("  total_points:", first["total_points"],
              "/", first["total_max_points"])
        print("  exam_points:", first["exam_points"])

        if first["report_rows_with_trends"]:
            row = first["report_rows_with_trends"][0]
            print("  First subject:", row["subject"])
            print("  Generated remark:", row["remarks"])
            for m in row["marks"]:
                print(
                    f"    exam={m['exam'].exam_type} "
                    f"mark={m['mark']} "
                    f"pct={m['percentage']} "
                    f"grade={m['grade']!r} "
                    f"points={m.get('points')!r} "
                    f"has_mark={m['has_mark']} "
                    f"trend={m['trend']!r}"
                )

    print("========================================")

    # =====================================================
    # 16. RENDER
    # =====================================================
    return render(
        request,
        "academics/class_report.html",
        {
            "classes": classes,
            "selected_class_id": school_class.id,
            "selected_year": selected_year,
            "selected_term": selected_term,
            "selected_term_id": selected_term_id,
            "school_class": school_class,
            "exams": exams,
            "filtered_reports": filtered_reports,
            "years": years,
            "terms": terms,
            "school": school,
            "grading_scale": grading_scale,
            "grade_bands": grade_bands,
            "max_band_points": max_band_points,
            "now": timezone.now(),
        },
    )


# =============================================================================
# MARKS OVERVIEW (admin)
# =============================================================================

@login_required
@role_required("schooladmin")
def admin_class_marks(request, class_id):
    school = request.user.school
    today = timezone.localdate()

    # =====================================================
    # 1. CLASS, STUDENTS AND SUBJECTS
    # =====================================================

    school_class = get_object_or_404(
        SchoolClass,
        id=class_id,
        school=school
    )

    students = list(
        Student.objects.filter(student_class=school_class)
        .select_related("user")
        .order_by("user__first_name", "user__last_name")
    )

    subjects = list(
        Subject.objects.filter(
            school=school,
            teachersubjectassignment__school_class=school_class
        )
        .distinct()
        .order_by("name")
    )

    subject_count = len(subjects)

    # =====================================================
    # 2. ACADEMIC YEARS - GET REAL YEARS FROM THE DATABASE
    # =====================================================

    years = list(get_years_for_school(school))

    requested_year = request.GET.get("year")

    try:
        requested_year = int(requested_year) if requested_year else None
    except (TypeError, ValueError):
        requested_year = None

    if requested_year in years:
        selected_year = requested_year
    elif years:
        selected_year = years[0]
    else:
        selected_year = today.year

    # =====================================================
    # 3. TERMS - FILTER BY SCHOOL AND SELECTED YEAR
    # =====================================================

    terms = list(
        get_terms_for_school(school, selected_year)
    )

    requested_term_id = request.GET.get("term")

    try:
        requested_term_id = (
            int(requested_term_id)
            if requested_term_id else None
        )
    except (TypeError, ValueError):
        requested_term_id = None

    term = None

    if requested_term_id:
        term = next(
            (
                t for t in terms
                if t.id == requested_term_id
            ),
            None
        )

    # Automatically select the first available term
    if term is None and terms:
        term = terms[0]

    selected_term_id = term.id if term else None
    selected_term_name = term.term if term else ""

    # =====================================================
    # 4. COMMON TEMPLATE CONTEXT
    # =====================================================

    context = {
        "school_class": school_class,
        "students": students,
        "subjects": subjects,
        "exam_tables": [],
        "years": years,
        "terms": terms,
        "selected_year": selected_year,
        "selected_term": selected_term_id,
        "selected_term_id": selected_term_id,
        "selected_term_name": selected_term_name,
        "term": term,
        "grading_scale": None,
        "grade_bands": [],
        "max_band_points": Decimal("0"),
    }

    # =====================================================
    # 5. HANDLE MISSING ACADEMIC YEARS OR TERMS
    # =====================================================

    if not years:
        messages.warning(
            request,
            "No academic years with exams have been configured "
            "for your school."
        )

        return render(
            request,
            "academics/admin_class_marks.html",
            context
        )

    if not terms or not term:
        messages.warning(
            request,
            f"No academic terms found for {selected_year}."
        )

        return render(
            request,
            "academics/admin_class_marks.html",
            context
        )

    # =====================================================
    # 6. CENTRAL SCHOOL GRADING SCALE
    # =====================================================

    grading_scale = (
        SchoolGradingScale.objects
        .filter(
            school=school,
            year=selected_year
        )
        .prefetch_related("grade_bands")
        .first()
    )

    grade_bands = (
        list(
            grading_scale.grade_bands.all()
            .order_by("-minimum_score")
        )
        if grading_scale else []
    )

    max_band_points = max(
        (
            Decimal(str(b.points))
            for b in grade_bands
            if b.points is not None
        ),
        default=Decimal("0")
    )

    # =====================================================
    # 7. FIND MATCHING GRADE BAND
    # =====================================================

    def find_grade_band(percentage):

        if percentage is None:
            return None

        percentage = Decimal(str(percentage))

        for band in grade_bands:

            minimum = Decimal(str(band.minimum_score))
            maximum = Decimal(str(band.maximum_score))

            if minimum <= percentage <= maximum:
                return band

        return None

    # =====================================================
    # 8. CALCULATE GRADE FROM CENTRAL SCHOOL SCALE
    # =====================================================

    def calculate_grade(mark, exam):

        result = {
            "percentage": None,
            "grade": "",
            "rubric": "",
            "description": "",
            "points": None,
        }

        if mark is None or exam.max_mark is None:
            return result

        try:

            maximum = Decimal(str(exam.max_mark))

            if maximum <= 0:
                return result

            percentage = (
                Decimal(str(mark))
                / maximum
                * Decimal("100")
            ).quantize(Decimal("0.01"))

            result["percentage"] = percentage

            band = find_grade_band(percentage)

            if band:

                result.update({
                    "grade": band.grade,
                    "rubric": band.grade,
                    "description": band.description or band.grade,
                    "points": band.points,
                })

            else:

                result["description"] = (
                    "No matching grading range"
                )

        except (
            InvalidOperation,
            TypeError,
            ValueError
        ):
            pass

        return result

    # =====================================================
    # 9. EXAMS FOR SELECTED TERM AND YEAR
    # =====================================================

    exam_order = {
        "Opener": 1,
        "Opening": 1,
        "Beginning": 1,
        "Mid-term": 2,
        "Midterm": 2,
        "End-term": 3,
        "End Term": 3,
    }

    exams = list(
        Exam.objects.filter(
            school=school,
            term=term,
            year=selected_year
        )
        .select_related("term")
    )

    exams.sort(
        key=lambda e: (
            exam_order.get(e.exam_type, 99),
            e.exam_type
        )
    )

    if not exams:

        messages.warning(
            request,
            f"No exams found for {term.term} {selected_year}."
        )

    # =====================================================
    # 10. EXISTING STUDENT MARKS
    # =====================================================

    marks_qs = (
        StudentMark.objects.filter(
            student__in=students,
            subject__in=subjects,
            exam__in=exams
        )
        .select_related(
            "student",
            "subject",
            "exam"
        )
    )

    marks_map = {
        (m.student_id, m.subject_id, m.exam_id): m.marks
        for m in marks_qs
    }

    # =====================================================
    # 11. TEACHERS
    # =====================================================

    teacher_qs = (
        TeacherSubjectAssignment.objects
        .filter(school_class=school_class)
        .select_related("teacher__user")
    )

    teachers = list({
        assignment.teacher.id: assignment.teacher
        for assignment in teacher_qs
    }.values())

    # =====================================================
    # 12. BUILD EXAM TABLES
    # =====================================================

    exam_tables = []

    for exam in exams:

        rows = []

        subject_totals = [
            {
                "subject": subject,
                "total": Decimal("0"),
                "count": 0,
            }
            for subject in subjects
        ]

        for student in students:

            student_total = Decimal("0")
            recorded_subject_count = 0
            student_marks = []

            for index, subject in enumerate(subjects):

                mark = marks_map.get(
                    (student.id, subject.id, exam.id)
                )

                grade_info = calculate_grade(mark, exam)

                student_marks.append({
                    "subject": subject,
                    "mark": mark if mark is not None else "-",
                    "numeric_mark": mark if mark is not None else 0,
                    "percentage": (
                        float(grade_info["percentage"])
                        if grade_info["percentage"] is not None
                        else None
                    ),
                    "grade": grade_info["grade"],
                    "rubric": grade_info["rubric"],
                    "description": grade_info["description"],
                    "points": grade_info["points"],
                })

                if mark is not None:

                    numeric_mark = Decimal(str(mark))

                    student_total += numeric_mark
                    recorded_subject_count += 1

                    subject_totals[index]["total"] += numeric_mark
                    subject_totals[index]["count"] += 1

            average = (
                round(
                    float(student_total / recorded_subject_count),
                    2
                )
                if recorded_subject_count else 0
            )

            rows.append({
                "student": student,
                "marks": student_marks,
                "total": student_total,
                "average": average,
            })

        # =================================================
        # 13. RANKING
        # =================================================

        rows.sort(
            key=lambda row: row["total"],
            reverse=True
        )

        rank = 1
        previous_total = None

        for index, row in enumerate(rows):

            if (
                previous_total is not None
                and row["total"] < previous_total
            ):
                rank = index + 1

            row["rank"] = rank
            previous_total = row["total"]

        # =================================================
        # 14. SUBJECT MEANS
        # =================================================

        for item in subject_totals:

            item["mean"] = (
                round(
                    float(item["total"] / item["count"]),
                    2
                )
                if item["count"] else 0
            )

        # =================================================
        # 15. CLASS MEAN
        # =================================================

        class_mean = (
            round(
                sum(row["average"] for row in rows) / len(rows),
                2
            )
            if rows else 0
        )

        # =================================================
        # 16. EXAM TABLE
        # =================================================

        exam_tables.append({
            "exam": exam,
            "subjects": subjects,
            "rows": rows,
            "subject_totals": subject_totals,
            "teachers": teachers,
            "school": school,
            "max_total": subject_count * exam.max_mark,
            "class_mean": class_mean,
            "student_count": len(rows),
        })

    # =====================================================
    # 17. GRADING WARNINGS
    # =====================================================

    if not grading_scale:

        messages.warning(
            request,
            f"No grading scale configured for {school.name} "
            f"in {selected_year}."
        )

    elif not grade_bands:

        messages.warning(
            request,
            "The selected grading scale has no grade ranges."
        )

    # =====================================================
    # 18. UPDATE TEMPLATE CONTEXT
    # =====================================================

    context.update({
        "exam_tables": exam_tables,
        "grading_scale": grading_scale,
        "grade_bands": grade_bands,
        "max_band_points": max_band_points,
    })

    # =====================================================
    # 19. DEBUG INFORMATION
    # =====================================================

    print("========== ADMIN CLASS MARKS DEBUG ==========")
    print("School:", school)
    print("Class:", school_class)
    print("Available years:", years)
    print("Selected year:", selected_year)
    print("Available terms:", [t.term for t in terms])
    print("Selected term:", term)
    print("Exams:", len(exams))
    print("Students:", len(students))
    print("Subjects:", len(subjects))
    print("Mark records:", len(marks_map))
    print("Grade bands:", len(grade_bands))
    print("=============================================")

    # =====================================================
    # 20. RENDER
    # =====================================================

    return render(
        request,
        "academics/admin_class_marks.html",
        context
    )



@login_required
@role_required("schooladmin")
def admin_class_list(request):
    classes = SchoolClass.objects.filter(school=request.user.school)
    return render(request, "academics/admin_class_list.html", {"classes": classes})


def student_results(request, student_id):
    student = get_object_or_404(
        Student, id=student_id, student_class__school=request.user.school
    )

    marks = (
        StudentMark.objects
        .filter(student=student)
        .select_related("subject", "exam", "exam__term")
    )

    results_by_exam = {}
    for mark in marks:
        exam_name = f"{mark.exam.exam_type} ({mark.exam.term.term} {mark.exam.year})"
        results_by_exam.setdefault(exam_name, []).append(mark)

    return render(
        request,
        "academics/student_results.html",
        {"student": student, "results_by_exam": results_by_exam},
    )


# =============================================================================
# TEACHER ASSIGNMENT
# =============================================================================

@login_required
@role_required("schooladmin")
def assign_teacher(request):
    school = request.user.school

    if request.method == "POST":
        teacher = get_object_or_404(Teacher, id=request.POST["teacher"], school=school)
        school_class = get_object_or_404(
            SchoolClass, id=request.POST["school_class"], school=school
        )
        subject = get_object_or_404(
            Subject, id=request.POST["subject"], school=school
        )

        obj, created = TeacherClass.objects.get_or_create(
            teacher=teacher,
            school_class=school_class,
            subject=subject,
        )

        if created:
            messages.success(
                request,
                f"{teacher.user.get_full_name()} assigned to "
                f"{school_class.name} ({subject.name})",
            )
        else:
            messages.warning(request, "This assignment already exists.")

        return redirect("academics:assign_teacher")

    context = {
        "teachers": Teacher.objects.filter(school=school),
        "classes": SchoolClass.objects.filter(school=school),
        "subjects": Subject.objects.filter(school=school),
    }
    return render(request, "academics/assign_teacher.html", context)


@login_required
def manage_grading_scale(request):
    if getattr(request.user, "role", None) != "schooladmin":
        raise PermissionDenied("Only school administrators can manage grading scales.")

    school = request.user.school
    if not school:
        raise PermissionDenied("Your account is not linked to a school.")

    try:
        selected_year = int(request.GET.get("year", request.POST.get("year", timezone.localdate().year)))
        if not 2000 <= selected_year <= 2099:
            raise ValueError
    except (TypeError, ValueError):
        selected_year = timezone.localdate().year

    grading_scale, _ = SchoolGradingScale.objects.get_or_create(
        school=school,
        year=selected_year,
        defaults={"name": f"{school.name} Grading Scale {selected_year}"},
    )

    redirect_url = f"{reverse('academics:manage_grading_scale')}?year={selected_year}"

    if request.method == "POST" and request.POST.get("action") == "delete":
        grade_band = get_object_or_404(
            GradeBand,
            pk=request.POST.get("grade_id"),
            grading_scale=grading_scale,
        )
        grade_band.delete()
        messages.success(request, f"{grade_band.grade} was deleted successfully.")
        return redirect(redirect_url)

    if request.method == "POST":
        grade_id = request.POST.get("grade_id")
        instance = (
            get_object_or_404(GradeBand, pk=grade_id, grading_scale=grading_scale)
            if grade_id
            else None
        )
        form = GradeBandForm(request.POST, instance=instance, grading_scale=grading_scale)
        if form.is_valid():
            grade_band = form.save()
            messages.success(request, f"{grade_band.grade} was saved successfully.")
            return redirect(redirect_url)
    else:
        edit_id = request.GET.get("edit")
        instance = None
        if edit_id:
            try:
                edit_id = int(edit_id)
            except (TypeError, ValueError):
                edit_id = None
        if edit_id:
            instance = get_object_or_404(
                GradeBand, pk=edit_id, grading_scale=grading_scale
            )

        form = GradeBandForm(instance=instance, grading_scale=grading_scale)

    grade_bands = grading_scale.grade_bands.all().order_by("-minimum_score")

    coverage_complete = False
    coverage_message = "No grading ranges have been configured yet."

    if grade_bands.exists():
        bands = list(grade_bands.order_by("minimum_score"))
        coverage_complete = bands[0].minimum_score == 0 and bands[-1].maximum_score == 100

        if coverage_complete:
            for index in range(len(bands) - 1):
                if bands[index + 1].minimum_score != bands[index].maximum_score + Decimal("0.01"):
                    coverage_complete = False
                    break

        coverage_message = (
            "Your grading scale covers 0% to 100% without gaps."
            if coverage_complete
            else "Your grading scale has gaps or does not cover the full 0% to 100% range."
        )

    return render(
        request,
        "academics/manage_grading_scale.html",
        {
            "school": school,
            "grading_scale": grading_scale,
            "grade_bands": grade_bands,
            "form": form,
            "selected_year": selected_year,
            "coverage_complete": coverage_complete,
            "coverage_message": coverage_message,
        },
    )