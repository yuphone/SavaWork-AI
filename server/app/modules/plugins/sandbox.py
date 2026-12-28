"""Skills 脚本沙箱执行（plugins.sandbox）。

拍板口径：Skills 可执行脚本，支持批量改 Excel、生成
图表；脚本隔离、限时、限资源、无网络默认、文件边界、
产物下载。本模块把技能包文件与输入文件写进一次性
临时目录，子进程以服务端同一解释器运行入口脚本：
环境变量清空只留最小集合，工作目录锁定临时目录，
RLIMIT 限 CPU/内存/文件大小/打开文件数/进程数，
超时杀整个进程组；无网络时优先 unshare 网络命名空间
隔离，叠加包装器 socket 封堵兜底，实际隔离强度在
结果中明示。产物只收 output 目录内文件，个数与大小
封顶后由业务层落文件存储供下载。脚本入参经 input.json
传入，约定读 inputs 目录、写 output 目录、标准输出
打印结果摘要；脚本是公司或本人上架内容，沙箱防的是
脚本失控与越界，不把脚本当可信代码直接在主进程跑。
"""

# asyncio：子进程异步等待与超时控制
import asyncio
# json：入参 input.json 写入
import json
# logging：沙箱失败分类日志，不记脚本内容与入参
import logging
# os：进程组信号与环境组装
import os
# shutil：unshare 可用性探测与临时目录清理
import shutil
# signal：超时杀进程组信号
import signal
# sys：服务端解释器路径，沙箱同解释器保证依赖一致
import sys
# tempfile：一次性沙箱临时目录
import tempfile
# time：单调时钟计算耗时
import time
# dataclasses.dataclass：沙箱结果结构定义
from dataclasses import dataclass, field
# pathlib.Path：沙箱目录与文件路径拼装
from pathlib import Path
# typing.Any：入参为任意 JSON 结构
from typing import Any

# 全局配置读取沙箱限时限资源
from app.core.config import get_settings
# 文本截断纯逻辑，输出摘要封顶
from app.modules.plugins.risk import truncate_text

# 本模块日志器
logger = logging.getLogger(__name__)

# 技能包允许的文本文件扩展名，脚本与模板只收文本不收二进制
ALLOWED_PACKAGE_EXTENSIONS = {
    ".py", ".md", ".txt", ".json", ".csv", ".yaml", ".yml",
}
# 输入文件允许扩展名，Excel 批量处理与图表数据为主
ALLOWED_INPUT_EXTENSIONS = {
    ".xlsx", ".xls", ".csv", ".json", ".txt", ".md",
    ".png", ".jpg", ".jpeg",
}
# 产物允许扩展名，Excel、图表图片与文本结果
ALLOWED_ARTIFACT_EXTENSIONS = {
    ".xlsx", ".csv", ".json", ".txt", ".md",
    ".png", ".jpg", ".jpeg", ".svg", ".pdf",
}
# 单个输入文件大小上限字节，防超大文件打满临时目录
MAX_INPUT_FILE_BYTES = 50 * 1024 * 1024

# 沙箱包装器脚本：设资源上限、封堵网络、再执行入口脚本。
# 以 -c 方式运行，参数依次为入口脚本、input.json、output 目录、
# 是否封堵网络、CPU 秒、内存 MB、单文件 MB。
_WRAPPER_CODE = """
import resource
import runpy
import socket
import sys

# 入口脚本路径
entry = sys.argv[1]
# 入参文件路径，脚本自行读取
input_path = sys.argv[2]
# 产物输出目录
output_dir = sys.argv[3]
# 是否封堵网络：1 封堵 0 放行（仅管理员技能申请时）
block_network = sys.argv[4] == "1"
# CPU 时间上限秒
cpu_seconds = int(sys.argv[5])
# 内存上限 MB
memory_mb = int(sys.argv[6])
# 单文件大小上限 MB
file_mb = int(sys.argv[7])

# CPU 时间上限，超限内核发 SIGXCPU 终止脚本
resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 5))
# 虚拟内存上限，超限分配失败脚本报错不拖垮主服务
resource.setrlimit(
    resource.RLIMIT_AS,
    (memory_mb * 1024 * 1024, memory_mb * 1024 * 1024),
)
# 单文件大小上限，防脚本写爆磁盘
resource.setrlimit(
    resource.RLIMIT_FSIZE,
    (file_mb * 1024 * 1024, file_mb * 1024 * 1024),
)
# 打开文件数上限
resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
# 进程数上限，防 fork 炸弹；部分环境不支持时忽略
try:
    resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
except (ValueError, OSError):
    pass

if block_network:
    # 封堵 socket 连接与 DNS 解析，网络命名空间之外的第二道防线
    def _blocked(*args, **kwargs):
        raise OSError("沙箱默认无网络，脚本不能访问网络")

    socket.socket.connect = _blocked
    socket.socket.connect_ex = _blocked
    socket.create_connection = _blocked
    socket.getaddrinfo = _blocked
    socket.gethostbyname = _blocked

# 脚本参数约定：argv[1] 入参文件、argv[2] 产物目录
sys.argv = [entry, input_path, output_dir]
# 以 __main__ 方式运行入口脚本
runpy.run_path(entry, run_name="__main__")
"""


@dataclass
class SandboxArtifact:
    """沙箱产物文件，业务层落文件存储用。"""

    # 产物文件名，output 目录相对名
    name: str
    # 产物完整字节，大小已封顶校验
    data: bytes


@dataclass
class SandboxResult:
    """沙箱运行结果归一化结构。"""

    # 是否成功，退出码为 0 且未超时
    ok: bool
    # 标准输出截断文本，结果摘要
    stdout: str = ""
    # 标准错误截断文本，失败排查摘要
    stderr: str = ""
    # 失败原因人话，成功为空
    error_message: str = ""
    # 产物列表，已按个数与大小封顶
    artifacts: list[SandboxArtifact] = field(default_factory=list)
    # 是否实际启用网络命名空间隔离
    network_isolated: bool = False
    # 运行耗时毫秒
    duration_ms: int = 0
    # 产物截断说明，超限未收产物时明示
    artifact_notice: str = ""


def validate_package_path(
    # 技能包内相对路径
    path: str,
) -> str | None:
    """校验技能包文件相对路径，防目录穿越与绝对路径。

    入参：path 相对路径。返回值：合法返回归一化路径，
    不合法返回 None。只许包内相对路径，不许 ..、绝对
    路径、盘符与空段，扩展名须在文本白名单内。
    """
    # 去空格后校验
    value = (path or "").strip().replace("\\", "/")
    # 空路径、绝对路径与盘符拒绝
    if not value or value.startswith("/") or ":" in value.split("/")[0]:
        return None
    # 按段拆分查穿越与空段
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    # 扩展名白名单校验
    suffix = Path(value).suffix.lower()
    if suffix not in ALLOWED_PACKAGE_EXTENSIONS:
        return None
    # 返回归一化相对路径
    return "/".join(parts)


def validate_skill_package(
    # 技能包字典，含 entryScript、files、allowNetwork 等
    package: Any,
    # 是否管理员市场技能，网络申请只许管理员技能
    admin_market: bool,
    # 技能包总大小上限字节
    max_bytes: int,
) -> str | None:
    """校验技能包结构，保存与运行前共用。

    入参：package 技能包、admin_market 是否管理员技能、
    max_bytes 大小上限。返回值：通过返回 None，不通过
    返回人话原因。纯说明技能 package 可为空或无脚本。
    """
    # 无技能包视为纯说明技能，放行
    if package is None:
        return None
    # 技能包必须是对象
    if not isinstance(package, dict):
        return "技能包格式不正确"
    # 文件清单校验
    files = package.get("files")
    # 总大小累计
    total_bytes = 0
    if files is not None:
        # files 必须是路径到文本内容的映射
        if not isinstance(files, dict):
            return "技能包 files 格式不正确"
        for path, content in files.items():
            # 路径合法性与扩展名校验
            if validate_package_path(str(path)) is None:
                return f"技能包文件路径不合法：{path}"
            # 内容必须是文本，二进制不收
            if not isinstance(content, str):
                return f"技能包文件必须是文本：{path}"
            # 累计大小
            total_bytes += len(content.encode("utf-8"))
    # 总大小超限拒绝
    if total_bytes > max_bytes:
        return "技能包超过大小上限，请精简脚本与模板"
    # 入口脚本校验：有入口必须在 files 内且为 .py
    entry = package.get("entryScript")
    if entry:
        # 入口路径合法性
        normalized = validate_package_path(str(entry))
        if normalized is None or not normalized.endswith(".py"):
            return "技能入口脚本必须是包内 .py 文件"
        # 入口必须在文件清单中
        if not isinstance(files, dict) or normalized not in files:
            return "技能入口脚本不在技能包文件清单中"
    # 网络申请只许管理员市场技能，个人技能一律无网络
    if package.get("allowNetwork") and not admin_market:
        return "个人技能不能申请网络，沙箱默认无网络"
    # 触发例句形态校验
    examples = package.get("triggerExamples")
    if examples is not None and (
        not isinstance(examples, list)
        or any(not isinstance(item, str) for item in examples)
    ):
        return "技能触发例句格式不正确"
    # 全部校验通过
    return None


def _safe_input_name(
    # 输入文件名，上传或附件原名
    name: str,
) -> str | None:
    """归一化沙箱输入文件名，防穿越与重名覆盖系统文件。

    入参：name 原文件名。返回值：安全文件名，不合法
    返回 None。只取文件名段，扩展名须在白名单内。
    """
    # 只取最后一段文件名，剥目录
    base = Path((name or "").replace("\\", "/")).name.strip()
    # 空名与隐藏文件拒绝
    if not base or base.startswith("."):
        return None
    # 扩展名白名单校验
    if Path(base).suffix.lower() not in ALLOWED_INPUT_EXTENSIONS:
        return None
    # 返回安全文件名
    return base


async def run_skill_script(
    # 技能包字典，已过 validate_skill_package
    package: dict,
    # 脚本入参字典，写 input.json 供脚本读取
    input_data: dict,
    # 输入文件列表，每项 (文件名, 字节)
    input_files: list[tuple[str, bytes]],
    # 是否管理员市场技能，网络申请判定用
    admin_market: bool,
) -> SandboxResult:
    """在沙箱子进程执行技能入口脚本并收集产物。

    入参：package 技能包、input_data 入参、input_files
    输入文件、admin_market 是否管理员技能。
    返回值：SandboxResult，失败如实记原因不冒充成功。
    约定：脚本读 argv[1] 的 input.json 与 inputs 目录，
    产物写 argv[2] 的 output 目录，标准输出打印摘要。
    """
    # 全局配置，限时限资源
    settings = get_settings()
    # 入口脚本相对路径
    entry = str(package.get("entryScript") or "")
    # 无入口脚本属调用错误，明确失败
    if not entry:
        return SandboxResult(ok=False, error_message="该技能没有可执行脚本")
    # 是否申请网络：仅管理员技能且包内声明才放行
    allow_network = bool(package.get("allowNetwork")) and admin_market
    # 开始单调时间
    started_at = time.monotonic()
    # 一次性临时目录，运行后整体清理
    with tempfile.TemporaryDirectory(prefix="savawork-skill-") as tmp:
        # 沙箱根目录
        root = Path(tmp)
        # 包文件目录、输入目录、产物目录
        package_dir = root / "package"
        inputs_dir = root / "inputs"
        output_dir = root / "output"
        for directory in (package_dir, inputs_dir, output_dir):
            directory.mkdir(parents=True, exist_ok=True)
        # 写技能包文件，路径已校验防穿越
        files = package.get("files") or {}
        for path, content in files.items():
            # 归一化路径后拼目标，校验失败跳过不写
            normalized = validate_package_path(str(path))
            if normalized is None or not isinstance(content, str):
                continue
            # 目标文件路径
            target = package_dir / normalized
            # 确保父目录存在
            target.parent.mkdir(parents=True, exist_ok=True)
            # 写文本内容
            target.write_text(content, encoding="utf-8")
        # 写输入文件，同名后者覆盖前者并封顶单文件大小
        for name, data in input_files:
            # 安全文件名校验，不合法跳过
            safe_name = _safe_input_name(name)
            if safe_name is None or len(data) > MAX_INPUT_FILE_BYTES:
                continue
            # 写输入文件字节
            (inputs_dir / safe_name).write_bytes(data)
        # 写脚本入参 JSON，含 inputs/output 目录约定路径
        input_payload = dict(input_data or {})
        input_payload.setdefault("_inputsDir", str(inputs_dir))
        input_payload.setdefault("_outputDir", str(output_dir))
        # 入参文件路径
        input_path = root / "input.json"
        input_path.write_text(
            json.dumps(input_payload, ensure_ascii=False), encoding="utf-8"
        )
        # 入口脚本绝对路径
        entry_path = package_dir / entry
        # 沙箱环境：清空继承只留最小集合，密钥与配置不进子进程
        env = {
            # 基础路径，供脚本调系统工具时找命令
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            # 家目录锁定沙箱根，防读写真实家目录配置
            "HOME": str(root),
            # matplotlib 缓存目录锁定沙箱，Agg 无头后端
            "MPLCONFIGDIR": str(root / ".mpl"),
            "MPLBACKEND": "Agg",
            # Python 不写字节码缓存、不读用户 site 包
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            # 语言环境固定 UTF-8
            "LANG": "C.UTF-8",
        }
        # 子进程命令：解释器隔离模式加包装器
        command = [
            sys.executable,
            "-I",
            "-c",
            _WRAPPER_CODE,
            str(entry_path),
            str(input_path),
            str(output_dir),
            # 是否封堵网络标记
            "0" if allow_network else "1",
            str(max(1, settings.plugin_sandbox_cpu_seconds)),
            str(max(64, settings.plugin_sandbox_memory_mb)),
            str(max(1, settings.plugin_sandbox_max_artifact_mb)),
        ]
        # 网络命名空间隔离：无网络时优先 unshare -rn，
        # 不可用或无权限时回落 socket 封堵并如实标记
        network_isolated = False
        if not allow_network:
            # unshare 命令探测
            unshare = shutil.which("unshare")
            if unshare:
                # 前置 unshare 建用户与网络命名空间
                command = [unshare, "-rn", "--"] + command
                network_isolated = True
            # 强制隔离配置下 unshare 不可用直接拒绝执行
            elif settings.plugin_sandbox_require_netns:
                return SandboxResult(
                    ok=False,
                    error_message="沙箱网络隔离不可用，已拒绝执行脚本",
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
        # 超时秒数配置
        timeout_seconds = max(1, settings.plugin_sandbox_timeout_seconds)
        try:
            # 启动子进程，独立进程组便于超时整组杀掉
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(root),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError:
            # 子进程启动失败明确报错，不记内部路径细节
            logger.warning("skill sandbox spawn failed")
            return SandboxResult(
                ok=False,
                error_message="沙箱启动失败，请稍后重试",
                network_isolated=network_isolated,
                duration_ms=int((time.monotonic() - started_at) * 1000),
            )
        # 是否超时标记
        timed_out = False
        try:
            # 等待子进程结束并收输出，超时封顶
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=timeout_seconds
            )
        except (asyncio.TimeoutError, TimeoutError):
            # 超时杀整个进程组，防子孙进程残留
            timed_out = True
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                # 进程已退出或无权限时尽力杀主进程
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            # 收尾等待并取已有输出
            stdout_bytes, stderr_bytes = await process.communicate()
        # unshare 无权限时退出码非零且错误含 unshare 字样：
        # 回落 socket 封堵重试一次，隔离强度如实降级标记
        if (
            network_isolated
            and not timed_out
            and process.returncode not in (0, None)
            and b"unshare" in (stderr_bytes or b"").lower()
            and not settings.plugin_sandbox_require_netns
        ):
            # 去掉 unshare 前缀重试，socket 封堵仍生效
            network_isolated = False
            # 重试子进程
            retry = await asyncio.create_subprocess_exec(
                *command[3:],
                cwd=str(root),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            try:
                # 等待重试结束
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    retry.communicate(), timeout=timeout_seconds
                )
                process = retry
            except (asyncio.TimeoutError, TimeoutError):
                # 重试超时同样整组杀掉
                timed_out = True
                try:
                    os.killpg(retry.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
                stdout_bytes, stderr_bytes = await retry.communicate()
                process = retry
        # 输出截断上限字符
        output_cap = max(1024, settings.plugin_sandbox_max_output_kb * 1024)
        # 标准输出与错误解码截断
        stdout_text = truncate_text(
            (stdout_bytes or b"").decode("utf-8", "replace"), output_cap
        )
        stderr_text = truncate_text(
            (stderr_bytes or b"").decode("utf-8", "replace"), output_cap
        )
        # 收集产物：只收 output 目录内白名单扩展名文件
        artifacts: list[SandboxArtifact] = []
        # 产物截断说明
        artifact_notice = ""
        # 产物个数与单文件大小上限
        max_artifacts = max(1, settings.plugin_sandbox_max_artifacts)
        max_artifact_bytes = (
            max(1, settings.plugin_sandbox_max_artifact_mb) * 1024 * 1024
        )
        # 遍历产物目录全部文件，按名排序保证结果稳定
        artifact_paths = sorted(
            path for path in output_dir.rglob("*") if path.is_file()
        )
        for path in artifact_paths:
            # 扩展名不在白名单的产物不收并明示
            if path.suffix.lower() not in ALLOWED_ARTIFACT_EXTENSIONS:
                artifact_notice = "部分产物类型不受支持，未收录"
                continue
            # 个数超限只收前若干并明示
            if len(artifacts) >= max_artifacts:
                artifact_notice = f"产物超过 {max_artifacts} 个，只收录前 {max_artifacts} 个"
                break
            # 单文件超限不收并明示
            if path.stat().st_size > max_artifact_bytes:
                artifact_notice = "部分产物超过大小上限，未收录"
                continue
            # 读产物字节，文件名只取相对名防路径泄露
            artifacts.append(
                SandboxArtifact(
                    name=path.relative_to(output_dir).as_posix(),
                    data=path.read_bytes(),
                )
            )
        # 耗时毫秒
        duration_ms = int((time.monotonic() - started_at) * 1000)
        # 超时失败明示
        if timed_out:
            return SandboxResult(
                ok=False,
                stdout=stdout_text,
                stderr=stderr_text,
                error_message=f"脚本运行超过 {timeout_seconds} 秒，已终止",
                artifacts=artifacts,
                network_isolated=network_isolated,
                duration_ms=duration_ms,
                artifact_notice=artifact_notice,
            )
        # 退出码非零失败，原因取错误输出末段摘要
        if process.returncode != 0:
            # 错误摘要取 stderr 最后一行非空文本
            error_lines = [
                line.strip()
                for line in stderr_text.splitlines()
                if line.strip()
            ]
            error_message = (
                error_lines[-1][:500] if error_lines else "脚本执行失败"
            )
            return SandboxResult(
                ok=False,
                stdout=stdout_text,
                stderr=stderr_text,
                error_message=error_message,
                artifacts=artifacts,
                network_isolated=network_isolated,
                duration_ms=duration_ms,
                artifact_notice=artifact_notice,
            )
        # 成功结果
        return SandboxResult(
            ok=True,
            stdout=stdout_text,
            stderr=stderr_text,
            artifacts=artifacts,
            network_isolated=network_isolated,
            duration_ms=duration_ms,
            artifact_notice=artifact_notice,
        )
