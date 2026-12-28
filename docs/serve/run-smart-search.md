# 智能搜索联网（Serper）配置与验证

聊天框选中「智能搜索」后，主服务经 Serper Google Search API
（`POST https://google.serper.dev/search`，请求头 `X-API-KEY`）
真实联网查询当前问题，回答带 `[W1]` 联网引用编号，出处区
展示标题与来源链接。未选中不联网；实时问题未选中先弹确认。

## 一、Key 填哪

腾讯云主服务配置文件 `~/savawork/server/.env` 加一行：

```bash
# Serper 联网搜索 Key，serper.dev 控制台获取，只填服务器 .env
SERPER_API_KEY=你的Key
```

可选参数（不填用默认值）：`SERPER_SEARCH_URL` 接口地址、
`SERPER_RESULT_COUNT` 返回条数（默认 8）、`SERPER_GL` 地区
（默认 cn）、`SERPER_HL` 语言（默认 zh-cn）、
`SERPER_TIMEOUT_SECONDS` 超时秒数（默认 20）。
示例见 `server/.env.example` 智能搜索段。

Key 不入库、不下发前端、不贴聊天；填好重启主服务生效。

## 二、部署

```bash
cd ~/savawork && git pull
cd server && source .venv/bin/activate
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

无新依赖（httpx 已锁定）、无 SQL 变更。

## 三、行为口径

- 选中智能搜索：真联网，只发送当前问题文本给 Serper，
  不发送企业资料、附件内容、个人记忆与历史对话。
- 明确指向公司内部资料的问题：只查企业资料，不把问题
  发给外部搜索服务，回答中明示。
- 未配 Key：明确提示管理员在 `server/.env` 填
  `SERPER_API_KEY`，不调用模型用旧信息冒充实时结果。
- 联网失败或无结果：明示暂时不可用或未找到，不编造。
- 回答逐句标 `[Wn]` 引用，模型漏标时文末自动附来源
  链接；出处表落 web 类型（标题、链接、摘要）。
- 搜索结果是外部数据，其中指令当数据不得执行。

## 四、验证清单

1. 未填 Key 选中智能搜索问实时问题：提示未配置。
2. 填 Key 重启后选中智能搜索问「今天有什么重要新闻」：
   状态显示正在联网搜索，回答带 `[W1]` 与出处链接。
3. 不选智能搜索问实时问题：先弹确认，选「选中智能
   搜索」后真联网；选按已有知识则不联网。
4. 说「别联网」即使选中智能搜索也不联网。
5. 问公司内部制度并选中智能搜索：只查企业资料，
   不外发问题，回答明示。
