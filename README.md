# i-boot-py

[![CI](https://github.com/fenyh/i-boot-py/actions/workflows/ci.yml/badge.svg)](https://github.com/fenyh/i-boot-py/actions/workflows/ci.yml) · [Apache-2.0](LICENSE) · [贡献指南](CONTRIBUTING.md)

**0.3.0 · Python 3.13 / 3.14 · FastAPI · SQLAlchemy 2 · PostgreSQL**

参考 [i-boot4](https://github.com/fenyh/i-boot4) 的异步管理系统脚手架。登录后可以直接管理用户、角色、部门、岗位、菜单、区域、字典、系统参数和公告；从已有业务表生成接口、管理表单和权限迁移。管理台由 FastAPI 同源提供，无需前端构建。

[从表生成页面](docs/开发与生成.md) · [配置和部署](docs/部署.md) · [版本记录](CHANGELOG.md) · [安全反馈](SECURITY.md)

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

访问 [管理台](http://127.0.0.1:8000/admin/)，用刚创建的账号登录，在「商品管理」中新增并搜索商品。也可以打开 [Swagger UI](http://127.0.0.1:8000/docs)：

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

## 管理与运维

- 用户权限取主角色和附加角色的并集。管理员可限时停用账号、撤销在线会话、查看登录及操作日志。菜单控制显示，接口独立鉴权。
- 任务支持五段 UTC Cron 和带秒的六段 Cron、参数、下次执行时间预览、手动执行和记录查询。自动执行需要单独开启。
- 支持分片上传、图形验证码、登录加密和独立巡检。模型助手支持授权跨表统计、查询计划复核和明确选择的联网搜索。全局限流需要 Redis。配置见[部署说明](docs/部署.md)。
- [业务生成器](docs/开发与生成.md)支持树形父子关系、字典、关联选项、范围过滤、图片、附件和主从表。复杂业务可参考[商品模块](iboot/modules/products.py)直接编写路由。

从 0.2.0 更新，特别是已经生成业务模块的工程，请先阅读[迁移与权限变更](docs/部署.md#升级与可选配置)。

## 从 0.1 升级

备份 PostgreSQL，停止旧服务，更新代码后运行 `uv sync --locked`、`uv run alembic upgrade head` 和 `uv run alembic check`，再启动新服务。迁移保留原账号、会话及商品，为内置角色初始化权限。若曾手动调整内置角色，请核对权限。Python 模块路径变更见[版本记录](CHANGELOG.md)。

本项目使用独立的数据库结构、管理台和路由，不能直接连接 i-boot4 的库。两者的功能边界见[开发说明](docs/开发与生成.md)。
