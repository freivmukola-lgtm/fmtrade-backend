"""
FM Trade — Backend
Приймає сигнали (TradingView webhook + Python-бот), зберігає останній сигнал,
історію свічок для власного графіка, віддає Telegram Mini App терміналу.
"""

import sqlite3
import time
import json
import urllib.request
import urllib.parse
from contextlib import contextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

DB_PATH = "signals.db"

TELEGRAM_BOT_TOKEN = "ВСТАВ_СЮДИ_СВІЙ_ТОКЕН"
TELEGRAM_CHAT_ID = "ВСТАВ_СЮДИ_СВІЙ_CHAT_ID"


def send_telegram_message(text: str):
    if not TELEGRAM_BOT_TOKEN or "ВСТАВ" in TELEGRAM_BOT_TOKEN:
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
        }).encode()
        req = urllib.request.Request(url, data=data)
        urllib.request.urlopen(req, timeout=5)
    except Exception as e:
        print("Telegram notify failed:", e)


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
                suggested_expiration TEXT,
                ts INTEGER NOT NULL,
                PRIMARY KEY (pair, mode)
            )
        """)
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
                strategy TEXT DEFAULT 'TradingView',
                ts INTEGER NOT NULL
            )
        """)
        result_cols = [r["name"] for r in conn.execute("PRAGMA table_info(results)").fetchall()]
        if "strategy" not in result_cols:
            conn.execute("ALTER TABLE results ADD COLUMN strategy TEXT DEFAULT 'TradingView'")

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

        conn.execute("""
            CREATE TABLE IF NOT EXISTS candle_history (
                pair TEXT NOT NULL,
                mode TEXT NOT NULL,
                candles_json TEXT NOT NULL,
                ts INTEGER NOT NULL,
                PRIMARY KEY (pair, mode)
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
    suggested_expiration: str = ""


class TradeResult(BaseModel):
    pair: str
    mode: str = "FOREX"
    direction: str = ""
    result: strclass AutoResult(BaseModel):
    pair: str
    mode: str = "FOREX"
    direction: str
    result: str
    auto: bool = True
    strategy: str = "TradingView"


class CandleData(BaseModel):
    time: int
    open: float
    high: float
    low: float
    close: float


class CandleHistoryUpload(BaseModel):
    pair: str
    mode: str = "OTC"
    candles: list[CandleData]


@app.post("/webhook")
async def receive_signal(request: Request):
    raw = await request.body()
    try:
        payload = json.loads(raw)
    except Exception:
        raise HTTPException(status_code=400, detail="Невалідний JSON")

    if "result" in payload:
        try:
            data = AutoResult.model_validate(payload)
        except Exception:
            raise HTTPException(status_code=400, detail="Невалідний формат результату")
        if data.result not in ("win", "loss"):
            raise HTTPException(status_code=400, detail="result має бути 'win' або 'loss'")
        with get_db() as conn:
            conn.execute("""
                INSERT INTO results (pair, mode, direction, result, auto, strategy, ts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (data.pair, data.mode, data.direction, data.result, 1, data.strategy, int(time.time())))
            stat_rows = conn.execute("SELECT result FROM results WHERE strategy = ?", (data.strategy,)).fetchall()

        wins = sum(1 for r in stat_rows if r["result"] == "win")
        losses = sum(1 for r in stat_rows if r["result"] == "loss")
        total = wins + losses
        winrate = round((wins / total) * 100, 1) if total > 0 else 0.0

        result_emoji = "✅" if data.result == "win" else "❌"
        result_msg = (
            f"{result_emoji} <b>{data.result.upper()}</b> {data.pair} ({data.mode}) {data.direction}\n"
            f"[{data.strategy}] Всього: {wins}W / {losses}L (вінрейт {winrate}%)"
        )
        send_telegram_message(result_msg)

        return {"status": "ok", "type": "result"}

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

    emoji = "🟢" if data.direction == "BUY" else "🔴"
    msg = (
        f"{emoji} <b>{data.direction}</b> {data.pair} ({data.mode})\n"
        f"Ціна: {data.price}\n"
        f"Експірація: {data.suggested_expiration or data.expiration} хв\n"
        f"Впевненість: {data.confidence}%\n"
        f"Фактори: {data.reasons}"
    )
    send_telegram_message(msg)

    return {"status": "ok", "type": "signal"}


@app.post("/api/candles")
def upload_candles(data: CandleHistoryUpload):
    candles_json = json.dumps([c.model_dump() for c in data.candles])
    with get_db() as conn:
        conn.execute("""
            INSERT INTO candle_history (pair, mode, candles_json, ts)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(pair, mode) DO UPDATE SET
                candles_json=excluded.candles_json,
                ts=excluded.ts
        """, (data.pair, data.mode, candles_json, int(time.time())))
    return {"status": "ok", "count": len(data.candles)}


@app.get("/api/candles")
def get_candles(pair: str, mode: str = "OTC"):
    with get_db() as conn:
        row = conn.execute("""
            SELECT candles_json, ts FROM candle_history WHERE pair = ? AND mode = ?
        """, (pair, mode)).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Немає збереженої історії свічок для цієї пари")

    return {
        "pair": pair,
        "mode": mode,
        "candles": json.loads(row["candles_json"]),
        "age_seconds": int(time.time() - row["ts"]),
    }@app.get("/api/signal")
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


@app.get("/api/stats/by-strategy")
def get_stats_by_strategy():
    with get_db() as conn:
        rows = conn.execute("SELECT strategy, result FROM results").fetchall()

    breakdown = {}
    for r in rows:
        s = r["strategy"] or "TradingView"
        if s not in breakdown:
            breakdown[s] = {"wins": 0, "losses": 0}
        if r["result"] == "win":
            breakdown[s]["wins"] += 1
        elif r["result"] == "loss":
            breakdown[s]["losses"] += 1

    result = []
    for strategy, counts in breakdown.items():
        total = counts["wins"] + counts["losses"]
        winrate = round((counts["wins"] / total) * 100, 1) if total > 0 else 0.0
        result.append({
            "strategy": strategy,
            "wins": counts["wins"],
            "losses": counts["losses"],
            "total": total,
            "winrate": winrate,
        })

    result.sort(key=lambda x: x["total"], reverse=True)
    return result


@app.get("/api/stats/by-pair")
def get_stats_by_pair(mode: str = None):
    with get_db() as conn:
        if mode:
            rows = conn.execute("SELECT pair, result FROM results WHERE mode = ?", (mode,)).fetchall()
        else:
            rows = conn.execute("SELECT pair, result FROM results").fetchall()

    breakdown = {}
    for r in rows:
        p = r["pair"]
        if p not in breakdown:
            breakdown[p] = {"wins": 0, "losses": 0}
        if r["result"] == "win":
            breakdown[p]["wins"] += 1
        elif r["result"] == "loss":
            breakdown[p]["losses"] += 1

    result = []
    for pair, counts in breakdown.items():
        total = counts["wins"] + counts["losses"]
        winrate = round((counts["wins"] / total) * 100, 1) if total > 0 else 0.0
        result.append({
            "pair": pair,
            "wins": counts["wins"],
            "losses": counts["losses"],
            "total": total,
            "winrate": winrate,
        })

    result.sort(key=lambda x: x["total"], reverse=True)
    return result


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
