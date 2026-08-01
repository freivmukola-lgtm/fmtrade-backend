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

# Дозволяємо запити з будь-якого джерела (термінал відкривається у Telegram WebView)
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
                ts INTEGER NOT NULL,
                PRIMARY KEY (pair, mode)
            )
        """)


init_db()


# ---------- МОДЕЛЬ ВХІДНИХ ДАНИХ З TRADINGVIEW ----------

class WebhookSignal(BaseModel):
    pair: str
    direction: str          # "BUY" / "SELL"
    mode: str = "FOREX"     # "FOREX" / "OTC"
    timeframe: str = "1"
    expiration: str = "3"
    price: str = ""
    trend: str = ""
    strength: int = 3


# ---------- WEBHOOK: приймає сигнали з TradingView ----------

@app.post("/webhook")
async def receive_signal(request: Request):
    raw = await request.body()
    try:
        data = WebhookSignal.model_validate_json(raw)
    except Exception:
        raise HTTPException(status_code=400, detail="Невалідний формат сигналу")

    with get_db() as conn:
        conn.execute("""
            INSERT INTO signals (pair, mode, direction, trend, strength, price, expiration, timeframe, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pair, mode) DO UPDATE SET
                direction=excluded.direction,
                trend=excluded.trend,
                strength=excluded.strength,
                price=excluded.price,
                expiration=excluded.expiration,
                timeframe=excluded.timeframe,
                ts=excluded.ts
        """, (
            data.pair, data.mode, data.direction, data.trend,
            data.strength, data.price, data.expiration, data.timeframe,
            int(time.time())
        ))

    return {"status": "ok"}


# ---------- API: термінал запитує останній сигнал ----------

@app.get("/api/signal")
def get_signal(pair: str, mode: str = "FOREX", expiration: str = "3", auto: bool = False):
    with get_db() as conn:
        if auto:
            # автосигнал — беремо найсвіжіший сигнал по режиму (незалежно від пари)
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

    # якщо сигнал старіший за 15 хвилин — вважаємо його неактуальним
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
    }


@app.get("/")
def health():
    return {"status": "FM Trade backend працює"}
