import os
from datetime import date, datetime, time, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from flask import Flask, flash, jsonify, redirect, render_template, request, session, url_for
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import Index, text
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")
db_url = os.environ.get("DATABASE_URL", "sqlite:///medika_plus.db")
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)
app.config["SQLALCHEMY_DATABASE_URI"] = db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("RENDER", "") == "true"
db = SQLAlchemy(app)
MOSCOW = ZoneInfo("Europe/Moscow")
OPEN_HOUR, CLOSE_HOUR = 9, 18

class Doctor(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    specialty = db.Column(db.String(120), nullable=False)
    bio = db.Column(db.Text, nullable=False, default="")
    price = db.Column(db.Integer, nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)

class Appointment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    doctor_id = db.Column(db.Integer, db.ForeignKey("doctor.id"), nullable=False)
    patient_name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(40), nullable=False)
    email = db.Column(db.String(160), nullable=False, default="")
    visit_date = db.Column(db.Date, nullable=False)
    visit_time = db.Column(db.Time, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(MOSCOW).replace(tzinfo=None))
    status = db.Column(db.String(20), nullable=False, default="confirmed")
    doctor = db.relationship("Doctor", backref="appointments")
    __table_args__ = (Index(
        "uq_doctor_slot_confirmed", "doctor_id", "visit_date", "visit_time",
        unique=True,
        postgresql_where=text("status = 'confirmed'"),
        sqlite_where=text("status = 'confirmed'"),
    ),)

class Admin(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)

def local_now():
    return datetime.now(MOSCOW)

def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("admin_id"):
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    return wrapped

def valid_slot(day, slot):
    return day.weekday() < 5 and time(OPEN_HOUR, 0) <= slot < time(CLOSE_HOUR, 0) and slot.minute in (0, 15, 30, 45)

def available_slots(doctor_id, day):
    if day.weekday() >= 5 or day < local_now().date():
        return []
    taken = {a.visit_time.strftime("%H:%M") for a in Appointment.query.filter_by(
        doctor_id=doctor_id, visit_date=day, status="confirmed").all()}
    slots = []
    current = datetime.combine(day, time(OPEN_HOUR, 0))
    end = datetime.combine(day, time(CLOSE_HOUR, 0))
    while current < end:
        if current.strftime("%H:%M") not in taken and (day > local_now().date() or current.time() > local_now().time()):
            slots.append(current.strftime("%H:%M"))
        current += timedelta(minutes=15)
    return slots

@app.get("/")
def index():
    doctors = Doctor.query.filter_by(active=True).order_by(Doctor.id).all()
    return render_template("index.html", doctors=doctors, today=local_now().date().isoformat())

@app.get("/api/doctors/<int:doctor_id>/slots")
def slots_api(doctor_id):
    doctor = db.session.get(Doctor, doctor_id)
    if not doctor or not doctor.active:
        return jsonify({"slots": []}), 404
    try:
        day = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        return jsonify({"slots": []}), 400
    if day < local_now().date() or day.weekday() >= 5:
        return jsonify({"slots": []})
    return jsonify({"slots": available_slots(doctor_id, day)})

@app.post("/book")
def book():
    try:
        doctor_id = int(request.form.get("doctor_id", ""))
        day = date.fromisoformat(request.form.get("visit_date", ""))
        slot = time.fromisoformat(request.form.get("visit_time", ""))
    except (ValueError, TypeError):
        flash("Проверьте выбранные дату и время.", "error")
        return redirect(url_for("index") + "#booking")
    doctor = db.session.get(Doctor, doctor_id)
    name = request.form.get("patient_name", "").strip()
    phone = request.form.get("phone", "").strip()
    email = request.form.get("email", "").strip()
    if not doctor or not doctor.active:
        flash("Выбранный врач сейчас недоступен.", "error")
    elif not name or len(name) > 120 or not phone or len(phone) > 40 or len(email) > 160:
        flash("Укажите корректные контактные данные.", "error")
    elif day < local_now().date() or not valid_slot(day, slot) or (day == local_now().date() and datetime.combine(day, slot) <= local_now().replace(tzinfo=None)):
        flash("Выберите свободное время в будний день с 09:00 до 18:00.", "error")
    else:
        appointment = Appointment(doctor_id=doctor.id, patient_name=name, phone=phone,
                                  email=email, visit_date=day, visit_time=slot)
        try:
            db.session.add(appointment)
            db.session.commit()
            flash(f"Вы записаны к врачу {doctor.name}: {day.strftime('%d.%m.%Y')} в {slot.strftime('%H:%M')}.", "success")
        except Exception:
            db.session.rollback()
            flash("Это время только что заняли. Выберите другой свободный слот.", "error")
    return redirect(url_for("index") + "#booking")

@app.get("/admin/login")
def admin_login():
    return render_template("login.html")

@app.post("/admin/login")
def admin_login_post():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    admin = Admin.query.filter_by(username=username).first()
    if admin and check_password_hash(admin.password_hash, password):
        session.clear()
        session["admin_id"] = admin.id
        return redirect(url_for("admin_dashboard"))
    flash("Неверный логин или пароль.", "error")
    return redirect(url_for("admin_login"))

@app.post("/admin/logout")
@admin_required
def admin_logout():
    session.clear()
    return redirect(url_for("index"))

@app.get("/admin")
@admin_required
def admin_dashboard():
    selected_date = request.args.get("date", local_now().date().isoformat())
    try:
        day = date.fromisoformat(selected_date)
    except ValueError:
        day = local_now().date()
    appointments = Appointment.query.filter_by(visit_date=day).order_by(Appointment.visit_time).all()
    doctors = Doctor.query.order_by(Doctor.id).all()
    return render_template("admin.html", appointments=appointments, doctors=doctors,
                           selected_date=day.isoformat(), today=local_now().date().isoformat())

@app.post("/admin/doctors")
@admin_required
def add_doctor():
    name = request.form.get("name", "").strip()
    specialty = request.form.get("specialty", "").strip()
    bio = request.form.get("bio", "").strip()
    try:
        price = int(request.form.get("price", ""))
    except ValueError:
        price = 0
    if not name or not specialty or not 1000 <= price <= 5000:
        flash("Заполните имя, специализацию и цену от 1 000 до 5 000 ₽.", "error")
    else:
        db.session.add(Doctor(name=name, specialty=specialty, bio=bio, price=price))
        db.session.commit()
        flash("Врач добавлен.", "success")
    return redirect(url_for("admin_dashboard"))

@app.post("/admin/doctors/<int:doctor_id>/toggle")
@admin_required
def toggle_doctor(doctor_id):
    doctor = db.session.get(Doctor, doctor_id)
    if doctor:
        doctor.active = not doctor.active
        db.session.commit()
        flash("Статус врача обновлён.", "success")
    return redirect(url_for("admin_dashboard"))

@app.post("/admin/appointments/<int:appointment_id>/cancel")
@admin_required
def cancel_appointment(appointment_id):
    appointment = db.session.get(Appointment, appointment_id)
    if appointment:
        appointment.status = "cancelled"
        db.session.commit()
        flash("Запись отменена.", "success")
    return redirect(url_for("admin_dashboard") + "?date=" + request.form.get("date", local_now().date().isoformat()))

@app.errorhandler(404)
def not_found(_):
    return render_template("404.html"), 404

def initialize():
    db.create_all()
    if Doctor.query.count() == 0:
        db.session.add_all([
            Doctor(name="Анна Викторовна Соколова", specialty="Терапевт", bio="Врач-терапевт. Профилактика, диагностика и лечение распространённых заболеваний.", price=1800),
            Doctor(name="Дмитрий Сергеевич Орлов", specialty="Кардиолог", bio="Специализируется на диагностике и профилактике заболеваний сердца.", price=3200),
            Doctor(name="Елена Андреевна Миронова", specialty="Невролог", bio="Помогает при головных болях, нарушениях сна и болевых синдромах.", price=2700),
            Doctor(name="Максим Ильич Волков", specialty="Дерматолог", bio="Диагностика и лечение заболеваний кожи.", price=2400),
            Doctor(name="Ольга Павловна Белова", specialty="Эндокринолог", bio="Консультации по вопросам гормонального здоровья и обмена веществ.", price=3500),
            Doctor(name="Ирина Михайловна Лебедева", specialty="Педиатр", bio="Профилактические осмотры и консультации для детей.", price=1500),
        ])
    username = os.environ.get("ADMIN_USERNAME", "admin")
    password = os.environ.get("ADMIN_PASSWORD")
    if password and not Admin.query.filter_by(username=username).first():
        db.session.add(Admin(username=username, password_hash=generate_password_hash(password)))
    db.session.commit()

with app.app_context():
    initialize()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
