"""日志配置模块。

日志分级落盘轮转在部署阶段接文件处理器，骨架阶段先统一格式输出控制台，
格式含时间、级别、模块、请求编号占位，便于后续审计与追踪对齐。
"""

# logging：标准库日志
import logging
# sys：日志输出到标准输出，由 systemd 收集
import sys


def setup_logging(
    # 日志级别名：DEBUG / INFO / WARNING / ERROR
    level: str = "INFO",
) -> None:
    """初始化全局日志格式与输出。

    入参：level 日志级别名。
    出参：无，配置根日志器，后续模块用 logging.getLogger(__name__) 取用。
    """
    # 统一格式：时间 级别 模块名 消息
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    # 控制台处理器，输出到标准输出
    handler = logging.StreamHandler(sys.stdout)
    # 处理器套用统一格式
    handler.setFormatter(formatter)
    # 根日志器设置级别并挂处理器，force 覆盖已有配置保证格式一致
    logging.basicConfig(level=level, handlers=[handler], force=True)
