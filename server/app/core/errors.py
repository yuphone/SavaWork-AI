"""统一错误模块。

契约约定：成功直接返回数据，出错统一 Error 结构
（code 错误码、message 人话说明、requestId 请求编号、details 字段级明细）。
本模块定义业务异常与错误响应构造，main 里注册全局异常处理。
"""

# uuid：生成请求编号，便于日志追溯
import uuid

# typing.Any：details 明细为任意 JSON 结构
from typing import Any


class ApiError(Exception):
    """业务接口异常类。

    业务层校验失败、权限不足、资源不存在等统一抛本异常，
    由全局处理转成契约 Error 响应，不在各接口里手写错误返回。
    """

    def __init__(
        self,
        # HTTP 状态码，如 400 参数错、401 未登录、403 无权、404 不存在、409 冲突、429 限流
        status_code: int,
        # 机器可读错误码，小写下划线，如 invalid_argument、unauthorized、forbidden、not_found
        code: str,
        # 给用户看的人话错误说明
        message: str,
        # 字段级校验明细列表，每项含 field 与 message；无明细时为 None
        details: list[dict[str, str]] | None = None,
    ) -> None:
        """初始化业务异常。

        入参：status_code 状态码、code 错误码、message 说明、details 明细。
        出参：无，异常对象携带上述字段供全局处理读取。
        """
        # 调用父类，异常文本用 message 便于日志阅读
        super().__init__(message)
        # 保存 HTTP 状态码
        self.status_code = status_code
        # 保存机器可读错误码
        self.code = code
        # 保存人话错误说明
        self.message = message
        # 保存字段级明细，无则空列表
        self.details = details or []


def new_request_id() -> str:
    """生成新的请求编号。

    返回值：32 位十六进制字符串，写入 Error 的 requestId 与日志。
    """
    # uuid4 随机生成，去掉连字符
    return uuid.uuid4().hex


def build_error_body(
    # 机器可读错误码
    code: str,
    # 人话错误说明
    message: str,
    # 请求编号，缺省自动生成
    request_id: str | None = None,
    # 字段级校验明细列表
    details: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """构造契约统一 Error 响应体。

    入参：code、message、request_id、details。
    返回值：含 code、message、requestId、details 四字段的字典，字段小驼峰。
    """
    # 按契约字段名组装，details 无内容时也返回空列表保持结构稳定
    return {
        "code": code,
        "message": message,
        "requestId": request_id or new_request_id(),
        "details": details or [],
    }
