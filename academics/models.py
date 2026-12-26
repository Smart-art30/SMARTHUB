from django.db import models
from django.db.models import Q
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from schools.models import School, SchoolClass
from students.models import Student


class AcademicTerm(models.Model):

    TERM_CHOICES = [
        ("Term 1", "Term 1"),
        ("Term 2", "Term 2"),
        ("Term 3", "Term 3"),
    ]

    term = models.CharField(
        max_length=50,
        choices=TERM_CHOICES,
        unique=True
    )

    def __str__(self):
        return self.term


class Subject(models.Model):
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=20, blank=True, null=True)
    short_name = models.CharField(max_length=10, blank=True) 
    assigned_teacher = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name='subjects',
        limit_choices_to={'role': 'teacher'},
        blank=True
    )

    class Meta:
        unique_together = ('school', 'code')

    def save(self, *args, **kwargs):
        self.short_name = self.name[:4].upper()
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.name} ({self.school.name})'


class Exam(models.Model):

    EXAM_TYPE_CHOICES = [
        ('Opener', 'Opener'),
        ('Mid-term', 'Mid-term'),
        ('End-term', 'End-term'),
    ]

    YEAR_CHOICES = [
        (y, y) for y in range(2020, 2090)
    ]
    school = models.ForeignKey(
        'schools.School',
        on_delete=models.CASCADE
    )
    year = models.IntegerField(
        choices=YEAR_CHOICES
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.CASCADE
    )
    exam_type = models.CharField(
        max_length=20,
        choices=EXAM_TYPE_CHOICES,
        default='Opener'
    )
    name = models.CharField(max_length=100)
    max_mark = models.PositiveIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        unique_together = (
            'school',
            'year',
            'term',
            'exam_type'
        )

    def __str__(self):
        return f'{self.exam_type} - {self.term} - {self.year}'    

class StudentMark(models.Model):
    student = models.ForeignKey(Student, on_delete=models.CASCADE)
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE)
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE)

    school_class = models.ForeignKey(SchoolClass,on_delete=models.CASCADE,null=True,blank=True)
    #term = models.CharField(max_length=20)

    marks = models.PositiveIntegerField(
        validators=[
            MinValueValidator(0),
            MaxValueValidator(100)
        ],
        null=True,
        blank=True
    )

    facilitator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='facilitated_marks'
    )

    class Meta:
        unique_together = ('student', 'subject', 'exam')

    def grade(self):
        from .grading import get_grade_description
        return get_grade_description(self)


class ExamSubject(models.Model):
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE)
    school_class = models.ForeignKey(SchoolClass, on_delete=models.CASCADE)
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE)

    class Meta:
        unique_together = ('exam', 'school_class', 'subject')

    def __str__(self):
        return f'{self.exam} - {self.school_class} - {self.subject}'

class SchoolGradingScale(models.Model):
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, related_name='grading_scales')
    year = models.PositiveIntegerField(help_text="Academic year this grading scale applies to.")
    name = models.CharField(max_length=100, default="School Grading Scale")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-year']
        constraints = [models.UniqueConstraint(fields=['school', 'year'], name='unique_school_grading_scale_per_year')]

    def __str__(self):
        return f"{self.school.name} - {self.year} Grading Scale"

class GradeBand(models.Model):
    grading_scale = models.ForeignKey(
        SchoolGradingScale,
        on_delete=models.CASCADE,
        related_name='grade_bands',
    )
    grade = models.CharField(
        max_length=10,
        help_text="Example: EE1, EE2, ME1, ME2.",
    )
    minimum_score = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    maximum_score = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    description = models.CharField(max_length=150, blank=True)
    points = models.PositiveSmallIntegerField(
        default=0,
        editable=False,
        help_text="Auto-computed from the grade label (EE1=8 … BE2=1).",
    )

    class Meta:
        ordering = ['-minimum_score']
        constraints = [
            models.UniqueConstraint(
                fields=['grading_scale', 'grade'],
                name='unique_grade_per_school_scale',
            ),
            models.CheckConstraint(
                condition=Q(minimum_score__lte=models.F('maximum_score')),
                name='grade_minimum_not_above_maximum',
            ),
        ]

    def save(self, *args, **kwargs):
        # Auto-derive points from the grade label on every save
        from .grading import get_points_for_grade
        self.grade = (self.grade or "").strip().upper()
        self.points = get_points_for_grade(self.grade)
        super().save(*args, **kwargs)

    def clean(self):
        from django.core.exceptions import ValidationError
        from .grading import GRADE_POINTS

        super().clean()

        self.grade = (self.grade or "").strip().upper()

        if self.minimum_score is not None and self.maximum_score is not None:
            if self.minimum_score > self.maximum_score:
                raise ValidationError(
                    "Minimum score cannot be greater than maximum score."
                )

        if self.grade and self.grade not in GRADE_POINTS:
            raise ValidationError({
                "grade": (
                    f"Unknown grade '{self.grade}'. "
                    f"Valid grades: {', '.join(GRADE_POINTS)}."
                )
            })

    def __str__(self):
        return f"{self.grade}: {self.minimum_score}% - {self.maximum_score}%"