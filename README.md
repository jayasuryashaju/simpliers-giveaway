# Simpliers Clone

A full-stack giveaway management platform built with a **Django REST Framework** backend and a **React + Vite** frontend.

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [Architecture](#architecture)
3. [Prerequisites](#prerequisites)
4. [Project Structure](#project-structure)
5. [Backend Setup (Django)](#backend-setup-django)
6. [Frontend Setup (React--Vite)](#frontend-setup-react--vite)
7. [Running the Application](#running-the-application)
8. [API Endpoints Reference](#api-endpoints-reference)
9. [Admin Panel](#admin-panel)
10. [Troubleshooting](#troubleshooting)
11. [Tech Stack Summary](#tech-stack-summary)

---

## Project Overview

Simpliers Clone lets you:

- **Create and manage giveaways** with configurable rules (number of winners, substitutes, drawing mode).
- **Run cryptographic draws** to fairly and transparently select winners.
- **Verify certificates** via a unique certificate code.
- **Companion tools**: Random number generator, dice roller, coin flipper, and social caption generator.
- **Admin panel**: Preset winners for Excel-based draws with token-protected authentication.
- **Excel winner picker**: Upload `.xlsx` / `.xls` participant sheets and draw winners instantly.

---

## Architecture

```
simpliers-clone/
├── backend/     # Django 5.2 + Django REST Framework (Python)
└── frontend/    # React 19 + Vite 8 (JavaScript)
```

The frontend dev server proxies all `/api/*` requests to the Django backend at `http://127.0.0.1:8000`, so no manual CORS configuration is needed during development.

---

## Prerequisites

Make sure the following are installed on your Mac **before** you start.

### 1. Python 3.11+

macOS ships with Python 3, but install the latest stable version via [Homebrew](https://brew.sh):

```bash
# Install Homebrew (if you do not have it)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Install Python
brew install python@3.12

# Verify
python3 --version   # should print Python 3.12.x
```

### 2. Node.js 18+

```bash
brew install node

# Verify
node --version    # should print v18.x.x or higher
npm --version     # should print 9.x.x or higher
```

### 3. Git (optional, already bundled with Xcode tools)

```bash
git --version
```

---

## Project Structure

```
simpliers-clone/
|
|-- README.md                    <- You are here
|
|-- backend/
|   |-- manage.py
|   |-- requirements.txt         <- Python dependencies
|   |-- db.sqlite3               <- SQLite database (auto-created on first run)
|   |-- winners_store.json       <- Preset winners storage
|   |-- giveaways/               <- Main Django app
|   |   |-- models.py
|   |   |-- views.py
|   |   |-- serializers.py
|   |   |-- urls.py
|   |   `-- migrations/
|   `-- simpliers_backend/       <- Django project settings
|       |-- settings.py
|       |-- urls.py
|       `-- wsgi.py
|
`-- frontend/
    |-- package.json
    |-- requirements.txt         <- Node.js dependency reference
    |-- vite.config.js
    |-- index.html
    |-- src/                     <- React source code
    `-- public/                  <- Static assets & pre-built HTML pages
```

---

## Backend Setup (Django)

> All commands below are run from your Terminal inside the `backend/` folder.

### Step 1 — Navigate to the backend directory

```bash
cd path/to/simpliers-clone/backend
```

### Step 2 — Create a Python virtual environment

```bash
python3 -m venv venv
```

### Step 3 — Activate the virtual environment

```bash
source venv/bin/activate
```

You should now see `(venv)` at the start of your terminal prompt.

### Step 4 — Install Python dependencies

```bash
pip install -r requirements.txt
```

### Step 5 — Apply database migrations

```bash
python manage.py migrate
```

This creates the `db.sqlite3` SQLite database and sets up all required tables.

### Step 6 — (Optional) Create a Django superuser

```bash
python manage.py createsuperuser
```

Follow the prompts. This is only needed if you want access to the Django Admin at `/django-admin/`.

### Step 7 — Start the backend server

```bash
python manage.py runserver
```

The backend will be available at **http://127.0.0.1:8000**

> **Keep this terminal window open.** The backend must be running before you start the frontend.

---

## Frontend Setup (React + Vite)

> Open a **new** Terminal tab/window for this section.

### Step 1 — Navigate to the frontend directory

```bash
cd path/to/simpliers-clone/frontend
```

### Step 2 — Install Node.js dependencies

```bash
npm install
```

### Step 3 — Start the development server

```bash
npm run dev
```

The frontend will be available at **http://127.0.0.1:5173**

---

## Running the Application

Once both servers are running, open your browser and visit:

| Page                   | URL                                             |
|------------------------|-------------------------------------------------|
| Main homepage clone    | http://127.0.0.1:5173/en                        |
| Instagram Giveaway     | http://127.0.0.1:5173/en/giveaway/instagram     |
| Admin Panel            | http://127.0.0.1:5173/admin                     |
| Backend API (browsable)| http://127.0.0.1:8000/api/                      |
| Django Admin           | http://127.0.0.1:8000/django-admin/             |

> **Note:** Always start the **backend first**, then the **frontend**.

---

## API Endpoints Reference

All API endpoints are prefixed with `/api/`.

### Giveaways

| Method   | Endpoint                                    | Description                              |
|----------|---------------------------------------------|------------------------------------------|
| `GET`    | `/api/giveaways/`                           | List all giveaways (paginated)           |
| `POST`   | `/api/giveaways/`                           | Create a new giveaway                    |
| `GET`    | `/api/giveaways/<id>/`                      | Get giveaway details                     |
| `GET`    | `/api/giveaways/<id>/entries/`              | List entries for a giveaway              |
| `POST`   | `/api/giveaways/<id>/draw/`                 | Execute a cryptographic draw             |
| `GET`    | `/api/giveaways/verify/<certificate_code>/` | Verify a giveaway certificate            |

### Tools

| Method | Endpoint                          | Description                                      |
|--------|-----------------------------------|--------------------------------------------------|
| `POST` | `/api/tools/random-number/`       | Generate cryptographically secure random numbers |
| `POST` | `/api/tools/roll-dice/`           | Roll virtual dice                                |
| `POST` | `/api/tools/flip-coin/`           | Flip virtual coins                               |
| `POST` | `/api/tools/caption-generator/`   | Generate social media giveaway captions          |
| `POST` | `/api/tools/excel-winner/`        | Pick winners from an Excel file upload           |

### Admin

| Method   | Endpoint               | Description                  |
|----------|------------------------|------------------------------|
| `POST`   | `/api/admin/login/`    | Login with admin credentials |
| `GET`    | `/api/admin/winners/`  | List preset winners          |
| `POST`   | `/api/admin/winners/`  | Add a preset winner          |
| `DELETE` | `/api/admin/winners/`  | Remove a preset winner       |

---

## Admin Panel

The admin panel is accessible at **http://127.0.0.1:5173/admin**

Default credentials:

| Field    | Value            |
|----------|------------------|
| Username | `admin`          |
| Password | `simpliers2024`  |

> **Security notice:** These are hardcoded development credentials. Do not expose this application to the public internet without changing them in `backend/giveaways/views.py`.

---

## Troubleshooting

### `command not found: python`

On macOS, use `python3` instead of `python`:

```bash
python3 manage.py runserver
```

### `ModuleNotFoundError` on backend start

Make sure your virtual environment is activated:

```bash
source venv/bin/activate   # inside the backend/ directory
```

Then re-install dependencies:

```bash
pip install -r requirements.txt
```

### Port already in use

If port `8000` or `5173` is already in use, start the servers on different ports:

```bash
# Backend on a different port
python manage.py runserver 8001

# Frontend — edit the port in vite.config.js, then:
npm run dev
```

### Frontend shows a blank page or network errors

- Confirm the backend is running at `http://127.0.0.1:8000`.
- Check the browser console (Right-click -> Inspect -> Console) for error messages.
- Make sure both servers are running simultaneously.

### `npm install` fails

Try clearing the npm cache and reinstalling:

```bash
npm cache clean --force
rm -rf node_modules package-lock.json
npm install
```

---

## Tech Stack Summary

| Layer             | Technology                | Version       |
|-------------------|---------------------------|---------------|
| Backend framework | Django                    | 5.2.8         |
| REST API          | Django REST Framework     | 3.16.0        |
| CORS              | django-cors-headers       | 4.7.0         |
| Excel parsing     | openpyxl + xlrd           | 3.1.5 / 2.0.1 |
| Database          | SQLite                    | (bundled)     |
| Frontend framework| React                     | 19.x          |
| Build tool        | Vite                      | 8.x           |
| Icons             | lucide-react              | 1.16.x        |
| Animations        | canvas-confetti           | 1.9.x         |
| Linter            | oxlint                    | 1.81.x        |
