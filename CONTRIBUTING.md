# 参与贡献

先按 README 启动本地 PostgreSQL。在项目根目录创建独立测试库（首次运行一次），再执行与 CI 相同的检查：

```bash
docker compose exec db createdb -U iboot iboot_test
export IBOOT_TEST_DATABASE_URL=postgresql+asyncpg://iboot:local-development-only@127.0.0.1:55432/iboot_test
IBOOT_DATABASE_URL="$IBOOT_TEST_DATABASE_URL" uv run alembic upgrade head
IBOOT_DATABASE_URL="$IBOOT_TEST_DATABASE_URL" uv run alembic check
uv run ruff check .
uv run ruff format --check .
uv run mypy iboot tests
for script in iboot/static/*.js; do node --input-type=module --check < "$script" || exit 1; done
uv run pytest --cov=iboot --cov-fail-under=80
```

完整测试还需设置 `IBOOT_TEST_REDIS_URL` 指向独立 Redis 测试库。测试使用已迁移的空库，常规请求用外层事务回滚，连接池、CLI 和提交失败测试使用真实连接。不要指向业务库。修改 ORM 后在已升级到 head 的开发库运行 `uv run alembic revision --autogenerate -m "describe change"`，检查生成的 SQL 操作并在临时库验证升级和回退。

提交时说明行为变化和验证方式。涉及接口变更时，同步更新响应模型和示例。不要提交本地环境变量、令牌或真实业务数据。
