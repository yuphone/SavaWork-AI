"""文件存储共享层。

后端架构口径：文件存储统一接口，配置切换本地磁盘与 S3 兼容对象存储；
文件名用编号，数据库存元数据与哈希；下载鉴权后出文件。
本期 local 实现落 file_storage_local_dir 目录；s3 只留接口与配置校验，
未接入前明确报错不静默降级到本地，避免部署误以为已进对象存储。
头像历史代码仍走本地目录直写，后续迁移复用本层，本期不改已联调功能。
"""

# hashlib：边写边算 sha256 内容哈希
import hashlib
# os：临时文件改名落正式键、删除文件
import os
# uuid：临时文件名随机后缀，防并发上传同名覆盖
import uuid
# dataclasses：保存结果结构定义
from dataclasses import dataclass
# pathlib.Path：本地存储路径拼装与穿越校验
from pathlib import Path
# typing.Protocol：上传文件对象结构约束，不绑定具体框架类型
from typing import Protocol

# 全局配置：存储类型与本地根目录
from app.core.config import get_settings
# 统一业务异常：超大小、存储未接入走统一 Error
from app.core.errors import ApiError

# 全局配置单例
settings = get_settings()

# 流式读写分块大小：1MB 一块，200MB 大文件不全量进内存
CHUNK_BYTES = 1024 * 1024
# 文件头采样字节数：供可执行文件魔数识别，覆盖常见文件头与脚本头
HEAD_BYTES = 8192


class UploadLike(Protocol):
    """上传文件对象协议：接口层传入的 UploadFile 满足此结构即可。

    业务层只依赖异步分块 read，不绑定 FastAPI 类型便于测试替换。
    """

    async def read(
        self,
        # 本次最多读取的字节数
        size: int = -1,
    ) -> bytes:
        """异步读取一块文件内容。

        入参：size 最多读取字节数。
        返回值：读到的字节，空字节表示已读完。
        """
        # 协议方法无实现，满足结构的上传对象自带实现
        ...


@dataclass
class SavedFile:
    """文件保存结果：业务层落库与隔离判定用。"""

    # 存储类型：local 本地 / s3 对象存储，与 files.storage_type 对应
    storage_type: str
    # 存储键：相对路径如 documents/fil_xxx.docx，文件名用编号
    storage_key: str
    # 文件大小，字节
    size_bytes: int
    # 内容 sha256 十六进制哈希
    sha256: str
    # 文件头采样字节，供可执行文件魔数识别，不落库
    head: bytes


def storage_type() -> str:
    """取当前存储类型并校验可用性。

    返回值：local。
    异常：配置 s3 但对象存储尚未接入、或配置了未知类型，抛 500
    统一 Error 明确说明，不静默降级到本地。
    """
    # 读配置并归一化大小写与空格
    value = (settings.file_storage_type or "local").strip().lower()
    # 本地存储直接可用
    if value == "local":
        return value
    # S3 配置项齐了也未接入实现，明确报错等对象存储阶段接
    if value == "s3":
        raise ApiError(
            500, "storage_not_configured",
            "对象存储尚未接入，请将 FILE_STORAGE_TYPE 改为 local 或等待对象存储接入",
        )
    # 未知存储类型属部署配置错误
    raise ApiError(
        500, "storage_not_configured",
        f"未知的文件存储类型配置：{settings.file_storage_type}",
    )


def _local_root() -> Path:
    """取本地存储根目录绝对路径。

    返回值：根目录 Path，作为路径穿越校验基准。
    """
    # 相对配置按进程工作目录解析为绝对路径
    return Path(settings.file_storage_local_dir).resolve()


def _local_target(
    # 存储键：相对路径如 documents/fil_xxx.docx
    storage_key: str,
) -> Path:
    """把存储键拼成本地绝对路径并校验不穿越根目录。

    入参：storage_key 存储键。
    返回值：根目录内的绝对路径。
    异常：存储键指向根目录外抛 500，属内部数据异常不对外泄露路径。
    """
    # 存储根目录
    root = _local_root()
    # 拼装后解析 .. 等相对段
    target = (root / storage_key).resolve()
    # 解析后必须仍在根目录内，防路径穿越读写根目录外文件
    if root != target and root not in target.parents:
        raise ApiError(500, "storage_error", "文件存储路径异常")
    # 返回安全路径
    return target


async def save_upload(
    # 上传文件对象，异步分块读取
    upload: UploadLike,
    # 目标存储键：相对路径，文件名用编号防冲突与穿越
    storage_key: str,
    # 单文件大小上限，字节；写的过程中超限即中断
    max_bytes: int,
) -> SavedFile:
    """流式保存上传文件：边写边算哈希与大小，校验通过再落正式键。

    入参：upload 上传对象、storage_key 存储键、max_bytes 大小上限。
    返回值：SavedFile，含大小、sha256 与文件头采样。
    异常：空文件或超上限抛 400 并删临时文件不留残留；
    存储未接入抛 500。写库失败时调用方用 delete_file 回滚删文件。
    """
    # 先校验存储可用，s3 未接入在读文件前就明确报错
    current_type = storage_type()
    # 正式目标路径，含穿越校验
    target = _local_target(storage_key)
    # 临时目录与正式文件同盘，保证改名是原子操作
    tmp_dir = _local_root() / ".tmp"
    # 确保临时目录与目标目录存在
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件路径，随机名防并发上传互相覆盖
    tmp_path = tmp_dir / f"{uuid.uuid4().hex}.part"
    # 已写字节数，超上限判断用
    size_bytes = 0
    # 内容哈希计算器，边写边更新
    hasher = hashlib.sha256()
    # 文件头采样缓冲，供魔数识别
    head = bytearray()
    try:
        # 打开临时文件二进制写入
        with tmp_path.open("wb") as sink:
            while True:
                # 分块读取上传内容，大文件不全量进内存
                chunk = await upload.read(CHUNK_BYTES)
                # 空块表示读完
                if not chunk:
                    break
                # 累计大小，超上限立即中断不等全量落盘
                size_bytes += len(chunk)
                if size_bytes > max_bytes:
                    raise ApiError(
                        400, "file_too_large",
                        f"文件超过大小上限 {max_bytes // (1024 * 1024)}MB",
                        [{"field": "file", "message": "文件超过大小上限"}],
                    )
                # 更新内容哈希
                hasher.update(chunk)
                # 采样文件头，未满采样长度时补齐
                if len(head) < HEAD_BYTES:
                    head.extend(chunk[: HEAD_BYTES - len(head)])
                # 写入临时文件
                sink.write(chunk)
        # 空文件无内容可管理可解析，直接拒绝
        if size_bytes == 0:
            raise ApiError(
                400, "invalid_argument", "文件为空，不能上传",
                [{"field": "file", "message": "文件为空"}],
            )
        # 校验全过，临时文件改名落正式存储键
        os.replace(tmp_path, target)
    except BaseException:
        # 任何失败都清掉临时文件，不留残留占磁盘
        tmp_path.unlink(missing_ok=True)
        # 原样抛出，业务层决定审计与提示
        raise
    # 组装保存结果
    return SavedFile(
        storage_type=current_type,
        storage_key=storage_key,
        size_bytes=size_bytes,
        sha256=hasher.hexdigest(),
        head=bytes(head),
    )


def local_path(
    # 存储键：相对路径如 documents/fil_xxx.docx
    storage_key: str,
) -> Path:
    """取已存文件的本地路径，供下载文件流使用。

    入参：storage_key 存储键。
    返回值：根目录内的绝对路径（存在性由调用方校验并决定报错口径）。
    异常：存储未接入或路径穿越抛 500 统一 Error。
    """
    # 校验存储可用，s3 未接入明确报错
    storage_type()
    # 拼路径并做穿越校验
    return _local_target(storage_key)


def delete_file(
    # 存储键：相对路径如 documents/fil_xxx.docx
    storage_key: str,
) -> None:
    """删除已存文件本体，写库失败回滚用；资料逻辑删除不调用本函数。

    入参：storage_key 存储键。
    出参：无。文件不存在或存储异常静默忽略，回滚清理尽力而为，
    不掩盖原始业务异常。
    """
    try:
        # 拼安全路径后删除，missing_ok 容忍文件已不在
        _local_target(storage_key).unlink(missing_ok=True)
    except Exception:
        # 清理失败不抛错，孤儿文件由后期巡检处理
        pass


def delete_file_strict(
    # 存储键：相对路径如 documents/fil_xxx.docx
    storage_key: str,
) -> None:
    """严格删除已存文件本体，回收站物理删除用，失败必须抛错。

    入参：storage_key 存储键。
    出参：无。文件不存在视为已删（上次尝试已删掉一部分后
    重试、或文件本就丢失时保证重试能推进）；权限、磁盘、
    路径穿越、存储未接入等失败抛 ApiError 500，调用方据此
    中止物理删除、不删库记录，修好后可重试。与 delete_file
    的静默回滚清理口径分开：物理删除绝不静默吞失败，否则
    库记录删了、文件本体留作孤儿且无从追溯。
    """
    # 先校验存储可用，s3 未接入明确报错不假装已清理
    storage_type()
    # 拼安全路径，穿越根目录抛 500
    target = _local_target(storage_key)
    try:
        # 删除文件本体，missing_ok 容忍文件已不在
        target.unlink(missing_ok=True)
    except OSError as exc:
        # 权限或磁盘异常转统一 Error，不泄露服务器路径细节
        raise ApiError(
            500, "storage_error", "文件物理删除失败，资料仍保留在回收站，请稍后重试"
        ) from exc


def save_bytes(
    # 目标存储键：相对路径如 documents/doc_xxx/1/parse/images/img_001.png
    storage_key: str,
    # 待保存的完整字节内容，结果包内文件逐个落存储用
    data: bytes,
) -> SavedFile:
    """保存内存中的字节内容到存储，解析结果文件落库用。

    入参：storage_key 存储键、data 完整字节。
    返回值：SavedFile，含大小与 sha256，head 为文件头采样。
    异常：存储未接入或路径穿越抛 500 统一 Error。
    说明：先写同目录临时文件再改名，避免半截文件被读到；
    空内容允许保存（结果包内可有空文件），与上传口径不同。
    """
    # 先校验存储可用，s3 未接入明确报错不静默降级
    current_type = storage_type()
    # 正式目标路径，含穿越校验
    target = _local_target(storage_key)
    # 确保目标目录存在
    target.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件与正式文件同目录，改名原子完成
    tmp_path = target.parent / f".{uuid.uuid4().hex}.part"
    try:
        # 写入临时文件后改名落正式存储键
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target)
    except BaseException:
        # 失败清临时文件不留残留
        tmp_path.unlink(missing_ok=True)
        raise
    # 组装保存结果，哈希与大小供 files 表落库
    return SavedFile(
        storage_type=current_type,
        storage_key=storage_key,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        head=data[:HEAD_BYTES],
    )


def save_local_file(
    # 目标存储键：相对路径如 documents/doc_xxx/1/parse/images/img_001.png
    storage_key: str,
    # 本地源文件路径，解析结果包解包文件
    source_path: Path,
) -> SavedFile:
    """流式保存本地文件到存储，大图片不全量进内存。

    入参：storage_key 存储键、source_path 源文件路径。
    返回值：SavedFile，含大小与 sha256。
    异常：存储未接入或路径穿越抛 500 统一 Error。
    """
    # 先校验存储可用
    current_type = storage_type()
    # 正式目标路径，含穿越校验
    target = _local_target(storage_key)
    # 确保目标目录存在
    target.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件同目录改名原子落键
    tmp_path = target.parent / f".{uuid.uuid4().hex}.part"
    # 已写字节数与哈希计算器
    size_bytes = 0
    hasher = hashlib.sha256()
    # 文件头采样
    head = bytearray()
    try:
        # 流式拷贝边算哈希
        with source_path.open("rb") as source, tmp_path.open("wb") as sink:
            while True:
                chunk = source.read(CHUNK_BYTES)
                if not chunk:
                    break
                size_bytes += len(chunk)
                hasher.update(chunk)
                if len(head) < HEAD_BYTES:
                    head.extend(chunk[: HEAD_BYTES - len(head)])
                sink.write(chunk)
        # 改名落正式存储键
        os.replace(tmp_path, target)
    except BaseException:
        # 失败清临时文件
        tmp_path.unlink(missing_ok=True)
        raise
    # 组装保存结果
    return SavedFile(
        storage_type=current_type,
        storage_key=storage_key,
        size_bytes=size_bytes,
        sha256=hasher.hexdigest(),
        head=bytes(head),
    )
