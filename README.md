# WCSC Attendance Manager

A production-ready Flask + SQLAlchemy + Tailwind CSS web application for **World Class Skill Centre (ITI Campus, Jail Road)** to manage courses, batch timings, student barcode ID cards (Code128), high-speed barcode scanning (USB barcode gun + camera), holidays, and Excel (`.xlsx`) / CSV attendance reports.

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
   On first startup, a clean database (`instance/attendance.db`) is created with **no sample data** — only:
   - **Institute Name & Logo:** `WCSC Attendance Manager` with the Sun Foundation / WCSC logo (`app/static/uploads/wcsc_logo.jpg`)
   - **Main Admin Login:** `admin` / `admin123` (create your own courses, batches, trainer IDs, and student barcodes directly inside the app)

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
