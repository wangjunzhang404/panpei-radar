import os
from datetime import datetime, timezone
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

API_KEY = os.getenv("THE_ODDS_API_KEY", "")
app = FastAPI(title="盘赔雷达", version="0.6.1")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "version": "0.6.1",
        "api_key_configured": bool(API_KEY),
        "mode": "key-configured-but-not-ingesting" if API_KEY else "demo/no-key",
        "server_time": datetime.now(timezone.utc).isoformat(),
    }

@app.get("/api/fixtures")
def fixtures():
    return {
        "items": [],
        "message": "尚未接入并验证实时赛事数据，不显示虚构赔率。",
    }

@app.get("/api/alerts")
def alerts():
    return {"items": [], "message": "暂无已验证的实时告警。"}

@app.get("/", response_class=HTMLResponse)
def home():
    return HTMLResponse("""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>盘赔雷达 0.6.1</title>
<style>
body{font-family:system-ui;margin:24px auto;padding:0 16px;max-width:760px;background:#f4f6fa;color:#172033}
section{background:white;padding:16px;border-radius:12px;margin:12px 0}
pre{white-space:pre-wrap;overflow-wrap:anywhere}
button{padding:10px 16px;border:0;border-radius:8px;background:#172033;color:white}
small{color:#687386}
</style></head><body>
<h2>盘赔雷达</h2><small>0.6.1 云端连通性检查台</small>
<section><h3>服务状态</h3><pre id="h">检查中…</pre>
<button onclick="loadAll()">刷新</button></section>
<section><h3>赛事</h3><pre id="f">读取中…</pre></section>
<section><h3>告警</h3><pre id="a">读取中…</pre></section>
<p><small>说明：当前版本只验证服务连通性；未接入验证的数据不会冒充真实赔率。</small></p>
<script>
async function loadAll(){
  for(const [path,id] of [['/api/health','h'],['/api/fixtures','f'],['/api/alerts','a']]){
    try{
      const response=await fetch(path);
      if(!response.ok) throw new Error(response.status);
      document.getElementById(id).textContent=JSON.stringify(await response.json(),null,2);
    }catch(error){document.getElementById(id).textContent='连接失败：'+error;}
  }
}
loadAll();
</script></body></html>""")
