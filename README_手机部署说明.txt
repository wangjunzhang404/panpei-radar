盘赔雷达 0.6.1｜GitHub 上传版

本版本用于验证云端服务是否成功启动，不是完整实时赔率采集系统。

上传到 GitHub 私有仓库根目录的文件：
- main.py
- requirements.txt
- Dockerfile
- render.yaml
- README_手机部署说明.txt

部署说明：
1. 在 Render 选择 New + -> Blueprint，连接 GitHub 私有仓库。
2. Render 读取 render.yaml 并创建服务。
3. 暂时没有 The Odds API Key 时，不配置 THE_ODDS_API_KEY 也可以先验证服务。
4. 部署后访问 Render 分配的 HTTPS 地址，页面应显示服务状态 status: ok。
5. /api/health 是健康检查接口。

安全限制：
- 不要把 API Key 放进这些文件、网页或 GitHub。
- 将来拿到密钥后，只能在 Render 服务的 Environment 环境变量中配置。
- 本版本尚未实现赔率采集、定时轮询、数据库持久化或手机推送。
- 免费实例可能休眠，不适合全天候正式监控。
