"""
FM Trade — Backend
Приймає сигнали з TradingView (webhook), зберігає останній сигнал по кожній парі,
віддає їх Telegram Mini App терміналу.
"""

import sqlite3
import time
import random
from contextlib import contextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

DB_PATH = "signals.db"

app = FastAPI(title="FM Trade Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS signals (
                pair TEXT NOT NULL,
                mode TEXT NOT NULL,
                direction TEXT NOT NULL,
                trend TEXT,
                strength INTEGER,
                price TEXT,
                expiration TEXT,
                timeframe TEXT,
                confidence INTEGER,
                reasons TEXT,
                ts INTEGER NOT NULL,
                PRIMARY KEY (pair, mode)
            )
        """)
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(signals)").fetchall()]
        if "confidence" not in cols:
            conn.execute("ALTER TABLE signals ADD COLUMN confidence INTEGER DEFAULT 70")
        if "reasons" not in cols:
            conn.execute("ALTER TABLE signals ADD COLUMN reasons TEXT DEFAULT ''")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pair TEXT NOT NULL,
                mode TEXT NOT NULL,
                direction TEXT NOT NULL,
                result TEXT NOT NULL,
                ts INTEGER NOT NULL
            )
        """)


init_db()


class WebhookSignal(BaseModel):
    pair: str
    direction: str
    mode: str = "FOREX"
    timeframe: str = "1"
    expiration: str = "3"
    price: str = ""
    trend: str = ""
    strength: int = 3
    confidence: int = 70
    reasons: str = ""


class TradeResult(BaseModel):
    pair: str
    mode: str = "FOREX"
    direction: str = ""
    result: str


@app.post("/webhook")
async def receive_signal(request: Request):
    raw = await request.body()
    try:
        data = WebhookSignal.model_validate_json(raw)
    except Exception:
        raise HTTPException(status_code=400, detail="Невалідний формат сигналу")

    with get_db() as conn:
        conn.execute("""
            INSERT INTO signals (pair, mode, direction, trend, strength, price, expiration, timeframe, confidence, reasons, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pair, mode) DO UPDATE SET
                direction=excluded.direction,
                trend=excluded.trend,
                strength=excluded.strength,
                price=excluded.price,
                expiration=excluded.expiration,
                timeframe=excluded.timeframe,
                confidence=excluded.confidence,
                reasons=excluded.reasons,
                ts=excluded.ts
        """, (
            data.pair, data.mode, data.direction, data.trend,
            data.strength, data.price, data.expiration, data.timeframe,
            data.confidence, data.reasons,
            int(time.time())
        ))

    return {"status": "ok"}


@app.get("/api/signal")
def get_signal(pair: str, mode: str = "FOREX", expiration: str = "3", auto: bool = False):
    with get_db() as conn:
        if auto:
            row = conn.execute("""
                SELECT * FROM signals WHERE mode = ?
                ORDER BY ts DESC LIMIT 1
            """, (mode,)).fetchone()
        else:
            row = conn.execute("""
                SELECT * FROM signals WHERE pair = ? AND mode = ?
            """, (pair, mode)).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Ще немає сигналу по цій парі")

    age = time.time() - row["ts"]
    if age > 15 * 60:
        raise HTTPException(status_code=404, detail="Сигнал застарів")

    return {
        "pair": row["pair"],
        "direction": row["direction"],
        "trend": row["trend"],
        "strength": row["strength"],
        "price": row["price"],
        "expiration": expiration or row["expiration"],
        "confidence": row["confidence"] if row["confidence"] is not None else 70,
        "reasons": row["reasons"] or "",
    }


@app.post("/api/result")
def record_result(data: TradeResult):
    if data.result not in ("win", "loss"):
        raise HTTPException(status_code=400, detail="result має бути 'win' або 'loss'")
    with get_db() as conn:
        conn.execute("""
            INSERT INTO results (pair, mode, direction, result, ts)
            VALUES (?, ?, ?, ?, ?)
        """, (data.pair, data.mode, data.direction, data.result, int(time.time())))
    return {"status": "ok"}


@app.get("/api/stats")
def get_stats(mode: str = None):
    with get_db() as conn:
        if mode:
            rows = conn.execute("SELECT result FROM results WHERE mode = ?", (mode,)).fetchall()
        else:
            rows = conn.execute("SELECT result FROM results").fetchall()

    wins = sum(1 for r in rows if r["result"] == "win")
    losses = sum(1 for r in rows if r["result"] == "loss")
    total = wins + losses
    winrate = round((wins / total) * 100, 1) if total > 0 else 0.0

    return {
        "wins": wins,
        "losses": losses,
        "total": total,
        "winrate": winrate,
    }


@app.get("/")
def health():
    return {"status": "FM Trade backend працює"}
