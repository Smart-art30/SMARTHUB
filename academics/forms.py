
from django import forms
from .models import Subject, Exam, AcademicTerm,GradeBand
from schools.models import SchoolClass


class SubjectForm(forms.ModelForm):

    class Meta:
        model = Subject
        fields = ["name", "code"]

    def __init__(self, *args, **kwargs):
        self.school = kwargs.pop("school", None)
        super().__init__(*args, **kwargs)

    def clean_code(self):
        code = self.cleaned_data["code"]

        qs = Subject.objects.filter(
            school=self.school,
            code__iexact=code
        )

        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)

        if qs.exists():
            raise forms.ValidationError(
                "A subject with this code already exists in your school."
            )

        return code


class AssignSubjectsToExamForm(forms.Form):

    year = forms.ChoiceField(
        label="Academic Year",
        required=True,
        choices=[
            ("", "Select Academic Year")
        ] + [
            (str(year), str(year))
            for year in range(2020, 2091)
        ],
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "id_year",
            }
        ),
    )

  
    term = forms.ModelChoiceField(
        label="Term",
        queryset=AcademicTerm.objects.all().order_by("id"),
        required=True,
        empty_label="Select Term",
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "id_term",
            }
        ),
    )

  
    exam = forms.ModelChoiceField(
        label="Exam",
        queryset=Exam.objects.none(),
        required=True,
        empty_label="Select Exam",
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "id_exam",
            }
        ),
    )

  
    school_class = forms.ModelMultipleChoiceField(
        label="Classes",
        queryset=SchoolClass.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=True,
    )

  
    subjects = forms.ModelMultipleChoiceField(
        label="Subjects",
        queryset=Subject.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=True,
    )

    def __init__(self, *args, **kwargs):

        school = kwargs.pop("school", None)

        super().__init__(*args, **kwargs)

        if school:

            self.fields["school_class"].queryset = (
                SchoolClass.objects
                .filter(school=school)
                .order_by("name", "stream")
            )

    
            self.fields["subjects"].queryset = (
                Subject.objects
                .filter(school=school)
                .order_by("name")
            )

         
            self.fields["exam"].queryset = (
                Exam.objects
                .filter(school=school)
                .select_related("term")
                .order_by("-year", "term_id", "id")
            )

       
        if self.is_bound:

            year = self.data.get("year")
            term_id = self.data.get("term")

            if year and term_id and school:

                try:
                    year = int(year)
                    term_id = int(term_id)

                    self.fields["exam"].queryset = (
                        Exam.objects
                        .filter(
                            school=school,
                            year=year,
                            term_id=term_id,
                        )
                        .select_related("term")
                        .order_by("id")
                    )

                except (ValueError, TypeError):
                    pass

class ExamForm(forms.ModelForm):

    year = forms.ChoiceField(
        label="Year",
        required=True,
        choices=[
            ("", "Select Year")
        ] + [
            (str(year), str(year))
            for year in range(2020, 2090)
        ],
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "id_year",
            }
        ),
    )

    class Meta:

        model = Exam

        fields = [
            "name",
            "exam_type",
            "year",
            "term",
        ]

        widgets = {

            "name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Enter exam name",
                }
            ),

            "exam_type": forms.Select(
                attrs={
                    "class": "form-select",
                }
            ),

            "term": forms.Select(
                attrs={
                    "class": "form-select",
                    "id": "id_term",
                }
            ),
        }

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        # -----------------------------------------------------
        # TERMS ARE UNIVERSAL
        # -----------------------------------------------------
        self.fields["term"].queryset = AcademicTerm.objects.all()

        # -----------------------------------------------------
        # EDITING EXISTING EXAM
        # -----------------------------------------------------
        if self.instance.pk:

            self.fields["year"].initial = str(
                self.instance.year
            )

            self.fields["term"].initial = (
                self.instance.term_id
            )

class GradeBandForm(forms.ModelForm):

    class Meta:
        model = GradeBand
        fields = [
            'grade',
            'minimum_score',
            'maximum_score',
            'description',
            
        ]

        widgets = {
            'grade': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Example: EE1'
            }),

            'minimum_score': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '0',
                'max': '100',
                'step': '0.01',
                'placeholder': 'Minimum percentage'
            }),

            'maximum_score': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '0',
                'max': '100',
                'step': '0.01',
                'placeholder': 'Maximum percentage'
            }),

            'description': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Example: Exceeding Expectation'
            }),
        }

    def __init__(self, *args, grading_scale=None, **kwargs):
        self.grading_scale = grading_scale
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned_data = super().clean()

        minimum = cleaned_data.get('minimum_score')
        maximum = cleaned_data.get('maximum_score')
        grade = cleaned_data.get('grade')

        if minimum is None or maximum is None:
            return cleaned_data

        if minimum > maximum:
            raise forms.ValidationError(
                "Minimum percentage cannot exceed maximum percentage."
            )

        if self.grading_scale:
            overlapping = GradeBand.objects.filter(
                grading_scale=self.grading_scale,
                minimum_score__lte=maximum,
                maximum_score__gte=minimum
            )

            if self.instance.pk:
                overlapping = overlapping.exclude(
                    pk=self.instance.pk
                )

            if overlapping.exists():
                raise forms.ValidationError(
                    "This percentage range overlaps an existing grade."
                )

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)

        if self.grading_scale:
            instance.grading_scale = self.grading_scale

        if commit:
            instance.save()

        return instance
