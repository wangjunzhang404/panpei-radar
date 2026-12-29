import os
import json
import sqlite3
from datetime import datetime, timezone
from typing import Optional

import requests
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

APP_VERSION = "0.8.1"
API_BASE = "https://api.the-odds-api.com/v4"
DB_PATH = os.getenv("DATABASE_PATH", "panpei_radar.db")
API_KEY = os.getenv("THE_ODDS_API_KEY", "").strip()
DEFAULT_REGIONS = os.getenv("ODDS_REGIONS", "uk")
DEFAULT_MARKETS = os.getenv("ODDS_MARKETS", "h2h")
TIMEOUT = 25

app = FastAPI(
    title="盘赔雷达",
    version=APP_VERSION,
    description="足球赛事赔率采集、快照保存与赔率变化分析服务"
)

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS odds_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at TEXT NOT NULL,
            sport_key TEXT NOT NULL,
            event_id TEXT NOT NULL,
            commence_time TEXT,
            home_team TEXT,
            away_team TEXT,
            bookmaker_key TEXT,
            bookmaker_title TEXT,
            bookmaker_updated_at TEXT,
            market_key TEXT,
            outcome_name TEXT,
            price REAL,
            point REAL,
            raw_json TEXT
        )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_event_capture ON odds_snapshots(event_id, captured_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sport_capture ON odds_snapshots(sport_key, captured_at)")
        conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_movement_lookup
        ON odds_snapshots(sport_key, event_id, bookmaker_key, market_key, outcome_name, captured_at)
        """)

init_db()

def odds_request(path: str, params=None):
    if not API_KEY:
        raise HTTPException(status_code=503, detail="未配置 THE_ODDS_API_KEY")
    headers = {"x-api-key": API_KEY, "Accept": "application/json"}
    try:
        response = requests.get(
            f"{API_BASE}{path}", params=params or {}, headers=headers, timeout=TIMEOUT
        )
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"数据商连接失败：{str(exc)[:200]}")
    if response.status_code == 401:
        raise HTTPException(status_code=401, detail="API Key 无效或未获授权，请检查 The Odds API 账户")
    if response.status_code == 403:
        raise HTTPException(status_code=403, detail="当前套餐或区域不支持该请求")
    if response.status_code == 429:
        raise HTTPException(status_code=429, detail="请求过于频繁或额度不足，请检查账户额度")
    if not response.ok:
        raise HTTPException(status_code=response.status_code, detail=f"数据商返回错误：{response.text[:300]}")
    try:
        data = response.json()
    except ValueError:
        raise HTTPException(status_code=502, detail="数据商返回内容不是有效 JSON")
    quota = {
        "requests_remaining": response.headers.get("x-requests-remaining"),
        "requests_used": response.headers.get("x-requests-used"),
        "requests_last": response.headers.get("x-requests-last"),
    }
    return data, quota

DASHBOARD_HTML = r"""
<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>盘赔雷达</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f8;color:#172033;font-family:Arial,"Microsoft YaHei",sans-serif}
header{background:#14243b;color:white;padding:22px 18px}header h1{margin:0;font-size:23px}header p{margin:7px 0 0;color:#cbd5e1;font-size:13px}
main{max-width:900px;margin:16px auto;padding:0 12px}.panel,.match{background:white;border-radius:14px;padding:15px;margin-bottom:12px;box-shadow:0 2px 9px #15243b0d}
.controls{display:flex;gap:8px;flex-wrap:wrap}select,input,button{padding:11px;border:1px solid #d8dee8;border-radius:9px;font-size:14px}
button{background:#1768d2;color:white;border:0;font-weight:600}button.secondary{background:#e8eef7;color:#20334f}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.stat{background:#f5f8fc;border-radius:10px;padding:12px}.stat b{display:block;font-size:22px;margin-top:5px}
small,.muted{color:#667085}.match h3{font-size:16px;margin:0 0 8px}.line{display:flex;justify-content:space-between;gap:8px;padding:8px 0;border-top:1px solid #edf0f4;font-size:13px}
.up{color:#c0392b;font-weight:bold}.down{color:#16834a;font-weight:bold}.same{color:#64748b}
.pill{display:inline-block;background:#eef4ff;color:#2456a6;border-radius:20px;padding:4px 8px;font-size:12px}
.note{font-size:12px;line-height:1.6;color:#687386}.empty{text-align:center;padding:25px;color:#667085}
@media(max-width:420px){.stats{grid-template-columns:repeat(3,1fr)}.stat{padding:9px}.stat b{font-size:18px}.line{font-size:12px}}
</style></head><body><header><h1>盘赔雷达 <span style="font-size:13px;color:#a9c7f5">0.8.1</span></h1><p>足球赔率变化监控 · 中文看板</p></header>
<main><section class="panel"><div class="controls">
<select id="sport"><option value="soccer_epl">英超</option><option value="soccer_france_ligue_one">法甲</option><option value="soccer_germany_bundesliga">德甲</option><option value="soccer_spain_la_liga">西甲</option><option value="soccer_italy_serie_a">意甲</option></select>
<select id="threshold"><option value="0">全部变化</option><option value="0.5">变化≥0.5%</option><option value="1" selected>变化≥1%</option><option value="2">变化≥2%</option><option value="5">变化≥5%</option></select>
<button onclick="loadData()">刷新分析</button><button class="secondary" onclick="location.href='/docs'">接口文档</button></div>
<p class="note">只读取已保存的快照，不会触发新的赔率采集，也不会消耗 The Odds API 赔率请求额度。</p></section>
<section class="panel"><div class="stats"><div class="stat"><small>符合筛选</small><b id="total">—</b></div><div class="stat"><small>赔率上升</small><b id="ups">—</b></div><div class="stat"><small>赔率下降</small><b id="downs">—</b></div></div><p id="status" class="note">正在读取数据…</p></section>
<section id="results"></section><p class="note">说明：赔率变化仅代表数据商报价变化，不代表真实投注资金流，也不能单独作为投注结论。数据取决于已采集的快照。</p></main>
<script>
async function loadData(){const sport=document.getElementById('sport').value,th=document.getElementById('threshold').value;
document.getElementById('status').textContent='正在读取已保存的赔率快照…';document.getElementById('results').innerHTML='';
try{const r=await fetch(`/api/movements?sport_key=${encodeURIComponent(sport)}&limit=1000&min_change_pct=${th}`);const d=await r.json();if(!r.ok)throw Error(d.detail||'读取失败');
const a=d.movements||[];document.getElementById('total').textContent=a.length;document.getElementById('ups').textContent=a.filter(x=>x.price_change>0).length;document.getElementById('downs').textContent=a.filter(x=>x.price_change<0).length;
document.getElementById('status').textContent=`${sport} · 已读取 ${a.length} 条赔率比较记录`;
if(!a.length){document.getElementById('results').innerHTML='<div class="panel empty">暂无达到筛选条件的赔率变化。可以切换“全部变化”查看，或等待下一次采集。</div>';return;}
const groups={};for(const x of a){const k=x.home_team+' vs '+x.away_team;(groups[k]??=[]).push(x);}
for(const [name,rows] of Object.entries(groups)){const card=document.createElement('section');card.className='match';const h=document.createElement('h3');h.textContent=name;card.appendChild(h);
for(const x of rows){const line=document.createElement('div');line.className='line';const left=document.createElement('span');left.textContent=`${x.bookmaker_title} · ${x.outcome_name}`;const right=document.createElement('span');right.className=x.price_change>0?'up':x.price_change<0?'down':'same';const pct=x.change_pct==null?'—':`${x.change_pct>0?'+':''}${x.change_pct}%`;right.textContent=`${x.previous_price} → ${x.latest_price} (${pct})`;line.append(left,right);card.appendChild(line);}
document.getElementById('results').appendChild(card);}
}catch(e){document.getElementById('status').textContent='读取失败：'+e.message;}}
loadData();
</script></body></html>
"""

@app.get("/", response_class=HTMLResponse)
def home():
    return HTMLResponse(DASHBOARD_HTML)

@app.get("/api/health")
def health():
    with db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0]
    return {
        "status": "ok",
        "version": APP_VERSION,
        "api_key_configured": bool(API_KEY),
        "mode": "ready-for-live-ingestion" if API_KEY else "demo/no-key",
        "stored_odds_rows": count,
        "server_time": now_iso()
    }

@app.get("/api/sports")
def sports():
    data, quota = odds_request("/sports/", {"all": "true"})
    soccer = [x for x in data if str(x.get("key", "")).startswith("soccer_")]
    return {
        "status": "ok",
        "source": "The Odds API",
        "count": len(soccer),
        "sports": soccer,
        "quota": quota,
        "note": "赛事列表接口不消耗赔率额度；具体联赛是否有赛程和赔率以返回数据为准。"
    }

@app.get("/api/fixtures")
def fixtures(
    sport_key: str = Query("soccer_epl", description="从 /api/sports 返回的足球 sport key"),
    regions: str = Query(DEFAULT_REGIONS),
    markets: str = Query(DEFAULT_MARKETS)
):
    if not sport_key.startswith("soccer_"):
        raise HTTPException(status_code=400, detail="只允许 soccer_ 开头的足球赛事 key")
    data, quota = odds_request(f"/sports/{sport_key}/odds/", {
        "regions": regions, "markets": markets, "oddsFormat": "decimal", "dateFormat": "iso"
    })
    return {
        "status": "ok", "sport_key": sport_key, "count": len(data),
        "fixtures": data, "quota": quota,
        "note": "赔率接口返回的是当前可用报价，不代表真实投注资金或交易量。"
    }

@app.post("/api/ingest")
def ingest(
    sport_key: str = Query("soccer_epl"),
    regions: str = Query(DEFAULT_REGIONS),
    markets: str = Query(DEFAULT_MARKETS)
):
    if not sport_key.startswith("soccer_"):
        raise HTTPException(status_code=400, detail="只允许 soccer_ 开头的足球赛事 key")
    data, quota = odds_request(f"/sports/{sport_key}/odds/", {
        "regions": regions, "markets": markets, "oddsFormat": "decimal", "dateFormat": "iso"
    })
    captured = now_iso()
    rows = 0
    with db() as conn:
        for event in data:
            for bookmaker in event.get("bookmakers", []):
                for market in bookmaker.get("markets", []):
                    for outcome in market.get("outcomes", []):
                        conn.execute("""
                        INSERT INTO odds_snapshots (
                            captured_at, sport_key, event_id, commence_time, home_team, away_team,
                            bookmaker_key, bookmaker_title, bookmaker_updated_at, market_key,
                            outcome_name, price, point, raw_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            captured, sport_key, event.get("id"), event.get("commence_time"),
                            event.get("home_team"), event.get("away_team"),
                            bookmaker.get("key"), bookmaker.get("title"), bookmaker.get("last_update"),
                            market.get("key"), outcome.get("name"), outcome.get("price"),
                            outcome.get("point"), json.dumps(outcome, ensure_ascii=False)
                        ))
                        rows += 1
    return {
        "status": "ok", "sport_key": sport_key, "events_received": len(data),
        "odds_rows_saved": rows, "captured_at": captured, "quota": quota,
        "note": "已保存本次赔率快照；至少采集两次后，赔率变化接口才能进行比较。"
    }

@app.get("/api/odds")
def saved_odds(
    sport_key: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500)
):
    sql = "SELECT * FROM odds_snapshots"
    params = []
    if sport_key:
        sql += " WHERE sport_key = ?"
        params.append(sport_key)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with db() as conn:
        rows = [dict(x) for x in conn.execute(sql, params).fetchall()]
    return {"status": "ok", "count": len(rows), "odds": rows}

@app.get("/api/movements")
def movements(
    sport_key: Optional[str] = Query(None, description="可选，例如 soccer_france_ligue_one"),
    limit: int = Query(1000, ge=1, le=2000),
    min_change_pct: float = Query(0.0, ge=0.0, le=100.0, description="只显示变化幅度百分比不低于此值的记录")
):
    """
    Compare the newest two distinct capture timestamps for each
    event/bookmaker/market/outcome combination.
    Positive delta means odds increased; negative delta means odds decreased.
    """
    where_sql = "WHERE sport_key = ?" if sport_key else ""
    params = [sport_key] if sport_key else []
    sql = f"""
    WITH ranked AS (
        SELECT
            id, captured_at, sport_key, event_id, commence_time,
            home_team, away_team, bookmaker_key, bookmaker_title,
            market_key, outcome_name, price, point,
            DENSE_RANK() OVER (
                PARTITION BY sport_key, event_id, bookmaker_key, market_key, outcome_name
                ORDER BY captured_at DESC
            ) AS capture_rank
        FROM odds_snapshots
        {where_sql}
    ),
    latest_two AS (
        SELECT * FROM ranked WHERE capture_rank <= 2
    ),
    paired AS (
        SELECT
            sport_key, event_id, commence_time, home_team, away_team,
            bookmaker_key, bookmaker_title, market_key, outcome_name,
            MAX(CASE WHEN capture_rank = 1 THEN captured_at END) AS latest_captured_at,
            MAX(CASE WHEN capture_rank = 2 THEN captured_at END) AS previous_captured_at,
            MAX(CASE WHEN capture_rank = 1 THEN price END) AS latest_price,
            MAX(CASE WHEN capture_rank = 2 THEN price END) AS previous_price,
            MAX(CASE WHEN capture_rank = 1 THEN point END) AS latest_point,
            MAX(CASE WHEN capture_rank = 2 THEN point END) AS previous_point
        FROM latest_two
        GROUP BY sport_key, event_id, commence_time, home_team, away_team,
                 bookmaker_key, bookmaker_title, market_key, outcome_name
        HAVING MAX(CASE WHEN capture_rank = 2 THEN price END) IS NOT NULL
    )
    SELECT *,
        ROUND(latest_price - previous_price, 4) AS price_change,
        ROUND(
            CASE WHEN previous_price = 0 THEN NULL
                 ELSE (latest_price - previous_price) * 100.0 / previous_price
            END, 2
        ) AS change_pct
    FROM paired
    ORDER BY latest_captured_at DESC
    LIMIT ?
    """
    params.append(limit)
    with db() as conn:
        rows = [dict(row) for row in conn.execute(sql, params).fetchall()]

    results = []
    for row in rows:
        change = row["price_change"]
        pct = row["change_pct"]
        if pct is not None and abs(pct) < min_change_pct:
            continue
        if change > 0:
            direction = "赔率上升"
        elif change < 0:
            direction = "赔率下降"
        else:
            direction = "赔率不变"
        row["direction"] = direction
        row["interpretation"] = (
            "报价变高" if change > 0 else
            "报价变低" if change < 0 else
            "本次与上次报价相同"
        )
        results.append(row)

    return {
        "status": "ok",
        "sport_key": sport_key,
        "count": len(results),
        "movements": results,
        "note": "仅比较本系统已保存的最近两次赔率快照。赔率升降不等同于真实投注资金流，也不能单独作为投注结论；至少完成两次采集才会出现变化记录。"
    }

@app.get("/api/usage")
def usage():
    data, quota = odds_request("/sports/", {"all": "true"})
    return {
        "status": "ok", "api_key_valid": True,
        "active_soccer_sports": sum(1 for x in data if str(x.get("key", "")).startswith("soccer_")),
        "quota": quota,
        "note": "额度信息来自最近一次 API 响应头；/sports 列表接口本身不消耗赔率额度。"
    }
