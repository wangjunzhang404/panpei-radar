盘赔雷达 0.7.0｜安卓手机部署说明

本版本新增：
1. /api/sports：读取 The Odds API 可用赛事列表，并筛选足球赛事。
2. /api/fixtures：按足球 sport_key 获取当前赔率。
3. /api/ingest：手动采集并将赔率快照写入 SQLite。
4. /api/odds：读取已保存赔率快照。
5. /api/usage：验证 API Key 并读取最近一次额度响应头。
6. /api/health：显示版本、密钥是否配置、已保存记录数。

安全：
- 不要把 API Key 写入 GitHub 文件。
- 在 Render Environment 中设置 THE_ODDS_API_KEY。
- 本版本从 x-api-key 请求头发送密钥。
- 若此前密钥曾发在聊天中，建议在 The Odds API 后台轮换密钥。

安卓手机更新步骤：
A. 下载并解压此 ZIP。
B. 打开 GitHub 仓库 panpei-radar。
C. 逐个替换仓库中的 main.py、requirements.txt、Dockerfile、render.yaml。
D. README_手机部署说明.txt 可上传作说明，也可不上传。
E. Commit changes 提交到 main 分支。
F. Render 若未自动部署，在服务页选择 Manual Deploy > Deploy latest commit。
G. 等待 Live 后打开：
   https://panpei-radar.onrender.com/api/health
   版本应为 0.7.0。
H. 打开：
   https://panpei-radar.onrender.com/api/sports
   检查返回的 soccer_ 开头赛事列表。
I. 选一个实际返回的 sport key，例如 soccer_epl（若列表中存在），在浏览器打开：
   https://panpei-radar.onrender.com/api/fixtures?sport_key=soccer_epl
   这会消耗赔率额度。先只测试一次。
J. 如需保存快照，在浏览器打开：
   https://panpei-radar.onrender.com/api/ingest?sport_key=soccer_epl
   注意：该接口为 POST；用手机浏览器直接打开会发送 GET，不能执行。可使用 API 文档页：
   https://panpei-radar.onrender.com/docs
   找到 POST /api/ingest，点 Try it out，再 Execute。

额度与运行限制：
- /sports 列表接口官方说明不消耗额度。
- /odds 赔率接口会按 regions × markets 计费；本版默认 regions=uk、markets=h2h，先小范围测试。
- Render 免费 Web Service 会休眠，不能保证全天定时采集。
- 免费实例本地 SQLite 文件可能在重启/重新部署后丢失；正式长期保存需要持久化磁盘或外部数据库。
- Bet365 是否覆盖由 The Odds API 实际返回的 bookmakers 决定，不作预先保证。
- 赔率快照不是投注量或真实资金流。
