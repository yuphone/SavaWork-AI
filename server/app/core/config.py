"""应用配置模块。

用 pydantic-settings 从环境变量与 .env 文件读取配置，
所有连接信息与密钥都走配置，不写死在代码里。
"""

# functools.lru_cache：配置单例缓存，避免重复解析环境变量
from functools import lru_cache

# pydantic-settings 基础配置类与配置字典类型
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """服务端全局配置类。

    字段与 .env.example 一一对应，环境变量名即字段大写形式。
    """

    # pydantic 配置：从 .env 读取、忽略未声明变量、字段名不区分大小写
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    # 应用名，用于日志与接口文档标题
    app_name: str = "SavaWork"
    # 运行环境：development 开发 / production 生产
    app_env: str = "development"
    # 监听地址，默认只听本机，由反向代理对外
    app_host: str = "127.0.0.1"
    # 监听端口
    app_port: int = 8000

    # MySQL 主机地址，唯一事实来源库
    mysql_host: str = "127.0.0.1"
    # MySQL 端口
    mysql_port: int = 3306
    # MySQL 数据库名
    mysql_database: str = "savawork"
    # MySQL 账号
    mysql_user: str = "savawork"
    # MySQL 密码，只从环境变量读，不入库
    mysql_password: str = ""

    # Redis 主机地址，缓存、队列、验证码与令牌状态
    redis_host: str = "127.0.0.1"
    # Redis 端口
    redis_port: int = 6379
    # Redis 密码，无密码为空字符串
    redis_password: str = ""
    # Redis 逻辑库编号
    redis_db: int = 0

    # 双令牌签名密钥，部署时注入随机长字符串
    jwt_secret_key: str = ""
    # access 令牌有效分钟数，契约 30 分钟
    access_token_expire_minutes: int = 30
    # refresh 令牌有效天数，契约 30 天轮换顺延
    refresh_token_expire_days: int = 30
    # 密钥加密主密钥，Fernet 加密模型 Key 与插件密钥；32 字节
    # urlsafe base64，生成方法见 .env.example；未配置或格式非法
    # 时 main 入口启动校验失败拒绝启动，不静默存明文
    encryption_key: str = ""
    # 一次性初始化令牌，部署时配置；为空则进程生成并打印日志，初始化后失效
    setup_token: str = ""

    # 文件存储类型：local 本地目录 / s3 对象存储，配置切换
    file_storage_type: str = "local"
    # 本地文件存储根目录
    file_storage_local_dir: str = "./data/files"
    # S3 兼容存储接入地址，local 时为空
    s3_endpoint: str = ""
    # S3 存储桶名
    s3_bucket: str = ""
    # S3 访问密钥标识
    s3_access_key: str = ""
    # S3 访问密钥，只从环境变量读
    s3_secret_key: str = ""
    # 资料单文件上传大小上限，单位 MB，契约默认 200MB，正式部署可按磁盘与带宽调
    document_max_upload_mb: int = 200
    # 可执行文件扩展名清单，逗号分隔不带点；命中的资料隔离存放不执行不解析，
    # 格式不限不设允许白名单，本清单只决定隔离；魔数识别在知识库业务层
    executable_extensions: str = (
        "exe,dll,com,scr,msi,bat,cmd,sh,bash,zsh,ps1,vbs,wsf,jse,"
        "jar,war,class,apk,ipa,dmg,pkg,deb,rpm,appimage,bin,run,elf,so,dylib,sys,drv,ocx,cpl"
    )

    # 聊天附件单文件大小上限，单位 MB，第一版默认 20MB，服务端配置管理
    chat_attachment_max_mb: int = 20
    # 聊天一条消息最多附件个数，第一版默认 5 个
    chat_attachment_max_count: int = 5
    # 聊天一条消息附件总大小上限，单位 MB，第一版默认 50MB
    chat_attachment_total_max_mb: int = 50
    # 未绑定聊天附件过期小时数，第一版默认 24 小时
    chat_attachment_expire_hours: int = 24
    # 单个聊天附件提取文本最多保存字符数，超过标记截断
    chat_attachment_extracted_text_max_chars: int = 500000
    # Office/PDF 附件经 MinerU 同步解析超时秒数，发送时等待上限
    chat_attachment_parse_timeout_seconds: int = 600
    # 图片附件视觉分析单图大小上限 MB，超过明确提示不送模型
    chat_attachment_image_max_mb: int = 10
    # 长附件会话内临时检索选块字符预算，超预算按问题选块
    chat_attachment_retrieval_budget_chars: int = 24000
    # 聊天单次输入上下文默认预算 token 数，模型窗口更小时按比例收紧
    chat_context_budget_tokens: int = 32000
    # 上下文达到预算的触发压缩百分比，第一版默认 70
    chat_context_compact_trigger_percent: int = 70
    # 压缩后核心摘要目标 token 上限，第一版默认 2000
    chat_context_summary_max_tokens: int = 2000
    # 压缩后保留最近完整轮次原文数，第一版默认 6 轮
    chat_context_recent_rounds: int = 6
    # 最近完整轮次原文 token 上限，超过时从新到旧截取完整轮次
    chat_context_recent_max_tokens: int = 8000
    # 模型流式调用连接超时秒数
    chat_model_connect_timeout_seconds: float = 10.0
    # 模型流式调用首字超时秒数，超过判定模型超时
    chat_model_first_token_timeout_seconds: float = 60.0
    # 模型流式调用总时长上限秒数（单次调用上限；单条
    # 消息多次调用叠加另受下方整条生成总预算约束）
    chat_model_total_timeout_seconds: float = 300.0
    # 单条消息生成链路总时限秒数：检索、摘要、首答与
    # 全部重生成共享同一预算，超时降级明示并落终态，
    # 不让 SSE 无限等待；默认 270 秒，留出终态落库与
    # 事件下发时间，附件同步解析等慢路径同受此约束，
    # 企业确需更长等待时在服务器 .env 调大此项
    chat_generation_total_timeout_seconds: float = 270.0
    # 企业资料证据问答单次模型调用上限秒数：带证据段
    # 的首答与重答实际取本项、整条生成剩余预算、单次
    # 调用上限三者最小值。沾边证据的应拒答问题不应把
    # 整条 270 秒预算耗满才落超时失败（测评 refuse-04
    # 等待 270 秒且正文为证据原文复读）；收紧后要么在
    # 上限内给出带引用回答或明示未找到依据，要么提前
    # 超时落终态，并给可选重生成留出剩余预算。普通聊
    # 天、附件分析与联网回答不带企业证据段，不受本项
    # 约束；企业模型更慢时在服务器 .env 调大本项
    chat_knowledge_generation_timeout_seconds: float = 150.0
    # 企业资料证据问答输出 token 上限：证据回答只需列
    # 结论与引用编号，不需要长篇生成；无上限时小模型
    # 面对无关沾边证据会复读证据原文直至总时限。设为
    # 0 表示不传 max_tokens（恢复供应商默认）；普通聊
    # 天长文写作不受本项约束
    chat_knowledge_max_output_tokens: int = 1536
    # 企业资料证据问答重复惩罚（OpenAI 兼容
    # frequency_penalty，取值 -2 到 2）：抑制小模型逐
    # 字复读证据段的循环生成；设为 0 表示不传该参数，
    # 供应商不支持时在服务器 .env 设 0 关闭
    chat_knowledge_frequency_penalty: float = 0.3
    # 单次可选重生成（强证据纠正、校验重答、骨架重
    # 生成、完整性重答）模型调用上限秒数，实际取本项
    # 与整条生成剩余预算的较小值
    chat_model_regeneration_timeout_seconds: float = 90.0
    # 单条消息可选重生成模型调用次数上限：纠正、校验、
    # 骨架、完整性四类合计封顶，超限改走确定性补齐、
    # 抽取兜底或明示拒答，不再叠加模型调用耗时
    chat_regeneration_max_calls: int = 3
    # SSE 事件短期保留秒数，供断线重连重放
    chat_event_retention_seconds: int = 3600
    # SSE 心跳间隔秒数，注释行不占用业务事件序号
    chat_sse_heartbeat_seconds: float = 15.0
    # 生成中消息超过该秒数且无进程内任务时，恢复检查标记失败
    chat_generation_stale_seconds: int = 600

    # 解析服务适配层地址：同机 http://127.0.0.1:8200，独立 GPU 机改内网地址
    parse_service_url: str = "http://127.0.0.1:8200"
    # 解析服务内部共享密钥，只放服务器 .env，两端一致；为空时内部接口一律 401
    parse_service_key: str = ""
    # 主服务对解析服务可达的基址：签名下载与回调地址以此拼装，
    # 同机 http://127.0.0.1:8000，独立 GPU 机改主服务内网地址
    parse_public_base_url: str = "http://127.0.0.1:8000"
    # 管理员全公司解析档位封顶：flash/basic/standard，预检选档不得超过
    parse_tier_ceiling: str = "standard"
    # 原文件签名下载地址有效分钟数，契约默认 30
    parse_download_expire_minutes: int = 30
    # 解析任务总尝试次数上限，含首次：默认 3（自动重试 2 次）
    parse_max_attempts: int = 3
    # 自动重试退避秒数，逗号分隔，依次用于第 1、2 次重试，默认 1 分钟与 5 分钟
    parse_retry_backoff_seconds: str = "60,300"
    # 解析超时动态计算：基础秒数加每 MB 秒数（或每页秒数），封顶秒数兜底
    parse_timeout_base_seconds: int = 900
    # 超时按原文件大小追加的每 MB 秒数，页数未知时用
    parse_timeout_per_mb_seconds: int = 30
    # 超时按页数追加的每页秒数，上次尝试已知页数时用
    parse_timeout_per_page_seconds: int = 20
    # 单任务超时封顶秒数，默认 2 小时
    parse_timeout_cap_seconds: int = 7200
    # 主服务巡检间隔秒数：捞超时、待重试与未派发任务，默认每分钟
    parse_patrol_interval_seconds: int = 60
    # 摘要后台 worker 轮询间隔秒数与单轮最多处理元素数
    parse_summary_interval_seconds: int = 5
    # 摘要单轮最多处理元素数，防一轮占满 worker
    parse_summary_batch_size: int = 20
    # 摘要模型单次调用超时秒数
    parse_summary_model_timeout_seconds: float = 120.0
    # 结果包下载大小上限 MB，防异常大包打满磁盘
    parse_result_max_mb: int = 500
    # 是否启用主服务内解析巡检与摘要后台 worker；多实例部署只开一台
    parse_worker_enabled: bool = True

    # 企业资料库回收站保留天数：删除进回收站，期满自动物理删除，默认 30 天；
    # 改小会使一批存量回收站资料下一轮巡检即被物理删除，调整前须确认
    document_recycle_retention_days: int = 30
    # 回收站自动清理巡检间隔秒数，默认每小时一轮
    document_recycle_cleanup_interval_seconds: int = 3600
    # 是否启用回收站自动清理 worker；多实例部署只开一台，防多台同时清理
    document_recycle_worker_enabled: bool = True

    # 是否启用知识库检索：向量化 worker、三路召回与问答
    retrieval_enabled: bool = True
    # Milvus 向量库主机，单独服务放 GPU 机时填 WireGuard 内网地址
    milvus_host: str = "127.0.0.1"
    # Milvus 端口
    milvus_port: int = 19530
    # Milvus 鉴权账号，未启用鉴权为空，正式生产启用
    milvus_user: str = ""
    # Milvus 鉴权密码，只放服务器 .env
    milvus_password: str = ""
    # Milvus 集合名前缀，实际集合名带向量维度后缀
    retrieval_collection_prefix: str = "savawork_elements"
    # 向量化 worker 轮询间隔秒数与单批元素数
    retrieval_index_interval_seconds: int = 5
    # 向量化单批元素数
    retrieval_index_batch_size: int = 32
    # 超长元素子块最大字符与重叠字符
    retrieval_chunk_max_chars: int = 800
    # 子块重叠字符
    retrieval_chunk_overlap_chars: int = 100
    # 双路各召回条数、合并候选上限、精排进上下文条数
    retrieval_recall_top_k: int = 40
    # 合并候选上限：查询改写多路融合后取 60 送预过滤，
    # 防规格表行被单路候选挤出；预过滤后才送精排
    retrieval_candidate_top_k: int = 60
    # 精排取前条数进上下文
    retrieval_final_top_k: int = 12
    # 精排相关性使用阈值：逐条过滤，达到才进上下文带引用回答；
    # 默认检索探测下此值决定证据强弱，须用测评集校准后调整
    retrieval_relevance_threshold: float = 0.30
    # 弱证据阈值：精排最高分在此值与使用阈值之间判弱相关，
    # 不用证据回答并明示未找到足够相关依据
    retrieval_weak_threshold: float = 0.10
    # 向量余弦预过滤下限：低于此值且 BM25 不强时不送精排，
    # 避免每个普通问题都把无关候选送重排序模型
    retrieval_vector_min_score: float = 0.45
    # 精排降级时的向量余弦使用下限：无精排分数时门槛更高，
    # 达不到判无足够依据，不拿融合序冒充相关性
    retrieval_degraded_vector_min_score: float = 0.60
    # 向量重排序模型调用超时秒数
    retrieval_model_timeout_seconds: float = 60.0
    # Milvus 调用超时秒数
    retrieval_milvus_timeout_seconds: float = 30.0
    # Neo4j 图数据库连接地址，GPU 机只绑 WireGuard 内网
    neo4j_uri: str = "bolt://127.0.0.1:7687"
    # Neo4j 账号
    neo4j_user: str = "neo4j"
    # Neo4j 密码，只从环境变量读
    neo4j_password: str = ""
    # 是否启用图关系召回与抽取 worker（拍板全 A）
    graph_enabled: bool = True
    # 图抽取 worker 空闲轮询间隔秒数；有积压时连续处理不等间隔，
    # 只有无待抽取或服务不可达才按此间隔等待防日志刷屏
    graph_extract_interval_seconds: int = 10
    # 图抽取单轮取元素数：相邻元素合并成块后一次调用抽多元素，
    # 单轮取够多元素凑满并发波次，存量全量补齐不再逐元素串行
    graph_extract_batch_size: int = 256
    # 单元素抽取文本上限字符，超长拆片分块抽取不截断丢内容
    graph_extract_max_chars: int = 6000
    # 合并块文本上限字符：同资料相邻元素拼到此长度一次抽取，
    # 太大输出 JSON 易截断、太小调用次数降不下来，测评后校准
    graph_extract_chunk_max_chars: int = 6000
    # 合并块最多元素数，防大量短元素拼成一块归属与输出失控
    graph_extract_chunk_max_elements: int = 20
    # 图抽取并发调用数：与 LLM 服务 max-num-seqs 对齐初值 4，
    # 聊天明显变慢时调小给聊天留算力，调大先确认模型服务序列上限
    graph_extract_concurrency: int = 4
    # 无实体短元素跳过下限：有意义字符少于此值且无型号类词形
    # 直接标记完成不调模型；标题元素不跳过，合并后成本可忽略
    graph_extract_min_chars: int = 12
    # 单次抽取输出 token 上限，防模型长篇输出拖慢整批
    graph_extract_max_output_tokens: int = 2048
    # 单元素抽取最大尝试次数：失败按分类退避重试，达到上限
    # 停在 failed 不再无限重试打爆模型，管理员修复后可重置重抽
    graph_extract_max_attempts: int = 3
    # 失败重试退避基数秒数：实际等待为基数乘 2 的已尝试次数减一次方
    graph_extract_retry_backoff_seconds: int = 300
    # 抽取置信度下限，低于丢弃
    graph_confidence_threshold: float = 0.6
    # 图遍历跳数初值 2，可配置
    graph_traversal_hops: int = 2
    # 每实体最多展开边数防爆炸
    graph_max_edges_per_entity: int = 20
    # 图路 RRF 权重初值 0.8，向量与 BM25 为 1.0
    graph_rrf_weight: float = 0.8
    # 图路召回元素上限
    graph_recall_top_k: int = 40
    # Neo4j 查询超时秒数
    graph_query_timeout_seconds: float = 2.0

    # Serper 联网搜索 API Key：智能搜索选中时真联网，
    # 只填服务器 .env 的 SERPER_API_KEY，不入库不下发；
    # 为空表示未配置，选中智能搜索明确提示不假装联网
    serper_api_key: str = ""
    # Serper 搜索接口地址，官方 Google Search 端点
    serper_search_url: str = "https://google.serper.dev/search"
    # 联网搜索返回条数，默认 8 条进上下文带来源作答
    serper_result_count: int = 8
    # 联网搜索地区代码，默认中国
    serper_gl: str = "cn"
    # 联网搜索界面语言，默认简体中文
    serper_hl: str = "zh-cn"
    # 联网搜索调用超时秒数
    serper_timeout_seconds: float = 20.0

    # 语音录入总开关：false 时语音入口明示未开通，文字聊天不受影响；
    # 地址与 Key 走模型域登记的 asr 模型，不在此重复存 Key
    voice_enabled: bool = True
    # 单次录音时长上限秒数，拍板 120；前端到限自动结束，
    # 服务端以转写服务返回时长复核，超限明示不截断
    voice_max_seconds: int = 120
    # 单次录音文件大小上限 MB，默认 10，防异常大文件打满内存
    voice_max_mb: int = 10
    # 主服务等转写结果超时秒数，超时明示失败不冒充识别结果
    voice_timeout_seconds: float = 60.0
    # 单用户同时转写数，防滥用占 GPU；超出明示稍后再试
    voice_user_concurrency: int = 1

    # 分享链接基址：创建分享时拼完整链接用，如 https://chat.example.com；
    # 为空时创建响应 url 只给相对路径，正式部署必须填对外可达地址
    share_base_url: str = ""
    # 是否允许创建公开分享链接：false 时创建 public 返回 403，
    # 企业内部分享 internal 不受影响；默认关闭，管理员确认后再开，
    # 已创建的公开链接不受开关影响、仍可查看与撤销
    share_public_enabled: bool = False

    # 是否启用自动化调度巡检 worker：到期捞取、重试与中断
    # 恢复；多实例部署只开一台，立即运行不受此开关影响
    automation_worker_enabled: bool = True
    # 自动化巡检间隔秒数，默认 30 秒，到期最迟约半分钟触发
    automation_patrol_interval_seconds: int = 30
    # 单轮巡检最多领取到期任务数，防积压一轮打满
    automation_patrol_batch_size: int = 20
    # 同时执行定时任务数上限，防多任务同时打满模型服务
    automation_max_concurrency: int = 2
    # 单次执行超时与租约秒数：等回答终态上限，租约过期
    # 判定进程已死可恢复重试，默认 30 分钟
    automation_run_timeout_seconds: int = 1800
    # 执行失败自动重试一次前的延迟秒数，默认 60 秒
    automation_retry_delay_seconds: int = 60

    # 插件 MCP 连接超时秒数：远程 HTTP/SSE 握手与单次请求连接阶段上限
    plugin_mcp_connect_timeout_seconds: float = 5.0
    # 插件 MCP 单次调用总超时秒数：含握手、拉工具与工具执行等待
    plugin_mcp_total_timeout_seconds: float = 30.0
    # 插件 MCP 单次响应大小上限字节：超限明确失败，防外部服务打满内存
    plugin_mcp_max_response_bytes: int = 1048576
    # 单个 MCP 服务最多缓存工具数：超限只取前 N 个并在连通结果明示截断
    plugin_mcp_max_tools: int = 100
    # 聊天单轮最多工具调用轮次：模型选工具、执行、回填为一轮，防死循环
    plugin_tool_max_rounds: int = 5
    # 高风险工具待确认有效分钟数：过期未确认自动作废，须重新发起
    plugin_confirmation_expire_minutes: int = 10
    # OAuth 授权 state 有效分钟数：回调超时或重复使用一律拒绝
    plugin_oauth_state_expire_minutes: int = 10
    # OAuth 回调对外基址：如 https://chat.example.com，回调地址以此拼装；
    # 为空时回落 SHARE_BASE_URL，两者都空时 OAuth 启动明确报错不猜地址
    plugin_public_base_url: str = ""
    # Skills 技能包大小上限 KB：说明、脚本与模板文本合计，防超大包入库
    plugin_skill_max_package_kb: int = 512
    # Skills 语义触发余弦相似度阈值：问题与技能说明向量达到才自动注入
    plugin_skill_semantic_threshold: float = 0.45
    # Skills 沙箱脚本总超时秒数：超时杀整个进程组并明示失败
    plugin_sandbox_timeout_seconds: int = 30
    # Skills 沙箱脚本内存上限 MB：RLIMIT_AS 限制，超限脚本失败不拖垮主服务
    plugin_sandbox_memory_mb: int = 512
    # Skills 沙箱脚本 CPU 时间上限秒数：RLIMIT_CPU 限制
    plugin_sandbox_cpu_seconds: int = 20
    # Skills 沙箱标准输出与错误输出各保留上限 KB：超限截断并标记
    plugin_sandbox_max_output_kb: int = 256
    # Skills 沙箱单个产物大小上限 MB：超限产物不落库并明示
    plugin_sandbox_max_artifact_mb: int = 20
    # Skills 沙箱单次最多产物个数：超限只收前 N 个并明示
    plugin_sandbox_max_artifacts: int = 10
    # Skills 沙箱是否强制网络命名空间隔离：true 时 unshare 不可用即拒绝执行；
    # false 时仍尝试 unshare 并叠加 socket 封堵，隔离强度在运行结果中明示
    plugin_sandbox_require_netns: bool = False

    # SMTP 服务器地址，验证码邮件发送；为空表示未配置邮件，发送走占位日志
    smtp_host: str = ""
    # SMTP 端口：465 带 SSL、25 不带 SSL
    smtp_port: int = 465
    # SMTP 登录账号，一般为完整邮箱地址
    smtp_username: str = ""
    # SMTP 登录密码或授权码，只从环境变量读，不入库
    smtp_password: str = ""
    # 发件人地址，为空时用 SMTP 登录账号
    smtp_from: str = ""
    # 是否使用 SSL：true 走 SMTP_SSL；端口 465 时即使未开也自动 SSL
    smtp_use_ssl: bool = False

    @property
    def mysql_async_url(self) -> str:
        """拼 SQLAlchemy 异步 MySQL 连接串。

        返回值：mysql+aiomysql://账号:密码@主机:端口/库名 形式的连接串。
        """
        # 连接串各段来自配置字段，驱动固定 aiomysql
        return (
            f"mysql+aiomysql://{self.mysql_user}:{self.mysql_password}"
            f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_database}"
        )


@lru_cache
def get_settings() -> Settings:
    """获取全局配置单例。

    返回值：Settings 配置对象，全进程共用一份，lru_cache 保证只解析一次。
    """
    # 首次调用时从环境变量与 .env 构建配置
    return Settings()
