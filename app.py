import os
import re
import hmac
import math
import secrets
import sqlite3
import uuid
from datetime import date
from functools import wraps
from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    flash,
    send_file,
    abort,
)
from werkzeug.security import generate_password_hash, check_password_hash
from PIL import Image
from models import (
    TERMS,
    ClassSection,
    GradingScheme,
    WeightError,
    RecordNotFoundError,
    AttendanceRecord,
    AssessmentRecord,
    GradeScale,
    PendingGrade,
    INCRemark,
    assessment_flags,
)
from services import DatabaseManager, ExcelImport, ExcelExport, find_record

BASE = os.path.dirname(os.path.abspath(__file__))
UPLOADS = os.path.join(BASE, "static", "uploads")
os.makedirs(UPLOADS, exist_ok=True)
app = Flask(__name__)
app.secret_key = os.environ.get("CAPMS_SECRET") or secrets.token_hex(32)
app.config.update(
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("CAPMS_COOKIE_SECURE", "").lower() == "true",
)
db = DatabaseManager(os.path.join(BASE, "capms.db"))
CODE_LABELS = [("P", "Present"), ("L", "Late"), ("E", "Excused"), ("A", "Absent")]


@app.context_processor
def inject_csrf_token():
    def csrf_token():
        token = session.get("_csrf_token")
        if token is None:
            token = secrets.token_urlsafe(32)
            session["_csrf_token"] = token
        return token
    return {"csrf_token": csrf_token}


@app.before_request
def protect_post_requests():
    if request.method == "POST":
        expected = session.get("_csrf_token", "")
        supplied = request.form.get("_csrf_token", "")
        if not expected or not supplied or not hmac.compare_digest(expected, supplied):
            abort(400, description="Your form session expired. Please reload and try again.")


def login_required(f):
    @wraps(f)
    def wrap(*a, **k):
        if "pid" not in session:
            return redirect(url_for("login"))
        return f(*a, **k)

    return wrap


def load_class(cid):
    r = db.rows("SELECT * FROM classes WHERE id=? AND prof_id=?", (cid, session["pid"]))
    if not r:
        abort(404)
    r = r[0]
    c = ClassSection(
        r["id"],
        r["name"],
        r["type"],
        GradingScheme.from_json(r["scheme"]),
        r["max_absences"],
    )
    # Classes Made Before Subject and Section Existed Only Have a Combined Name.
    c.subject, c.section = (r.get("subject") or r["name"]), (r.get("section") or "")
    return c, r


def students_of(cid):
    return db.rows("SELECT * FROM students WHERE class_id=? ORDER BY name", (cid,))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        r = db.rows(
            "SELECT * FROM professors WHERE username=?",
            (request.form.get("username", "").strip().lower(),),
        )
        password = request.form.get("password", "")
        if r and check_password_hash(r[0]["password_hash"], password):
            session.clear()
            session.update(pid=r[0]["id"], pname=r[0]["username"])
            return redirect(url_for("dashboard"))
        flash("Invalid email or password.", "danger")
    return render_template("login.html")


@app.route("/register", methods=["POST"])
def register():
    u, p = request.form.get("username", "").strip().lower(), request.form.get("password", "")
    confirm = request.form.get("confirm")
    error = None
    if (not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", u)
            or len(u) > 254 or len(p) < 10 or len(p) > 256):
        error = "Enter a valid email and a password between 10 and 256 characters."
    elif confirm != p:
        error = "The two passwords do not match."
    elif db.rows("SELECT 1 FROM professors WHERE username=?", (u,)):
        error = "That email is already registered."
    if error:
        flash(error, "danger")
        # Show The Form Again on The Create Account Tab And Keep The Email That Was Typed
        return render_template("login.html", tab="register", email=u), 400
    try:
        db.run(
            "INSERT INTO professors(username, password_hash) VALUES(?,?)",
            (u, generate_password_hash(p)),
        )
    except sqlite3.IntegrityError:
        flash("That email is already registered.", "danger")
        return render_template("login.html", tab="register", email=u), 400
    flash("Account created. You can log in now.", "success")
    return redirect(url_for("login"))



@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    # SIR FOR DESIGN LANG PO ITO HEHE.
    if request.method == "POST":
        flash("This feature is still under development and isn't available yet.", "info")
        return redirect(url_for("forgot"))
    return render_template("forgot.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.template_filter("comp_label")
def comp_label(name):
    """Show the lab component as 'Laboratory' on screen (stored as 'Lab')."""
    return {"Lab": "Laboratory"}.get(name, name)


@app.route("/")
@login_required
def dashboard():
    classes = db.rows(
        "SELECT c.*, (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id) AS n "
        "FROM classes c WHERE c.prof_id=?",
        (session["pid"],),
    )
    return render_template("dashboard.html", classes=classes)


@app.route("/classes", methods=["POST"])
@login_required
def create_class():
    subject = request.form.get("subject", "").strip()
    section = request.form.get("section", "").strip()
    ctype = request.form.get("type", "")
    if (not subject or len(subject) > 120 or not section or len(section) > 60
            or ctype not in ("lecture", "lecture_lab")):
        flash("Enter a subject (up to 120 characters) and section (up to 60 characters), and choose a class type.", "danger")
        return redirect(url_for("dashboard"))
    duplicate = db.rows(
        "SELECT 1 FROM classes WHERE prof_id=? AND lower(subject)=lower(?) AND lower(section)=lower(?)",
        (session["pid"], subject, section),
    )
    if duplicate:
        flash("That subject and section already exist in your classes.", "danger")
        return redirect(url_for("dashboard"))
    cid = db.run(
        "INSERT INTO classes(prof_id, name, type, scheme, subject, section) VALUES(?,?,?,?,?,?)",
        (
            session["pid"],
            f"{subject} - {section}",
            ctype,
            GradingScheme.default(ctype).to_json(),
            subject,
            section,
        ),
    )
    return redirect(url_for("setup", cid=cid))


@app.route("/template")
@login_required
def template():
    return send_file(
        ExcelImport.template(), as_attachment=True, download_name="PFET.xlsx"
    )


@app.route("/class/<int:cid>/setup")
@login_required
def setup(cid):
    c, row = load_class(cid)
    return render_template(
        "setup.html",
        c=c,
        sc=c.scheme,
        terms=TERMS,
        students=students_of(cid),
        school_name=row.get("school_name") or "",
    )


@app.route("/class/<int:cid>/import", methods=["POST"])
@login_required
def import_roster(cid):
    load_class(cid)
    try:
        names = ExcelImport.read(request.files["file"])
    except (ValueError, KeyError) as e:
        flash(str(e), "danger")
        return redirect(url_for("setup", cid=cid))
    have = {" ".join(s["name"].casefold().split()) for s in students_of(cid)}
    new = []
    for name in names:
        key = " ".join(name.casefold().split())
        if key not in have:
            new.append(name)
            have.add(key)
    db.run_many(
        "INSERT INTO students(class_id, name) VALUES(?,?)",
        [(cid, name) for name in new],
    )
    flash(
        f"Imported {len(new)} student(s); skipped {len(names) - len(new)} already in the class.",
        "success",
    )
    return redirect(url_for("setup", cid=cid))


def parse_cats(text):
    out = {}
    for line in text.splitlines():
        if line.strip():
            name, sep, weight = line.partition(":")
            name = name.strip()
            if not sep or not name:
                raise ValueError("Each category needs a name and weight, e.g. Quizzes: 30")
            normalized = " ".join(name.casefold().split())
            if any(" ".join(existing.casefold().split()) == normalized for existing in out):
                raise ValueError(f"Duplicate category name: {name}")
            try:
                out[name] = float(weight.strip())
            except ValueError:
                raise ValueError(f"Invalid weight for category {name}.") from None
    return out


@app.route("/class/<int:cid>/weights", methods=["POST"])
@login_required
def save_weights(cid):
    c, _ = load_class(cid)
    try:
        new = GradingScheme.default(c.class_type)
        new.set_terms({t: float(request.form[f"term_{t}"]) for t in TERMS})
        comps = list(c.scheme.components)
        new.set_components({k: float(request.form[f"comp_{k}"]) for k in comps})
        for k in comps:
            new.set_categories(k, parse_cats(request.form[f"cats_{k}"]))
        absences = max(0, int(request.form["max_absences"]))
    except WeightError as e:
        flash(str(e), "danger")
    except (ValueError, KeyError):
        flash("Use valid numbers for all weights and the absence limit (for example: Quizzes: 30).", "danger")
    else:
        db.run(
            "UPDATE classes SET scheme=?, max_absences=? WHERE id=?",
            (new.to_json(), absences, cid),
        )
        flash("Grading weights saved.", "success")
    return redirect(url_for("setup", cid=cid))


@app.route("/class/<int:cid>/logos", methods=["POST"])
@login_required
def save_logos(cid):
    _, row = load_class(cid)
    if "school_name" in request.form:
        name = request.form["school_name"].strip()[:160]
        db.run("UPDATE classes SET school_name=? WHERE id=?", (name, cid))
        flash("School name saved.", "success")

    for key, col in (("school", "school_logo"), ("dept", "dept_logo")):
        uploaded = request.files.get(key)
        if not uploaded or not uploaded.filename:
            continue
        ext = os.path.splitext(uploaded.filename)[1].lower()
        if ext not in (".png", ".jpg", ".jpeg"):
            flash("Logos must be PNG or JPG files.", "danger")
            continue
        filename = f"{cid}_{key}_{uuid.uuid4().hex}{ext}"
        destination = os.path.join(UPLOADS, filename)
        try:
            uploaded.stream.seek(0)
            with Image.open(uploaded.stream) as image:
                if image.format not in ("PNG", "JPEG") or image.width > 5000 or image.height > 5000:
                    raise ValueError
                image.verify()
            uploaded.stream.seek(0)
            uploaded.save(destination)
        except Exception:
            if os.path.exists(destination):
                os.remove(destination)
            flash("The uploaded logo is not a valid PNG or JPG image.", "danger")
            continue
        db.run(f"UPDATE classes SET {col}=? WHERE id=?", (filename, cid))
        old_name = row.get(col)
        if old_name and old_name != filename:
            old_path = os.path.join(UPLOADS, os.path.basename(old_name))
            if os.path.isfile(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass
        flash(f"{key.title()} logo saved.", "success")
    return redirect(url_for("setup", cid=cid))


@app.route("/class/<int:cid>/attendance", methods=["GET", "POST"])
@login_required
def attendance(cid):
    c, _ = load_class(cid)
    studs = students_of(cid)
    if request.method == "POST":
        day = request.form.get("date", "")
        try:
            day = date.fromisoformat(day).isoformat()
            recs = [
                (
                    s["id"],
                    AttendanceRecord(request.form.get(f"code_{s['id']}", "P"), day),
                )
                for s in studs
            ]
        except ValueError as e:
            flash(str(e), "danger")
            return redirect(url_for("attendance", cid=cid, date=day))
        db.run_many(
            "INSERT INTO attendance(student_id, day, code) VALUES(?,?,?) "
            "ON CONFLICT(student_id, day) DO UPDATE SET code=excluded.code",
            [(sid, record.day, record.code) for sid, record in recs],
        )
        flash(f"Attendance saved for {day}.", "success")
        return redirect(url_for("attendance", cid=cid, date=day))
    day = request.args.get("date") or date.today().isoformat()
    try:
        day = date.fromisoformat(day).isoformat()
    except ValueError:
        abort(400, description="Invalid attendance date.")
    cur = {
        r["student_id"]: r["code"]
        for r in db.rows(
            "SELECT at.* FROM attendance at JOIN students st ON st.id=at.student_id "
            "WHERE at.day=? AND st.class_id=?",
            (day, cid),
        )
    }
    return render_template(
        "attendance.html", c=c, students=studs, day=day, cur=cur, codes=CODE_LABELS
    )


@app.route("/class/<int:cid>/scores")
@login_required
def scores(cid):
    c, _ = load_class(cid)
    items = db.rows("SELECT * FROM assessments WHERE class_id=? ORDER BY id", (cid,))
    cur = next((a for a in items if str(a["id"]) == request.args.get("a")), None)
    vals = {}
    if cur:
        for r in db.rows("SELECT * FROM scores WHERE assessment_id=?", (cur["id"],)):
            vals[r["student_id"]] = "E" if r["excused"] else f"{r['score']:g}"
    targets = [(k, cat) for k in c.scheme.components for cat in c.scheme.categories(k)]
    return render_template(
        "scores.html",
        c=c,
        items=items,
        cur=cur,
        vals=vals,
        targets=targets,
        terms=TERMS,
        students=students_of(cid),
    )


@app.route("/class/<int:cid>/assessments", methods=["POST"])
@login_required
def add_assessment(cid):
    c, _ = load_class(cid)
    comp, sep, cat = request.form.get("target", "").partition("|")
    name = request.form.get("name", "").strip()
    term = request.form.get("term", "")
    try:
        mx = float(request.form.get("max_score", ""))
        valid_categories = c.scheme.categories(comp) if comp in c.scheme.components else {}
        if (
            not math.isfinite(mx) or mx <= 0
            or not sep or comp not in c.scheme.components
            or cat not in valid_categories
            or term not in TERMS
            or not name or len(name) > 120
        ):
            raise ValueError
    except ValueError:
        flash("Enter a maximum score above 0 and a valid category and term.", "danger")
        return redirect(url_for("scores", cid=cid))
    duplicate = db.rows(
        "SELECT 1 FROM assessments WHERE class_id=? AND component=? AND term=? AND category=? AND lower(name)=lower(?)",
        (cid, comp, term, cat, name),
    )
    if duplicate:
        flash("An assessment with this name already exists in that category and term.", "danger")
        return redirect(url_for("scores", cid=cid))
    aid = db.run(
        "INSERT INTO assessments(class_id, component, term, category, name, max_score) VALUES(?,?,?,?,?,?)",
        (cid, comp, term, cat, name, mx),
    )
    return redirect(url_for("scores", cid=cid, a=aid))


@app.route("/class/<int:cid>/scores/<int:a>", methods=["POST"])
@login_required
def save_scores(cid, a):
    plan, problems = [], []
    try:
        load_class(cid)                                    # 404 if not the professor's class
        item = find_record(db, "assessment", a)            # RecordNotFoundError if missing
        if item["class_id"] != cid:
            raise RecordNotFoundError("assessment", a)
        for s in students_of(cid):                         # validate EVERYTHING first
            raw = request.form.get(f"s_{s['id']}", "").strip()
            try:
                if raw == "":
                    plan.append((s["id"], None, 0))
                elif raw.upper() == "E":
                    plan.append((s["id"], None, 1))
                else:
                    plan.append((s["id"], AssessmentRecord(float(raw), item["max_score"]).score, 0))
            except ValueError as e:
                problems.append(f"{s['name']}: {e}")
        if problems:
            raise ValueError(" ".join(problems[:3]))
    except RecordNotFoundError as e:
        flash(str(e), "danger")
        return redirect(url_for("dashboard"))              # safe recovery: back to a page that exists
    except ValueError as e:
        flash("Nothing was saved. " + str(e), "danger")    # old scores stay exactly as they were
    else:                                                  # runs only when nothing above failed
        deletes = [(a, sid) for sid, score, exc in plan if score is None and not exc]
        updates = [(a, sid, score, exc) for sid, score, exc in plan if score is not None or exc]
        operations = []
        if deletes:
            operations.append(("DELETE FROM scores WHERE assessment_id=? AND student_id=?", deletes))
        if updates:
            operations.append((
                "INSERT INTO scores(assessment_id, student_id, score, excused) VALUES(?,?,?,?) "
                "ON CONFLICT(assessment_id, student_id) DO UPDATE SET score=excluded.score, excused=excluded.excused",
                updates,
            ))
        if operations:
            db.run_batch(operations)
        flash("Scores saved.", "success")
    finally:                                               # always runs, success or failure
        app.logger.info("save_scores attempted: class=%s assessment=%s", cid, a)
    return redirect(url_for("scores", cid=cid, a=a))


def missing_flags(cid):
    rows = db.rows(
        """SELECT st.id AS sid, a.id AS aid, a.term AS term,
                  sc.score AS score, sc.excused AS excused
        FROM students st JOIN assessments a ON a.class_id = st.class_id
        LEFT JOIN scores sc ON sc.assessment_id = a.id AND sc.student_id = st.id
        WHERE st.class_id = ?""",
        (cid,),
    )
    return assessment_flags(rows)


def auto_final(final, remark, flag):
    """Automatically Determine The Final Grade When no Manual Remark Is Set."""

    if remark in ("INC", "FDA") or final.status == "FDA" or not flag:
        return final

    if flag["blank"]:
        return INCRemark()

    if flag["excused"]:
        return PendingGrade()

    return final


def compute(c):
    sc = db.score_rows(c.id)
    ab = db.absences(c.id)
    rm = db.remarks(c.id)
    flags = missing_flags(c.id)

    out = []

    for s in students_of(c.id):
        rows = sc.get(s["id"], [])
        student_flags = flags.get(s["id"], {})

        out.append(
            dict(
                id=s["id"],
                name=s["name"],
                remark=rm.get(s["id"], ""),

                terms=[
                    INCRemark()
                    if t in student_flags.get("inc_terms", ())
                    else PendingGrade()
                    if t in student_flags.get("pending_terms", ())
                    else c.term_result(t, rows)
                    for t in TERMS
                ],

                final=auto_final(
                    c.final_result(
                        rows,
                        ab.get(s["id"], 0),
                        rm.get(s["id"]),
                    ),
                    rm.get(s["id"]),
                    student_flags,
                ),
            )
        )

    return out


@app.template_global("grade_parts")
def grade_parts(g):
    """Precent And Equivalent For A Numeric Grade (None For INC, FDA Or Pending)."""
    if g.status == "Numeric":
        return {"pct": f"{g.percent:.2f}", "eq": GradeScale.equivalent(g.percent)}
    return None


@app.template_global("outcome")
def outcome(g):
    """PASSED or Failed For a Numeric Grade; INC, FDA, or PENDING otherwise."""
    p = grade_parts(g)
    if p:
        return "FAILED" if p["eq"] == "5.00" else "PASSED"
    return g.status.upper()


def summarize(rows):
    """Numbers For The Summary Cards on The Results Page."""
    nums = [r["final"].percent for r in rows if r["final"].status == "Numeric"]
    avg = sum(nums) / len(nums) if nums else None
    return dict(
        total=len(rows),
        passing=sum(1 for p in nums if GradeScale.equivalent(p) != "5.00"),
        inc=sum(1 for r in rows if r["final"].status == "INC"),
        fda=sum(1 for r in rows if r["final"].status == "FDA"),
        avg_pct=None if avg is None else f"{avg:.2f}",
        avg_eq=None if avg is None else GradeScale.equivalent(avg),
    )


@app.route("/class/<int:cid>/results")
@login_required
def results(cid):
    c, _ = load_class(cid)
    rows = compute(c)
    return render_template(
        "results.html", c=c, rows=rows, stats=summarize(rows), terms=TERMS
    )


@app.route("/class/<int:cid>/remark", methods=["POST"])
@login_required
def set_remark(cid):
    load_class(cid)
    try:
        sid = int(request.form.get("student", ""))
    except ValueError:
        abort(400)
    remark = request.form.get("remark", "")
    if remark not in ("", "INC", "FDA"):
        abort(400)
    if not db.rows("SELECT 1 FROM students WHERE id=? AND class_id=?", (sid, cid)):
        abort(404)
    if remark in ("INC", "FDA"):
        db.run(
            "INSERT OR REPLACE INTO remarks(student_id, remark) VALUES(?,?)",
            (sid, remark),
        )
    else:
        db.run("DELETE FROM remarks WHERE student_id=?", (sid,))
    return redirect(url_for("results", cid=cid))


def term_cell(g):
    """Term: Column The Equivalent (e.g., 1.50), or a Blank Line if not Graded Yet"""
    p = grade_parts(g)
    return p["eq"] if p else "–"


def final_cell(g):
    """Final Column: The Culculated Equivalent, or INC, FDA, PENDING"""
    p = grade_parts(g)
    return p["eq"] if p else g.status.upper()


@app.route("/class/<int:cid>/export")
@login_required
def export(cid):
    c, row = load_class(cid)
    data = [
        [
            r["name"],
            *[term_cell(g) for g in r["terms"]],
            final_cell(r["final"]),
            outcome(r["final"]),  # PASSED / FAILED / INC / FDA / PENDING
        ]
        for r in compute(c)
    ]

    def logo(col):
        p = os.path.join(UPLOADS, os.path.basename(row[col])) if row[col] else None
        return p if p and os.path.exists(p) else None

    header = ["STUDENT NAME", *[t.upper() for t in TERMS], "FINAL", "STATUS"]
    buf = ExcelExport.build(
        row.get("school_name") or "",
        f"SUBJECT: {c.subject}",
        f"SECTION: {c.section}",
        header,
        data,
        school_logo=logo("school_logo"),
        dept_logo=logo("dept_logo"),
    )
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"{c.name} Grades.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


if __name__ == "__main__":
    app.run(debug=True)
