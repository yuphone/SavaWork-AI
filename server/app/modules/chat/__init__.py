"""聊天任务域包（chat）。

对应接口契约 docs/api/paths/chat.yaml 第一版 14 接口，域内分
接口层 router、业务层 service、数据层 models、出入参 schemas、
意图路由 router_intent、上下文 context、附件 attachments、
事件 events 与模型流式 generation。分享、导出与动态推荐后续
实现。域间只通过业务层接口调用，不跨域直查表。
"""
