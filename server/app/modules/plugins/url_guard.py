"""插件外部地址 SSRF 护栏（plugins.url_guard）。

拍板口径：MCP 只做远程 HTTP/SSE，不做本地 stdio；
个人 MCP 可填公网 https，也可填企业内网地址（管理员
全局开关与单独停用管控），但一律防 SSRF 打到云元数据
与本机敏感端口；管理员上架可填内网与本机非敏感端口
（企业内网系统是主要场景），同样拦云元数据与敏感端口。
公网地址只许 https，防密钥明文传输；内网地址可 http。
地址里不许带账号密码与查询串，密钥走请求头或 OAuth，
不拼进地址进库进日志。域名先解析再逐个 IP 分类，任一
记录落入拦截范围或公网内网混合即整体拒绝，防多记录
与重绑定绕过；保存、连通测试与每次调用前同口径复检。
本模块只做地址校验，不发请求；重定向由 MCP 客户端
拒绝跟随，逐跳复核等价于不跟随。
"""

# asyncio：DNS 解析放线程池执行，不阻塞事件循环
import asyncio
# ipaddress：IP 字面量解析与公网/内网/元数据地址分类
import ipaddress
# socket：域名解析取全部 A/AAAA 记录做 SSRF 检查
import socket
# urllib.parse：地址解析与校验
from urllib.parse import urlparse

# 统一业务异常，校验失败抛 400 走统一 Error
from app.core.errors import ApiError

# 云元数据等危险目标 IP：任何来源一律拦截，
# 防借服务端读云厂商实例元数据（含临时凭据），与模型域同表
BLOCKED_METADATA_IPS = {
    # AWS/GCP/Azure/腾讯云等通用实例元数据地址
    "169.254.169.254",
    # AWS ECS 任务元数据地址
    "169.254.170.2",
    # 阿里云实例元数据地址
    "100.100.100.200",
    # AWS IPv6 实例元数据地址
    "fd00:ec2::254",
}
# 云元数据危险主机名：解析结果再查一遍 IP，这里先按名字拦
BLOCKED_METADATA_HOSTNAMES = {"metadata.google.internal", "metadata.goog"}
# 本机与内网敏感端口：一律拦截，防借插件探本机与内网
# 基础设施服务；企业 MCP 服务应使用业务端口而非下列端口
BLOCKED_SENSITIVE_PORTS = {
    # SSH 远程登录
    22,
    # Telnet 远程登录
    23,
    # Docker 未加密远程 API
    2375,
    # Docker TLS 远程 API
    2376,
    # MySQL 数据库
    3306,
    # PostgreSQL 数据库
    5432,
    # Redis 缓存
    6379,
    # 随应AI 主服务本机端口
    8000,
    # MinerU 本体本机端口
    8100,
    # MinerU 适配层本机端口
    8200,
    # 私有大模型服务本机端口
    8300,
    # 私有向量模型服务本机端口
    8310,
    # 私有重排序模型服务本机端口
    8320,
    # 私有语音模型服务本机端口
    8330,
    # MinIO 对象存储控制台常用端口
    9000,
    # Milvus 健康与管理端口
    9091,
    # Ollama 本机模型服务端口
    11434,
    # Milvus 向量库端口
    19530,
    # MongoDB 数据库
    27017,
}
# 显式拦截的非公网 IPv4 网段：分类不只靠 is_global，
# 各 Python 版本特殊网段口径有差异，逐段写死兜底，
# 命中即按内网口径处理（公网 https 规则不适用）
NON_PUBLIC_IPV4_NETWORKS = (
    # 本网段：未指定与软件范围地址
    ipaddress.ip_network("0.0.0.0/8"),
    # 运营商级 NAT 共享地址段，不算公网
    ipaddress.ip_network("100.64.0.0/10"),
    # IETF 特殊用途网段
    ipaddress.ip_network("192.0.0.0/24"),
    # TEST-NET-1 文档示例网段
    ipaddress.ip_network("192.0.2.0/24"),
    # 基准测试网段
    ipaddress.ip_network("198.18.0.0/15"),
    # TEST-NET-2 文档示例网段
    ipaddress.ip_network("198.51.100.0/24"),
    # TEST-NET-3 文档示例网段
    ipaddress.ip_network("203.0.113.0/24"),
    # 保留网段，含广播地址
    ipaddress.ip_network("240.0.0.0/4"),
)


def _bad_url(
    # 给用户看的人话说明
    message: str,
    # 出错字段名，契约 details 用，如 endpointUrl
    field: str = "endpointUrl",
) -> ApiError:
    """构造地址校验失败的 400 异常，details 指出字段。

    入参：message 人话说明、field 字段名。
    返回值：ApiError，调用方 raise。
    """
    # 统一 invalid_argument 错误码与字段明细
    return ApiError(
        400, "invalid_argument", message,
        [{"field": field, "message": message}],
    )


def _unwrap_ip(
    # 待分类的 IP 地址对象
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """剥掉 IPv6 封装形态，拿到真实目标 IPv4 再分类。

    入参：ip 解析出的 IP 对象。
    返回值：IPv4 映射/6to4/Teredo 封装时返回内层 IPv4，
    否则原样返回；防 ::ffff:127.0.0.1 写法绕过本机检查。
    """
    # 普通 IPv4 无封装，直接返回
    if isinstance(ip, ipaddress.IPv4Address):
        return ip
    # IPv4 映射地址 ::ffff:a.b.c.d 取内层 IPv4
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    # 6to4 地址 2002::/16 取内层 IPv4
    if ip.sixtofour is not None:
        return ip.sixtofour
    # Teredo 地址 2001::/32 取服务器 IPv4
    if ip.teredo is not None:
        return ip.teredo[0]
    # 普通 IPv6 原样返回
    return ip


def _normalize_hostname(
    # urlparse 解析出的主机名，可带大小写、尾随点、IPv6 作用域
    hostname: str,
) -> str:
    """归一化主机名供名字层校验，防写法变体绕过拦截。

    入参：hostname 原始主机名。
    返回值：小写、剥掉 IPv6 作用域后缀与全部尾随点的主机名。
    """
    # 统一小写去空格
    value = hostname.strip().lower()
    # IPv6 作用域后缀 %eth0 不参与分类，先剥掉
    value = value.split("%")[0]
    # 尾随点是同一主机的合法写法，剥掉后按同一名字校验
    return value.rstrip(".")


def _parse_ip_literal(
    # 待判断的主机名，可带尾随点或 IPv6 作用域
    hostname: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """判断主机名是否为标准 IP 字面量。

    入参：hostname 主机名。
    返回值：标准 IPv4/IPv6 字面量返回 IP 对象，
    域名与非标准 IP 写法返回 None 交名字层与 DNS 层处理。
    """
    try:
        # 归一化后按标准 IP 解析
        return ipaddress.ip_address(_normalize_hostname(hostname))
    except ValueError:
        # 不是标准 IP 字面量
        return None


def _is_numeric_label(
    # 主机名按点拆出的一段标签
    label: str,
) -> bool:
    """判断域名标签是否为纯数字或十六进制写法。

    入参：label 单段标签。
    返回值：十进制数字或 0x 开头十六进制返回 True。
    说明：全标签皆数字是非标准 IP 写法（整数、八进制、
    少段等），ipaddress 不认但系统解析可能认，须拦截。
    """
    # 十进制数字标签，如 192、0300、3232235777
    if label.isdigit():
        return True
    # 十六进制标签，如 0xc0
    if label.startswith("0x") and len(label) > 2:
        return all(char in "0123456789abcdef" for char in label[2:])
    # 普通域名标签
    return False


def is_public_ip(
    # 已剥封装形态的真实目标 IP
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """判断目标 IP 是否为公网地址。

    入参：ip 目标 IP。
    返回值：公网返回 True；私有、回环、链路本地、组播、
    保留、未指定与显式写死的非公网网段返回 False。
    """
    # 私有网段，如 10/8、172.16/12、192.168/16、fc00::/7
    if ip.is_private or ip.is_loopback or ip.is_link_local:
        return False
    # 组播、保留、未指定都不是公网服务地址
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    # 显式写死的非公网 IPv4 网段兜底
    if isinstance(ip, ipaddress.IPv4Address) and any(
        ip in network for network in NON_PUBLIC_IPV4_NETWORKS
    ):
        return False
    # 其余以全局可达标记兜底
    return bool(ip.is_global)


async def _resolve_host_ips(
    # 待解析主机名或 IP 字面量
    hostname: str,
    # 目标端口，解析时带上取对应记录
    port: int,
    # 出错字段名
    field: str,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """解析主机名拿到全部目标 IP，供 SSRF 检查。

    入参：hostname 主机名、port 端口、field 出错字段名。
    返回值：去重后的 IP 对象列表，含 A 与 AAAA 全部记录。
    异常：解析失败或无记录抛 400，保存与调用同口径。
    """
    # 标准 IP 字面量直接分类，不走 DNS
    literal_ip = _parse_ip_literal(hostname)
    if literal_ip is not None:
        return [literal_ip]
    try:
        # getaddrinfo 是阻塞调用，放线程池不堵事件循环
        infos = await asyncio.to_thread(
            socket.getaddrinfo, hostname, port, 0, socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError):
        # 解析不了的地址保存了也调不通，明确拒绝
        raise _bad_url("服务地址无法解析，请检查地址是否正确", field) from None
    # 收集全部记录的 IP 并去重
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    # 已见 IP 文本集合，去重用
    seen: set[str] = set()
    for info in infos:
        # sockaddr 首元素即 IP 文本，剥 IPv6 作用域后缀
        ip_text = str(info[4][0]).split("%")[0]
        # 去重后转 IP 对象
        if ip_text in seen:
            continue
        seen.add(ip_text)
        try:
            ips.append(ipaddress.ip_address(ip_text))
        except ValueError:
            continue
    # 一条可用记录都没有视为地址不正确
    if not ips:
        raise _bad_url("服务地址无法解析，请检查地址是否正确", field)
    # 返回全部目标 IP 供逐个分类
    return ips


async def validate_plugin_url(
    # 客户端提交的外部服务地址（MCP 或 OAuth 授权/令牌地址）
    url: str,
    # 是否个人插件口径：True 个人添加，False 管理员上架
    personal: bool,
    # 出错字段名，契约 details 用
    field: str = "endpointUrl",
) -> str:
    """校验插件外部地址并返回归一化地址，保存与调用共用。

    入参：url 原始地址、personal 是否个人口径、field 字段名。
    返回值：去尾斜杠的归一化地址。
    异常：协议、形态或 SSRF 校验不通过抛 400。
    规则：只许 http/https；不许账号密码、查询串与片段；
    云元数据与敏感端口一律拦截；个人口径拦回环（本机），
    管理员口径可回环非敏感端口；公网只许 https，内网可
    http；域名解析出公网与内网混合记录整体拒绝。
    说明：解析与实际连接之间仍有 DNS 重绑定时间窗，
    调用时不跟随重定向、不走环境代理并每次复检收窄绕过面。
    """
    # 解析地址各段
    parsed = urlparse((url or "").strip())
    # 只允许 http/https，file、gopher、stdio 等一律拒绝
    if parsed.scheme not in ("http", "https"):
        raise _bad_url("服务地址只支持 http 或 https 开头", field)
    # 必须有主机名
    hostname = parsed.hostname
    if not hostname:
        raise _bad_url("服务地址缺少主机名，请检查地址是否正确", field)
    # 地址里不许带账号密码，防凭据进库进日志与混淆真实主机
    if parsed.username or parsed.password:
        raise _bad_url("服务地址不能包含账号密码，密钥请填在密钥栏", field)
    # 不许带查询串与片段，防把密钥拼进地址与参数注入
    if parsed.query or parsed.fragment:
        raise _bad_url("服务地址不能包含查询参数，密钥请填在密钥栏", field)
    try:
        # 端口越界或非数字时 urlparse 在此抛错
        port = parsed.port
    except ValueError:
        raise _bad_url("服务地址端口不正确", field) from None
    # 归一化主机名，大小写与尾随点变体同等校验
    normalized = _normalize_hostname(hostname)
    # 云元数据主机名按名字先拦，不等解析
    if normalized in BLOCKED_METADATA_HOSTNAMES:
        raise _bad_url("该地址是云服务器元数据地址，出于安全不能使用", field)
    # 非标准 IP 写法拦截：全标签皆数字或十六进制
    if _parse_ip_literal(normalized) is None:
        # 按点拆标签查空标签与数字写法
        labels = normalized.split(".")
        # 空标签不是合法域名
        if any(not label for label in labels):
            raise _bad_url("服务地址主机名不正确，请检查地址", field)
        # 非标准 IP 写法系统解析可能还原成内网 IP，一律拒绝
        if all(_is_numeric_label(label) for label in labels):
            raise _bad_url("服务地址请填写标准域名或标准 IP 地址", field)
    # 有效端口：显式端口或协议默认端口
    effective_port = port or (443 if parsed.scheme == "https" else 80)
    # 敏感端口一律拦截，不分个人与管理员
    if effective_port in BLOCKED_SENSITIVE_PORTS:
        raise _bad_url(
            "该端口是本机或内网基础设施敏感端口，出于安全不能使用", field
        )
    # localhost 本机名：个人口径拒绝，管理员口径按回环处理
    if normalized == "localhost" or normalized.endswith(".localhost"):
        # 个人插件不许打本机，防探主服务与同机服务
        if personal:
            raise _bad_url("个人插件不能填写本机地址", field)
        # 管理员本机地址放行（敏感端口已在上面拦截）
        return (url or "").strip().rstrip("/")
    # 解析全部目标 IP 逐个分类
    ips = await _resolve_host_ips(hostname, effective_port, field)
    # 公网与内网标记，混合记录整体拒绝防重绑定
    has_public = False
    has_non_public = False
    for raw_ip in ips:
        # 先剥封装形态再分类
        ip = _unwrap_ip(raw_ip)
        # 云元数据地址一律拦截，含临时凭据风险
        if str(ip) in BLOCKED_METADATA_IPS:
            raise _bad_url(
                "该地址是云服务器元数据地址，出于安全不能使用", field
            )
        # 链路本地、组播、未指定不是可用服务地址
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise _bad_url("该地址不是可用的服务地址", field)
        # 回环地址：个人口径拒绝，管理员口径放行非敏感端口
        if ip.is_loopback and personal:
            raise _bad_url("个人插件不能填写本机地址", field)
        # 记录公网与内网分布
        if is_public_ip(ip):
            has_public = True
        else:
            has_non_public = True
    # 公网与内网混合解析结果拒绝，防连接时落到内网记录
    if has_public and has_non_public:
        raise _bad_url("该域名同时解析到公网与内网地址，出于安全不能使用", field)
    # 公网地址只许 https，防密钥与令牌明文传输
    if has_public and parsed.scheme != "https":
        raise _bad_url("公网地址只许填写 https，企业内网地址可填 http", field)
    # 归一化：去尾斜杠，路径保持用户填写的 /mcp 等前缀
    return (url or "").strip().rstrip("/")


def url_host_label(
    # 已校验的服务地址
    url: str | None,
) -> str:
    """取地址的主机标签供清单展示，不下发完整内网路径细节。

    入参：url 服务地址，可为空。
    返回值：主机名加非默认端口，如 api.example.com 或
    192.168.1.10:8080；地址为空或解析不出返回空字符串。
    """
    # 空地址无标签
    if not url:
        return ""
    # 解析主机与端口
    parsed = urlparse(url)
    # 主机名缺失返回空
    if not parsed.hostname:
        return ""
    try:
        # 显式端口才拼进标签
        port = parsed.port
    except ValueError:
        port = None
    # 有显式端口拼主机:端口，否则只主机
    return f"{parsed.hostname}:{port}" if port else parsed.hostname
