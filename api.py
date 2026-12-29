import os
import hmac
import hashlib
import secrets
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import parse_qsl

import psycopg
from psycopg.rows import dict_row

from fastapi import FastAPI, HTTPException, Header, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field


app = FastAPI(title="PetFamily API 2.0")

BASE_DIR = Path(__file__).resolve().parent
HTML_PATH = BASE_DIR / "petfamily.html"

DATABASE_URL = os.getenv("DATABASE_URL")
BOT_TOKEN = os.getenv("BOT_TOKEN")


# =========================
# DATABASE
# =========================

def get_db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")

    return psycopg.connect(
        DATABASE_URL,
        row_factory=dict_row
    )


def create_tables():
    queries = [

        """
        CREATE TABLE IF NOT EXISTS users (
            id BIGSERIAL PRIMARY KEY,
            telegram_id BIGINT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS families (
            id BIGSERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            invite_code TEXT UNIQUE NOT NULL,
            owner_id BIGINT REFERENCES users(id),
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS family_members (
            id BIGSERIAL PRIMARY KEY,
            family_id BIGINT REFERENCES families(id),
            user_id BIGINT UNIQUE REFERENCES users(id),
            role TEXT NOT NULL DEFAULT 'member',
            joined_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS pets (
            id BIGSERIAL PRIMARY KEY,
            family_id BIGINT UNIQUE REFERENCES families(id),
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            breed TEXT DEFAULT '',
            birth_year INTEGER,
            notes TEXT DEFAULT ''
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS tasks (
            id BIGSERIAL PRIMARY KEY,
            family_id BIGINT REFERENCES families(id),
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            responsible TEXT DEFAULT '',
            repeat TEXT DEFAULT 'daily',
            time TEXT DEFAULT '18:00',
            claimed_by BIGINT REFERENCES users(id),
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,

        """
        CREATE TABLE IF NOT EXISTS history (
            id BIGSERIAL PRIMARY KEY,
            family_id BIGINT REFERENCES families(id),
            user_id BIGINT REFERENCES users(id),
            task_id BIGINT,
            action TEXT NOT NULL,
            task_title TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """
    ]

    with get_db() as connection:
        for query in queries:
            connection.execute(query)
        connection.execute("ALTER TABLE pets ADD COLUMN IF NOT EXISTS birth_year INTEGER")
        connection.execute("ALTER TABLE pets ADD COLUMN IF NOT EXISTS notes TEXT DEFAULT ''")
        connection.execute("ALTER TABLE history ADD COLUMN IF NOT EXISTS task_time TEXT")
        connection.execute("ALTER TABLE history ADD COLUMN IF NOT EXISTS task_status TEXT")
        connection.execute("ALTER TABLE history ADD COLUMN IF NOT EXISTS task_created_at TIMESTAMPTZ")
        connection.execute("ALTER TABLE history ADD COLUMN IF NOT EXISTS task_closed_at TIMESTAMPTZ")


@app.on_event("startup")
def startup():
    create_tables()


# =========================
# TELEGRAM AUTH
# =========================

def verify_telegram_data(init_data: str):

    if not BOT_TOKEN:
        raise HTTPException(
            status_code=500,
            detail="BOT_TOKEN is not configured"
        )

    data = dict(parse_qsl(init_data))

    received_hash = data.pop("hash", None)

    if not received_hash:
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram data"
        )

    data_check_string = "\n".join(
        f"{key}={value}"
        for key, value in sorted(data.items())
    )

    secret_key = hmac.new(
        b"WebAppData",
        BOT_TOKEN.encode(),
        hashlib.sha256
    ).digest()

    calculated_hash = hmac.new(
        secret_key,
        data_check_string.encode(),
        hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(
        calculated_hash,
        received_hash
    ):
        raise HTTPException(
            status_code=401,
            detail="Telegram verification failed"
        )

    try:
        auth_date = int(data["auth_date"])
    except (KeyError, ValueError):
        raise HTTPException(
            status_code=401,
            detail="Invalid authentication date"
        )

    now = int(datetime.now(timezone.utc).timestamp())

    if not 0 <= now - auth_date <= 86400:
        raise HTTPException(
            status_code=401,
            detail="Telegram authentication expired"
        )

    import json

    try:
        return json.loads(data["user"])
    except (KeyError, ValueError):
        raise HTTPException(
            status_code=401,
            detail="Telegram user not found"
        )


def get_current_user(
    x_telegram_init_data: str = Header(
        alias="X-Telegram-Init-Data"
    )
):

    telegram_user = verify_telegram_data(
        x_telegram_init_data
    )

    telegram_id = telegram_user["id"]

    name = telegram_user.get(
        "first_name",
        "Пользователь"
    )

    with get_db() as connection:

        user = connection.execute(
            """
            INSERT INTO users (telegram_id, name)
            VALUES (%s, %s)
            ON CONFLICT (telegram_id)
            DO UPDATE SET name = EXCLUDED.name
            RETURNING *
            """,
            (telegram_id, name)
        ).fetchone()

        return user


def get_family(connection, user_id):

    return connection.execute(
        """
        SELECT f.*, fm.role
        FROM families f
        JOIN family_members fm
            ON fm.family_id = f.id
        WHERE fm.user_id = %s
        """,
        (user_id,)
    ).fetchone()


def require_family(connection, user_id):

    family = get_family(connection, user_id)

    if not family:
        raise HTTPException(
            status_code=400,
            detail="Join or create a family first"
        )

    return family


# =========================
# MODELS
# =========================

class FamilyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)


class FamilyRename(BaseModel):
    name: str = Field(min_length=1, max_length=40)


class FamilyJoin(BaseModel):
    invite_code: str = Field(
        min_length=6,
        max_length=20
    )


class PetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    type: str = Field(min_length=1, max_length=40)
    breed: str = Field(default="", max_length=50)
    birth_year: int | None = Field(default=None, ge=1900, le=2100)
    notes: str = Field(default="", max_length=1000)


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    time: str = Field(default="18:00", max_length=5)
    repeat: str = Field(default="daily", pattern="^(daily|once)$")


class TaskUpdate(BaseModel):
    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=80
    )

    time: str | None = Field(
        default=None,
        max_length=5
    )

    status: str | None = None


# =========================
# GENERAL
# =========================

@app.get("/")
def home():
    return {
        "message": "PetFamily API 2.0 is running!"
    }


@app.get("/app")
def open_app():

    if not HTML_PATH.exists():
        raise HTTPException(
            status_code=404,
            detail="petfamily.html not found"
        )

    return FileResponse(HTML_PATH)


@app.get("/api/me")
def get_me(
    user=Depends(get_current_user)
):

    with get_db() as connection:

        family = get_family(
            connection,
            user["id"]
        )

        return {
            "user": user,
            "family": family
        }


# =========================
# FAMILY
# =========================

@app.get("/api/family")
def family_info(
    user=Depends(get_current_user)
):

    with get_db() as connection:

        family = get_family(
            connection,
            user["id"]
        )

        if not family:
            return {
                "family": None,
                "members": []
            }

        members = connection.execute(
            """
            SELECT
                u.id,
                u.name,
                fm.role,
                fm.joined_at
            FROM family_members fm
            JOIN users u ON u.id = fm.user_id
            WHERE fm.family_id = %s
            ORDER BY fm.id
            """,
            (family["id"],)
        ).fetchall()

        return {
            "family": family,
            "members": members
        }


@app.post("/api/family")
def create_family(
    data: FamilyCreate,
    user=Depends(get_current_user)
):

    name = data.name.strip()

    if not name:
        raise HTTPException(
            status_code=400,
            detail="Family name is required"
        )

    with get_db() as connection:

        existing = get_family(
            connection,
            user["id"]
        )

        if existing:
            raise HTTPException(
                status_code=400,
                detail="You already have a family"
            )

        invite_code = secrets.token_hex(4).upper()

        family = connection.execute(
            """
            INSERT INTO families
                (name, invite_code, owner_id)
            VALUES (%s, %s, %s)
            RETURNING *
            """,
            (
                name,
                invite_code,
                user["id"]
            )
        ).fetchone()

        connection.execute(
            """
            INSERT INTO family_members
                (family_id, user_id, role)
            VALUES (%s, %s, 'owner')
            """,
            (
                family["id"],
                user["id"]
            )
        )

        return family


@app.post("/api/family/join")
def join_family(
    data: FamilyJoin,
    user=Depends(get_current_user)
):

    with get_db() as connection:

        existing = get_family(
            connection,
            user["id"]
        )

        if existing:
            raise HTTPException(
                status_code=400,
                detail="You already have a family"
            )

        family = connection.execute(
            """
            SELECT * FROM families
            WHERE invite_code = %s
            """,
            (data.invite_code.strip().upper(),)
        ).fetchone()

        if not family:
            raise HTTPException(
                status_code=404,
                detail="Invalid invite code"
            )

        connection.execute(
            """
            INSERT INTO family_members
                (family_id, user_id, role)
            VALUES (%s, %s, 'member')
            """,
            (
                family["id"],
                user["id"]
            )
        )

        return {
            "message": "Joined successfully",
            "family": family
        }


@app.patch("/api/family")
def rename_family(data: FamilyRename, user=Depends(get_current_user)):
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Family name is required")
    with get_db() as connection:
        family = require_family(connection, user["id"])
        if family["owner_id"] != user["id"]:
            raise HTTPException(status_code=403, detail="Only the owner can rename the family")
        return connection.execute("UPDATE families SET name = %s WHERE id = %s RETURNING *", (name, family["id"])).fetchone()


@app.delete("/api/family")
def remove_family(user=Depends(get_current_user)):
    with get_db() as connection:
        family = require_family(connection, user["id"])
        if family["owner_id"] != user["id"]:
            raise HTTPException(status_code=403, detail="Only the owner can delete the family")
        fid = family["id"]
        for table in ("history", "tasks", "pets", "family_members"):
            connection.execute(f"DELETE FROM {table} WHERE family_id = %s", (fid,))
        connection.execute("DELETE FROM families WHERE id = %s", (fid,))
        return {"message": "Family deleted"}


# =========================
# PET
# =========================

@app.get("/api/pet")
def get_pet(
    user=Depends(get_current_user)
):

    with get_db() as connection:

        family = require_family(
            connection,
            user["id"]
        )

        pet = connection.execute(
            """
            SELECT * FROM pets
            WHERE family_id = %s
            """,
            (family["id"],)
        ).fetchone()

        return pet


@app.post("/api/pet")
def save_pet(
    pet: PetCreate,
    user=Depends(get_current_user)
):

    name = pet.name.strip()
    pet_type = pet.type.strip()

    if not name or not pet_type:
        raise HTTPException(
            status_code=400,
            detail="Pet name and type are required"
        )

    with get_db() as connection:

        family = require_family(
            connection,
            user["id"]
        )

        saved_pet = connection.execute(
            """
            INSERT INTO pets
                (family_id, name, type, breed, birth_year, notes)
            VALUES (%s, %s, %s, %s, %s, %s)

            ON CONFLICT (family_id)
            DO UPDATE SET
                name = EXCLUDED.name,
                type = EXCLUDED.type,
                breed = EXCLUDED.breed,
                birth_year = EXCLUDED.birth_year,
                notes = EXCLUDED.notes

            RETURNING *
            """,
            (
                family["id"],
                name,
                pet_type,
                pet.breed.strip(),
                pet.birth_year,
                pet.notes.strip()
            )
        ).fetchone()

        return saved_pet


# =========================
# TASKS
# =========================

def archive_expired_tasks(connection, family_id):
    # Row locks prevent two simultaneous requests from archiving the same task twice.
    expired = connection.execute("""
        SELECT * FROM tasks
        WHERE family_id = %s AND created_at <= NOW() - INTERVAL '24 hours'
        FOR UPDATE
    """, (family_id,)).fetchall()
    for task in expired:
        connection.execute("""
            INSERT INTO history
                (family_id, user_id, task_id, action, task_title,
                 task_time, task_status, task_created_at, task_closed_at)
            VALUES (%s, NULL, %s, 'archived', %s, %s, %s, %s, NOW())
        """, (family_id, task["id"], task["title"], task["time"],
              task["status"], task["created_at"]))
        if task["repeat"] == "daily":
            connection.execute("""
                UPDATE tasks SET status='pending', claimed_by=NULL,
                    responsible='', created_at=NOW()
                WHERE id=%s
            """, (task["id"],))
        else:
            connection.execute("DELETE FROM tasks WHERE id=%s", (task["id"],))


@app.get("/api/tasks")
def get_tasks(
    user=Depends(get_current_user)
):

    with get_db() as connection:

        family = require_family(
            connection,
            user["id"]
        )

        archive_expired_tasks(connection, family["id"])
        tasks = connection.execute(
            """
            SELECT * FROM tasks
            WHERE family_id = %s
            ORDER BY id DESC
            """,
            (family["id"],)
        ).fetchall()

        return tasks


@app.post("/api/tasks")
def add_task(
    task: TaskCreate,
    user=Depends(get_current_user)
):

    title = task.title.strip()

    if not title:
        raise HTTPException(status_code=400, detail="Task title cannot be empty")
    try:
        datetime.strptime(task.time, "%H:%M")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid time")

    with get_db() as connection:

        family = require_family(
            connection,
            user["id"]
        )

        pet = connection.execute(
            """
            SELECT id FROM pets
            WHERE family_id = %s
            """,
            (family["id"],)
        ).fetchone()

        if not pet:
            raise HTTPException(
                status_code=400,
                detail="Create a pet profile first"
            )

        saved_task = connection.execute(
            """
            INSERT INTO tasks
                (family_id, title, status, time, repeat)
            VALUES (%s, %s, 'pending', %s, %s)
            RETURNING *
            """,
            (
                family["id"],
                title,
                task.time,
                task.repeat
            )
        ).fetchone()

        connection.execute(
            """
            INSERT INTO history
                (family_id, user_id, task_id,
                 action, task_title)
            VALUES (%s, %s, %s, 'created', %s)
            """,
            (
                family["id"],
                user["id"],
                saved_task["id"],
                title
            )
        )

        return saved_task


@app.patch("/api/tasks/{task_id}")
def update_task(
    task_id: int,
    update: TaskUpdate,
    user=Depends(get_current_user)
):

    changes = update.model_dump(
        exclude_unset=True
    )

    if not changes:
        raise HTTPException(
            status_code=400,
            detail="No changes provided"
        )

    if "title" in changes:
        title = (changes["title"] or "").strip()

        if not title:
            raise HTTPException(
                status_code=400,
                detail="Task title cannot be empty"
            )

        changes["title"] = title

    if "status" in changes:

        if changes["status"] not in {
            "pending",
            "claimed",
            "done",
            "need_help"
        }:
            raise HTTPException(
                status_code=400,
                detail="Invalid task status"
            )

    if "time" in changes:

        try:
            datetime.strptime(
                changes["time"],
                "%H:%M"
            )
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=400,
                detail="Invalid time"
            )

    allowed = {
        "title",
        "time",
        "status"
    }

    if not set(changes).issubset(allowed):
        raise HTTPException(
            status_code=400,
            detail="Invalid fields"
        )

    with get_db() as connection:

        family = require_family(
            connection,
            user["id"]
        )

        archive_expired_tasks(connection, family["id"])
        task = connection.execute(
            """
            SELECT * FROM tasks
            WHERE id = %s AND family_id = %s
            FOR UPDATE
            """,
            (
                task_id,
                family["id"]
            )
        ).fetchone()

        if not task:
            raise HTTPException(
                status_code=404,
                detail="Task not found"
            )

        assignments = [
            f"{column} = %s"
            for column in changes
        ]

        values = list(changes.values())

        if "status" in changes:

            status = changes["status"]

            if status == "claimed":

                if task["status"] not in {
                    "pending",
                    "need_help"
                }:
                    raise HTTPException(
                        status_code=409,
                        detail="Task is already claimed or completed"
                    )

                assignments.append(
                    "claimed_by = %s"
                )
                values.append(user["id"])

                assignments.append(
                    "responsible = %s"
                )
                values.append(user["name"])

            elif status in {
                "pending",
                "need_help"
            }:

                assignments.append(
                    "claimed_by = NULL"
                )

                assignments.append(
                    "responsible = ''"
                )

        values.extend([
            task_id,
            family["id"]
        ])

        saved_task = connection.execute(
            f"""
            UPDATE tasks
            SET {", ".join(assignments)}
            WHERE id = %s AND family_id = %s
            RETURNING *
            """,
            values
        ).fetchone()

        if "status" in changes:

            connection.execute(
                """
                INSERT INTO history
                    (family_id, user_id, task_id,
                     action, task_title)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    family["id"],
                    user["id"],
                    task_id,
                    changes["status"],
                    saved_task["title"]
                )
            )

        return saved_task


@app.delete("/api/tasks/{task_id}")
def delete_task(
    task_id: int,
    user=Depends(get_current_user)
):

    with get_db() as connection:

        family = require_family(
            connection,
            user["id"]
        )

        archive_expired_tasks(connection, family["id"])
        task = connection.execute(
            """
            DELETE FROM tasks
            WHERE id = %s AND family_id = %s
            RETURNING *
            """,
            (
                task_id,
                family["id"]
            )
        ).fetchone()

        if not task:
            raise HTTPException(
                status_code=404,
                detail="Task not found"
            )

        connection.execute(
            """
            INSERT INTO history
                (family_id, user_id, task_id,
                 action, task_title)
            VALUES (%s, %s, %s, 'deleted', %s)
            """,
            (
                family["id"],
                user["id"],
                task_id,
                task["title"]
            )
        )

        return {
            "message": "Task deleted!"
        }


# =========================
# HISTORY
# =========================

@app.get("/api/history")
def get_history(
    user=Depends(get_current_user)
):

    with get_db() as connection:

        family = require_family(
            connection,
            user["id"]
        )

        archive_expired_tasks(connection, family["id"])
        history = connection.execute(
            """
            SELECT
                h.id,
                h.action,
                h.task_title,
                h.created_at,
                h.task_time,
                h.task_status,
                h.task_created_at,
                h.task_closed_at,
                u.name AS user_name
            FROM history h
            LEFT JOIN users u ON u.id = h.user_id
            WHERE h.family_id = %s
            ORDER BY h.created_at DESC, h.id DESC
            LIMIT 100
            """,
            (family["id"],)
        ).fetchall()

        return history
