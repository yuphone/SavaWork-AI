# 批量删除测评会话执行说明

批量问答测评每题新建一个独立会话，多轮测评后聊天列表堆满
「测评 题号」「新对话」「新任务」窗口。用清理脚本调主服务
接口，按标题或首问与测评题集匹配，列出待删清单，人工确认后
逐个删除，不动正式对话。脚本只用 Python 标准库，不装依赖。

## 文件位置

- 脚本：`server/scripts/clean_eval_conversations.py`
- 默认题集：`server/eval/questions.jsonl` 加
  `server/eval/questions.example.jsonl`（两套都匹配，
  示例题集不存在时只用真实题集）
- 匹配口径：标题为「测评 题号」、标题为问题全文或前缀截断、
  或通用名（新对话/新任务/空标题）会话的首条用户消息与题集
  某题问题全文相同。通用名但首问对不上题集的一律保留。

## 前提

- 主服务已启动。
- 用测评时同一账号登录，脚本只删本人会话。

## 第一步：拉代码

在腾讯云执行（Mac 上跑则跳过，基址改公网地址见第二步）：

```bash
cd ~/savawork && git pull --ff-only
```

## 第二步：设置凭据环境变量

凭据只走环境变量，不写进脚本、不发聊天。二选一：

```bash
export SAVAWORK_EMAIL="你的登录邮箱"
export SAVAWORK_PASSWORD="你的登录密码"
```

或已有双令牌（401 时先刷新、失败再用邮箱密码重登）：

```bash
export SAVAWORK_ACCESS_TOKEN="桌面端登录后的 access 令牌"
export SAVAWORK_REFRESH_TOKEN="桌面端登录后的 refresh 令牌"
```

Mac 上跑时基址指向腾讯云公网：

```bash
export SAVAWORK_BASE_URL="http://118.25.113.146:8000/api/v1"
```

## 第三步：先看待删清单（不删）

```bash
cd ~/savawork/server && python3 scripts/clean_eval_conversations.py --dry-run
```

预期：打印本人会话总数、待删测评会话清单（类型、标题、
题号、匹配方式、会话 id），最后提示未删除。核对清单里
没有正式对话再进下一步；通用名空会话默认不列入，确认
也要清时加 `--include-empty` 一起看。

## 第四步：确认删除

```bash
cd ~/savawork/server && python3 scripts/clean_eval_conversations.py
```

脚本再次列出待删清单，输入 `DELETE` 后回车才逐个删除；
输错或直接回车取消，一条不删。删除是服务端逻辑删除，
逐个打印已删除/失败，结束汇总成功与失败数；个别失败
不中断其余，修好原因后重跑即可（已删的不再出现）。

可选参数：

- `--questions eval/你的题集.jsonl`：只按指定题集匹配，
  可多次传合并多个题集。
- `--include-empty`：通用名空会话（新对话/新任务且无
  消息）一并列入待删，默认保留。

## 注意事项

- 只删当前登录账号本人的会话，测评账号与日常账号不同时
  须换测评账号凭据再跑。
- 标题像正式对话、首问对不上题集的会话一律保留，
  宁可漏删不可误删；漏掉的在桌面端手动删。
- 定时任务类测评题真实创建的定时任务不在本脚本范围，
  到定时任务页单独删除。
