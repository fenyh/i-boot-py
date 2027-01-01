# i-boot-py

[![CI](https://github.com/fenyh/i-boot-py/actions/workflows/ci.yml/badge.svg)](https://github.com/fenyh/i-boot-py/actions/workflows/ci.yml) · [Apache-2.0](LICENSE) · [贡献指南](CONTRIBUTING.md)

**用 FastAPI 和 PostgreSQL 开发异步管理接口。** 从一条商品记录开始，跑通登录、权限校验、事务写入、分页查询和错误追踪。

借鉴 [i-boot4](https://github.com/fenyh/i-boot4) 的响应和分页约定。这个仓库是独立的 Python 后端起点，使用自己的数据库和路由。首版不含 Vue 管理台、代码生成器或任务调度。

## 本地启动

准备 [uv](https://docs.astral.sh/uv/) 和 Docker Compose。默认使用 Python 3.13，CI 同时验证 3.14。以下命令在仓库根目录执行。

```bash
git clone https://github.com/fenyh/i-boot-py.git
cd i-boot-py
cp .env.example .env
uv sync --locked
docker compose up -d --wait
uv run alembic upgrade head
uv run python -m iboot.cli iboot --role admin
uv run uvicorn iboot.main:create_app --factory --reload
```

创建账号时终端会提示输入 12–256 位密码。没有默认账号。已有 PostgreSQL 的项目可跳过 Compose，修改 `.env` 中的 `IBOOT_DATABASE_URL`，使用 `postgresql+asyncpg://` 连接独立的空数据库。

打开 [Swagger UI](http://127.0.0.1:8000/docs)：

1. 在 `POST /api/auth/login` 提交用户名和密码，复制返回的 `data.access_token`。
2. 点击 **Authorize**，只粘贴令牌。调用 `GET /api/auth/me` 查看角色和权限。
3. 在 `POST /api/products` 提交下面的 JSON。再执行 `GET /api/products?name=咖啡&pageIndex=1&pageSize=20`。

```json
{"sku":"COFFEE-01","name":"挂耳咖啡","price":"29.90"}
```

首次创建返回 HTTP 201。价格使用十进制字符串，避免客户端浮点数丢失精度。再次提交相同 SKU 会收到 HTTP 409：

```json
{
  "code": 40901,
  "msg": "SKU already exists",
  "data": null,
  "traceId": "115aa681cbf74379bb2a1506ad05c8f3"
}
```

用 `uv run python -m iboot.cli reader` 创建只读账号，登录后重复上面的写入，应收到 HTTP 403。按 Ctrl+C 停止服务，`docker compose down` 停止数据库并保留数据卷。

## 接口约定

| 接口 | 权限或用途 |
| --- | --- |
| `GET /health` | 检查数据库连接 |
| `POST /api/auth/login` | 登录，返回可撤销的 Bearer 令牌 |
| `GET /api/auth/me`、`POST /api/auth/logout` | 查看当前账号、注销当前令牌 |
| `GET /api/products`、`GET /api/products/{product_id}` | `product:read`，viewer 和 admin |
| `POST /api/products`、`PUT /api/products/{product_id}`、`DELETE /api/products/{product_id}` | `product:write`，admin |

HTTP 状态表示请求结果，业务成功码为 200。分页的 `size` 是符合条件的记录总数，`pages` 是总页数。错误时按 `code` 处理，排查时用 `traceId` 对应响应头 `X-Trace-Id`。

| 业务码 | 含义 |
| --- | --- |
| 40101 / 40102 | 会话无效或缺失 / 登录失败 |
| 40301 | 当前角色没有所需权限 |
| 40401 / 40901 | 商品不存在 / SKU 重复 |
| 42200 | 入参错误，`data` 包含字段路径和错误类型 |
| 50000 / 50300 | 未处理的服务错误 / 健康检查无法连接数据库 |

## 新增业务

以 [商品模块](iboot/products.py) 为例。路由声明 `Result[T]`，FastAPI 直接生成对应的 OpenAPI 模型。可预期的业务错误抛出 `Problem`，其余异常交给[统一处理器](iboot/http.py)。

- 在 [models.py](iboot/models.py) 添加 ORM 模型，用 Alembic 生成并审查迁移。
- 在业务模块声明输入、输出和路由，使用 `require(...)` 绑定权限，在 [main.py](iboot/main.py) 注册路由。新权限需要同时更新 CLI 初始角色和已有角色的迁移。
- 通过 [Session](iboot/db.py) 注入请求事务。在业务代码里用 `flush()` 获取主键或检查约束，提交和回滚由依赖统一处理。并发任务各自使用独立会话。
- 参考 [集成测试](tests/test_api.py)，覆盖有权限与无权限两条路径。

## 部署

在独立环境注入数据库连接串和 `IBOOT_SESSION_HOURS`（默认 8 小时）。示例数据库密码仅供本机开发。先运行一次迁移，再启动服务：

```bash
uv sync --locked --no-dev
.venv/bin/alembic upgrade head
.venv/bin/uvicorn iboot.main:create_app --factory --host 127.0.0.1 --port 8000
```

在反向代理配置 HTTPS 和登录限流。每个进程独立持有连接池，密码校验使用 Argon2 和受并发限制的工作线程。数据库仅保存令牌摘要；退出登录立即撤销当前令牌，后续登录清理该用户的过期会话。非交互创建账号可向 CLI 进程单独注入 `IBOOT_NEW_PASSWORD`。
