from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from .models import StudentAttendance
from students.models import Student
from schools.models import SchoolClass
from accounts.decorators import role_required
import json
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Count, Q
from django.db import transaction
from datetime import datetime, timedelta
from django.core.cache import cache

def is_class_teacher_for(teacher, student_class):
    return (
        teacher is not None
        and student_class.class_teacher_id == teacher.id
    )

@login_required
def attendance_list(request):
    school = request.user.school
    attendances = StudentAttendance.objects.filter(
        school=school
    )
    return render(request, 'attendance/attendance_list.html', {
        'attendances': attendances
    })

@login_required
def attendance_detail(request, pk):
    attendance = get_object_or_404(
        StudentAttendance,
        pk=pk,
        school=request.user.school
    )
    return render(request, 'attendance/attendance_detail.html',{
        'attendance': attendance
    })
from datetime import datetime

@login_required
@role_required('teacher')
def attendance_add(request):
    school = request.user.school
    teacher = get_object_or_404(Teacher, user=request.user)

    classes = SchoolClass.objects.filter(school=school, class_teacher=teacher)
    students = Student.objects.filter(
        school=school,
        student_class__class_teacher=teacher,
    ).distinct()

    if request.method == 'POST':
        student_id = request.POST.get('student')
        class_id = request.POST.get('student_class')
        date_str = request.POST.get('date')
        status = request.POST.get('status')
        remarks = request.POST.get('remarks', '')

        if not (student_id and class_id and status):
            messages.error(request, "Student, class, and status are required.")
            return redirect('attendance:attendance_add')

        valid_statuses = {choice[0] for choice in StudentAttendance.STATUS_CHOICES}
        if status not in valid_statuses:
            messages.error(request, "Invalid attendance status.")
            return redirect('attendance:attendance_add')

        student_class = get_object_or_404(SchoolClass, id=class_id, school=school)

        # Authorization first.
        if not is_class_teacher_for(teacher, student_class):
            messages.error(
                request,
                "Access denied. Only the assigned class teacher can mark "
                "attendance for this class.",
            )
            return redirect("dashboard:teacher_dashboard")

        # Parse date.
        if date_str:
            try:
                date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                messages.error(request, "Invalid date format.")
                return redirect('attendance:attendance_add')
        else:
            date = timezone.now().date()

        # Ensure the student is in the selected class (scoping).
        student = get_object_or_404(
            Student,
            id=student_id,
            school=school,
            student_class=student_class,
        )

        attendance, created = StudentAttendance.objects.get_or_create(
            student=student,
            date=date,
            defaults={
                'school': school,
                'student_class': student_class,
                'status': status,
                'remarks': remarks,
                'marked_by': teacher,
            },
        )

        if created:
            messages.success(request, f'Attendance marked for {student}.')
        else:
            messages.error(
                request,
                'Attendance already marked for this student today.',
            )
        return redirect('attendance:attendance_add')

    return render(request, 'attendance/attendance_add.html', {
        'students': students,
        'classes': classes,
        'today': timezone.now().date(),
        'status_choices': StudentAttendance.STATUS_CHOICES,
    })
@login_required
@role_required('teacher')
def attendance_edit(request, pk):

    teacher = request.user.teacher

    # Get attendance record belonging to the teacher's school
    attendance = get_object_or_404(
        StudentAttendance,
        pk=pk,
        school=teacher.school
    )

    # Verify that this teacher is the main class teacher
    if attendance.student_class.class_teacher_id != teacher.id:
        messages.error(
            request,
            "ACCESS DENIED: Only the assigned class teacher can edit attendance."
        )
        return redirect('attendance:attendance_list')

    if request.method == 'POST':

        status = request.POST.get('status')
        remarks = request.POST.get('remarks', '')

        valid_statuses = [
            choice[0]
            for choice in StudentAttendance.STATUS_CHOICES
        ]

        if status not in valid_statuses:
            messages.error(request, "Invalid attendance status.")
            return redirect(
                'attendance:attendance_edit',
                pk=attendance.pk
            )

        attendance.status = status
        attendance.remarks = remarks
        attendance.marked_by = teacher
        attendance.save(
            update_fields=['status', 'remarks', 'marked_by']
        )

        messages.success(request, 'Attendance updated successfully.')

        return redirect(
            'attendance:attendance_detail',
            pk=attendance.pk
        )

    return render(request, 'attendance/attendance_edit.html', {
        'attendance': attendance,
        'status_choices': StudentAttendance.STATUS_CHOICES
    })
@login_required
def attendance_delete(request, pk):
    attendance = get_object_or_404(
        StudentAttendance,
        pk=pk,
        school=request.user.school
    )
    if request.method == 'POST':
        attendance.delete()
        messages.success(request, 'Attendance delete.')
        return redirect('attendance_list')
    return render(request, 'attendance/attendance_confirm_delete.html',{
        'attendance': attendance
    })
from datetime import datetime

@login_required
@role_required('teacher')
def bulk_attendance(request):
    school = request.user.school
    teacher = get_object_or_404(Teacher, user=request.user)
    classes = SchoolClass.objects.filter(school=school, class_teacher=teacher)

    selected_class = None
    students = []
    attendance_date = timezone.now().date()
    opening_count = 0

    if request.method == 'POST' and 'load_students' in request.POST:
        class_id = request.POST.get('student_class')
        if not class_id:
            messages.error(request, "Please select a class.")
            return redirect('attendance:bulk_attendance')

        # Parse date safely.
        date_str = request.POST.get('date')
        if date_str:
            try:
                attendance_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                messages.error(request, "Invalid date format.")
                return redirect('attendance:bulk_attendance')

        selected_class = get_object_or_404(
            SchoolClass, id=class_id, school=school
        )

        # Authorization — must come after selected_class is loaded.
        if not is_class_teacher_for(teacher, selected_class):
            messages.error(
                request,
                "Access denied. You are not the assigned class teacher for this class.",
            )
            return redirect("dashboard:teacher_dashboard")

        students = Student.objects.filter(
            school=school, student_class=selected_class
        ).order_by('user__first_name', 'user__last_name')

        # Check if the register can be opened.
        can_open, message, opening_count = can_open_attendance_register(
            teacher, selected_class, attendance_date
        )
        if not can_open:
            messages.error(request, message)
            return render(request, 'attendance/bulk_attendance.html', {
                'classes': classes,
                'students': students,
                'selected_class': selected_class,
                'date': attendance_date,
                'status_choices': StudentAttendance.STATUS_CHOICES,
                'is_locked': True,
                'lock_message': message,
                'opening_count': opening_count,
                'marked_by': teacher,
            })

        # Auto-mark all students as present, and increment the counter atomically.
        with transaction.atomic():
            for student in students:
                StudentAttendance.objects.get_or_create(
                    student=student,
                    date=attendance_date,
                    defaults={
                        'school': school,
                        'student_class': selected_class,
                        'status': 'present',
                        'remarks': 'Auto-marked present',
                        'marked_by': teacher,
                    },
                )
            new_count = increment_opening_count(
                teacher, selected_class, attendance_date
            )

        messages.success(
            request,
            f'Attendance register opened. All students marked present by default. '
            f'(Opening #{new_count})',
        )
        if new_count >= 2:
            messages.warning(
                request,
                '⚠️ This is the 2nd opening. The register will now be locked. '
                'No further openings allowed.',
            )

        return redirect('attendance_list')

    return render(request, 'attendance/bulk_attendance.html', {
        'classes': classes,
        'students': students,
        'selected_class': selected_class,
        'date': attendance_date,
        'status_choices': StudentAttendance.STATUS_CHOICES,
        'is_locked': False,
        'lock_message': None,
        'opening_count': opening_count,
        'marked_by': teacher,
    })

@login_required
def student_attendance_report(request, student_id):
    school = request.user.school
    student = get_object_or_404(
        Student, id=student_id, school=school
    )
    records = StudentAttendance.objects.filter(
        student=student
    )
    return render(request, 'attendance/student_attendance_report.html',{
        'student': student,
        'records': records
    })

@login_required
def class_attendance_report(request, class_id):
    school = request.user.school
    student_class = get_object_or_404(
        SchoolClass, id=class_id, school=school
    )
    records = StudentAttendance.objects.filter(
        student_class=student_class
    )
    return render(request, 'attendance/class_report.html',{
        'student_class': student_class,
        'records': records
    })

def get_opening_count(teacher, student_class, date):
    """
    Get the number of times the register has been opened for this class today.
    Uses cache for better performance.
    """
    cache_key = f"attendance_open_{teacher.id}_{student_class.id}_{date}"
    return cache.get(cache_key, 0)

def increment_opening_count(teacher, student_class, date):
    """
    Increment the opening count for this class today.
    """
    cache_key = f"attendance_open_{teacher.id}_{student_class.id}_{date}"
    current_count = cache.get(cache_key, 0)
    cache.set(cache_key, current_count + 1, timeout=86400)  # 24 hours timeout
    return current_count + 1

def can_open_attendance_register(teacher, student_class, date):
    """
    Check if a teacher can open the attendance register for a specific class on a given date.
    Returns (can_open, message, opening_count)
    """
    opening_count = get_opening_count(teacher, student_class, date)
    
    # If already opened 2 times, block
    if opening_count >= 2:
        return False, f"This attendance register has been opened {opening_count} times today. Maximum of 2 openings allowed. ACCESS DENIED.", opening_count
    
    # Check if there are any attendance records for this class today
    records = StudentAttendance.objects.filter(
        student_class=student_class,
        date=date
    )
    
    if not records.exists():
        # No records exist, can open
        return True, "Register can be opened.", opening_count
    
    # Check if there are any records with status other than 'present' (indicates manual changes)
    manual_changes = records.exclude(status='present').exists()
    
    if manual_changes:
        return False, "This attendance register has been finalized and cannot be reopened. Please contact admin for changes.", opening_count
    
    # Check if there are auto-marked records
    auto_marked = records.filter(remarks__icontains='auto-marked')
    
    if auto_marked.exists():
        # Check if this is the first or second opening
        if opening_count == 0:
            return True, "Register can be opened.", opening_count
        elif opening_count == 1:
            return True, "Register can be opened. (Last opening allowed)", opening_count
    
    return True, "Register can be opened.", opening_count

@login_required
@role_required('teacher')
def teacher_mark(request, class_id):
    teacher = request.user.teacher
    today = timezone.now().date()

    student_class = get_object_or_404(
        SchoolClass,
        id=class_id,
        school=teacher.school
    )

    # CRITICAL: Only the officially assigned class teacher is allowed.
    if not is_class_teacher_for(teacher, student_class):
        messages.error(
            request,
            "Access denied. Only the assigned class teacher can mark attendance for this class."
        )
        return redirect("dashboard:teacher_dashboard")

    can_open, lock_message, opening_count = can_open_attendance_register(
        teacher, student_class, today
    )

    if not can_open:
        messages.error(request, f"ACCESS DENIED: {lock_message}")
        return redirect(
            'attendance:attendance_blocked',
            class_id=class_id
        )

    students = Student.objects.filter(
        student_class=student_class,
        school=teacher.school
    )

    existing_attendance = StudentAttendance.objects.filter(
        student_class=student_class,
        school=teacher.school,
        date=today
    )

    if request.method == "POST":
        can_open_post, lock_message, opening_count = (
            can_open_attendance_register(teacher, student_class, today)
        )

        if not can_open_post:
            messages.error(request, f"ACCESS DENIED: {lock_message}")
            return redirect(
                "attendance:attendance_blocked",
                class_id=class_id
            )

        updated_count = 0

        with transaction.atomic():
            for student in students:
                status = request.POST.get(f"status_{student.id}")
                remarks = request.POST.get(f"remarks_{student.id}", "")

                if status:
                    StudentAttendance.objects.update_or_create(
                        student=student,
                        date=today,
                        defaults={
                            'school': teacher.school,
                            'student_class': student_class,
                            'status': status,
                            'remarks': remarks,
                            'marked_by': teacher,
                        }
                    )
                    updated_count += 1

        messages.success(
            request,
            f"Attendance updated for {updated_count} students."
        )
        return redirect("dashboard:teacher_dashboard")

    if not existing_attendance.exists():
        with transaction.atomic():
            for student in students:
                StudentAttendance.objects.create(
                    student=student,
                    student_class=student_class,
                    school=teacher.school,
                    date=today,
                    status='present',
                    remarks='Auto-marked present when register was opened',
                    marked_by=teacher,
                )

        new_count = increment_opening_count(
            teacher, student_class, today
        )

        messages.info(
            request,
            f"Attendance register opened. All {students.count()} students marked present. "
            f"(Opening #{new_count})"
        )

        if new_count >= 2:
            messages.warning(
                request,
                "This was the second opening. The register is now locked."
            )

    existing_count = StudentAttendance.objects.filter(
        student_class=student_class,
        school=teacher.school,
        date=today
    ).count()

    return render(request, "attendance/teacher_mark.html", {
        "students": students,
        "student_class": student_class,
        "status_choices": StudentAttendance.STATUS_CHOICES,
        "today": today,
        "existing_attendance_count": existing_count,
        "opening_count": get_opening_count(
            teacher, student_class, today
        ),
        "max_openings": 2,
        "remaining_openings": max(
            0, 2 - get_opening_count(teacher, student_class, today)
        ),
    })

@login_required
@role_required('teacher')
def class_attendance_report(request, class_id):
    student_class = get_object_or_404(SchoolClass, id=class_id)

    date = request.GET.get("date")

    records = StudentAttendance.objects.filter(
        student__student_class=student_class
    ).select_related("student", "marked_by")

    if date:
        records = records.filter(date=date)

    students = Student.objects.filter(student_class=student_class)

    context = {
        "student_class": student_class,
        "records": records.order_by("-date"),
        "students": students,
        "selected_date": date,
    }
    return render(
        request,
        "attendance/class_report.html",
        context
    )

@login_required
def attendance_blocked(request, class_id):
    """
    View to show when attendance is blocked (3rd attempt)
    """
    student_class = get_object_or_404(SchoolClass, id=class_id, school=request.user.school)
    today = timezone.now().date()
    
    # Get opening count
    opening_count = get_opening_count(request.user.teacher, student_class, today)
    
    return render(request, 'attendance/attendance_blocked.html', {
        'student_class': student_class,
        'today': today,
        'opening_count': opening_count,
        'max_openings': 2
    })
@login_required
@role_required('teacher')
def mark_attendance_ajax(request, class_id):

    if request.method != "POST":
        return JsonResponse({
            "success": False,
            "error": "POST requests only."
        }, status=405)

    teacher = request.user.teacher
    today = timezone.now().date()

    # 1. Get the class belonging to this teacher's school
    student_class = get_object_or_404(
        SchoolClass,
        id=class_id,
        school=teacher.school
    )

    # 2. VERIFY THAT THIS TEACHER IS THE MAIN CLASS TEACHER
    if student_class.class_teacher_id != teacher.id:
        return JsonResponse({
            "success": False,
            "error": "ACCESS DENIED: Only the assigned class teacher can mark attendance."
        }, status=403)

    # 3. Read AJAX request data
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({
            "success": False,
            "error": "Invalid request data."
        }, status=400)

    student_id = data.get("student_id")
    status = data.get("status", "present")
    remarks = data.get("remarks", "")

    # 4. Verify that the learner belongs to this class
    student = get_object_or_404(
        Student,
        id=student_id,
        school=teacher.school,
        student_class=student_class
    )

    # 5. Validate attendance status
    valid_statuses = [
        choice[0]
        for choice in StudentAttendance.STATUS_CHOICES
    ]

    if status not in valid_statuses:
        return JsonResponse({
            "success": False,
            "error": "Invalid attendance status."
        }, status=400)

    # 6. Check whether attendance register is locked
    can_open, lock_message, opening_count = (
        can_open_attendance_register(
            teacher,
            student_class,
            today
        )
    )

    if not can_open:
        return JsonResponse({
            "success": False,
            "error": f"ACCESS DENIED: {lock_message}"
        }, status=403)

    # 7. Create or update attendance
    attendance, created = StudentAttendance.objects.update_or_create(
        student=student,
        date=today,
        defaults={
            'school': teacher.school,
            'student_class': student_class,
            'status': status,
            'remarks': remarks,
            'marked_by': teacher,
        }
    )

    # 8. Return response to JavaScript
    return JsonResponse({
        "success": True,
        "status": attendance.status,
        "message": "Attendance saved successfully."
    })
@login_required
@role_required('schooladmin')
def attendance_dashboard(request):
    school = request.user.school
    classes = SchoolClass.objects.filter(school=school)

    selected_class_id = request.GET.get('class')
    selected_date = request.GET.get('date')

    records = StudentAttendance.objects.filter(
        school=school
    ).select_related('student', 'student_class')

    if selected_class_id:
        records = records.filter(student_class__id=selected_class_id)

    if selected_date:
        records = records.filter(date=selected_date)

    # Convert records to a list so we can prepare class-based data
    records_list = list(
        records.order_by('student_class', 'student', '-date')
    )

    # Group records by class
    class_records = []

    for student_class in classes:
        class_students = [
            record for record in records_list
            if record.student_class_id == student_class.id
        ]

        if not class_students:
            continue

        class_records.append({
            'grouper': student_class,
            'list': class_students,
            'present_count': sum(
                1 for record in class_students
                if record.status.lower() == 'present'
            ),
            'absent_count': sum(
                1 for record in class_students
                if record.status.lower() == 'absent'
            ),
            'late_count': sum(
                1 for record in class_students
                if record.status.lower() == 'late'
            ),
        })

    total_students = records.values('student').distinct().count()

    status_summary = records.values('status').annotate(
        total=Count('id')
    )

    context = {
        'classes': classes,
        'records': records_list,
        'class_records': class_records,
        'selected_class_id': selected_class_id,
        'selected_date': selected_date,
        'total_students': total_students,
        'status_summary': status_summary,
    }

    return render(
        request,
        'attendance/attendance_dashboard.html',
        context
    )
@login_required
@role_required('teacher')
def open_attendance_register(request, class_id):
    """
    A dedicated view to explicitly open the attendance register
    and mark all students as present by default.
    """
    teacher = get_object_or_404(Teacher, user=request.user)
    today = timezone.now().date()

    student_class = get_object_or_404(
        SchoolClass,
        id=class_id,
        school=teacher.school,
    )

    # Authorization first — before any side effects.
    if not is_class_teacher_for(teacher, student_class):
        messages.error(
            request,
            "Access denied. Only the assigned class teacher can open this attendance register.",
        )
        return redirect("dashboard:teacher_dashboard")

    # Check if register can be opened — BLOCK ON 3RD ATTEMPT
    can_open, lock_message, opening_count = can_open_attendance_register(
        teacher, student_class, today
    )
    if not can_open:
        messages.error(request, f"ACCESS DENIED: {lock_message}")
        return redirect("attendance:attendance_blocked", class_id=class_id)

    # Check if attendance already exists for today
    if StudentAttendance.objects.filter(
        student_class=student_class, date=today
    ).exists():
        messages.warning(
            request,
            "Attendance for this class has already been marked today. "
            "You can update individual statuses.",
        )
        return redirect("attendance:teacher_mark", class_id=class_id)

    students = Student.objects.filter(
        student_class=student_class,
        school=teacher.school,
    ).order_by('user__first_name', 'user__last_name')

    student_count = students.count()
    new_count = opening_count + 1

    # Create the rows and increment the counter atomically.
    with transaction.atomic():
        StudentAttendance.objects.bulk_create(
            [
                StudentAttendance(
                    student=student,
                    student_class=student_class,
                    school=teacher.school,
                    date=today,
                    status='present',
                    remarks=(
                        f'Auto-marked present when register was opened '
                        f'(Opening #{new_count})'
                    ),
                    marked_by=teacher,
                )
                for student in students
            ],
            ignore_conflicts=True,
        )
        new_count = increment_opening_count(teacher, student_class, today)

    messages.success(
        request,
        f"Attendance register opened. All {student_count} students marked as "
        f"present. (Opening #{new_count} of 2)",
    )

    if new_count >= 2:
        messages.warning(
            request,
            "⚠️ This is the 2nd opening. The register is now LOCKED. "
            "No further access will be allowed.",
        )

    return redirect("attendance:teacher_mark", class_id=class_id)
@login_required
@role_required('schooladmin')
def pending_attendance_report(request):
    """
    View for admin to see which classes have had their attendance marked today
    and which haven't, including lock status.
    """
    school = request.user.school
    today = timezone.now().date()
    
    classes = SchoolClass.objects.filter(school=school)
    
    class_attendance_status = []
    
    for class_obj in classes:
        attendance_today = StudentAttendance.objects.filter(
            student_class=class_obj,
            date=today
        )
        
        total_students = Student.objects.filter(
            student_class=class_obj,
            school=school
        ).count()
        
        marked_students = attendance_today.count()
        
        # Check opening count (using a default teacher - in production, get the assigned teacher)
        # For now, we'll use a sample approach
        is_locked = False
        opening_count = 0
        
        if attendance_today.exists():
            # Check if there are any manual changes
            has_manual_changes = attendance_today.exclude(status='present').exists()
            
            # Check opening count from cache
            # We need to check for all teachers - simplified approach
            from django.contrib.auth.models import User
            teachers = User.objects.filter(teacher__school=school)
            
            max_openings = 0
            for teacher_user in teachers:
                if hasattr(teacher_user, 'teacher'):
                    count = get_opening_count(teacher_user.teacher, class_obj, today)
                    if count > max_openings:
                        max_openings = count
            
            opening_count = max_openings
            
            if has_manual_changes or opening_count >= 2:
                is_locked = True
        
        class_attendance_status.append({
            'class_obj': class_obj,
            'total_students': total_students,
            'marked_students': marked_students,
            'is_complete': marked_students == total_students and total_students > 0,
            'is_partial': 0 < marked_students < total_students,
            'is_not_started': marked_students == 0,
            'is_locked': is_locked,
            'opening_count': opening_count,
            'max_openings': 2,
        })
    
    context = {
        'classes': class_attendance_status,
        'today': today,
    }
    
    return render(request, 'attendance/pending_attendance_report.html', context)

@login_required
@role_required('schooladmin')
def unlock_attendance_register(request, class_id):
    """
    Admin view to manually unlock an attendance register.
    """
    if request.method != 'POST':
        messages.error(request, "Invalid request method.")
        return redirect('attendance:pending_attendance_report')
    
    school = request.user.school
    today = timezone.now().date()
    
    student_class = get_object_or_404(
        SchoolClass,
        id=class_id,
        school=school
    )
    
    # Clear the opening count from cache for all teachers
    from django.contrib.auth.models import User
    teachers = User.objects.filter(teacher__school=school)
    
    cleared_count = 0
    for teacher_user in teachers:
        if hasattr(teacher_user, 'teacher'):
            cache_key = f"attendance_open_{teacher_user.teacher.id}_{class_id}_{today}"
            if cache.get(cache_key):
                cache.delete(cache_key)
                cleared_count += 1
    
   
    with transaction.atomic():
        StudentAttendance.objects.filter(
            student_class=student_class,
            date=today,
            remarks__icontains='auto-marked'
        ).update(
            remarks='Manually unlocked by admin. Changes can now be made.'
        )
    
    messages.success(
        request, 
        f"Attendance register for {student_class.name} has been unlocked. {cleared_count} teacher records cleared."
    )
    return redirect('attendance:pending_attendance_report')

@login_required
@role_required('teacher')
def attendance_blocked(request, class_id):
    student_class = get_object_or_404(
        SchoolClass,
        id=class_id,
        school=request.user.teacher.school
    )

    return render(
        request,
        'attendance/attendance_blocked.html',
        {
            'student_class': student_class,
        }
    )