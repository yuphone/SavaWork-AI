"""随应AI向量与图谱数据清理脚本。

用途：整库重置（新企业从注册管理员开始）时，删除 Milvus 旧向量集合
与 Neo4j 全部节点关系。MySQL 业务表清理由运维 SQL 完成，本脚本不碰
MySQL、不碰 plugins/models/enterprise_settings，也不删任何文件。

运行位置：腾讯云主服务机（能经 WireGuard 内网连 GPU 机）。
运行命令：cd ~/savawork/server && uv run python scripts/clean_vectors.py

环境变量（未设置时自动读 server/.env 同名项）：
- MILVUS_HOST：Milvus 地址，可写 host 或 host:port，
  默认 10.66.0.2:19530；MILVUS_PORT 可单独覆盖端口。
- MILVUS_USER / MILVUS_PASSWORD：Milvus 鉴权，未启用可空。
- NEO4J_URI：默认 bolt://10.66.0.2:7687。
- NEO4J_USER：默认 neo4j；NEO4J_PASSWORD：必填，无默认。

安全：执行前要求终端输入 DELETE 确认；删集合按前缀
savawork_elements 匹配（实际集合名带维度后缀如 _1024），
新资料导入时主服务会自动重建集合与图谱。
"""

# 标准库：os 读环境变量、sys 退出码、pathlib 定位 .env
import os
import sys
from pathlib import Path

# Milvus 集合名前缀：与 app.core.config 的
# retrieval_collection_prefix 默认值保持一致
COLLECTION_PREFIX = "savawork_elements"


def load_env_file() -> None:
    """把 server/.env 读进环境变量（已有环境变量优先）。

    入参：无。返回值：无。
    说明：脚本在 server/ 目录运行，.env 与 scripts/ 同级上级；
    只做 KEY=VALUE 简单解析，不覆盖终端已导出的变量，
    密码值只进进程内存，不打印、不写日志。
    """
    # env_path：server/.env 绝对路径
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        # line：去空白后的单行配置
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        # key/value：等号两侧的变量名与值，值去掉首尾引号
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def milvus_uri() -> str:
    """组装 Milvus 连接地址。

    入参：无。返回值：http://host:port 形式的连接地址。
    说明：MILVUS_HOST 可带端口；带端口时以它为准，
    未带时用 MILVUS_PORT（默认 19530）。
    """
    # host_value：环境变量里的 Milvus 主机（可含端口）
    host_value = os.environ.get("MILVUS_HOST", "10.66.0.2:19530").strip()
    if ":" in host_value:
        return f"http://{host_value}"
    # port_value：单独配置的端口，未配置用 Milvus 默认端口
    port_value = os.environ.get("MILVUS_PORT", "19530").strip()
    return f"http://{host_value}:{port_value}"


def clean_milvus() -> list[str]:
    """删除 Milvus 中全部随应AI向量集合。

    入参：无。返回值：已删除的集合名列表。
    说明：按前缀匹配，维度后缀不同的旧集合一并删除；
    无匹配集合时返回空列表，不报错（可重复运行）。
    """
    # 延迟导入：依赖随 server 的 uv 环境锁定版本安装
    from pymilvus import MilvusClient

    # client：Milvus 客户端，鉴权未启用时账号密码传空
    client = MilvusClient(
        uri=milvus_uri(),
        user=os.environ.get("MILVUS_USER", ""),
        password=os.environ.get("MILVUS_PASSWORD", ""),
    )
    # targets：前缀匹配到的全部集合名
    targets = [
        name
        for name in client.list_collections()
        if name.startswith(COLLECTION_PREFIX)
    ]
    for name in targets:
        client.drop_collection(collection_name=name)
        print(f"已删除 Milvus 集合：{name}")
    if not targets:
        print("Milvus 无随应AI集合，无需清理")
    return targets


def clean_neo4j() -> int:
    """删除 Neo4j 全部节点与关系。

    入参：无。返回值：删除的节点数。
    说明：分批删除防大图单事务内存溢出；密码只从环境变量
    NEO4J_PASSWORD 读，缺失直接报错退出，不猜默认密码。
    """
    # password：Neo4j 密码，必填
    password = os.environ.get("NEO4J_PASSWORD", "")
    if not password:
        raise SystemExit(
            "未设置 NEO4J_PASSWORD：请在 server/.env 配置或终端导出后重试"
        )
    # 延迟导入：依赖随 server 的 uv 环境锁定版本安装
    from neo4j import GraphDatabase

    # driver：Neo4j 驱动，地址默认 GPU 机 WireGuard 内网
    driver = GraphDatabase.driver(
        os.environ.get("NEO4J_URI", "bolt://10.66.0.2:7687"),
        auth=(os.environ.get("NEO4J_USER", "neo4j"), password),
    )
    # deleted_total：累计删除节点数
    deleted_total = 0
    try:
        with driver.session() as session:
            while True:
                # record：单批删除结果，含本批删除节点数
                record = session.run(
                    "MATCH (n) WITH n LIMIT 10000 "
                    "DETACH DELETE n RETURN count(n) AS deleted"
                ).single()
                # batch_deleted：本批实际删除节点数
                batch_deleted = int(record["deleted"]) if record else 0
                deleted_total += batch_deleted
                if batch_deleted == 0:
                    break
    finally:
        driver.close()
    print(f"已删除 Neo4j 节点：{deleted_total} 个（含全部关系）")
    return deleted_total


def main() -> int:
    """脚本入口：确认后依次清 Milvus 与 Neo4j。

    入参：无。返回值：进程退出码，0 成功、1 用户取消。
    """
    load_env_file()
    print("将删除 Milvus 全部随应AI向量集合与 Neo4j 全部节点关系。")
    print("MySQL、插件、模型、企业设置不受影响。")
    # confirm：终端确认输入，必须原样输入 DELETE
    confirm = input("确认清理请输入 DELETE：").strip()
    if confirm != "DELETE":
        print("已取消，未删除任何数据")
        return 1
    clean_milvus()
    clean_neo4j()
    print("清理完成：新资料导入后集合与图谱会自动重建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
