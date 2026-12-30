from django import forms
from .models import School, SchoolClass
from academics.models import Subject
from academics.models import Exam
from django.contrib.auth import get_user_model

class SchoolSignupForm(forms.ModelForm):
    admin_email = forms.EmailField()
    admin_password = forms.CharField(widget=forms.PasswordInput)

    class Meta:
        model = School
        fields = ['name','code','address']


class SchoolClassForm(forms.ModelForm):
    class Meta:
        model = SchoolClass
        fields = ['name', 'stream', 'section', 'subjects']

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        if user and hasattr(user, 'school'):
            qs = Subject.objects.filter(school=user.school)
            self.fields['subjects'].queryset = qs
            print("DEBUG subjects queryset:", list(qs)) 

        self.fields['subjects'].widget = forms.CheckboxSelectMultiple()



class AssignExamForm(forms.Form):
    exam = forms.ModelChoiceField(queryset=Exam.objects.none())
    classes = forms.ModelMultipleChoiceField(
        queryset=SchoolClass.objects.none(),
        widget=forms.CheckboxSelectMultiple
    )

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        if user and hasattr(user, 'school'):
           
            self.fields['exam'].queryset = Exam.objects.filter(school=user.school)
            self.fields['classes'].queryset = SchoolClass.objects.filter(school=user.school)



# ============================================================
# SUPER ADMIN SCHOOL MANAGEMENT FORM
# ============================================================

class SchoolManagementForm(forms.ModelForm):

    class Meta:
        model = School

        fields = [
            'name',
            'code',
            'address',
            'phone',
            'email',
            'logo',
            'motto',
        ]

        widgets = {
            'name': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter school name',
            }),

            'code': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter unique school code',
            }),

            'address': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Enter school address',
            }),

            'phone': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter school phone number',
            }),

            'email': forms.EmailInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter school email',
            }),

            'logo': forms.ClearableFileInput(attrs={
                'class': 'form-control',
            }),

            'motto': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Enter school motto',
            }),
        }



# ============================================================
# SUPER ADMIN SCHOOL REGISTRATION FORM
# ============================================================

class SuperAdminSchoolCreateForm(SchoolManagementForm):

    admin_email = forms.EmailField(
        label="School Admin Email",
        widget=forms.EmailInput(attrs={
            "class": "form-control",
            "placeholder": "admin@school.com",
        })
    )

    admin_password = forms.CharField(
        label="Initial Admin Password",
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "placeholder": "Enter initial password",
        })
    )

    def clean_admin_email(self):
        email = self.cleaned_data["admin_email"].strip().lower()

        User = __import__(
            "django.contrib.auth",
            fromlist=["get_user_model"]
        ).get_user_model()

        if User.objects.filter(username=email).exists():
            raise forms.ValidationError(
                "A user with this username already exists."
            )

        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                "This email address is already registered."
            )

        return email
