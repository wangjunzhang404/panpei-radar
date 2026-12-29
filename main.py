import os, sqlite3, json
from datetime import datetime, timezone
from typing import Optional
import requests
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

APP_VERSION = "0.8.2"
DB_PATH = os.getenv("DB_PATH", "panpei_radar.db")
API_BASE = "https://api.the-odds-api.com/v4"
API_KEY = os.getenv("THE_ODDS_API_KEY", "").strip()

app = FastAPI(title="盘赔雷达", version=APP_VERSION, description="足球赛事赔率采集、快照保存与赔率变化分析服务")

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS odds_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          sport_key TEXT NOT NULL, event_id TEXT NOT NULL,
          commence_time TEXT, home_team TEXT, away_team TEXT,
          bookmaker_key TEXT NOT NULL, bookmaker_title TEXT,
          market_key TEXT NOT NULL, outcome_name TEXT NOT NULL,
          price REAL NOT NULL, point REAL,
          captured_at TEXT NOT NULL
        )""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_odds_identity ON odds_snapshots(sport_key,event_id,bookmaker_key,market_key,outcome_name,captured_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_odds_captured ON odds_snapshots(captured_at)")
init_db()

def api_get(path, params=None):
    if not API_KEY:
        raise HTTPException(503, "未配置 THE_ODDS_API_KEY")
    p = dict(params or {})
    p["apiKey"] = API_KEY
    try:
        r = requests.get(API_BASE + path, params=p, timeout=35)
    except requests.RequestException as e:
        raise HTTPException(502, f"The Odds API 网络错误: {e}")
    if r.status_code in (401, 403, 429):
        raise HTTPException(r.status_code, f"The Odds API 返回 {r.status_code}: {r.text[:500]}")
    if not r.ok:
        raise HTTPException(r.status_code, r.text[:1000])
    return r.json(), {
        "requests_remaining": r.headers.get("x-requests-remaining"),
        "requests_used": r.headers.get("x-requests-used"),
        "requests_last": r.headers.get("x-requests-last")
    }

@app.get("/", response_class=HTMLResponse)
def home():
    return HTML

@app.get("/api/health")
def health():
    with db() as c:
        n = c.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0]
        captures = c.execute("SELECT COUNT(DISTINCT captured_at) FROM odds_snapshots").fetchone()[0]
    return {"status":"ok","version":APP_VERSION,"api_key_configured":bool(API_KEY),
            "mode":"ready-for-live-ingestion" if API_KEY else "demo/no-key",
            "stored_odds_rows":n,"distinct_capture_times":captures,
            "server_time":datetime.now(timezone.utc).isoformat()}

@app.get("/api/sports")
def sports():
    data, quota = api_get("/sports", {"all":"false"})
    return {"status":"ok","count":len(data),"sports":data,"quota":quota}

@app.get("/api/fixtures")
def fixtures(sport_key: str = Query("soccer_epl"), regions: str = "uk", markets: str = "h2h"):
    if not sport_key.startswith("soccer_"):
        raise HTTPException(400, "仅支持 soccer_ 开头的足球赛事")
    data, quota = api_get(f"/sports/{sport_key}/odds", {"regions":regions,"markets":markets,"oddsFormat":"decimal"})
    return {"status":"ok","sport_key":sport_key,"count":len(data),"fixtures":data,"quota":quota}

@app.post("/api/ingest")
def ingest(sport_key: str = Query("soccer_epl"), regions: str = "uk", markets: str = "h2h"):
    if not sport_key.startswith("soccer_"):
        raise HTTPException(400, "仅支持 soccer_ 开头的足球赛事")
    data, quota = api_get(f"/sports/{sport_key}/odds", {"regions":regions,"markets":markets,"oddsFormat":"decimal"})
    captured = datetime.now(timezone.utc).isoformat()
    rows = []
    for ev in data:
        for bm in ev.get("bookmakers", []):
            for market in bm.get("markets", []):
                for outcome in market.get("outcomes", []):
                    if outcome.get("price") is None:
                        continue
                    rows.append((sport_key, ev.get("id",""), ev.get("commence_time"),
                        ev.get("home_team"), ev.get("away_team"), bm.get("key",""),
                        bm.get("title",""), market.get("key",""), outcome.get("name",""),
                        float(outcome["price"]), outcome.get("point"), captured))
    with db() as c:
        c.executemany("""INSERT INTO odds_snapshots
        (sport_key,event_id,commence_time,home_team,away_team,bookmaker_key,bookmaker_title,
         market_key,outcome_name,price,point,captured_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    return {"status":"ok","sport_key":sport_key,"events_received":len(data),
            "odds_rows_saved":len(rows),"captured_at":captured,"quota":quota}

@app.get("/api/odds")
def odds(sport_key: str = "soccer_epl", limit: int = Query(100, ge=1, le=5000)):
    with db() as c:
        rows = c.execute("""SELECT * FROM odds_snapshots WHERE sport_key=?
        ORDER BY captured_at DESC,id DESC LIMIT ?""",(sport_key,limit)).fetchall()
    return {"status":"ok","count":len(rows),"odds":[dict(x) for x in rows]}

@app.get("/api/diagnostics")
def diagnostics(sport_key: str = "soccer_epl"):
    with db() as c:
        total = c.execute("SELECT COUNT(*) FROM odds_snapshots WHERE sport_key=?",(sport_key,)).fetchone()[0]
        caps = c.execute("""SELECT captured_at,COUNT(*) AS rows FROM odds_snapshots
          WHERE sport_key=? GROUP BY captured_at ORDER BY captured_at DESC LIMIT 10""",(sport_key,)).fetchall()
    return {"status":"ok","sport_key":sport_key,"stored_rows":total,
            "capture_count":len(caps),"captures":[dict(x) for x in caps]}

@app.get("/api/movements")
def movements(sport_key: str = "soccer_epl", min_change_pct: float = 0.0,
              limit: int = Query(1000, ge=1, le=5000)):
    sql = """
    WITH ranked AS (
      SELECT sport_key,event_id,commence_time,home_team,away_team,
        bookmaker_key,bookmaker_title,market_key,outcome_name,price,point,captured_at,
        DENSE_RANK() OVER (
          PARTITION BY sport_key,event_id,bookmaker_key,market_key,outcome_name
          ORDER BY captured_at DESC
        ) AS capture_rank
      FROM odds_snapshots WHERE sport_key=?
    ),
    paired AS (
      SELECT sport_key,event_id,
        MAX(commence_time) AS commence_time,MAX(home_team) AS home_team,MAX(away_team) AS away_team,
        bookmaker_key,MAX(bookmaker_title) AS bookmaker_title,market_key,outcome_name,
        MAX(CASE WHEN capture_rank=1 THEN captured_at END) AS latest_captured_at,
        MAX(CASE WHEN capture_rank=2 THEN captured_at END) AS previous_captured_at,
        MAX(CASE WHEN capture_rank=1 THEN price END) AS latest_price,
        MAX(CASE WHEN capture_rank=2 THEN price END) AS previous_price,
        MAX(CASE WHEN capture_rank=1 THEN point END) AS latest_point,
        MAX(CASE WHEN capture_rank=2 THEN point END) AS previous_point
      FROM ranked WHERE capture_rank<=2
      GROUP BY sport_key,event_id,bookmaker_key,market_key,outcome_name
      HAVING MAX(CASE WHEN capture_rank=2 THEN price END) IS NOT NULL
    )
    SELECT *, ROUND(latest_price-previous_price,6) AS price_change,
      CASE WHEN previous_price=0 THEN NULL
        ELSE ROUND((latest_price-previous_price)*100.0/previous_price,4) END AS change_pct
    FROM paired ORDER BY ABS(CASE WHEN previous_price=0 THEN 0
      ELSE (latest_price-previous_price)*100.0/previous_price END) DESC
    LIMIT ?
    """
    with db() as c:
        rows = c.execute(sql,(sport_key,limit)).fetchall()
    out=[]
    for row in rows:
        d=dict(row)
        pct=d["change_pct"] or 0
        d["direction"]="赔率上升" if d["price_change"]>0 else ("赔率下降" if d["price_change"]<0 else "赔率不变")
        d["interpretation"]="报价上调" if d["price_change"]>0 else ("报价下调" if d["price_change"]<0 else "本次与上次报价相同")
        if abs(pct) >= min_change_pct:
            out.append(d)
    return {"status":"ok","sport_key":sport_key,"count":len(out),"movements":out,
      "note":"仅比较最近两次已保存的不同采集快照。赔率变化是报价变化，不代表真实投注资金流，也不能单独作为投注结论。"}

@app.get("/api/bookmakers")
def bookmakers(sport_key: str = "soccer_epl", limit: int = Query(1000, ge=1, le=5000)):
    with db() as c:
        rows=c.execute("""
          SELECT event_id,MAX(home_team) home_team,MAX(away_team) away_team,
            market_key,outcome_name,bookmaker_key,MAX(bookmaker_title) bookmaker_title,
            price,MAX(captured_at) captured_at
          FROM odds_snapshots WHERE sport_key=? AND captured_at=(
            SELECT MAX(s2.captured_at) FROM odds_snapshots s2
            WHERE s2.sport_key=odds_snapshots.sport_key)
          GROUP BY event_id,market_key,outcome_name,bookmaker_key,price
          ORDER BY home_team,away_team,outcome_name LIMIT ?""",(sport_key,limit)).fetchall()
    return {"status":"ok","sport_key":sport_key,"count":len(rows),"quotes":[dict(x) for x in rows]}

@app.get("/api/usage")
def usage():
    return {"status":"ok","note":"额度以最近一次 The Odds API 响应头为准；请查看 /api/ingest 返回的 quota 字段。"}

HTML = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>盘赔雷达 0.8.2</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f9;color:#172033;font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif}
.wrap{max-width:980px;margin:auto;padding:18px}.hero{background:linear-gradient(135deg,#13233f,#24558b);color:white;padding:22px;border-radius:18px}
h1{font-size:24px;margin:0 0 6px}.sub{opacity:.8;font-size:13px}.panel{background:white;border-radius:14px;padding:15px;margin-top:14px;box-shadow:0 3px 14px #1720330c}
.controls{display:flex;gap:9px;flex-wrap:wrap;margin-top:15px}select,button,a.btn{border:1px solid #d8deea;border-radius:10px;padding:11px 13px;background:white;color:#172033;font-size:14px;text-decoration:none}
button.primary{background:#1769c2;color:white;border:0}.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:9px}.stat{background:#f5f8fc;border-radius:12px;padding:13px}.num{font-size:25px;font-weight:750}.muted{color:#667085;font-size:12px}
.item{border-top:1px solid #edf0f5;padding:12px 0}.tag{display:inline-block;padding:3px 8px;border-radius:20px;background:#fff2d8;color:#875500;font-size:12px}.good{background:#e7f7ee;color:#167044}.bad{background:#ffebeb;color:#b42318}
h2{font-size:17px;margin:0 0 10px}.line{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap}.warn{background:#fff8e8;border:1px solid #f4dfae;padding:10px;border-radius:10px;font-size:12px;color:#765000}
@media(max-width:560px){.wrap{padding:12px}.stats{grid-template-columns:repeat(3,1fr)}.num{font-size:21px}}
</style></head><body><div class="wrap">
<div class="hero"><h1>盘赔雷达 0.8.2</h1><div class="sub">足球赔率变化监控 · 中文看板</div>
<div class="controls"><select id="sport"><option value="soccer_epl">英超</option><option value="soccer_france_ligue_one">法甲</option><option value="soccer_germany_bundesliga">德甲</option><option value="soccer_spain_la_liga">西甲</option><option value="soccer_italy_serie_a">意甲</option></select>
<select id="threshold"><option value="0">全部变化</option><option value="0.5">变化≥0.5%</option><option value="1" selected>变化≥1%</option><option value="2">变化≥2%</option><option value="5">变化≥5%</option></select>
<button class="primary" onclick="refresh()">刷新分析</button><a class="btn" href="/docs">接口文档</a></div></div>
<div class="panel"><div class="muted">只读取已保存快照，不会触发新的赔率采集。</div><div class="stats" style="margin-top:12px">
<div class="stat"><div class="num" id="total">-</div><div class="muted">符合筛选</div></div><div class="stat"><div class="num" id="up">-</div><div class="muted">赔率上升</div></div><div class="stat"><div class="num" id="down">-</div><div class="muted">赔率下降</div></div></div>
<div id="summary" class="muted" style="margin-top:12px">等待读取…</div></div>
<div class="panel"><h2>异常变化预警</h2><div id="alerts" class="muted">等待分析…</div></div>
<div class="panel"><h2>赔率变化明细</h2><div id="list" class="muted">等待读取…</div></div>
<div class="panel"><h2>博彩公司报价对比</h2><div id="books" class="muted">点击刷新分析后读取最新报价。</div></div>
<div class="warn" style="margin-top:14px">说明：赔率变化仅代表数据商报价变化，不代表真实投注资金流。异常提示是数据筛查，不是投注建议；数据取决于已采集快照。</div>
</div>
<script>
const $=id=>document.getElementById(id);
function esc(s){return String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
async function refresh(){
 const sport=$("sport").value, min=$("threshold").value;
 $("summary").textContent="正在读取已保存快照…";
 try{
  const [m,b]=await Promise.all([
   fetch(`/api/movements?sport_key=${encodeURIComponent(sport)}&min_change_pct=${min}&limit=1000`).then(r=>r.json()),
   fetch(`/api/bookmakers?sport_key=${encodeURIComponent(sport)}&limit=1000`).then(r=>r.json())
  ]);
  const rows=m.movements||[], up=rows.filter(x=>x.price_change>0).length, down=rows.filter(x=>x.price_change<0).length;
  $("total").textContent=rows.length;$("up").textContent=up;$("down").textContent=down;
  $("summary").textContent=`${sport} · 已读取 ${rows.length} 条赔率比较记录`;
  const alerts=rows.filter(x=>Math.abs(Number(x.change_pct||0))>=5);
  $("alerts").innerHTML=alerts.length?alerts.slice(0,30).map(x=>`<div class="item"><span class="tag bad">大幅变化 ${Number(x.change_pct).toFixed(2)}%</span><b> ${esc(x.home_team)} vs ${esc(x.away_team)}</b><div class="muted">${esc(x.bookmaker_title)} · ${esc(x.outcome_name)}：${x.previous_price} → ${x.latest_price}</div></div>`).join(""):"暂无达到5%的异常报价变化。";
  $("list").innerHTML=rows.length?rows.slice(0,150).map(x=>`<div class="item"><div class="line"><b>${esc(x.home_team)} vs ${esc(x.away_team)}</b><span class="tag ${x.price_change===0?'good':(x.price_change>0?'':'bad')}">${esc(x.direction)} ${Number(x.change_pct||0).toFixed(2)}%</span></div><div class="muted">${esc(x.bookmaker_title)} · ${esc(x.market_key)} · ${esc(x.outcome_name)}</div><div>${x.previous_price} → <b>${x.latest_price}</b></div></div>`).join(""):"暂无达到筛选条件的赔率变化。可切换“全部变化”查看，或等待下一次采集。";
  const quotes=b.quotes||[];
  $("books").innerHTML=quotes.length?quotes.slice(0,100).map(x=>`<div class="item"><b>${esc(x.home_team)} vs ${esc(x.away_team)}</b><div class="muted">${esc(x.outcome_name)} · ${esc(x.bookmaker_title)}</div><b>${x.price}</b></div>`).join(""):"暂无博彩公司报价数据。";
 }catch(e){$("summary").textContent="读取失败："+e;}
}
refresh();
</script></body></html>"""
