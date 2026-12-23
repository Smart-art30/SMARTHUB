import re
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from students.models import Student, StudentPromotion
from schools.models import SchoolClass

class Command(BaseCommand):
    help = "Automatically promote students to the next class."

    EARLY_YEARS = {"playgroup": "PP1", "pp1": "PP2", "pp2": "Grade 1"}

    def add_arguments(self, parser):
        parser.add_argument("--academic-year", type=int, default=None, help="Academic year being completed. Example: 2026")
        parser.add_argument("--dry-run", action="store_true", help="Preview promotions without changing the database.")

    def get_next_class_name(self, current_class_name):
        class_name = current_class_name.strip()
        normalised_name = class_name.lower()
        if normalised_name in self.EARLY_YEARS:
            return self.EARLY_YEARS[normalised_name]
        match = re.fullmatch(r"Grade\s*(\d+)", class_name, re.IGNORECASE)
        if match:
            current_grade = int(match.group(1))
            if current_grade < 9:
                return f"Grade {current_grade + 1}"
        return None

    def handle(self, *args, **options):
        academic_year = options["academic_year"] or timezone.localdate().year - 1
        dry_run = options["dry_run"]
        promoted = graduated = skipped = 0
        self.stdout.write(self.style.NOTICE(f"Starting promotion for academic year {academic_year}"))
        if dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN: No database changes will be made."))

        with transaction.atomic():
            students = (Student.objects.select_for_update().select_related("school", "student_class", "user")
                        .filter(is_graduated=False, student_class__isnull=False).order_by("id"))

            for student in students:
                current_class = student.student_class
                if StudentPromotion.objects.filter(student=student, academic_year=academic_year).exists():
                    skipped += 1
                    continue

                if current_class.name.strip().lower() == "grade 9":
                    if not dry_run:
                        StudentPromotion.objects.create(student=student, previous_class=current_class, new_class=None, academic_year=academic_year)
                        student.student_class = None
                        student.is_graduated = True
                        student.graduation_year = academic_year
                        student.save(update_fields=["student_class", "is_graduated", "graduation_year"])
                    graduated += 1
                    self.stdout.write(self.style.SUCCESS(f"{'[DRY RUN] ' if dry_run else ''}Graduated: {student.user.get_full_name()}"))
                    continue

                next_class_name = self.get_next_class_name(current_class.name)
                if next_class_name is None:
                    self.stdout.write(self.style.WARNING(f"Skipped {student.user.get_full_name()}: Unrecognised class {current_class.name}"))
                    skipped += 1
                    continue

                matching_classes = list(SchoolClass.objects.filter(
                    school=student.school, name__iexact=next_class_name, stream=current_class.stream))

                if len(matching_classes) != 1:
                    self.stdout.write(self.style.WARNING(
                        f"Skipped {student.user.get_full_name()}: Expected exactly one destination "
                        f"{next_class_name} in stream {current_class.stream}, but found {len(matching_classes)}."))
                    skipped += 1
                    continue

                next_class = matching_classes[0]
                if not dry_run:
                    StudentPromotion.objects.create(student=student, previous_class=current_class, new_class=next_class, academic_year=academic_year)
                    student.student_class = next_class
                    student.save(update_fields=["student_class"])
                promoted += 1
                self.stdout.write(self.style.SUCCESS(
                    f"{'[DRY RUN] ' if dry_run else ''}Promoted {student.user.get_full_name()} "
                    f"from {current_class.name} to {next_class.name} ({next_class.stream})"))

        self.stdout.write("\n========== PROMOTION SUMMARY ==========")
        self.stdout.write(self.style.SUCCESS(f"Promoted: {promoted}"))
        self.stdout.write(self.style.SUCCESS(f"Graduated: {graduated}"))
        self.stdout.write(self.style.WARNING(f"Skipped: {skipped}"))
        self.stdout.write(self.style.SUCCESS("Promotion process completed."))