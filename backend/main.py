
from fastapi import FastAPI, HTTPException, Depends, Header, Query
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from pathlib import Path
from datetime import datetime
from typing import Optional, Any
import sqlite3
import hashlib
import secrets
import json
import os
import re
import urllib.request
import urllib.parse

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR)))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.getenv("DATABASE_PATH", str(DATA_DIR / "gestao_casa.db")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
FRONTEND_DIR = BASE_DIR / "frontend"

app = FastAPI(title="Casa Control API", version="1.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def current_month_ref() -> str:
    return datetime.now().strftime("%Y-%m")


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def row_to_dict(row):
    return dict(row) if row else None


def hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        120000
    ).hex()


def column_exists(conn, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(row["name"] == column for row in rows)


def init_db():
    with connect() as conn:
        cur = conn.cursor()

        cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            user_id INTEGER PRIMARY KEY,
            month_limit REAL DEFAULT 3000
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            month_ref TEXT DEFAULT '',
            name TEXT NOT NULL,
            value REAL DEFAULT 0,
            due TEXT DEFAULT '',
            paid INTEGER DEFAULT 0,
            fixed INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS shopping (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            qty TEXT NOT NULL,
            value REAL DEFAULT 0,
            status TEXT DEFAULT 'stock',
            created_at TEXT NOT NULL,
            consumed_at TEXT DEFAULT ''
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS previous_stock (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            qty TEXT NOT NULL,
            value REAL DEFAULT 0,
            saved_at TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS wishlist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            value REAL DEFAULT 0,
            link TEXT DEFAULT '',
            status TEXT DEFAULT 'wishlist',
            created_at TEXT NOT NULL,
            bought_at TEXT DEFAULT ''
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS bill_month_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            month_ref TEXT NOT NULL,
            title TEXT NOT NULL,
            total REAL DEFAULT 0,
            paid_total REAL DEFAULT 0,
            remaining_total REAL DEFAULT 0,
            bill_count INTEGER DEFAULT 0,
            paid_count INTEGER DEFAULT 0,
            payload TEXT NOT NULL,
            closed_at TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS incomes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            month_ref TEXT NOT NULL,
            source TEXT NOT NULL,
            value REAL DEFAULT 0,
            received INTEGER DEFAULT 0,
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS meal_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            plan_date TEXT NOT NULL,
            title TEXT NOT NULL,
            ingredients TEXT NOT NULL,
            instructions TEXT NOT NULL,
            source TEXT DEFAULT 'local',
            created_at TEXT NOT NULL
        )
        """)

        # Migração para bancos antigos já existentes.
        if not column_exists(conn, "bills", "month_ref"):
            cur.execute("ALTER TABLE bills ADD COLUMN month_ref TEXT DEFAULT ''")

        cur.execute(
            "UPDATE bills SET month_ref = ? WHERE month_ref IS NULL OR month_ref = ''",
            (current_month_ref(),)
        )

        conn.commit()


@app.on_event("startup")
def startup():
    init_db()


class AuthPayload(BaseModel):
    username: str
    password: str


class BillIn(BaseModel):
    name: str
    value: float = 0
    due: str = ""
    month_ref: str = ""


class BillPatch(BaseModel):
    name: Optional[str] = None
    value: Optional[float] = None
    due: Optional[str] = None
    paid: Optional[bool] = None
    month_ref: Optional[str] = None


class ShoppingIn(BaseModel):
    name: str
    qty: str
    value: float = 0


class ShoppingPatch(BaseModel):
    name: Optional[str] = None
    qty: Optional[str] = None
    value: Optional[float] = None


class WishIn(BaseModel):
    name: str
    value: float = 0
    link: str = ""


class SettingsPatch(BaseModel):
    month_limit: float


class CloseMonthPayload(BaseModel):
    month_ref: str


class IncomeIn(BaseModel):
    month_ref: str = ""
    source: str
    value: float = 0
    received: bool = False
    note: str = ""


class IncomePatch(BaseModel):
    month_ref: Optional[str] = None
    source: Optional[str] = None
    value: Optional[float] = None
    received: Optional[bool] = None
    note: Optional[str] = None


def get_current_user(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Token ausente.")

    token = authorization.replace("Bearer ", "").strip()

    with connect() as conn:
        row = conn.execute("""
            SELECT users.id, users.username, users.created_at
            FROM sessions
            JOIN users ON users.id = sessions.user_id
            WHERE sessions.token = ?
        """, (token,)).fetchone()

    if not row:
        raise HTTPException(status_code=401, detail="Token inválido.")

    return dict(row)


def create_default_data(user_id: int):
    fixed = ["Água", "Luz", "Net (Internet)", "Aluguel", "Emprestado"]
    month = current_month_ref()

    with connect() as conn:
        conn.execute(
            "INSERT INTO settings (user_id, month_limit) VALUES (?, ?)",
            (user_id, 3000)
        )

        for name in fixed:
            conn.execute("""
                INSERT INTO bills (user_id, month_ref, name, value, due, paid, fixed, created_at)
                VALUES (?, ?, ?, 0, '', 0, 1, ?)
            """, (user_id, month, name, now()))

        conn.commit()


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(48)

    with connect() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)",
            (token, user_id, now())
        )
        conn.commit()

    return token


@app.post("/api/auth/register")
def register(payload: AuthPayload):
    username = payload.username.strip().lower()

    if len(username) < 3:
        raise HTTPException(status_code=400, detail="Usuário muito curto.")

    if len(payload.password) < 4:
        raise HTTPException(status_code=400, detail="Senha muito curta.")

    salt = secrets.token_hex(16)
    password_hash = hash_password(payload.password, salt)

    try:
        with connect() as conn:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO users (username, password_hash, salt, created_at)
                VALUES (?, ?, ?, ?)
            """, (username, password_hash, salt, now()))
            user_id = cur.lastrowid
            conn.commit()

        create_default_data(user_id)
        token = create_session(user_id)

        return {"token": token, "user": {"id": user_id, "username": username}}

    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="Esse usuário já existe.")


@app.post("/api/auth/login")
def login(payload: AuthPayload):
    username = payload.username.strip().lower()

    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    if not row:
        raise HTTPException(status_code=401, detail="Usuário ou senha inválidos.")

    if hash_password(payload.password, row["salt"]) != row["password_hash"]:
        raise HTTPException(status_code=401, detail="Usuário ou senha inválidos.")

    token = create_session(row["id"])

    return {"token": token, "user": {"id": row["id"], "username": row["username"]}}


@app.get("/api/me")
def me(user=Depends(get_current_user)):
    return user


@app.get("/api/settings")
def get_settings(user=Depends(get_current_user)):
    with connect() as conn:
        row = conn.execute("SELECT * FROM settings WHERE user_id = ?", (user["id"],)).fetchone()

    return row_to_dict(row)


@app.patch("/api/settings")
def patch_settings(payload: SettingsPatch, user=Depends(get_current_user)):
    with connect() as conn:
        conn.execute(
            "UPDATE settings SET month_limit = ? WHERE user_id = ?",
            (payload.month_limit, user["id"])
        )
        conn.commit()

    return {"ok": True}


@app.get("/api/bills")
def list_bills(month_ref: str = Query(default=""), user=Depends(get_current_user)):
    if not month_ref:
        month_ref = current_month_ref()

    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM bills
            WHERE user_id = ? AND month_ref = ?
            ORDER BY fixed DESC, id ASC
        """, (user["id"], month_ref)).fetchall()

    return [dict(row) for row in rows]


@app.post("/api/bills")
def create_bill(payload: BillIn, user=Depends(get_current_user)):
    month_ref = payload.month_ref or current_month_ref()

    with connect() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO bills (user_id, month_ref, name, value, due, paid, fixed, created_at)
            VALUES (?, ?, ?, ?, ?, 0, 0, ?)
        """, (user["id"], month_ref, payload.name, payload.value, payload.due, now()))
        conn.commit()

        row = conn.execute(
            "SELECT * FROM bills WHERE id = ? AND user_id = ?",
            (cur.lastrowid, user["id"])
        ).fetchone()

    return row_to_dict(row)


@app.patch("/api/bills/{bill_id}")
def update_bill(bill_id: int, payload: BillPatch, user=Depends(get_current_user)):
    fields = []
    values: list[Any] = []

    if payload.name is not None:
        fields.append("name = ?")
        values.append(payload.name)

    if payload.value is not None:
        fields.append("value = ?")
        values.append(payload.value)

    if payload.due is not None:
        fields.append("due = ?")
        values.append(payload.due)

    if payload.paid is not None:
        fields.append("paid = ?")
        values.append(1 if payload.paid else 0)

    if payload.month_ref is not None:
        fields.append("month_ref = ?")
        values.append(payload.month_ref)

    if not fields:
        return {"ok": True}

    values.extend([bill_id, user["id"]])

    with connect() as conn:
        conn.execute(
            f"UPDATE bills SET {', '.join(fields)} WHERE id = ? AND user_id = ?",
            values
        )
        conn.commit()

    return {"ok": True}


@app.delete("/api/bills/{bill_id}")
def delete_bill(bill_id: int, user=Depends(get_current_user)):
    with connect() as conn:
        conn.execute("DELETE FROM bills WHERE id = ? AND user_id = ?", (bill_id, user["id"]))
        conn.commit()

    return {"ok": True}


@app.get("/api/bills/summary")
def bills_summary(month_ref: str = Query(default=""), user=Depends(get_current_user)):
    if not month_ref:
        month_ref = current_month_ref()

    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM bills
            WHERE user_id = ? AND month_ref = ?
        """, (user["id"], month_ref)).fetchall()

    total = sum(float(row["value"] or 0) for row in rows)
    paid_total = sum(float(row["value"] or 0) for row in rows if row["paid"])
    remaining_total = total - paid_total
    paid_count = len([row for row in rows if row["paid"]])

    return {
        "month_ref": month_ref,
        "total": total,
        "paid_total": paid_total,
        "remaining_total": remaining_total,
        "bill_count": len(rows),
        "paid_count": paid_count
    }


@app.post("/api/bills/close-month")
def close_bills_month(payload: CloseMonthPayload, user=Depends(get_current_user)):
    month_ref = payload.month_ref or current_month_ref()

    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM bills
            WHERE user_id = ? AND month_ref = ?
            ORDER BY fixed DESC, id ASC
        """, (user["id"], month_ref)).fetchall()

        if not rows:
            raise HTTPException(status_code=400, detail="Não existem contas nesse mês para memorizar.")

        bills = [dict(row) for row in rows]
        total = sum(float(row["value"] or 0) for row in bills)
        paid_total = sum(float(row["value"] or 0) for row in bills if row["paid"])
        remaining_total = total - paid_total
        paid_count = len([row for row in bills if row["paid"]])

        title = f"Contas de {month_ref}"

        conn.execute("""
            INSERT INTO bill_month_snapshots (
                user_id, month_ref, title, total, paid_total, remaining_total,
                bill_count, paid_count, payload, closed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user["id"], month_ref, title, total, paid_total, remaining_total,
            len(bills), paid_count, json.dumps(bills, ensure_ascii=False), now()
        ))

        conn.commit()

    return {
        "ok": True,
        "message": "Mês memorizado com sucesso.",
        "month_ref": month_ref,
        "total": total,
        "paid_total": paid_total,
        "remaining_total": remaining_total,
        "bill_count": len(bills),
        "paid_count": paid_count
    }


@app.get("/api/bills/history")
def bills_history(user=Depends(get_current_user)):
    with connect() as conn:
        rows = conn.execute("""
            SELECT id, month_ref, title, total, paid_total, remaining_total,
                   bill_count, paid_count, closed_at
            FROM bill_month_snapshots
            WHERE user_id = ?
            ORDER BY closed_at DESC, id DESC
        """, (user["id"],)).fetchall()

    return [dict(row) for row in rows]


@app.get("/api/bills/history/{snapshot_id}")
def bills_history_detail(snapshot_id: int, user=Depends(get_current_user)):
    with connect() as conn:
        row = conn.execute("""
            SELECT *
            FROM bill_month_snapshots
            WHERE id = ? AND user_id = ?
        """, (snapshot_id, user["id"])).fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Histórico não encontrado.")

    data = dict(row)
    data["bills"] = json.loads(data["payload"])
    data.pop("payload", None)

    return data


@app.get("/api/shopping")
def list_shopping(status: str = "stock", user=Depends(get_current_user)):
    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM shopping
            WHERE user_id = ? AND status = ?
            ORDER BY id DESC
        """, (user["id"], status)).fetchall()

    return [dict(row) for row in rows]


@app.post("/api/shopping")
def create_shopping(payload: ShoppingIn, user=Depends(get_current_user)):
    with connect() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO shopping (user_id, name, qty, value, status, created_at, consumed_at)
            VALUES (?, ?, ?, ?, 'stock', ?, '')
        """, (user["id"], payload.name, payload.qty, payload.value, now()))
        conn.commit()

        row = conn.execute(
            "SELECT * FROM shopping WHERE id = ? AND user_id = ?",
            (cur.lastrowid, user["id"])
        ).fetchone()

    return row_to_dict(row)


@app.patch("/api/shopping/{item_id}")
def update_shopping(item_id: int, payload: ShoppingPatch, user=Depends(get_current_user)):
    fields = []
    values: list[Any] = []

    if payload.name is not None:
        fields.append("name = ?")
        values.append(payload.name)

    if payload.qty is not None:
        fields.append("qty = ?")
        values.append(payload.qty)

    if payload.value is not None:
        fields.append("value = ?")
        values.append(payload.value)

    if not fields:
        return {"ok": True}

    values.extend([item_id, user["id"]])

    with connect() as conn:
        conn.execute(
            f"UPDATE shopping SET {', '.join(fields)} WHERE id = ? AND user_id = ?",
            values
        )
        conn.commit()

    return {"ok": True}


@app.delete("/api/shopping/{item_id}")
def delete_shopping(item_id: int, user=Depends(get_current_user)):
    with connect() as conn:
        conn.execute("DELETE FROM shopping WHERE id = ? AND user_id = ?", (item_id, user["id"]))
        conn.commit()

    return {"ok": True}


@app.post("/api/shopping/{item_id}/consume")
def consume_item(item_id: int, user=Depends(get_current_user)):
    with connect() as conn:
        conn.execute("""
            UPDATE shopping
            SET status = 'consumed', consumed_at = ?
            WHERE id = ? AND user_id = ?
        """, (now(), item_id, user["id"]))
        conn.commit()

    return {"ok": True}


@app.post("/api/shopping/{item_id}/restore")
def restore_item(item_id: int, user=Depends(get_current_user)):
    with connect() as conn:
        conn.execute("""
            UPDATE shopping
            SET status = 'stock', consumed_at = ''
            WHERE id = ? AND user_id = ?
        """, (item_id, user["id"]))
        conn.commit()

    return {"ok": True}


@app.post("/api/shopping/save-month-base")
def save_month_base(user=Depends(get_current_user)):
    with connect() as conn:
        rows = conn.execute("""
            SELECT name, qty, value FROM shopping
            WHERE user_id = ?
        """, (user["id"],)).fetchall()

        conn.execute("DELETE FROM previous_stock WHERE user_id = ?", (user["id"],))

        for row in rows:
            conn.execute("""
                INSERT INTO previous_stock (user_id, name, qty, value, saved_at)
                VALUES (?, ?, ?, ?, ?)
            """, (user["id"], row["name"], row["qty"], row["value"], now()))

        conn.commit()

    return {"ok": True, "items_saved": len(rows)}


@app.get("/api/shopping/suggestions")
def shopping_suggestions(user=Depends(get_current_user)):
    with connect() as conn:
        previous = conn.execute(
            "SELECT * FROM previous_stock WHERE user_id = ?",
            (user["id"],)
        ).fetchall()

        stock = conn.execute("""
            SELECT * FROM shopping
            WHERE user_id = ? AND status = 'stock'
        """, (user["id"],)).fetchall()

        consumed = conn.execute("""
            SELECT * FROM shopping
            WHERE user_id = ? AND status = 'consumed'
        """, (user["id"],)).fetchall()

    stock_names = {row["name"].strip().lower() for row in stock}
    consumed_names = {row["name"].strip().lower() for row in consumed}

    suggestions = []
    added = set()

    def add(name: str, reason: str):
        key = name.strip().lower()
        if key and key not in added:
            added.add(key)
            suggestions.append({"name": name, "reason": reason})

    for row in previous:
        key = row["name"].strip().lower()

        if key in consumed_names:
            add(row["name"], "Foi consumido durante o mês.")
        elif key not in stock_names:
            add(row["name"], "Existia no mês anterior e está faltando no estoque atual.")

    for row in consumed:
        add(row["name"], "Marcado como gasto/consumido neste mês.")

    return suggestions




# ---------------- CÉREBRO LOCAL / CARDÁPIO IA ----------------

LOCAL_PRICE_TABLE = {
    "arroz": 29.90,
    "feijao": 9.90,
    "feijão": 9.90,
    "acucar": 5.99,
    "açúcar": 5.99,
    "cafe": 18.90,
    "café": 18.90,
    "oleo": 7.99,
    "óleo": 7.99,
    "macarrao": 4.99,
    "macarrão": 4.99,
    "leite": 5.49,
    "farinha": 6.49,
    "farofa": 10.00,
    "sal": 3.49,
    "manteiga": 12.90,
    "margarina": 8.90,
    "frango": 19.90,
    "carne": 39.90,
    "bife": 39.90,
    "ovo": 18.90,
    "ovos": 18.90,
    "batata": 6.99,
    "cebola": 5.99,
    "tomate": 8.99,
    "banana": 6.99,
    "suco": 10.00,
    "suco laranja": 10.00,
    "papel higienico": 22.90,
    "papel higiênico": 22.90,
    "detergente": 2.99,
    "sabao em po": 18.90,
    "sabão em pó": 18.90,
    "amaciante": 12.90,
    "desinfetante": 7.90,
    "agua sanitaria": 5.99,
    "água sanitária": 5.99,
}

def today_ref() -> str:
    return datetime.now().strftime("%Y-%m-%d")

def normalize_text(value: str) -> str:
    return value.strip().lower()

def local_price_fallback(query: str):
    q = normalize_text(query)

    for key, price in LOCAL_PRICE_TABLE.items():
        if key in q or q in key:
            return {
                "query": query,
                "suggested_price": float(price),
                "min_price": round(float(price) * 0.85, 2),
                "max_price": round(float(price) * 1.25, 2),
                "source": "Tabela local inteligente",
                "products": [
                    {"title": f"{query} - estimativa local", "price": float(price), "link": ""}
                ],
                "offline": True
            }

    return {
        "query": query,
        "suggested_price": 10.00,
        "min_price": 7.00,
        "max_price": 15.00,
        "source": "Estimativa local genérica",
        "products": [
            {"title": f"{query} - estimativa genérica", "price": 10.00, "link": ""}
        ],
        "offline": True
    }

def ollama_is_online() -> bool:
    try:
        req = urllib.request.Request(os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/tags")
        with urllib.request.urlopen(req, timeout=3) as response:
            return response.status == 200
    except Exception:
        return False

def ollama_request(prompt: str, model: str = "gemma2:2b") -> str:
    payload = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": 0.35,
            "num_predict": 700
        }
    }).encode("utf-8")

    req = urllib.request.Request(
        os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    with urllib.request.urlopen(req, timeout=90) as response:
        data = json.loads(response.read().decode("utf-8"))
        return data.get("response", "").strip()

def parse_stock_items(rows) -> list[str]:
    items = []
    for row in rows:
        name = str(row["name"] or "").strip()
        qty = str(row["qty"] or "").strip()
        if name:
            items.append(f"{name} ({qty})" if qty else name)
    return items

def deterministic_recipes_from_stock(items: list[str]) -> list[dict]:
    clean = [item.split("(")[0].strip().lower() for item in items]
    joined = " ".join(clean)
    recipes = []

    def has(*names):
        return any(name in joined for name in names)

    def add(title, ingredients, instructions):
        recipes.append({
            "title": title,
            "ingredients": ingredients,
            "instructions": instructions,
            "source": "local"
        })

    if has("arroz") and has("feij"):
        add(
            "Arroz com feijão reforçado",
            "Arroz, feijão, alho/cebola se tiver, óleo e sal.",
            "Faça ou aqueça o arroz e o feijão. Refogue alho ou cebola se tiver e sirva com ovo, carne ou farofa se estiverem no estoque."
        )

    if has("ovo", "ovos"):
        add(
            "Omelete rápida",
            "Ovos, sal, cebola/tomate se tiver e um fio de óleo.",
            "Bata os ovos com sal, misture os itens picados que tiver e leve à frigideira até firmar."
        )

    if has("carne", "bife"):
        add(
            "Carne acebolada com acompanhamento",
            "Carne ou bife, cebola se tiver, arroz, feijão ou farofa.",
            "Doure a carne na panela, tempere e sirva com arroz, feijão ou farofa conforme o estoque."
        )

    if has("farofa"):
        add(
            "Prato feito com farofa",
            "Farofa, arroz/feijão se tiver e uma proteína como ovo ou carne.",
            "Monte um prato simples usando a farofa como acompanhamento. Combine com arroz, feijão e ovo/carne se disponíveis."
        )

    if has("macarrao", "macarrão"):
        add(
            "Macarrão simples de despensa",
            "Macarrão, sal, óleo ou manteiga e temperos disponíveis.",
            "Cozinhe o macarrão, escorra e misture com óleo, manteiga ou molho disponível."
        )

    if has("suco"):
        add(
            "Acompanhamento com suco",
            "Suco e o prato principal do dia.",
            "Prepare o suco para acompanhar a refeição principal, priorizando os alimentos que vencem primeiro."
        )

    while len(recipes) < 4:
        base_names = ", ".join(items[:8]) if items else "itens básicos do armazém"
        idx = len(recipes) + 1
        add(
            f"Receita econômica {idx}",
            base_names,
            "Escolha uma base como arroz, feijão, ovo, carne, macarrão ou farofa. Cozinhe/refogue e tempere de forma simples."
        )

    return recipes[:4]

def parse_ollama_recipes(text: str) -> list[dict]:
    recipes = []
    blocks = re.split(r"\n\s*\n", text.strip())

    for block in blocks:
        title = ""
        ingredients = ""
        instructions = ""

        for line in block.splitlines():
            stripped = line.strip().lstrip("-*0123456789. ")
            lower = stripped.lower()

            if lower.startswith("receita:"):
                title = stripped.split(":", 1)[1].strip()
            elif lower.startswith("ingredientes:"):
                ingredients = stripped.split(":", 1)[1].strip()
            elif lower.startswith("preparo:"):
                instructions = stripped.split(":", 1)[1].strip()

        if title and ingredients and instructions:
            recipes.append({
                "title": title,
                "ingredients": ingredients,
                "instructions": instructions,
                "source": "ollama"
            })

    return recipes[:4]

def generate_recipes_with_brain(items: list[str]) -> list[dict]:
    if not items:
        return [{
            "title": "Armazém vazio",
            "ingredients": "Nenhum item encontrado no estoque atual.",
            "instructions": "Adicione alimentos na área Compras para o Cérebro gerar receitas reais do dia.",
            "source": "local"
        }]

    if ollama_is_online():
        prompt = f"""
Você é um assistente culinário residencial.
Gere 4 receitas simples, econômicas e realistas usando principalmente os itens do estoque abaixo.

Estoque atual:
{json.dumps(items, ensure_ascii=False, indent=2)}

Regras:
- Responda em português do Brasil.
- Não invente ingredientes caros.
- Pode citar temperos básicos como sal, alho, cebola e óleo como opcionais.
- Receitas curtas e fáceis.
- Use exatamente este formato, repetido 4 vezes:

Receita: nome da receita
Ingredientes: lista curta
Preparo: modo de preparo curto
"""
        try:
            answer = ollama_request(prompt)
            parsed = parse_ollama_recipes(answer)
            if parsed:
                return parsed
        except Exception:
            pass

    return deterministic_recipes_from_stock(items)

def save_meal_plan(user_id: int, plan_date: str, recipes: list[dict]):
    with connect() as conn:
        conn.execute(
            "DELETE FROM meal_plans WHERE user_id = ? AND plan_date = ?",
            (user_id, plan_date)
        )

        for recipe in recipes:
            conn.execute("""
                INSERT INTO meal_plans (
                    user_id, plan_date, title, ingredients,
                    instructions, source, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                user_id,
                plan_date,
                recipe["title"],
                recipe["ingredients"],
                recipe["instructions"],
                recipe.get("source", "local"),
                now()
            ))

        conn.commit()

def load_meal_plan(user_id: int, plan_date: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM meal_plans
            WHERE user_id = ? AND plan_date = ?
            ORDER BY id ASC
        """, (user_id, plan_date)).fetchall()

    return [dict(row) for row in rows]

def deterministic_house_advice(data: dict) -> str:
    income = float(data.get("income_total") or 0)
    debt = float(data.get("debt_total") or 0)
    net = float(data.get("net_after_all") or 0)
    remaining = float(data.get("debt_remaining_total") or 0)

    lines = []
    lines.append("🧠 Cérebro local ativo.")
    lines.append(f"Receita bruta prevista: R$ {income:.2f}.")
    lines.append(f"Dívidas do mês: R$ {debt:.2f}.")
    lines.append(f"Falta pagar: R$ {remaining:.2f}.")
    lines.append(f"Sobra prevista pagando tudo: R$ {net:.2f}.")

    if income <= 0:
        lines.append("Cadastre suas receitas primeiro: pagamento, adiantamento, VR, VT e extras.")
    elif net < 0:
        lines.append("Alerta: suas dívidas estão maiores que sua receita. Priorize aluguel, luz, água e alimentação.")
    elif net < income * 0.15:
        lines.append("A sobra está apertada. Evite compras não essenciais até fechar as contas principais.")
    else:
        lines.append("Situação positiva. Separe uma parte da sobra para reserva e outra para melhorias da casa.")

    return "\n".join(lines)


@app.get("/api/shopping/summary")
def shopping_summary(user=Depends(get_current_user)):
    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM shopping
            WHERE user_id = ?
        """, (user["id"],)).fetchall()

    total_all = sum(float(row["value"] or 0) for row in rows)
    total_stock = sum(float(row["value"] or 0) for row in rows if row["status"] == "stock")
    total_consumed = sum(float(row["value"] or 0) for row in rows if row["status"] == "consumed")

    return {
        "total_all": total_all,
        "total_stock": total_stock,
        "total_consumed": total_consumed,
        "stock_count": len([row for row in rows if row["status"] == "stock"]),
        "consumed_count": len([row for row in rows if row["status"] == "consumed"]),
        "item_count": len(rows)
    }


@app.get("/api/shopping/price-suggest")
def shopping_price_suggest(name: str, user=Depends(get_current_user)):
    query = name.strip()

    if len(query) < 2:
        raise HTTPException(status_code=400, detail="Digite o nome do produto.")

    url = "https://api.mercadolibre.com/sites/MLB/search?q=" + urllib.parse.quote(query) + "&limit=10"

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CasaControl/1.0"})

        with urllib.request.urlopen(req, timeout=8) as response:
            data = json.loads(response.read().decode("utf-8"))

        results = data.get("results", [])
        prices = []
        products = []

        for item in results:
            price = item.get("price")
            title = item.get("title", "")
            link = item.get("permalink", "")

            if isinstance(price, (int, float)) and price > 0:
                prices.append(float(price))
                products.append({"title": title, "price": float(price), "link": link})

        if prices:
            sample = sorted(prices)[:5]
            average = sum(sample) / len(sample)

            return {
                "query": query,
                "suggested_price": round(average, 2),
                "min_price": round(min(sample), 2),
                "max_price": round(max(sample), 2),
                "source": "Mercado Livre",
                "products": products[:5],
                "offline": False
            }

        return local_price_fallback(query)

    except Exception:
        return local_price_fallback(query)

@app.get("/api/wishlist")
def list_wishlist(status: str = "wishlist", user=Depends(get_current_user)):
    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM wishlist
            WHERE user_id = ? AND status = ?
            ORDER BY id DESC
        """, (user["id"], status)).fetchall()

    return [dict(row) for row in rows]


@app.post("/api/wishlist")
def create_wish(payload: WishIn, user=Depends(get_current_user)):
    with connect() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO wishlist (user_id, name, value, link, status, created_at, bought_at)
            VALUES (?, ?, ?, ?, 'wishlist', ?, '')
        """, (user["id"], payload.name, payload.value, payload.link, now()))
        conn.commit()

        row = conn.execute(
            "SELECT * FROM wishlist WHERE id = ? AND user_id = ?",
            (cur.lastrowid, user["id"])
        ).fetchone()

    return row_to_dict(row)


@app.delete("/api/wishlist/{wish_id}")
def delete_wish(wish_id: int, user=Depends(get_current_user)):
    with connect() as conn:
        conn.execute("DELETE FROM wishlist WHERE id = ? AND user_id = ?", (wish_id, user["id"]))
        conn.commit()

    return {"ok": True}


@app.post("/api/wishlist/{wish_id}/buy")
def buy_wish(wish_id: int, user=Depends(get_current_user)):
    with connect() as conn:
        conn.execute("""
            UPDATE wishlist
            SET status = 'achieved', bought_at = ?
            WHERE id = ? AND user_id = ?
        """, (now(), wish_id, user["id"]))
        conn.commit()

    return {"ok": True}



@app.get("/api/incomes")
def list_incomes(month_ref: str = Query(default=""), user=Depends(get_current_user)):
    if not month_ref:
        month_ref = current_month_ref()

    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM incomes
            WHERE user_id = ? AND month_ref = ?
            ORDER BY id DESC
        """, (user["id"], month_ref)).fetchall()

    return [dict(row) for row in rows]


@app.post("/api/incomes")
def create_income(payload: IncomeIn, user=Depends(get_current_user)):
    month_ref = payload.month_ref or current_month_ref()

    with connect() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO incomes (user_id, month_ref, source, value, received, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            user["id"],
            month_ref,
            payload.source,
            payload.value,
            1 if payload.received else 0,
            payload.note,
            now()
        ))
        conn.commit()

        row = conn.execute(
            "SELECT * FROM incomes WHERE id = ? AND user_id = ?",
            (cur.lastrowid, user["id"])
        ).fetchone()

    return row_to_dict(row)


@app.patch("/api/incomes/{income_id}")
def update_income(income_id: int, payload: IncomePatch, user=Depends(get_current_user)):
    fields = []
    values: list[Any] = []

    if payload.month_ref is not None:
        fields.append("month_ref = ?")
        values.append(payload.month_ref)

    if payload.source is not None:
        fields.append("source = ?")
        values.append(payload.source)

    if payload.value is not None:
        fields.append("value = ?")
        values.append(payload.value)

    if payload.received is not None:
        fields.append("received = ?")
        values.append(1 if payload.received else 0)

    if payload.note is not None:
        fields.append("note = ?")
        values.append(payload.note)

    if not fields:
        return {"ok": True}

    values.extend([income_id, user["id"]])

    with connect() as conn:
        conn.execute(
            f"UPDATE incomes SET {', '.join(fields)} WHERE id = ? AND user_id = ?",
            values
        )
        conn.commit()

    return {"ok": True}


@app.delete("/api/incomes/{income_id}")
def delete_income(income_id: int, user=Depends(get_current_user)):
    with connect() as conn:
        conn.execute(
            "DELETE FROM incomes WHERE id = ? AND user_id = ?",
            (income_id, user["id"])
        )
        conn.commit()

    return {"ok": True}


@app.get("/api/incomes/summary")
def incomes_summary(month_ref: str = Query(default=""), user=Depends(get_current_user)):
    if not month_ref:
        month_ref = current_month_ref()

    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM incomes
            WHERE user_id = ? AND month_ref = ?
        """, (user["id"], month_ref)).fetchall()

    total = sum(float(row["value"] or 0) for row in rows)
    received_total = sum(float(row["value"] or 0) for row in rows if row["received"])
    pending_total = total - received_total

    return {
        "month_ref": month_ref,
        "total": total,
        "received_total": received_total,
        "pending_total": pending_total,
        "income_count": len(rows),
        "received_count": len([row for row in rows if row["received"]])
    }


@app.get("/api/dashboard")
def dashboard(user=Depends(get_current_user)):
    month = current_month_ref()

    with connect() as conn:
        bills = conn.execute(
            "SELECT * FROM bills WHERE user_id = ? AND month_ref = ?",
            (user["id"], month)
        ).fetchall()

        incomes = conn.execute(
            "SELECT * FROM incomes WHERE user_id = ? AND month_ref = ?",
            (user["id"], month)
        ).fetchall()

        market = conn.execute("SELECT * FROM shopping WHERE user_id = ?", (user["id"],)).fetchall()
        settings = conn.execute("SELECT * FROM settings WHERE user_id = ?", (user["id"],)).fetchone()

    total_bills = sum(float(row["value"] or 0) for row in bills)
    remaining = sum(float(row["value"] or 0) for row in bills if not row["paid"])
    market_total = sum(float(row["value"] or 0) for row in market)
    consumed_count = len([row for row in market if row["status"] == "consumed"])
    month_limit = float(settings["month_limit"] or 3000) if settings else 3000

    income_total = sum(float(row["value"] or 0) for row in incomes)
    income_received_total = sum(float(row["value"] or 0) for row in incomes if row["received"])
    income_pending_total = income_total - income_received_total

    debt_total = total_bills + market_total
    debt_remaining_total = remaining + market_total
    net_after_all = income_total - debt_total
    net_after_remaining = income_total - debt_remaining_total

    return {
        "total_bills": total_bills,
        "remaining": remaining,
        "market_total": market_total,
        "consumed_count": consumed_count,
        "spent_total": debt_total,
        "month_limit": month_limit,
        "month_ref": month,
        "income_total": income_total,
        "income_received_total": income_received_total,
        "income_pending_total": income_pending_total,
        "debt_total": debt_total,
        "debt_remaining_total": debt_remaining_total,
        "gross_value": income_total,
        "net_after_all": net_after_all,
        "net_after_remaining": net_after_remaining
    }



@app.get("/api/recipes/today")
def get_today_recipes(user=Depends(get_current_user)):
    plan_date = today_ref()
    saved = load_meal_plan(user["id"], plan_date)

    if saved:
        return {
            "plan_date": plan_date,
            "generated_now": False,
            "recipes": saved
        }

    with connect() as conn:
        stock_rows = conn.execute("""
            SELECT * FROM shopping
            WHERE user_id = ? AND status = 'stock'
            ORDER BY id DESC
        """, (user["id"],)).fetchall()

    items = parse_stock_items(stock_rows)
    recipes = generate_recipes_with_brain(items)
    save_meal_plan(user["id"], plan_date, recipes)

    return {
        "plan_date": plan_date,
        "generated_now": True,
        "recipes": load_meal_plan(user["id"], plan_date)
    }


@app.post("/api/recipes/regenerate")
def regenerate_today_recipes(user=Depends(get_current_user)):
    plan_date = today_ref()

    with connect() as conn:
        stock_rows = conn.execute("""
            SELECT * FROM shopping
            WHERE user_id = ? AND status = 'stock'
            ORDER BY id DESC
        """, (user["id"],)).fetchall()

    items = parse_stock_items(stock_rows)
    recipes = generate_recipes_with_brain(items)
    save_meal_plan(user["id"], plan_date, recipes)

    return {
        "plan_date": plan_date,
        "generated_now": True,
        "recipes": load_meal_plan(user["id"], plan_date)
    }


@app.get("/api/recipes/history")
def recipes_history(user=Depends(get_current_user)):
    with connect() as conn:
        rows = conn.execute("""
            SELECT plan_date, COUNT(*) as recipe_count, MAX(created_at) as created_at
            FROM meal_plans
            WHERE user_id = ?
            GROUP BY plan_date
            ORDER BY plan_date DESC
            LIMIT 30
        """, (user["id"],)).fetchall()

    return [dict(row) for row in rows]


@app.get("/api/recipes/by-date/{plan_date}")
def recipes_by_date(plan_date: str, user=Depends(get_current_user)):
    return {
        "plan_date": plan_date,
        "recipes": load_meal_plan(user["id"], plan_date)
    }


@app.get("/api/ai/status")
def ai_status(user=Depends(get_current_user)):
    online = ollama_is_online()
    return {
        "ollama_online": online,
        "default_model": "gemma2:2b",
        "message": "Ollama conectado." if online else "Ollama não detectado. Usando cérebro local por regras."
    }


@app.get("/api/ai/advice")
def ai_advice(user=Depends(get_current_user)):
    month = current_month_ref()

    with connect() as conn:
        bills = conn.execute(
            "SELECT * FROM bills WHERE user_id = ? AND month_ref = ?",
            (user["id"], month)
        ).fetchall()

        incomes = conn.execute(
            "SELECT * FROM incomes WHERE user_id = ? AND month_ref = ?",
            (user["id"], month)
        ).fetchall()

        market = conn.execute(
            "SELECT * FROM shopping WHERE user_id = ?",
            (user["id"],)
        ).fetchall()

    total_bills = sum(float(row["value"] or 0) for row in bills)
    remaining = sum(float(row["value"] or 0) for row in bills if not row["paid"])
    market_total = sum(float(row["value"] or 0) for row in market)
    income_total = sum(float(row["value"] or 0) for row in incomes)
    income_received_total = sum(float(row["value"] or 0) for row in incomes if row["received"])

    data = {
        "month_ref": month,
        "income_total": income_total,
        "income_received_total": income_received_total,
        "total_bills": total_bills,
        "market_total": market_total,
        "debt_total": total_bills + market_total,
        "debt_remaining_total": remaining + market_total,
        "net_after_all": income_total - (total_bills + market_total)
    }

    if ollama_is_online():
        prompt = f"""
Você é o Cérebro da Casa, um assistente financeiro residencial local.
Analise os números abaixo e responda em português do Brasil, direto e prático.

Dados do mês:
{json.dumps(data, ensure_ascii=False, indent=2)}

Dê:
1. Diagnóstico curto.
2. Alerta principal.
3. Próximas 3 ações.
4. O que evitar neste mês.
"""
        try:
            answer = ollama_request(prompt)
            if answer:
                return {"mode": "ollama", "advice": answer, "data": data}
        except Exception:
            pass

    return {"mode": "local_rules", "advice": deterministic_house_advice(data), "data": data}


@app.get("/healthz")
def healthz():
    return {"ok": True, "database": str(DB_PATH)}


@app.get("/")
def home():
    return FileResponse(FRONTEND_DIR / "index.html")
