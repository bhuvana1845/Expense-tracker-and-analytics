import csv, io, os
from datetime import date
from functools import wraps

import mysql.connector
from flask import (Flask, Response, flash, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-me-in-production")


def db():
    return mysql.connector.connect(
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", 3306)),
        user=os.environ.get("DB_USER", "root"),
        password=os.environ.get("DB_PASSWORD", ""),
        database=os.environ.get("DB_NAME", "expense_tracker"),
    )


def query(sql, params=(), one=False, commit=False):
    conn = db()
    cur = conn.cursor(dictionary=True)
    cur.execute(sql, params)
    if commit:
        conn.commit()
        result = cur.lastrowid
    else:
        result = cur.fetchone() if one else cur.fetchall()
    cur.close()
    conn.close()
    return result


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return f(*a, **kw)
    return wrapper


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name, email = request.form["name"].strip(), request.form["email"].strip().lower()
        if query("SELECT id FROM users WHERE email=%s", (email,), one=True):
            flash("Email already registered.")
        else:
            query("INSERT INTO users (name,email,password_hash) VALUES (%s,%s,%s)",
                  (name, email, generate_password_hash(request.form["password"])), commit=True)
            flash("Account created. Please log in.")
            return redirect(url_for("login"))
    return render_template("auth.html", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = query("SELECT * FROM users WHERE email=%s",
                     (request.form["email"].strip().lower(),), one=True)
        if user and check_password_hash(user["password_hash"], request.form["password"]):
            session["user_id"], session["name"] = user["id"], user["name"]
            return redirect(url_for("dashboard"))
        flash("Invalid email or password.")
    return render_template("auth.html", mode="login")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def dashboard():
    uid = session["user_id"]
    month = request.args.get("month", date.today().strftime("%Y-%m"))

    by_category = query(
        """SELECT c.name, SUM(t.amount) AS total FROM transactions t
           JOIN categories c ON c.id=t.category_id
           WHERE t.user_id=%s AND c.type='expense' AND DATE_FORMAT(t.date,'%%Y-%%m')=%s
           GROUP BY c.name ORDER BY total DESC""", (uid, month))

    trend = query(
        """SELECT DATE_FORMAT(t.date,'%%Y-%%m') AS m,
                  SUM(CASE WHEN c.type='income'  THEN t.amount ELSE 0 END) AS income,
                  SUM(CASE WHEN c.type='expense' THEN t.amount ELSE 0 END) AS expense
           FROM transactions t JOIN categories c ON c.id=t.category_id
           WHERE t.user_id=%s GROUP BY m ORDER BY m""", (uid,))

    budgets = query(
        """SELECT c.name, b.limit_amount,
                  COALESCE((SELECT SUM(t.amount) FROM transactions t
                            WHERE t.user_id=b.user_id AND t.category_id=b.category_id
                              AND DATE_FORMAT(t.date,'%%Y-%%m')=b.month),0) AS spent
           FROM budgets b JOIN categories c ON c.id=b.category_id
           WHERE b.user_id=%s AND b.month=%s""", (uid, month))
    for b in budgets:
        b["pct"] = round(float(b["spent"]) / float(b["limit_amount"]) * 100, 1)

    totals = query(
        """SELECT COALESCE(SUM(CASE WHEN c.type='income' THEN t.amount END),0) AS income,
                  COALESCE(SUM(CASE WHEN c.type='expense' THEN t.amount END),0) AS expense
           FROM transactions t JOIN categories c ON c.id=t.category_id
           WHERE t.user_id=%s AND DATE_FORMAT(t.date,'%%Y-%%m')=%s""", (uid, month), one=True)

    recent = query(
        """SELECT t.id, t.date, c.name AS category, c.type, t.amount, t.payment_mode, t.note
           FROM transactions t JOIN categories c ON c.id=t.category_id
           WHERE t.user_id=%s ORDER BY t.date DESC, t.id DESC LIMIT 15""", (uid,))

    return render_template(
        "dashboard.html", month=month, totals=totals, budgets=budgets, recent=recent,
        categories=query("SELECT * FROM categories ORDER BY type, name"),
        cat_labels=[r["name"] for r in by_category],
        cat_values=[float(r["total"]) for r in by_category],
        trend_labels=[r["m"] for r in trend],
        trend_income=[float(r["income"]) for r in trend],
        trend_expense=[float(r["expense"]) for r in trend])


@app.route("/add", methods=["POST"])
@login_required
def add():
    f = request.form
    query("""INSERT INTO transactions (user_id,category_id,amount,date,payment_mode,note)
             VALUES (%s,%s,%s,%s,%s,%s)""",
          (session["user_id"], f["category_id"], f["amount"], f["date"],
           f.get("payment_mode", "UPI"), f.get("note", "")), commit=True)
    return redirect(url_for("dashboard"))


@app.route("/delete/<int:tid>", methods=["POST"])
@login_required
def delete(tid):
    query("DELETE FROM transactions WHERE id=%s AND user_id=%s", (tid, session["user_id"]), commit=True)
    return redirect(url_for("dashboard"))


@app.route("/budget", methods=["POST"])
@login_required
def set_budget():
    f = request.form
    query("""INSERT INTO budgets (user_id,category_id,month,limit_amount) VALUES (%s,%s,%s,%s)
             ON DUPLICATE KEY UPDATE limit_amount=VALUES(limit_amount)""",
          (session["user_id"], f["category_id"], f["month"], f["limit_amount"]), commit=True)
    return redirect(url_for("dashboard", month=f["month"]))


@app.route("/export")
@login_required
def export():
    rows = query(
        """SELECT t.date, c.name AS category, c.type, t.amount, t.payment_mode, t.note
           FROM transactions t JOIN categories c ON c.id=t.category_id
           WHERE t.user_id=%s ORDER BY t.date""", (session["user_id"],))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "category", "type", "amount", "payment_mode", "note"])
    for r in rows:
        w.writerow([r["date"], r["category"], r["type"], r["amount"], r["payment_mode"], r["note"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=transactions.csv"})


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
