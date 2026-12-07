# Barcode-Based Student Attendance & Course Management System

A production-ready Flask + SQLAlchemy + Tailwind CSS web application for managing courses, batch schedules, student barcode ID cards (Code128), live kiosk attendance scanning (USB barcode gun + webcam/mobile camera), holidays, and formatted Excel (`.xlsx`) / CSV reports.

## Tech Stack
- **Backend:** Python 3.14, Flask, Flask-SQLAlchemy (SQLite by default; switchable to PostgreSQL or MySQL via `DATABASE_URL`)
- **Frontend:** HTML5, Tailwind CSS v4, Vanilla JavaScript
- **Barcode Generation & Scanning:** `JsBarcode` (Code128) + `html5-qrcode` (camera) + global keyboard-wedge listener (USB barcode gun)
- **Exports:** `openpyxl` (`.xlsx` matrix reports) and CSV

## Quick Start

1. **Activate the virtual environment & install dependencies** (already created in `.venv`):
   ```bash
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Run the development server**:
   ```bash
   python run.py        # defaults to port 5050 (avoids macOS AirPlay on 5000)
   # or specify any port:
   python run.py 5004
   ```
   Open **http://127.0.0.1:5050** (or **http://127.0.0.1:5004**) in your browser.
   On first startup, the database (`instance/attendance.db`) is automatically created and seeded with:
   - **Main Admin Login:** `admin` / `admin123` (full access to all data, teacher ID creation/deletion, courses, backups)
   - **Teacher Login:** `teacher1` / `teacher123` (generate student barcode codes, print ID cards, scan/mark attendance, view reports)
   - **2 Courses:** `WEB101` (Full-Stack Web Development), `PY201` (Python & Data Engineering)
   - **3 Batches:** `Morning 10:00 AM`, `Afternoon 02:00 PM`, `Evening 04:00 PM` (15-minute late grace period)
   - **15 Sample Students:** `STU26001` through `STU26015`
   - **Sample Holidays & 12-day historical attendance** (including low-attendance alerts below 75%)

3. **Switching to PostgreSQL or MySQL**:
   Copy `.env.example` to `.env` and set `DATABASE_URL`:
   ```env
   DATABASE_URL=postgresql+psycopg2://user:password@localhost:5432/attendance_db
   # or
   DATABASE_URL=mysql+pymysql://user:password@localhost:3306/attendance_db
   ```

## Running Automated Tests
```bash
.venv/bin/python -m pytest -v
```
