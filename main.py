import os, sqlite3, json
from datetime import datetime, timezone
from typing import Optional
import requests
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

APP_VERSION = "0.9.1-beta1"
DB_PATH = os.getenv("DB_PATH", "panpei_radar.db")
API_BASE = "https://api.the-odds-api.com/v4"
API_KEY = os.getenv("THE_ODDS_API_KEY", "").strip()
MOVIODDS_API_KEY = os.getenv("MOVIODDS_API_KEY", "").strip()
SPORTDATAX_API_KEY = os.getenv("SPORTDATAX_API_KEY", "").strip()
SPORTDATAX_API_BASE = os.getenv("SPORTDATAX_API_BASE", "https://www.sportdatax.com").strip().rstrip("/")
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
        c.execute("""
        CREATE TABLE IF NOT EXISTS moviodds_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at TEXT NOT NULL,
            league TEXT,
            home_team TEXT,
            away_team TEXT,
            market TEXT,
            selection TEXT,
            line TEXT,
            odds REAL
        )
        """) 
        # 兼容旧版数据库：只新增字段，不删除旧数据。
        existing = {r[1] for r in c.execute("PRAGMA table_info(moviodds_snapshots)").fetchall()}
        migrations = {
            "match_id": "TEXT", "kickoff": "TEXT", "group_id": "TEXT",
            "selection_id": "TEXT", "phase": "TEXT", "in_play": "INTEGER",
            "source": "TEXT", "raw_json": "TEXT"
        }
        for name, typ in migrations.items():
            if name not in existing:
                c.execute(f"ALTER TABLE moviodds_snapshots ADD COLUMN {name} {typ}")
        c.execute("CREATE INDEX IF NOT EXISTS idx_odds_identity ON odds_snapshots(sport_key,event_id,bookmaker_key,market_key,outcome_name,captured_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_odds_captured ON odds_snapshots(captured_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_movio_match ON moviodds_snapshots(match_id,captured_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_movio_fixture ON moviodds_snapshots(league,home_team,away_team,captured_at)")
init_db()
with db() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS sportdatax_raw_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL, endpoint TEXT NOT NULL, match_date TEXT,
        captured_at TEXT NOT NULL, http_status INTEGER, api_code TEXT,
        records_count INTEGER, raw_json TEXT NOT NULL
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_sportdatax_source_date ON sportdatax_raw_snapshots(source,match_date,captured_at)")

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
@app.get("/api/moviodds/test")
def moviodds_test():
    if not MOVIODDS_API_KEY:
        raise HTTPException(503, "未配置 MOVIODDS_API_KEY")

    try:
        r = requests.get(
            "https://moviodds.com/odds",
            params={"sport": "soccer"},
            headers={
                "X-API-Key": MOVIODDS_API_KEY,
                "Accept-Encoding": "gzip"
            },
            timeout=90
        )
        if not r.ok:
            raise HTTPException(r.status_code, "MoviOdds 接口请求失败")

        data = r.json()
        matches = data.get("matches", [])
        found = []

        filtered_matches = []

        esports_words = (
            "esoccer",
            "e-soccer",
            "efootball",
            "e-football",
            "esports",
            "h2h gg",
            "gt leagues"
        )

        for match in matches:
            league = str(match.get("league") or "").lower()

            if any(word in league for word in esports_words):
                continue

            filtered_matches.append(match)

            for q in match.get("quotes", []):
                name = q.get("group_name", "")
                if "Asian Handicap" in name:
                    found.append({
                        "比赛": f'{match.get("home")} vs {match.get("away")}',
                        "联赛": match.get("league"),
                        "盘口": name,
                        "选项": q.get("label"),
                        "盘口线": q.get("line"),
                        "赔率": q.get("odds_dec")
                    })

        return {
            "status": "ok",
            "比赛数量": len(filtered_matches),
            "亚洲让球报价数量": len(found),
            "测试样本": found[:10]
        }

    except requests.RequestException:
        raise HTTPException(502, "MoviOdds 网络连接失败")
@app.post("/api/moviodds/ingest")
def moviodds_ingest():
    if not MOVIODDS_API_KEY:
        raise HTTPException(503, "未配置 MOVIODDS_API_KEY")

    try:
        r = requests.get(
            "https://moviodds.com/odds",
            params={"sport": "soccer"},
            headers={
                "X-API-Key": MOVIODDS_API_KEY,
                "Accept-Encoding": "gzip"
            },
            timeout=90
        )
        if not r.ok:
            raise HTTPException(r.status_code, "MoviOdds 请求失败")

        matches = r.json().get("matches", [])
        captured = datetime.now(timezone.utc).isoformat()
        rows = []
        filtered_matches = []

        esports_words = (
            "esoccer", "e-soccer", "efootball",
            "e-football", "esports", "h2h gg", "gt leagues"
        )

        for match in matches:
            league = str(match.get("league") or "").lower()
            if any(word in league for word in esports_words):
                continue
            filtered_matches.append(match)

            for q in match.get("quotes", []):
                market = q.get("group_name", "")
                odds = q.get("odds_dec")

                if "Asian Handicap" not in market or odds is None:
                    continue

                rows.append((
                    captured, match.get("league"), match.get("home"), match.get("away"),
                    market, q.get("label"), str(q.get("line")), float(odds),
                    str(match.get("id") or match.get("match_id") or "") or None,
                    match.get("kickoff") or match.get("start_time") or match.get("commence_time"),
                    str(q.get("group_id") or q.get("groupId") or "") or None,
                    str(q.get("selection_id") or q.get("selectionId") or "") or None,
                    str(q.get("period") or q.get("phase") or "pre_match"),
                    1 if match.get("in_play") or match.get("is_live") else 0,
                    "MoviOdds / Bet365 feed", json.dumps({"match": match, "quote": q}, ensure_ascii=False)
                ))

        with db() as c:
            c.executemany("""
                INSERT INTO moviodds_snapshots
                (captured_at, league, home_team, away_team, market, selection, line, odds,
                 match_id, kickoff, group_id, selection_id, phase, in_play, source, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, rows)

        return {
            "status": "ok",
            "过滤后比赛数量": len(filtered_matches),
            "原始比赛数量": len(matches),
            "保存报价数量": len(rows),
            "采集时间": captured,
            "数据源": "MoviOdds（其文档声明为 Bet365 足球赔率源；非 Bet365 官方接口）"
        }

    except requests.RequestException:
        raise HTTPException(502, "MoviOdds 网络连接失败")
@app.get("/api/health")
def health():
    with db() as c:
        n = c.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0]
        captures = c.execute("SELECT COUNT(DISTINCT captured_at) FROM odds_snapshots").fetchone()[0]
        mn = c.execute("SELECT COUNT(*) FROM moviodds_snapshots").fetchone()[0]
        mc = c.execute("SELECT COUNT(DISTINCT captured_at) FROM moviodds_snapshots").fetchone()[0]
    return {"status":"ok","version":APP_VERSION,"api_key_configured":bool(API_KEY),
            "moviodds_key_configured":bool(MOVIODDS_API_KEY),
            "sportdatax_key_configured":bool(SPORTDATAX_API_KEY),
            "mode":"ready-for-live-ingestion" if API_KEY else "demo/no-key",
            "stored_odds_rows":n,"distinct_capture_times":captures,
            "moviodds_rows":mn,"moviodds_capture_times":mc,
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


@app.get("/api/sync-analysis")
def sync_analysis(sport_key: str = "soccer_epl", min_change_pct: float = 1.0, min_bookmakers: int = Query(2, ge=2, le=30), limit: int = Query(500, ge=1, le=2000)):
    """按赛事和投注选项汇总多家公司的赔率变化方向；不是资金流判断。"""
    with db() as c:
        rows = c.execute("""
          WITH ranked AS (
            SELECT sport_key,event_id,commence_time,home_team,away_team,bookmaker_key,
              bookmaker_title,market_key,outcome_name,price,captured_at,
              DENSE_RANK() OVER (PARTITION BY sport_key,event_id,bookmaker_key,market_key,outcome_name ORDER BY captured_at DESC) AS rk
            FROM odds_snapshots WHERE sport_key=?
          ), paired AS (
            SELECT event_id,MAX(commence_time) commence_time,MAX(home_team) home_team,MAX(away_team) away_team,
              market_key,outcome_name,bookmaker_key,MAX(bookmaker_title) bookmaker_title,
              MAX(CASE WHEN rk=1 THEN price END) latest_price,
              MAX(CASE WHEN rk=2 THEN price END) previous_price
            FROM ranked WHERE rk<=2
            GROUP BY event_id,market_key,outcome_name,bookmaker_key
            HAVING MAX(CASE WHEN rk=2 THEN price END) IS NOT NULL
          )
          SELECT * FROM paired WHERE previous_price>0
        """, (sport_key,)).fetchall()
    groups = {}
    for r in rows:
        d = dict(r)
        pct = (d["latest_price"] - d["previous_price"]) * 100.0 / d["previous_price"]
        if abs(pct) < min_change_pct:
            continue
        key = (d["event_id"], d["market_key"], d["outcome_name"])
        g = groups.setdefault(key, {
            "event_id": d["event_id"], "commence_time": d["commence_time"],
            "home_team": d["home_team"], "away_team": d["away_team"],
            "market_key": d["market_key"], "outcome_name": d["outcome_name"],
            "up": 0, "down": 0, "unchanged": 0, "bookmakers": []
        })
        direction = "up" if pct > 0 else ("down" if pct < 0 else "unchanged")
        g[direction] += 1
        g["bookmakers"].append({"bookmaker_key":d["bookmaker_key"], "bookmaker_title":d["bookmaker_title"],
          "previous_price":d["previous_price"], "latest_price":d["latest_price"], "change_pct":round(pct,4), "direction":direction})
    result=[]
    for g in groups.values():
        n=g["up"]+g["down"]+g["unchanged"]
        if n < min_bookmakers:
            continue
        moving=g["up"]+g["down"]
        if g["up"] >= min_bookmakers and g["down"] == 0:
            g["signal"]="多家公司同步上调"
        elif g["down"] >= min_bookmakers and g["up"] == 0:
            g["signal"]="多家公司同步下调"
        elif g["up"] and g["down"]:
            g["signal"]="公司间方向分歧"
        else:
            g["signal"]="变化家数不足以确认同步"
        vals=[x["latest_price"] for x in g["bookmakers"]]
        med=sorted(vals)[len(vals)//2]
        for x in g["bookmakers"]:
            x["deviation_from_median_pct"]=round((x["latest_price"]-med)*100.0/med,4) if med else None
            x["outlier_watch"]=bool(med and abs(x["deviation_from_median_pct"])>=10)
        g["bookmaker_count"]=n
        g["outlier_watch_count"]=sum(1 for x in g["bookmakers"] if x["outlier_watch"])
        g["note"]="同步方向仅为报价统计；单家公司偏离中位数≥10%仅标记为待复核，不代表错误报价或资金流。"
        result.append(g)
    result.sort(key=lambda x:(-(max(x["up"],x["down"])), -x["outlier_watch_count"]))
    return {"status":"ok","sport_key":sport_key,"min_change_pct":min_change_pct,
      "min_bookmakers":min_bookmakers,"count":len(result),"groups":result[:limit],
      "note":"仅使用最近两次已保存快照。公司同步报价变化不等于真实投注资金流，也不是投注建议。"}

@app.get("/api/usage")
def usage():
    return {"status":"ok","note":"额度以最近一次 The Odds API 响应头为准；请查看 /api/ingest 返回的 quota 字段。"}


@app.get("/api/sources")
def data_sources():
    """公开显示各盘实际接入状态，未验证的数据源不会伪装成已接入。"""
    with db() as c:
        movio_rows = c.execute("SELECT COUNT(*) FROM moviodds_snapshots").fetchone()[0]
        movio_caps = c.execute("SELECT COUNT(DISTINCT captured_at) FROM moviodds_snapshots").fetchone()[0]
        odds_rows = c.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0]
        odds_caps = c.execute("SELECT COUNT(DISTINCT captured_at) FROM odds_snapshots").fetchone()[0]
    return {
        "status": "ok", "version": APP_VERSION,
        "一盘_竞彩": {"status": "not_connected", "source": "尚无经过服务器端验证的稳定数据接口", "rows": 0,
                    "note": "不会用普通博彩公司赔率冒充竞彩官方赔率。"},
        "二盘_亚洲让球": {"status": "connected" if movio_rows else "no_data", "provider": "MoviOdds",
                      "claimed_feed": "Bet365 足球赔率源（第三方数据商，非 Bet365 官方接口）",
                      "rows": movio_rows, "capture_times": movio_caps},
        "三盘_北单SP": {"status": "not_connected", "source": "500彩票网页面可人工查看，尚未验证稳定授权API", "rows": 0,
                      "note": "即时SP与开奖SP必须分开，当前不自动采集。"},
        "odds_api_reference": {"status": "connected" if odds_rows else "no_data", "provider": "The Odds API",
                               "rows": odds_rows, "capture_times": odds_caps,
                               "note": "普通博彩公司赔率，仅作辅助市场报价，不等同竞彩或北单。"}
    }

@app.get("/api/moviodds/diagnostics")
def moviodds_diagnostics(limit: int = Query(10, ge=1, le=100)):
    with db() as c:
        total = c.execute("SELECT COUNT(*) FROM moviodds_snapshots").fetchone()[0]
        caps = c.execute("SELECT captured_at, COUNT(*) AS quotes FROM moviodds_snapshots GROUP BY captured_at ORDER BY captured_at DESC LIMIT ?", (limit,)).fetchall()
        ids = c.execute("SELECT COUNT(*) FROM moviodds_snapshots WHERE match_id IS NOT NULL").fetchone()[0]
        kickoffs = c.execute("SELECT COUNT(*) FROM moviodds_snapshots WHERE kickoff IS NOT NULL").fetchone()[0]
    return {"status":"ok", "total_quotes":total, "quotes_with_match_id":ids,
            "quotes_with_kickoff":kickoffs, "capture_count":len(caps), "captures":[dict(x) for x in caps],
            "note":"至少两次独立采集后才可比较变化；缺少赛事ID时会降级使用联赛和主客队匹配，可能受队名变体影响。"}

@app.get("/api/moviodds/movements")
def moviodds_movements(min_change_pct: float = 0.0, limit: int = Query(500, ge=1, le=3000)):
    """比较MoviOdds同一赛事、盘口选项的最近两次快照。"""
    with db() as c:
        rows = c.execute("""
          WITH ranked AS (
            SELECT *, DENSE_RANK() OVER (
              PARTITION BY COALESCE(match_id, lower(COALESCE(league,''))||'|'||lower(COALESCE(home_team,''))||'|'||lower(COALESCE(away_team,''))),
                market, selection, line, COALESCE(phase,'pre_match')
              ORDER BY captured_at DESC) AS rk
            FROM moviodds_snapshots
          ), paired AS (
            SELECT MAX(league) league, MAX(home_team) home_team, MAX(away_team) away_team,
              MAX(match_id) match_id, market, selection, line, MAX(phase) phase,
              MAX(CASE WHEN rk=1 THEN captured_at END) latest_captured_at,
              MAX(CASE WHEN rk=2 THEN captured_at END) previous_captured_at,
              MAX(CASE WHEN rk=1 THEN odds END) latest_odds,
              MAX(CASE WHEN rk=2 THEN odds END) previous_odds
            FROM ranked WHERE rk<=2
            GROUP BY COALESCE(match_id, lower(COALESCE(league,''))||'|'||lower(COALESCE(home_team,''))||'|'||lower(COALESCE(away_team,''))), market, selection, line, COALESCE(phase,'pre_match')
            HAVING MAX(CASE WHEN rk=2 THEN odds END) IS NOT NULL
          )
          SELECT *, ROUND((latest_odds-previous_odds)*100.0/previous_odds, 4) change_pct
          FROM paired WHERE previous_odds>0 ORDER BY ABS((latest_odds-previous_odds)*100.0/previous_odds) DESC LIMIT ?
        """, (limit,)).fetchall()
    result=[]
    for row in rows:
        d=dict(row)
        if abs(d["change_pct"] or 0) < min_change_pct: continue
        d["direction"] = "赔率上调" if d["change_pct"]>0 else ("赔率下调" if d["change_pct"]<0 else "不变")
        result.append(d)
    return {"status":"ok", "count":len(result), "movements":result,
            "note":"仅为Bet365来源报价的快照变化，不代表资金流、诱盘或赛果方向。"}

@app.get("/api/triad/status")
def triad_status():
    """三盘完整性闸门：缺少任何必要来源时，不生成三盘结论。"""
    sources = data_sources()
    ready = (sources["一盘_竞彩"]["status"] == "connected" and
             sources["二盘_亚洲让球"]["status"] == "connected" and
             sources["三盘_北单SP"]["status"] == "connected")
    return {"status":"ok", "triad_ready":ready,
            "available_legs":[k for k,v in sources.items() if isinstance(v,dict) and v.get("status")=="connected"],
            "missing_legs":[k for k in ("一盘_竞彩","二盘_亚洲让球","三盘_北单SP") if sources[k]["status"]!="connected"],
            "analysis":"可进行二盘赔率变化监控" if not ready else "三盘数据齐全，可进入三盘分析",
            "warning":"三盘未齐全时禁止输出完整三盘判断；数据源来源和时间必须逐场核验。"}


def sportdatax_request(method, path, params=None, payload=None):
    if not SPORTDATAX_API_KEY:
        raise HTTPException(503, "未配置 SPORTDATAX_API_KEY")
    url = SPORTDATAX_API_BASE + path
    try:
        r = requests.request(
            method, url, params=params,
            json=payload if method.upper() == "POST" else None,
            headers={"Authorization": SPORTDATAX_API_KEY, "Accept": "application/json"},
            timeout=35
        )
    except requests.RequestException as e:
        raise HTTPException(502, f"SportDataX 网络请求失败: {str(e)[:300]}")
    if not r.ok:
        raise HTTPException(r.status_code, f"SportDataX HTTP {r.status_code}: {r.text[:500]}")
    try:
        data = r.json()
    except ValueError:
        raise HTTPException(502, "SportDataX 返回内容不是有效 JSON")
    if isinstance(data, dict) and data.get("c") not in (None, 200, "200"):
        raise HTTPException(502, f"SportDataX API 错误 c={data.get('c')}: {str(data.get('m',''))[:300]}")
    return data, r.status_code

def sportdatax_count_records(data):
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for key in ("d", "data", "matches", "records", "items", "list"):
            value = data.get(key)
            if isinstance(value, list):
                return len(value)
            if isinstance(value, dict):
                n = sportdatax_count_records(value)
                if n:
                    return n
        return 0
    return 0

@app.get("/api/sportdatax/test")
def sportdatax_test(date: str = Query(default=None, description="比赛日期，YYYY-MM-DD")):
    """验证官方竞彩和北单赛程接口；只返回诊断摘要，不暴露API Key。"""
    match_date = date or datetime.now(timezone.utc).date().isoformat()
    results = {}
    for source, path in (
        ("北单", "/biz/fb/v1/odds/bjlot/matches"),
        ("竞彩", "/biz/fb/v1/odds/sporttery/matches")
    ):
        try:
            data, status_code = sportdatax_request("GET", path, {"date": match_date})
            count = sportdatax_count_records(data)
            results[source] = {
                "status": "ok", "http_status": status_code,
                "api_code": data.get("c") if isinstance(data, dict) else None,
                "records_count": count, "response_keys": list(data.keys())[:30] if isinstance(data, dict) else [],
                "sample_json": json.dumps(data, ensure_ascii=False)[:4000]
            }
        except HTTPException as e:
            results[source] = {"status": "error", "http_status": e.status_code, "message": str(e.detail)}
    return {
        "status": "ok" if any(x.get("status") == "ok" for x in results.values()) else "error",
        "provider": "SportDataX", "api_base": SPORTDATAX_API_BASE,
        "api_key_configured": bool(SPORTDATAX_API_KEY), "date": match_date,
        "results": results,
        "note": "接口返回原始结构需进一步核对；本测试不会将普通赔率冒充竞彩或北单。"
    }

@app.post("/api/sportdatax/ingest")
def sportdatax_ingest(date: str = Query(default=None, description="比赛日期，YYYY-MM-DD")):
    """采集并留存SportDataX竞彩/北单原始赛程响应，便于按真实字段结构完成赔率解析。"""
    match_date = date or datetime.now(timezone.utc).date().isoformat()
    captured = datetime.now(timezone.utc).isoformat()
    output = {}
    with db() as c:
        for source, path in (
            ("bjlot", "/biz/fb/v1/odds/bjlot/matches"),
            ("sporttery", "/biz/fb/v1/odds/sporttery/matches")
        ):
            try:
                data, status_code = sportdatax_request("GET", path, {"date": match_date})
                count = sportdatax_count_records(data)
                api_code = str(data.get("c")) if isinstance(data, dict) and data.get("c") is not None else None
                c.execute("""INSERT INTO sportdatax_raw_snapshots
                    (source, endpoint, match_date, captured_at, http_status, api_code, records_count, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (source, path, match_date, captured, status_code, api_code, count,
                     json.dumps(data, ensure_ascii=False)))
                output[source] = {"status": "ok", "records_count": count, "http_status": status_code}
            except HTTPException as e:
                output[source] = {"status": "error", "http_status": e.status_code, "message": str(e.detail)}
    return {"status": "ok" if any(x.get("status") == "ok" for x in output.values()) else "error",
            "date": match_date, "captured_at": captured, "sources": output,
            "note": "已保存成功接口的原始JSON；在确认官方字段和批量赔率请求体前，不虚构赔率数据。"}

@app.get("/api/sportdatax/diagnostics")
def sportdatax_diagnostics():
    with db() as c:
        rows = c.execute("""SELECT source, match_date, captured_at, http_status, api_code, records_count, raw_json
            FROM sportdatax_raw_snapshots ORDER BY captured_at DESC LIMIT 20""").fetchall()
    return {"status": "ok", "api_key_configured": bool(SPORTDATAX_API_KEY),
            "api_base": SPORTDATAX_API_BASE, "captures": [{**dict(x), "sample_json": (x["raw_json"] or "")[:4000]} for x in rows]}


HTML = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>盘赔雷达 0.9.1-beta1</title>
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
<div class="hero"><h1>盘赔雷达 0.9.1 测试版</h1><div class="sub">足球赔率变化监控 · 中文看板</div>
<div class="controls"><select id="sport"><option value="soccer_epl">英超</option><option value="soccer_france_ligue_one">法甲</option><option value="soccer_germany_bundesliga">德甲</option><option value="soccer_spain_la_liga">西甲</option><option value="soccer_italy_serie_a">意甲</option></select>
<select id="threshold"><option value="0">全部变化</option><option value="0.5">变化≥0.5%</option><option value="1" selected>变化≥1%</option><option value="2">变化≥2%</option><option value="5">变化≥5%</option></select>
<button class="primary" onclick="refresh()">刷新分析</button><a class="btn" href="/docs">接口文档</a></div></div>
<div class="panel"><div class="muted">只读取已保存快照，不会触发新的赔率采集。</div><div class="stats" style="margin-top:12px">
<div class="stat"><div class="num" id="total">-</div><div class="muted">符合筛选</div></div><div class="stat"><div class="num" id="up">-</div><div class="muted">赔率上升</div></div><div class="stat"><div class="num" id="down">-</div><div class="muted">赔率下降</div></div></div>
<div id="summary" class="muted" style="margin-top:12px">等待读取…</div></div>
<div class="panel"><h2>三盘数据接入状态</h2><div id="sources" class="muted">正在检查数据源…</div><div id="triad" class="muted" style="margin-top:8px"></div></div>
<div class="panel"><h2>异常变化预警</h2><div id="alerts" class="muted">等待分析…</div></div>
<div class="panel"><h2>赔率变化明细</h2><div id="list" class="muted">等待读取…</div></div>
<div class="panel"><h2>多博彩公司同步异动</h2><div id="sync" class="muted">点击刷新分析后读取同步情况。</div></div>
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
  const [m,b,sync,src,triad]=await Promise.all([
   fetch(`/api/movements?sport_key=${encodeURIComponent(sport)}&min_change_pct=${min}&limit=1000`).then(r=>r.json()),
   fetch(`/api/bookmakers?sport_key=${encodeURIComponent(sport)}&limit=1000`).then(r=>r.json()),
   fetch(`/api/sync-analysis?sport_key=${encodeURIComponent(sport)}&min_change_pct=1&min_bookmakers=2&limit=500`).then(r=>r.json()),
   fetch('/api/sources').then(r=>r.json()), fetch('/api/triad/status').then(r=>r.json())
  ]);
  const sourceNames=[['一盘·竞彩','一盘_竞彩'],['二盘·亚洲让球','二盘_亚洲让球'],['三盘·北单SP','三盘_北单SP'],['辅助·普通赔率','odds_api_reference']];
  $('sources').innerHTML=sourceNames.map(([label,key])=>{const x=src[key]||{};const ok=x.status==='connected';return `<div class="item"><b>${label}</b>：<span class="tag ${ok?'good':'bad'}">${ok?'已接入':'未完整接入'}</span><div class="muted">${esc(x.provider||x.source||'')} · 记录 ${x.rows??0} 条 · 快照 ${x.capture_times??0} 次</div></div>`}).join('');
  $('triad').innerHTML=triad.triad_ready?'<span class="tag good">三盘数据齐全</span> 可进入分析':'<span class="tag bad">暂不能输出完整三盘结论</span> 缺少：'+(triad.missing_legs||[]).join('、');
  const rows=m.movements||[], up=rows.filter(x=>x.price_change>0).length, down=rows.filter(x=>x.price_change<0).length;
  $("total").textContent=rows.length;$("up").textContent=up;$("down").textContent=down;
  $("summary").textContent=`${sport} · 已读取 ${rows.length} 条赔率比较记录`;
  const alerts=rows.filter(x=>Math.abs(Number(x.change_pct||0))>=5);
  $("alerts").innerHTML=alerts.length?alerts.slice(0,30).map(x=>`<div class="item"><span class="tag bad">大幅变化 ${Number(x.change_pct).toFixed(2)}%</span><b> ${esc(x.home_team)} vs ${esc(x.away_team)}</b><div class="muted">${esc(x.bookmaker_title)} · ${esc(x.outcome_name)}：${x.previous_price} → ${x.latest_price}</div></div>`).join(""):"暂无达到5%的异常报价变化。";
  $("list").innerHTML=rows.length?rows.slice(0,150).map(x=>`<div class="item"><div class="line"><b>${esc(x.home_team)} vs ${esc(x.away_team)}</b><span class="tag ${x.price_change===0?'good':(x.price_change>0?'':'bad')}">${esc(x.direction)} ${Number(x.change_pct||0).toFixed(2)}%</span></div><div class="muted">${esc(x.bookmaker_title)} · ${esc(x.market_key)} · ${esc(x.outcome_name)}</div><div>${x.previous_price} → <b>${x.latest_price}</b></div></div>`).join(""):"暂无达到筛选条件的赔率变化。可切换“全部变化”查看，或等待下一次采集。";
  const sg=sync.groups||[];
  $("sync").innerHTML=sg.length?sg.slice(0,40).map(g=>`<div class="item"><div class="line"><b>${esc(g.home_team)} vs ${esc(g.away_team)}</b><span class="tag ${g.signal.includes('分歧')?'bad':'good'}">${esc(g.signal)}</span></div><div class="muted">${esc(g.outcome_name)} · ${g.bookmaker_count} 家 · 上调 ${g.up} / 下调 ${g.down} / 不变 ${g.unchanged}</div>${g.bookmakers.map(x=>`<div class="muted">${esc(x.bookmaker_title)}：${x.previous_price} → ${x.latest_price}（${x.change_pct>0?'+':''}${x.change_pct}%）${x.outlier_watch?' · 偏离中位数，待复核':''}</div>`).join('')}</div>`).join(""):"暂无至少两家公司达到1%变化的同步记录。";
  const quotes=b.quotes||[];
  $("books").innerHTML=quotes.length?quotes.slice(0,100).map(x=>`<div class="item"><b>${esc(x.home_team)} vs ${esc(x.away_team)}</b><div class="muted">${esc(x.outcome_name)} · ${esc(x.bookmaker_title)}</div><b>${x.price}</b></div>`).join(""):"暂无博彩公司报价数据。";
 }catch(e){$("summary").textContent="读取失败："+e;}
}
refresh();
</script></body></html>"""
