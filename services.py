import io
import sqlite3
import textwrap
from contextlib import closing
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils.units import pixels_to_EMU
from openpyxl.worksheet.properties import PageSetupProperties
from PIL import Image as PILImage
from models import AssessmentRecord, GradingScheme, RecordNotFoundError

SCHEMA = """
CREATE TABLE IF NOT EXISTS professors(id INTEGER PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT);
CREATE TABLE IF NOT EXISTS classes(id INTEGER PRIMARY KEY, prof_id INTEGER, name TEXT, type TEXT,
  scheme TEXT, max_absences INTEGER DEFAULT 5, school_logo TEXT, dept_logo TEXT, school_name TEXT, subject TEXT, section TEXT);
CREATE TABLE IF NOT EXISTS students(id INTEGER PRIMARY KEY, class_id INTEGER, name TEXT);
CREATE TABLE IF NOT EXISTS attendance(student_id INTEGER, day TEXT, code TEXT, PRIMARY KEY(student_id, day));
CREATE TABLE IF NOT EXISTS assessments(id INTEGER PRIMARY KEY, class_id INTEGER, component TEXT,
  term TEXT, category TEXT, name TEXT, max_score REAL);
CREATE TABLE IF NOT EXISTS scores(assessment_id INTEGER, student_id INTEGER, score REAL, excused INTEGER DEFAULT 0,
  PRIMARY KEY(assessment_id, student_id));
CREATE TABLE IF NOT EXISTS remarks(student_id INTEGER PRIMARY KEY, remark TEXT);
CREATE INDEX IF NOT EXISTS idx_classes_prof ON classes(prof_id);
CREATE INDEX IF NOT EXISTS idx_students_class_name ON students(class_id, name);
CREATE INDEX IF NOT EXISTS idx_assessments_class ON assessments(class_id, term, component, category);
CREATE INDEX IF NOT EXISTS idx_scores_student ON scores(student_id);
CREATE INDEX IF NOT EXISTS idx_attendance_day_code ON attendance(day, code);
CREATE INDEX IF NOT EXISTS idx_attendance_student_code ON attendance(student_id, code);
"""


class DatabaseManager:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path, timeout=10)) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=10000")
            c.executescript(SCHEMA)
            # Databased Made Before The School Name Existed Need The New Column Added Once.
            have = {r[1] for r in c.execute("PRAGMA table_info(classes)")}
            for col in ("school_name", "subject", "section"):
                if col not in have:
                    c.execute(f"ALTER TABLE classes ADD COLUMN {col} TEXT")
            c.commit()

    def run(self, sql, args=()):
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            c.execute("PRAGMA busy_timeout=10000")
            cur = c.execute(sql, args)
            c.commit()
            return cur.lastrowid

    def run_many(self, sql, rows):
        """Execute a Group of Identical Writes Atomically in One Transaction."""
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            c.execute("PRAGMA busy_timeout=10000")
            c.executemany(sql, rows)
            c.commit()

    def run_batch(self, operations):
        """Execute Multiple Parameterized Write Groups in One Transaction."""
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            c.execute("PRAGMA busy_timeout=10000")
            with c:
                for sql, rows in operations:
                    c.executemany(sql, rows)

    def rows(self, sql, args=()):
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=10000")
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    def score_rows(self, class_id):
        out = {}
        for r in self.rows("""SELECT st.id AS sid, a.component, a.term, a.category, a.max_score, sc.score
            FROM students st JOIN assessments a ON a.class_id = st.class_id
            LEFT JOIN scores sc ON sc.assessment_id = a.id AND sc.student_id = st.id
            WHERE st.class_id = ?""", (class_id,)):
            out.setdefault(r["sid"], []).append(r)
        return out

    def absences(self, class_id):
        return {
            r["student_id"]: r["n"]
            for r in self.rows(
                """SELECT at.student_id, COUNT(*) AS n FROM attendance at JOIN students st ON st.id = at.student_id
            WHERE st.class_id = ? AND at.code = 'A' GROUP BY at.student_id""",
                (class_id,),
            )
        }

    def remarks(self, class_id):
        return {
            r["student_id"]: r["remark"]
            for r in self.rows(
                """SELECT r.student_id, r.remark FROM remarks r JOIN students st ON st.id = r.student_id
            WHERE st.class_id = ?""",
                (class_id,),
            )
        }


LOGO_BOX = 72  # Pixels Reserved For Each Logo. The Actual Logo May Be Smaller, But It Will Be Centered In This Box.
LOGO_GAP = 8
GREY = "94A3B8"
_THIN = Side(style="thin", color="94A3B8")
BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
HEAD_FILL = PatternFill("solid", fgColor="E2E8F0")


def _logo(path):
    """A Real Logo, Scaled To Fit The Logo Box While Keeping Its Proportions."""
    with PILImage.open(path) as im:
        w, h = im.size
    k = min(LOGO_BOX / w, LOGO_BOX / h)
    return XLImage(path), max(1, round(w * k)), max(1, round(h * k))


def _place(ws, item, x_px, col=0):
    img, w, h = item
    marker = AnchorMarker(
        col=col, colOff=pixels_to_EMU(x_px), row=0, rowOff=pixels_to_EMU(4)
    )
    img.anchor = OneCellAnchor(
        _from=marker, ext=XDRPositiveSize2D(pixels_to_EMU(w), pixels_to_EMU(h))
    )
    ws.add_image(img)


def _col_px(width):
    """Approximate Pixel Width of an Excel Column."""
    return int(width * 7 + 5)


def _wrap_name(name, avail_px):
    """Break The School Name Into at Most 2 Lines, Shrinking The Font if Needed."""
    name = (name or "").strip()
    size = 18
    for size in (18, 16, 14, 12, 10):
        per_line = max(8, int(avail_px / (size * 1.333 * 0.55)))
        lines = textwrap.wrap(name, per_line) or [""]
        if len(lines) <= 2:
            break
    return "\n".join(lines), size, len(lines)


def _export_top_block(ws, last_col, school_name, subject, section, logos):
    """
    rows 1-2  School Logo (Left), School Name (Always Centered), Department Logo (Right)
    row 3     Gap
    row 4     SUBJECT
    row 5     SECTION
    row 6     Gap
    row 7     STUDENT NAME  ETC...
    """
    widths = {1: 36}
    for col in range(2, last_col + 1):
        widths[col] = 16
    for col, w in widths.items():
        ws.column_dimensions[ws.cell(1, col).column_letter].width = w
    total_px = sum(_col_px(w) for w in widths.values())

    side = LOGO_BOX + LOGO_GAP + 12
    text, size, n_lines = _wrap_name(school_name, total_px - 2 * side)
    row_h = max(28, (n_lines * size * 1.45 + 6) / 2)
    ws.row_dimensions[1].height = row_h
    ws.row_dimensions[2].height = row_h
    ws.merge_cells(start_row=1, start_column=1, end_row=2, end_column=last_col)
    name = ws.cell(1, 1, text or None)
    name.font = Font(size=size, bold=True)
    name.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    school, dept = logos
    for path, side_name in ((school, "left"), (dept, "right")):
        if not path:
            continue
        try:
            item = _logo(path)
        except Exception:
            continue
        if side_name == "left":
            _place(ws, item, 4)
        else:
            _place(ws, item, max(0, _col_px(widths[last_col]) - item[1] - 4), last_col - 1)

    ws.row_dimensions[3].height = 18
    for row, text_ in ((4, subject), (5, section)):
        ws.row_dimensions[row].height = 20
        c = ws.cell(row, 1, text_)
        c.font = Font(size=12, bold=True)
        c.alignment = Alignment(vertical="center")
    ws.row_dimensions[6].height = 18 


def _head_cell(ws, row, col, text):
    c = ws.cell(row, col, text)
    c.font = Font(bold=True)
    c.fill = HEAD_FILL
    c.border = BORDER
    c.alignment = Alignment(
        horizontal="left" if col == 1 else "center", vertical="center"
    )
    return c


class ExcelImport:
    HEADER = "STUDENT NAME"

    @classmethod
    def template(cls):
        wb = Workbook()
        ws = wb.active
        ws.title = "Class List"
        ws.column_dimensions["A"].width = 44
        ws.cell(1, 1, "Last Name, First Name Middle Name.").font = Font(size=12, bold=True)
        ws.cell(2, 1, "e.g., Samonte, Amliv Rian A.").font = Font(size=12, color=GREY)
        for r in (1, 2):
            ws.row_dimensions[r].height = 20
            ws.cell(r, 1).alignment = Alignment(vertical="center")
        ws.row_dimensions[3].height = 18
        head = _head_cell(ws, 4, 1, cls.HEADER)
        head.comment = Comment(
            "Type one student per row below, for example: Samonte, Amliv Rian A.\n"
            "Please keep this header as it is.",
            "CAPMS",
            width=260,
            height=70,
        )
        for r in range(5, 51):
            ws.cell(r, 1).border = BORDER
        ws.freeze_panes = "A5"
        ws.page_setup.orientation = "portrait"
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf

    @classmethod
    def read(cls, file):
        workbook = None
        try:
            workbook = load_workbook(file, read_only=True, data_only=False)
            ws = workbook.active
            found = None
            for row in ws.iter_rows(min_row=1, max_row=20, max_col=50):
                for cell in row:
                    if str(cell.value or "").strip().upper() == cls.HEADER:
                        found = (cell.row, cell.column)
                        break
                if found:
                    break
            if not found:
                raise ValueError(
                    f"Could not find the '{cls.HEADER}' header. Please use the provided template."
                )

            header_row, name_column = found
            names, seen, dupes = [], set(), set()
            for row_number, row in enumerate(
                ws.iter_rows(min_row=header_row + 1, min_col=name_column, max_col=name_column),
                start=header_row + 1,
            ):
                if row_number > header_row + 2001:
                    raise ValueError("The class list exceeds the 2,000-student import limit.")
                cell = row[0]
                if cell.data_type == "f":
                    raise ValueError(f"Formula cells are not allowed in the student-name column (row {row_number}).")
                value = cell.value
                if value is None or not str(value).strip():
                    continue
                name = str(value).strip()
                key = " ".join(name.casefold().split())
                if key in seen:
                    dupes.add(name)
                else:
                    seen.add(key)
                    names.append(name)
            if not names:
                raise ValueError("The class list is empty.")
            if dupes:
                raise ValueError("Duplicate names in the file: " + ", ".join(sorted(dupes)))
            return names
        except ValueError:
            raise
        except Exception:
            raise ValueError(
                "The file could not be read. Please upload the .xlsx template."
            ) from None
        finally:
            if workbook is not None:
                workbook.close()


class ExcelExport:
    HEAD_ROW = 7

    @staticmethod
    def build(
        school_name,
        subject_text,
        section_text,
        header,
        rows,
        school_logo=None,
        dept_logo=None,
    ):
        wb = Workbook()
        ws = wb.active
        ws.title = "Grade Sheet"
        _export_top_block(
            ws, len(header), school_name, subject_text, section_text,
            (school_logo, dept_logo),
        )
        h = ExcelExport.HEAD_ROW
        for j, text in enumerate(header, 1):
            _head_cell(ws, h, j, text)
        for i, r in enumerate(rows, h + 1):
            for j, v in enumerate(r, 1):
                c = ws.cell(i, j, v)
                if isinstance(v, str):
                    c.data_type = "s"
                c.border = BORDER
                c.alignment = Alignment(
                    horizontal="left" if j == 1 else "center", vertical="center"
                )
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf


# ---------------------------------------------------------------------------
# Backend operations that validate BEFORE they change anything.
# ---------------------------------------------------------------------------
TABLES = {"class": "classes", "student": "students", "assessment": "assessments"}


def find_record(db, kind, record_id):
    """Return one row, or raise RecordNotFoundError (nothing is changed)."""
    rows = db.rows(f"SELECT * FROM {TABLES[kind]} WHERE id=?", (record_id,))
    if not rows:
        raise RecordNotFoundError(kind, record_id)
    return rows[0]


class ScoreService:
    def __init__(self, db):
        self.db = db

    def record_score(self, assessment_id, student_id, raw):
        assessment = find_record(self.db, "assessment", assessment_id)  # missing record
        find_record(self.db, "student", student_id)                     # missing record
        record = AssessmentRecord(raw, assessment["max_score"])         # invalid value (ValueError)
        self.db.run(                                                    # only reached if valid
            "INSERT INTO scores(assessment_id, student_id, score, excused) VALUES(?,?,?,0) "
            "ON CONFLICT(assessment_id, student_id) DO UPDATE SET score=excluded.score, excused=0",
            (assessment_id, student_id, record.score),
        )
        return record.score


class WeightService:
    def __init__(self, db):
        self.db = db

    def update_term_weights(self, class_id, new_weights):
        row = find_record(self.db, "class", class_id)                   # missing record
        scheme = GradingScheme.from_json(row["scheme"])
        scheme.set_terms(new_weights)                                   # WeightError BEFORE any change
        self.db.run("UPDATE classes SET scheme=? WHERE id=?", (scheme.to_json(), class_id))
        return scheme.terms
