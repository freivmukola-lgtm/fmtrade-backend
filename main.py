"""
FM Trade — Backend
Приймає сигнали з TradingView (webhook), зберігає останній сигнал по кожній парі,
віддає їх Telegram Mini App терміналу.
"""

import sqlite3
import time
import random
import json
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
                confidence INTEGER,
                reasons TEXT,
                suggested_expiration TEXT,
                ts INTEGER NOT NULL,
                PRIMARY KEY (pair, mode)
            )
        """)
        # м'яка міграція для вже існуючої бази без нових колонок
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(signals)").fetchall()]
        if "confidence" not in cols:
            conn.execute("ALTER TABLE signals ADD COLUMN confidence INTEGER DEFAULT 70")
        if "reasons" not in cols:
            conn.execute("ALTER TABLE signals ADD COLUMN reasons TEXT DEFAULT ''")
        if "suggested_expiration" not in cols:
            conn.execute("ALTER TABLE signals ADD COLUMN suggested_expiration TEXT DEFAULT ''")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pair TEXT NOT NULL,
                mode TEXT NOT NULL,
                direction TEXT NOT NULL,
                result TEXT NOT NULL,
                auto INTEGER DEFAULT 0,
                ts INTEGER NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS signal_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pair TEXT NOT NULL,
                mode TEXT NOT NULL,
                direction TEXT NOT NULL,
                price TEXT,
                confidence INTEGER,
                reasons TEXT,
                expiration TEXT,
                ts INTEGER NOT NULL
            )
        """)


init_db()


# ---------- МОДЕЛЬ ВХІДНИХ ДАНИХ З TRADINGVIEW ----------

class WebhookSignal(BaseModel):
    pair: str
    direction: str          # "BUY" / "SELL"
    mode: str = "FOREX"     # "FOREX" / "OTC" / "STOCKS"
    timeframe: str = "1"
    expiration: str = "3"
    price: str = ""
    trend: str = ""
    strength: int = 3
    confidence: int = 70    # % впевненості 0-100
    reasons: str = ""       # напр. "OB, RSI, MACD"
    suggested_expiration: str = ""  # рекомендована ботом експірація (хв)


class TradeResult(BaseModel):
    pair: str
    mode: str = "FOREX"
    direction: str = ""
    result: str


class AutoResult(BaseModel):
    pair: str
    mode: str = "FOREX"
    direction: str
    result: str  # "win" / "loss"
    auto: bool = True


# ---------- WEBHOOK: приймає сигнали з TradingView ----------

@app.post("/webhook")
async def receive_signal(request: Request):
    raw = await request.body()
    try:
        payload = json.loads(raw)
    except Exception:
        raise HTTPException(status_code=400, detail="Невалідний JSON")

    # автоматичний результат угоди (надсилає Pine Script після завершення експірації)
    if "result" in payload:
        try:
            data = AutoResult.model_validate(payload)
        except Exception:
            raise HTTPException(status_code=400, detail="Невалідний формат результату")
        if data.result not in ("win", "loss"):
            raise HTTPException(status_code=400, detail="result має бути 'win' або 'loss'")
        with get_db() as conn:
            conn.execute("""
                INSERT INTO results (pair, mode, direction, result, auto, ts)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (data.pair, data.mode, data.direction, data.result, 1, int(time.time())))
        return {"status": "ok", "type": "result"}

    # звичайний торговий сигнал
    try:
        data = WebhookSignal.model_validate(payload)
    except Exception:
        raise HTTPException(status_code=400, detail="Невалідний формат сигналу")

    with get_db() as conn:
        conn.execute("""
            INSERT INTO signals (pair, mode, direction, trend, strength, price, expiration, timeframe, confidence, reasons, suggested_expiration, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pair, mode) DO UPDATE SET
                direction=excluded.direction,
                trend=excluded.trend,
                strength=excluded.strength,
                price=excluded.price,
                expiration=excluded.expiration,
                timeframe=excluded.timeframe,
                confidence=excluded.confidence,
                reasons=excluded.reasons,
                suggested_expiration=excluded.suggested_expiration,
                ts=excluded.ts
        """, (
            data.pair, data.mode, data.direction, data.trend,
            data.strength, data.price, data.expiration, data.timeframe,
            data.confidence, data.reasons, data.suggested_expiration,
            int(time.time())
        ))
        conn.execute("""
            INSERT INTO signal_history (pair, mode, direction, price, confidence, reasons, expiration, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data.pair, data.mode, data.direction, data.price,
            data.confidence, data.reasons, data.suggested_expiration or data.expiration,
            int(time.time())
        ))

    return {"status": "ok", "type": "signal"}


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
    if age > 60 * 60:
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
        "suggested_expiration": row["suggested_expiration"] or "",
        "age_minutes": int(age // 60),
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


@app.get("/api/history")
def get_history(mode: str = None, limit: int = 20):
    with get_db() as conn:
        if mode:
            rows = conn.execute("""
                SELECT * FROM signal_history WHERE mode = ?
                ORDER BY ts DESC LIMIT ?
            """, (mode, limit)).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM signal_history ORDER BY ts DESC LIMIT ?
            """, (limit,)).fetchall()

    return [
        {
            "pair": r["pair"],
            "mode": r["mode"],
            "direction": r["direction"],
            "price": r["price"],
            "confidence": r["confidence"],
            "reasons": r["reasons"],
            "expiration": r["expiration"],
            "ts": r["ts"],
        }
        for r in rows
    ]


@app.get("/")
def health():
    return {"status": "FM Trade backend працює"}
