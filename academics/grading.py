from decimal import Decimal, InvalidOperation
from .models import SchoolGradingScale, GradeBand

_EMPTY = {"grade": "", "description": "", "percentage": None, "band": None, "points": None}


# ---------------------------------------------------------------
# AUTHORITATIVE GRADE → POINTS MAP
# Used by GradeBand.save() and by get_grade_result() fallback.
# EE1=8, EE2=7, ME1=6, ME2=5, AE1=4, AE2=3, BE1=2, BE2=1
# ---------------------------------------------------------------
GRADE_POINTS = {
    "EE1": 8,
    "EE2": 7,
    "ME1": 6,
    "ME2": 5,
    "AE1": 4,
    "AE2": 3,
    "BE1": 2,
    "BE2": 1,
}


def get_points_for_grade(grade):
    """
    Return integer points for a grade label like 'EE1', 'BE2'.

    Case-insensitive, whitespace-tolerant. Returns 0 for unknown labels.
    """
    if not grade:
        return 0
    key = str(grade).strip().upper().replace(" ", "")
    return GRADE_POINTS.get(key, 0)


def calculate_percentage(mark, max_mark=100):
    if mark is None:
        return None
    try:
        mark = Decimal(str(mark))
        max_mark = Decimal(str(max_mark or 100))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return (mark / max_mark) * Decimal("100") if max_mark > 0 else None


def get_grade_result(mark, exam=None, school=None, year=None, max_mark=None):
    """
    Resolve a mark to a grade, description, percentage, band, and points.

    `mark` may be:
      - a StudentMark instance (uses .marks / .exam),
      - a numeric mark, with `exam` / `school` / `year` / `max_mark` supplied.
    """
    if mark is None:
        return dict(_EMPTY)

    # ---- Unwrap StudentMark ----
    if hasattr(mark, "marks"):
        raw_mark = mark.marks
        if raw_mark is None:
            return dict(_EMPTY)
        exam = exam or mark.exam
        school = school or mark.exam.school
        year = year or mark.exam.year
        if max_mark is None:
            max_mark = mark.exam.max_mark
    else:
        raw_mark = mark

    # ---- Resolve exam context ----
    if max_mark is None:
        max_mark = exam.max_mark if exam else 100
    if school is None and exam:
        school = exam.school
    if year is None and exam:
        year = exam.year

    percentage = calculate_percentage(raw_mark, max_mark)
    if percentage is None:
        return dict(_EMPTY)

    # ---- Look up configured grading scale ----
    grading_scale = None
    if school is not None and year is not None:
        grading_scale = (
            SchoolGradingScale.objects
            .filter(school=school, year=year)
            .prefetch_related("grade_bands")
            .first()
        )

    if grading_scale:
        band = grading_scale.grade_bands.filter(
            minimum_score__lte=percentage,
            maximum_score__gte=percentage,
        ).first()
        if band:
            # Prefer stored points, but auto-derive if stored is 0.
            points = band.points or get_points_for_grade(band.grade)
            return {
                "grade": band.grade,
                "description": band.description or band.grade,
                "percentage": percentage,
                "band": band,
                "points": points,
            }
        return {
            "grade": "",
            "description": "No grade range matches this mark.",
            "percentage": percentage,
            "band": None,
            "points": None,
        }

    # ---- Fallback: default grading until a scale is configured ----
    if percentage >= 80:
        grade, description, points = "EE", "Exceeding Expectation", 8
    elif percentage >= 60:
        grade, description, points = "ME", "Meeting Expectation", 6
    elif percentage >= 40:
        grade, description, points = "AE", "Approaching Expectation", 4
    else:
        grade, description, points = "BE", "Below Expectation", 2

    return {
        "grade": grade,
        "description": description,
        "percentage": percentage,
        "band": None,
        "points": points,
    }


def get_grade_code(mark, exam=None, school=None, year=None, max_mark=None):
    return get_grade_result(mark, exam, school, year, max_mark)["grade"]


def get_grade_description(mark, exam=None, school=None, year=None, max_mark=None):
    return get_grade_result(mark, exam, school, year, max_mark)["description"]


def get_grade_points(percentage, school=None, year=None):
    """
    Return the points for the grade band matching `percentage`.
    Prefers stored band.points, auto-derives from grade if stored is 0.
    """
    if percentage is None:
        return None
    try:
        pct = Decimal(str(percentage))
    except (InvalidOperation, TypeError, ValueError):
        return None

    band = (
        GradeBand.objects
        .filter(
            grading_scale__school=school,
            grading_scale__year=year,
            minimum_score__lte=pct,
            maximum_score__gte=pct,
        )
        .first()
    )
    if not band:
        return None
    return band.points or get_points_for_grade(band.grade)