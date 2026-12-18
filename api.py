from pathlib import Path
import sqlite3

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field


app = FastAPI(title="PetFamily API")

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "petfamily.db"
HTML_PATH = BASE_DIR / "petfamily.html"


def get_db():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def create_tables():
    connection = get_db()

    connection.execute("""
        CREATE TABLE IF NOT EXISTS pets (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            breed TEXT DEFAULT ''
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            responsible TEXT DEFAULT '',
            repeat TEXT NOT NULL DEFAULT 'daily',
            time TEXT NOT NULL DEFAULT '18:00'
        )
    """)

    columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(tasks)").fetchall()
    }
    if "time" not in columns:
        connection.execute(
            "ALTER TABLE tasks ADD COLUMN time TEXT NOT NULL DEFAULT '18:00'"
        )

    connection.execute(
        "UPDATE tasks SET status = 'pending' WHERE status = 'not_done'"
    )

    connection.commit()
    connection.close()


class PetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    type: str = Field(min_length=1, max_length=40)
    breed: str = Field(default="", max_length=50)


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    time: str = Field(default="18:00", max_length=5)


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    time: str | None = Field(default=None, max_length=5)
    status: str | None = None


@app.get("/")
def home():
    return {"message": "PetFamily API is running!"}


@app.get("/app")
def open_app():
    if not HTML_PATH.exists():
        raise HTTPException(status_code=404, detail="petfamily.html not found")
    return FileResponse(HTML_PATH)


@app.get("/api/pet")
def get_pet():
    connection = get_db()
    pet = connection.execute(
        "SELECT * FROM pets WHERE id = 1"
    ).fetchone()
    connection.close()
    return dict(pet) if pet else None


@app.post("/api/pet")
def save_pet(pet: PetCreate):
    name = pet.name.strip()
    pet_type = pet.type.strip()
    if not name or not pet_type:
        raise HTTPException(status_code=400, detail="Pet name and type are required")

    connection = get_db()
    connection.execute("""
        INSERT INTO pets (id, name, type, breed)
        VALUES (1, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            type = excluded.type,
            breed = excluded.breed
    """, (name, pet_type, pet.breed.strip()))
    connection.commit()

    saved_pet = connection.execute(
        "SELECT * FROM pets WHERE id = 1"
    ).fetchone()
    connection.close()
    return dict(saved_pet)


@app.get("/api/tasks")
def get_tasks():
    connection = get_db()
    tasks = connection.execute(
        "SELECT * FROM tasks ORDER BY id DESC"
    ).fetchall()
    connection.close()
    return [dict(task) for task in tasks]


@app.post("/api/tasks")
def add_task(task: TaskCreate):
    title = task.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Task title cannot be empty")

    connection = get_db()
    pet = connection.execute(
        "SELECT id FROM pets WHERE id = 1"
    ).fetchone()
    if not pet:
        connection.close()
        raise HTTPException(status_code=400, detail="Create a pet profile first")

    cursor = connection.execute(
        "INSERT INTO tasks (title, status, time) VALUES (?, 'pending', ?)",
        (title, task.time)
    )
    connection.commit()

    saved_task = connection.execute(
        "SELECT * FROM tasks WHERE id = ?", (cursor.lastrowid,)
    ).fetchone()
    connection.close()
    return dict(saved_task)


@app.patch("/api/tasks/{task_id}")
def update_task(task_id: int, update: TaskUpdate):
    changes = update.dict(exclude_unset=True)

    if not changes:
        raise HTTPException(status_code=400, detail="No changes provided")

    if "title" in changes:
        title = (changes["title"] or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="Task title cannot be empty")
        changes["title"] = title

    if "status" in changes and changes["status"] not in {"pending", "claimed", "done"}:
        raise HTTPException(status_code=400, detail="Invalid task status")

    if "time" in changes:
        time_value = changes["time"] or ""
        if len(time_value) != 5 or time_value[2] != ":":
            raise HTTPException(status_code=400, detail="Time must use HH:MM format")
        changes["time"] = time_value

    allowed_columns = {"title", "time", "status"}
    if not set(changes).issubset(allowed_columns):
        raise HTTPException(status_code=400, detail="Invalid fields")

    assignments = ", ".join(f"{column} = ?" for column in changes)
    values = list(changes.values()) + [task_id]

    connection = get_db()
    cursor = connection.execute(
        f"UPDATE tasks SET {assignments} WHERE id = ?",
        values
    )
    connection.commit()

    if cursor.rowcount == 0:
        connection.close()
        raise HTTPException(status_code=404, detail="Task not found")

    task = connection.execute(
        "SELECT * FROM tasks WHERE id = ?", (task_id,)
    ).fetchone()
    connection.close()
    return dict(task)


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: int):
    connection = get_db()
    cursor = connection.execute(
        "DELETE FROM tasks WHERE id = ?", (task_id,)
    )
    connection.commit()
    deleted = cursor.rowcount
    connection.close()

    if deleted == 0:
        raise HTTPException(status_code=404, detail="Task not found")

    return {"message": "Task deleted!"}


create_tables()
