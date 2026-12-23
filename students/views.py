from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.contrib import messages
from django.db import IntegrityError
from django.http import HttpResponse
from reportlab.pdfgen import canvas
from accounts.decorators import role_required
from schools.models import SchoolClass
from .models import Student, Parent, StudentPromotion
from .forms import StudentAddForm, ParentForm
import secrets, csv

User = get_user_model()

@login_required
@role_required('schooladmin')
def student_list(request):
    classes = SchoolClass.objects.filter(school=request.user.school).prefetch_related('student_set')
    return render(request, 'students/students_list.html', {'classes': classes})

@login_required
@role_required('schooladmin')
def class_list(request):
    classes = SchoolClass.objects.filter(school=request.user.school)
    return render(request, 'students/class_list.html', {'classes': classes})

@login_required
@role_required('schooladmin')
def class_detail(request, pk):
    school_class = get_object_or_404(SchoolClass.objects.select_related('school', 'class_teacher'), pk=pk, school=request.user.school)
    students = Student.objects.filter(student_class=school_class, school=request.user.school).select_related('user').order_by('admission_number', 'user__last_name', 'user__first_name')
    context = {"class": school_class, "school": school_class.school, "students": students,
               "boys": students.filter(gender__iexact="male").count(),
               "girls": students.filter(gender__iexact="female").count(),
               "total": students.count()}
    return render(request, "students/class_detail.html", context)

@login_required
@role_required('schooladmin')
def class_download(request, class_id):
    school_class = get_object_or_404(SchoolClass, pk=class_id, school=request.user.school)
    students = school_class.student_set.select_related('user')
    response = HttpResponse(content_type='text/csv', headers={'Content-Disposition': f'attachment; filename="{school_class.name}_students.csv"'})
    writer = csv.writer(response)
    writer.writerow(['No', 'First Name', 'Last Name', 'Admission', 'DOB', 'Gender'])
    for i, s in enumerate(students, start=1):
        writer.writerow([i, s.user.first_name, s.user.last_name, s.admission_number, s.date_of_birth, s.gender])
    return response

@login_required
@role_required('schooladmin')
def student_add(request):
    school = request.user.school
    classes = SchoolClass.objects.filter(school=school)
    if request.method == "POST":
        first_name, last_name, username = request.POST.get('first_name'), request.POST.get('last_name'), request.POST.get('username')
        admission, class_id, dob = request.POST.get('admission_number'), request.POST.get('student_class'), request.POST.get('date_of_birth')
        gender, photo = request.POST.get('gender'), request.FILES.get('photo')
        if User.objects.filter(username=username).exists():
            messages.error(request, "Username already exists"); return redirect('students:student_add')
        if Student.objects.filter(admission_number=admission, school=school).exists():
            messages.error(request, f"Admission number {admission} already exists in this school."); return redirect('students:student_add')
        password = secrets.token_urlsafe(8)
        try:
            user = User.objects.create_user(username=username, password=password, first_name=first_name, last_name=last_name, role='student', school=school, is_active=True, must_change_password=True)
            Student.objects.create(user=user, school=school, student_class_id=class_id, admission_number=admission, date_of_birth=dob or None, gender=gender or None, photo=photo or None)
        except IntegrityError:
            messages.error(request, "Could not create student due to duplicate data."); return redirect('students:student_add')
        messages.success(request, f"Student added successfully. Temporary password: {password}")
        return redirect('students:student_list')
    return render(request, 'students/student_add.html', {'classes': classes})

@login_required
@role_required('schooladmin')
def student_update(request, pk):
    student = get_object_or_404(Student, pk=pk, school=request.user.school)
    if request.method == 'POST':
        form = StudentAddForm(request.POST, request.FILES, instance=student)
        if form.is_valid():
            form.save(); messages.success(request, 'Student updated successfully.')
            return redirect('students:class_detail', pk=student.student_class.id)
    else:
        form = StudentAddForm(instance=student)
    return render(request, 'students/student_form.html', {'form': form, 'student': student, 'title': f'Edit {student.user.get_full_name()}'})

@login_required
@role_required('schooladmin')
def student_delete(request, pk):
    student = get_object_or_404(Student, pk=pk, school=request.user.school)
    if request.method == 'POST':
        student.delete()
        messages.success(request, 'Student deleted successfully.')
        return redirect('students:student_list')
    return render(request, 'students/student_confirm_delete.html', {'student': student})

@login_required
@role_required('schooladmin')
def student_detail(request, pk):
    student = get_object_or_404(Student, pk=pk, school=request.user.school)
    return render(request, 'students/student_detail.html', {'student': student})
@login_required
@role_required('schooladmin')
def parent_list(request):
    parents = Parent.objects.filter(school=request.user.school)
    return render(request, 'students/parent_list.html', {'parents': parents})

@login_required
@role_required('schooladmin')
def parent_detail(request, pk):
    parent = get_object_or_404(Parent, pk=pk, school=request.user.school)
    students = parent.students.filter(school=request.user.school).select_related('user')
    return render(request, 'students/parent_detail.html', {'parent': parent, 'students': students})

@login_required
@role_required('schooladmin')
def parent_update(request, pk):
    parent = get_object_or_404(Parent, pk=pk, school=request.user.school)
    form = ParentForm(request.POST or None, instance=parent)
    if request.method == 'POST' and form.is_valid():
        form.save(); messages.success(request, 'parent updated successfully.')
        return redirect('students:parent_detail', pk=parent.id)
    return render(request, 'students/parent_form.html', {'form': form, 'parent': parent})

@login_required
@role_required("schooladmin")
def parent_delete(request, pk):
    parent = get_object_or_404(Parent, pk=pk, school=request.user.school)
    if request.method == 'POST':
        parent.delete(); messages.success(request, 'Parent deleted successfully.')
        return redirect('students:parent_list')
    return render(request, 'students/parent_confirm_delete.html', {'parent': parent})

@login_required
@role_required('schooladmin')
def add_parent(request):
    school = request.user.school
    students = Student.objects.filter(school=school)
    if request.method == 'POST':
        first_name, last_name = request.POST.get('first_name'), request.POST.get('last_name')
        email, phone, address = request.POST.get('email'), request.POST.get('phone'), request.POST.get('address')
        student_ids = request.POST.getlist('students')
        if User.objects.filter(username=email).exists():
            messages.error(request, f'A user with this email: "{email}" already exists.'); return redirect('students:add_parent')
        password = secrets.token_urlsafe(8)
        user = User.objects.create_user(username=email, email=email, first_name=first_name, last_name=last_name, password=password)
        user.role, user.school = 'parent', school; user.save()
        parent = Parent.objects.create(user=user, school=school, phone=phone, address=address)
        if student_ids: parent.students.set(student_ids)
        messages.success(request, f'Parent added successfully. Temporary password: {password}')
        return redirect('students:parent_list')
    return render(request, 'students/add_parent.html', {'students': students})

@login_required
@role_required('schooladmin')
def class_pdf(request, class_id):
    student_class = get_object_or_404(SchoolClass, id=class_id, school=request.user.school)
    students = student_class.student_set.select_related('user').all()
    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{student_class.name}.pdf"'
    p = canvas.Canvas(response)
    p.setFont("Helvetica", 10)
    y = 800
    p.drawString(50, y, f"Class: {student_class.name}")
    y -= 30
    for i, student in enumerate(students, start=1):
        p.drawString(50, y, f"{i}. {student.user.first_name} {student.user.last_name} - {student.admission_number}")
        y -= 20
        if y < 50:
            p.showPage()
            p.setFont("Helvetica", 10)
            y = 800
    p.save()
    return response

@login_required
@role_required('schooladmin')
def promotion_history(request):
    school = request.user.school
    records = StudentPromotion.objects.filter(student__school=school).select_related('student__user', 'previous_class', 'new_class')
    available_years = range(2020, 2091)
    selected_year = request.GET.get('year', '').strip()
    if selected_year:
        try:
            selected_year = int(selected_year)
            if 2020 <= selected_year <= 2090:
                records = records.filter(academic_year=selected_year)
            else:
                selected_year = ''
        except ValueError:
            selected_year = ''
    promoted_count = records.filter(new_class__isnull=False).count()
    graduated_count = records.filter(new_class__isnull=True).count()
    records = records.order_by('previous_class__name', 'previous_class__stream', 'student__admission_number')
    grouped_classes = {}
    for record in records:
        class_id = record.previous_class_id
        if class_id not in grouped_classes:
            grouped_classes[class_id] = {
                'previous_class': record.previous_class,
                'class_name': record.previous_class.name if record.previous_class else 'Previous class unavailable',
                'stream': record.previous_class.stream if record.previous_class else '—',
                'section': record.previous_class.section if record.previous_class else '—',
                'records': [], 'promoted_count': 0, 'graduated_count': 0}
        group = grouped_classes[class_id]
        group['records'].append(record)
        if record.new_class_id is None:
            group['graduated_count'] += 1
        else:
            group['promoted_count'] += 1
    class_groups = list(grouped_classes.values())
    context = {'class_groups': class_groups, 'available_years': available_years, 'selected_year': selected_year,
               'promoted_count': promoted_count, 'graduated_count': graduated_count,
               'total_processed': promoted_count + graduated_count}
    return render(request, 'students/promotion_history.html', context)