# 批量问答测评执行说明

一句句在桌面端测太慢时，用测评脚本批量把题集发给主服务聊天接口，
逐题记录路由、回答、引用、耗时与自动判定，生成 Markdown + JSON 报告。
把 Markdown 报告文件发回，即可按题定位误路由、误拒答、引用不对、
要点缺失，再逐项修复。脚本只用 Python 标准库，不装任何依赖，
不引入 LangSmith 等外部平台，企业数据不外发。

## 文件位置

- 脚本：`server/scripts/eval_qa.py`
- 默认题集：`server/eval/questions.jsonl`（真实资料 60 题：
  技术 15、人力 10、财务 15、行政 15、应拒答 5）
- 示例题集：`server/eval/questions.example.jsonl`（30 题：行政制度、
  报销查资料、应拒答、工具/定时、附件、联网、普通聊天；
  用 `--questions eval/questions.example.jsonl` 显式指定）
- 报告输出：`server/eval/reports/eval-时间戳.md` 与同名 `.json`

## 前提

- 主服务已启动，模型、向量、重排序、解析服务正常。
- 资料库已有示例题对应的行政制度资料并解析入库；换自己的资料时，
  先按下面「题集格式」改题集再跑。
- 测评账号能登录；测知识题时账号须对资料有可见权限
  （管理员账号可看全部）。

## 第一步：拉代码

在腾讯云执行（Mac 上跑则跳过，基址改公网地址见第三步）：

```bash
cd ~/savawork && git pull --ff-only
```

## 第二步：设置凭据环境变量

凭据只走环境变量，不写进脚本、不写进题集、不发聊天。
二选一：邮箱密码登录，或直接给已有 access 令牌。

```bash
export SAVAWORK_EMAIL="你的登录邮箱"
export SAVAWORK_PASSWORD="你的登录密码"
```

或：

```bash
export SAVAWORK_ACCESS_TOKEN="桌面端登录后的 access 令牌"
```

可选：指定模型（不设自动取企业默认对话模型）、改基址
（Mac 上跑时指向腾讯云公网）：

```bash
export SAVAWORK_MODEL_ID="mdl_开头的模型标识"
export SAVAWORK_BASE_URL="http://118.25.113.146:8000/api/v1"
```

## 第三步：先跑 3 题冒烟

```bash
cd ~/savawork/server && python3 scripts/eval_qa.py --limit 3
```

预期：逐题打印通过/未通过、路线与耗时，最后生成报告并打印路径。
登录失败先核对邮箱密码与主服务是否启动；无可用模型先在
管理 → 企业模型启用一个对话模型。

## 第四步：跑完整题集

```bash
cd ~/savawork/server && python3 scripts/eval_qa.py
```

单题默认等 300 秒，模型慢时加 `--timeout 600`；
默认跑真实资料 60 题，用自己的题集加 `--questions eval/你的题集.jsonl`；
报告目录加 `--out-dir eval/reports`（默认即此）。

## 第五步：看报告并发回

打开 `server/eval/reports/` 下最新 `eval-*.md`：

- 顶部汇总：总题数、通过、未通过、接口错误数。
- 汇总表：每题结果、实际路线、要点命中率、引用条数、是否拒答、耗时。
- 逐题详情（未通过在前）：期望与实际对照、引用标题、回答原文。
- 把 Markdown 报告文件发回，即可按题号逐项修复；
  JSON 报告供脚本二次分析，不必发。

## 题集格式

JSONL 每行一题，`#` 开头为注释行：

| 字段 | 说明 |
| --- | --- |
| `id` | 题号，必填，报告定位用 |
| `question` | 问题，必填 |
| `expectedPoints` | 期望要点列表，逐个查是否出现在回答里 |
| `expectedSources` | 期望引用文件名/标题片段，查引用标题是否包含 |
| `expectRefusal` | true 表示应拒答/明示无依据 |
| `kind` | `chat` 或 `task`，工具/定时类题用 `task` |
| `smartSearch` | true 打开智能搜索（联网题） |
| `expectedRoute` | 期望主路线 general/attachment/knowledge/web/tool |

判定口径：要点命中率、引用是否含期望文件、拒答是否正确、
路线是否一致，全部已配置判定通过才算通过。期望附件路线且
实际等待上传附件算正确分流、按通过计；权限拒答（无权查看、
绕过权限拦截）算拒答。自动判定只作筛查，最终以报告里回答
原文人工复核为准。

## 注意事项

- 每题新建独立会话，会在聊天列表留下「测评 题号」会话，
  测完可批量删除，不影响正式对话。
- 工具类题可能真实创建定时任务或触发工具，跑前确认题集内容；
  示例题集的定时题会建真实定时任务，测完到定时任务页删除。
- 附件题不带真实附件，测的是未上传时是否正确提示等附件；
  带附件测评后续再扩展。
- 报告含回答原文与引用标题，按企业资料同等保管，不外发。
