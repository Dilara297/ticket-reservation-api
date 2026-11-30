# Bus Ticket Reservation API

A backend API built with Django REST Framework, PostgreSQL, and Redis, designed to prevent race conditions and ensure seat reservation integrity during simultaneous booking requests.

## 🚀 Engineering Challenges Solved

- **Atomic Seat Locking & Race Condition Prevention:** Combined Redis atomic locks (`SET key user_id NX EX 600`) with PostgreSQL row-level **Pessimistic Locking** (`select_for_update()` inside `transaction.atomic()`) so that two users cannot reserve or purchase the same seat simultaneously.
- **Temporary Seat Holding (TTL):** Integrated **Redis** to hold a reserved seat for 10 minutes (600 seconds) tied to the requesting user's ID. If the reservation is not confirmed within 600 seconds, the key expires automatically without requiring background cron jobs.
- **Ownership & Expiration Verification:** Enforced strict ownership checks on the purchase endpoint—expired locks return `400 Bad Request` and attempts to confirm another user's reserved seat return `403 Forbidden`.
- **Secure Authentication & Automated Tests:** Integrated **JWT (SimpleJWT)** authentication and wrote unit tests (`fakeredis` + `APITestCase`) covering double-booking, lock expiration, and unauthorized purchase scenarios.

## 🛠️ Tech Stack

- **Backend:** Python, Django, Django REST Framework
- **Authentication:** SimpleJWT
- **Database:** PostgreSQL 16
- **In-Memory Cache / Lock:** Redis 7
- **Containerization:** Docker & Docker Compose

## ⚙️ Installation & Setup

### 1. Clone the repository

```bash
git clone https://github.com/Dilara297/ticket-reservation-api.git
cd ticket-reservation-api
```

### 2. Create and activate a virtual environment

```bash
python -m venv venv

# Windows (CMD):
venv\Scripts\activate

# Linux / macOS:
source venv/bin/activate

# Windows (Git Bash):
source venv/Scripts/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

Create a `.env` file in the root directory:

```env
SECRET_KEY=your-secret-key
DEBUG=True
DB_NAME=ticket_db
DB_USER=ticket_user
DB_PASSWORD=ticket_password
DB_HOST=localhost
DB_PORT=5432
REDIS_HOST=localhost
REDIS_PORT=6379
```

### 5. Start PostgreSQL and Redis via Docker Compose

```bash
docker compose up -d
```

### 6. Apply database migrations and run tests

```bash
python manage.py migrate
python manage.py test
```

### 7. Run the development server

```bash
python manage.py runserver
```

## 📡 API Endpoints

| Method | Endpoint | Description | Auth Required |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/token/` | Obtain JWT access and refresh tokens | No |
| `POST` | `/api/rezerve/<id>/` | Lock a seat for 10 minutes (Redis atomic TTL) | Yes (JWT) |
| `POST` | `/api/satin-al/<id>/` | Confirm reservation, verify lock owner, finalize ticket | Yes (JWT) |
| `GET` | `/api/biletlerim/` | List all tickets booked by the authenticated user | Yes (JWT) |

## ⚠️ Known Limitations

- **No Payment Gateway Integration:** The `/api/satin-al/<id>/` endpoint simulates seat confirmation and booking completion without third-party payment processing.
- **No Load Testing Benchmarks:** Concurrency safety is enforced at the protocol level via atomic Redis `SET NX` locks and PostgreSQL row-level locks (`select_for_update`), and verified via sequential integration tests (`fakeredis`), rather than multi-worker load testing (e.g., Locust or k6).