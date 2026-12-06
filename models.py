from abc import ABC, abstractmethod
import json
from datetime import date
from math import isfinite

TERMS = ("Prelim", "Midterm", "Finals")
CODES = ("P", "L", "E", "A")


class Person(ABC):
    def __init__(self, name):
        self._name = name

    def get_display_name(self):
        return self._name

    @abstractmethod
    def role(self):
        ...


class Professor(Person):
    def role(self):
        return "Professor"


class Student(Person):
    def role(self):
        return "Student"


class GradeScale:
    # Lower Bound (Inclusive) -> Equivalent, LPU Cavite scale
    BANDS = (
        (99, "1.00"),
        (96, "1.25"),
        (93, "1.50"),
        (90, "1.75"),
        (87, "2.00"),
        (84, "2.25"),
        (81, "2.50"),
        (78, "2.75"),
        (75, "3.00"),
    )

    @classmethod
    def equivalent(cls, pct):
        pct = float(pct)
        if not isfinite(pct):
            raise ValueError("Percentage must be a finite number.")
        pct = round(pct, 2)
        if not 0 <= pct <= 100:
            raise ValueError("Percentage must be between 0 and 100.")
        for low, eq in cls.BANDS:
            if pct >= low:
                return eq
        return "5.00"


class GradeResult(ABC):
    status = ""

    @abstractmethod
    def display_value(self):
        ...


class NumericGrade(GradeResult):
    status = "Numeric"

    def __init__(self, percent):
        try:
            percent = float(percent)
        except (TypeError, ValueError):
            raise ValueError("Percentage must be a number.") from None
        if not isfinite(percent) or not 0 <= percent <= 100:
            raise ValueError("Percentage must be finite and between 0 and 100.")
        self.percent = round(percent, 2)

    def display_value(self):
        return f"{self.percent:.2f} ({GradeScale.equivalent(self.percent)})"


class PendingGrade(GradeResult):
    status = "Pending"

    def display_value(self):
        return "Pending"


class INCRemark(GradeResult):
    status = "INC"

    def display_value(self):
        return "INC"


class FDARemark(GradeResult):
    status = "FDA"

    def display_value(self):
        return "FDA"
    

class CAPMSError(Exception):
    """Base class for every rule violation raised by CAPMS."""


class RecordNotFoundError(CAPMSError, LookupError):
    def __init__(self, kind, record_id):
        self.kind, self.record_id = kind, record_id
        super().__init__(f"No {kind} with id {record_id} was found.")


class WeightError(CAPMSError, ValueError):
    """Grading weights break the rule that every group must total 100%."""


def _check(label, weights):
    if not weights:
        raise WeightError(f"{label}: add at least one entry.")
    if any(not str(key).strip() for key in weights):
        raise WeightError(f"{label}: names cannot be empty.")
    normalized_names = [" ".join(str(key).casefold().split()) for key in weights]
    if len(normalized_names) != len(set(normalized_names)):
        raise WeightError(f"{label}: names must be unique, ignoring capitalization and extra spaces.")
    try:
        values = [float(w) for w in weights.values()]
    except (TypeError, ValueError):
        raise WeightError(f"{label}: weights must be numbers.") from None
    if any(not isfinite(w) or w < 0 for w in values):
        raise WeightError(f"{label}: weights must be finite and cannot be negative.")
    total = round(sum(values), 2)
    if total != 100:
        diff = round(abs(100 - total), 2)
        raise WeightError(
            f"{label} weights total {total:g}%, which is {diff:g}% "
            f"{'over' if total > 100 else 'under'} 100%."
        )


class GradingScheme:
    """Weights Are Private And Can Only Changed Through Validated Setters."""

    def __init__(self, terms, components, categories):
        try:
            self.__terms = {str(k): float(v) for k, v in terms.items()}
            self.__components = {str(k): float(v) for k, v in components.items()}
            self.__categories = {
                str(component): {str(k): float(v) for k, v in weights.items()}
                for component, weights in categories.items()
            }
        except (AttributeError, TypeError, ValueError):
            raise WeightError("Grading scheme weights must be valid numeric mappings.") from None
        _check("Term", self.__terms)
        _check("Component", self.__components)
        if set(self.__components) != set(self.__categories):
            raise WeightError("Every component must have exactly one category group.")
        for component, weights in self.__categories.items():
            _check(f"{component} category", weights)

    @classmethod
    def default(cls, class_type):
        terms = {"Prelim": 30, "Midterm": 30, "Finals": 40}
        lec = {"Seatwork": 20, "Quizzes": 30, "Exams": 50}
        if class_type == "lecture_lab":
            return cls(
                terms,
                {"Lecture": 60, "Lab": 40},
                {"Lecture": lec, "Lab": {"Activities": 50, "Exams": 50}},
            )
        return cls(terms, {"Lecture": 100}, {"Lecture": lec})

    @property
    def terms(self):
        return dict(self.__terms)

    @property
    def components(self):
        return dict(self.__components)

    def categories(self, comp):
        try:
            return dict(self.__categories[comp])
        except KeyError:
            raise ValueError(f"Unknown grading component: {comp}") from None

    def set_terms(self, w):
        _check("Term", w)
        self.__terms = {str(k): float(v) for k, v in w.items()}

    def set_components(self, w):
        _check("Component", w)
        self.__components = {str(k): float(v) for k, v in w.items()}

    def set_categories(self, comp, w):
        if comp not in self.__components:
            raise WeightError(f"Unknown grading component: {comp}")
        _check(f"{comp} category", w)
        self.__categories[comp] = {str(k): float(v) for k, v in w.items()}

    def to_json(self):
        return json.dumps(
            {"t": self.__terms, "c": self.__components, "k": self.__categories}
        )

    @classmethod
    def from_json(cls, text):
        d = json.loads(text)
        return cls(d["t"], d["c"], d["k"])


class GradeComponent(ABC):
    @abstractmethod
    def compute_grade(self, entries, weights):
        """Entries: (Category, Score, Max_Score) For Graded Items Only."""

    @staticmethod
    def _category_percents(entries):
        tot = {}
        for cat, score, mx in entries:
            s, m = tot.get(cat, (0, 0))
            tot[cat] = (s + score, m + mx)
        return {c: s / m * 100 for c, (s, m) in tot.items() if m > 0}


class LectureComponent(GradeComponent):
    """Needs Graded Work in Every Category Before a Grade Exists."""

    def compute_grade(self, entries, weights):
        p = self._category_percents(entries)
        if any(c not in p for c in weights):
            return None
        return sum(p[c] * w for c, w in weights.items()) / 100


class LabComponent(GradeComponent):
    """Uses The Categories That Have Graded Work, Re-Scaling Their Weights."""

    def compute_grade(self, entries, weights):
        p = self._category_percents(entries)
        used = {c: w for c, w in weights.items() if c in p}
        if not used:
            return None
        return sum(p[c] * w for c, w in used.items()) / sum(used.values())


class AttendanceRecord:
    def __init__(self, code, day):
        code = str(code).strip().upper()
        if code not in CODES:
            raise ValueError(f"Invalid attendance code '{code}'. Use P, L, E or A.")
        try:
            parsed_day = date.fromisoformat(str(day))
        except (TypeError, ValueError):
            raise ValueError("Enter a valid attendance date.") from None
        self.code, self.day = code, parsed_day.isoformat()


class AssessmentRecord:
    def __init__(self, score, max_score):
        try:
            score, max_score = float(score), float(max_score)
        except (TypeError, ValueError):
            raise ValueError("Score and maximum score must be numbers.") from None
        if not isfinite(score) or not isfinite(max_score):
            raise ValueError("Score and maximum score must be finite numbers.")
        if max_score <= 0:
            raise ValueError("Maximum score must be above 0.")
        if score < 0:
            raise ValueError(f"Score {score:g} is negative.")
        if score > max_score:
            raise ValueError(f"Score {score:g} is above the maximum of {max_score:g}.")
        self.score, self.max_score = score, max_score


def assessment_flags(rows):
    """
    Blank, Non-Excused Scores Are INC.
    Excused, PENDING
    If a Term Contains Both, The Blank Score Takes Priority, INC.
    """
    flags = {}

    for row in rows:
        student_id = row["sid"]
        term = row["term"]

        student_flags = flags.setdefault(
            student_id,
            {
                "blank": False,
                "excused": False,
                "terms": set(),
                "inc_terms": set(),
                "pending_terms": set(),
            },
        )

        if bool(row["excused"]):
            student_flags["excused"] = True
            student_flags["pending_terms"].add(term)

        elif row["score"] is None:
            student_flags["blank"] = True
            student_flags["inc_terms"].add(term)

    for student_flags in flags.values():
        # INC Takes Priority Over PENDING Within The Same Term.
        student_flags["pending_terms"] -= student_flags["inc_terms"]

        student_flags["terms"] = (
            student_flags["inc_terms"]
            | student_flags["pending_terms"]
        )

    return {
        sid: value
        for sid, value in flags.items()
        if value["terms"]
    }


class ClassSection:
    def __init__(self, cid, name, class_type, scheme, max_absences=5):
        self.id, self.name, self.class_type = cid, name, class_type
        self.scheme, self.max_absences = scheme, max_absences

    def term_percent(self, term, rows):
        total = 0
        for comp, cw in self.scheme.components.items():
            comp_cls = LectureComponent if comp == "Lecture" else LabComponent
            entries = [
                (r["category"], r["score"], r["max_score"])
                for r in rows
                if r["component"] == comp
                and r["term"] == term
                and r["score"] is not None
            ]
            g = comp_cls().compute_grade(entries, self.scheme.categories(comp))
            if g is None:
                return None
            total += g * cw / 100
        return total

    def final_percent(self, rows):
        total = 0
        for t, w in self.scheme.terms.items():
            p = self.term_percent(t, rows)
            if p is None:
                return None
            total += p * w / 100
        return total

    @staticmethod
    def _wrap(p):
        return PendingGrade() if p is None else NumericGrade(min(100.0, max(0.0, p)))

    def term_result(self, term, rows):
        return self._wrap(self.term_percent(term, rows))

    def final_result(self, rows, absences, remark):
        if remark == "INC":
            return INCRemark()
        if remark == "FDA" or absences > self.max_absences:
            return FDARemark()
        return self._wrap(self.final_percent(rows))
