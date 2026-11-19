"""Schema 缓存刷新服务启动接入测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.asyncio
class TestCacheRefresherBootstrap:
    """覆盖功能 6.4.1 的应用生命周期接入。"""

    # 方法作用：验证启用时创建刷新服务并注册到 AppContext。
    # Args: self - pytest 测试类实例；monkeypatch - pytest 补丁工具。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    async def test_start_registers_cache_refresh_service(self, monkeypatch) -> None:
        """服务必须在启动阶段注册关闭器，不能创建失管后台任务。"""
        # Arrange
        import src.datasource.registry as registry_module
        import src.knowledge.cache_refresher as refresher_module
        import src.knowledge.schema_manager as schema_module
        from src import app_context, bootstrap

        context = SimpleNamespace(set_resource=MagicMock())
        registry = SimpleNamespace()
        manager = SimpleNamespace()
        refresher = SimpleNamespace()
        service = SimpleNamespace(start=AsyncMock(), close=AsyncMock())
        monkeypatch.setattr(app_context, "get_app_context", lambda: context)
        monkeypatch.setattr(registry_module, "get_registry", lambda: registry)
        monkeypatch.setattr(schema_module, "SchemaManager", MagicMock(return_value=manager))
        refresher_factory = MagicMock(return_value=refresher)
        service_factory = MagicMock(return_value=service)
        monkeypatch.setattr(refresher_module, "CacheRefresher", refresher_factory)
        monkeypatch.setattr(refresher_module, "CacheRefreshService", service_factory)
        settings = SimpleNamespace(
            schema_cache_refresh_enabled=True,
            schema_cache_refresh_interval_seconds=3600,
            datasource_cache_backend="local",
            redis_url="redis://localhost:6379/0",
        )

        # Act
        await bootstrap._start_schema_cache_refresh(settings)

        # Assert
        refresher_factory.assert_called_once_with(
            schema_manager=manager,
            redis_client=None,
        )
        service_factory.assert_called_once_with(refresher, registry, 3600)
        service.start.assert_awaited_once()
        assert context.set_resource.call_args.args[:2] == (
            "schema_cache_refresh_service",
            service,
        )

    # 方法作用：验证关闭时不创建刷新器、不启动后台任务、不登记资源。
    # Args: self - pytest 测试类实例；monkeypatch - pytest 补丁工具。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    async def test_start_skips_when_disabled(self, monkeypatch) -> None:
        """关闭定时同步后，启动阶段不得留下任何后台任务；表结构只在手动点击时同步。"""
        # Arrange
        import src.knowledge.cache_refresher as refresher_module
        from src import app_context, bootstrap

        context = SimpleNamespace(set_resource=MagicMock())
        refresher_factory = MagicMock()
        service_factory = MagicMock()
        monkeypatch.setattr(app_context, "get_app_context", lambda: context)
        monkeypatch.setattr(refresher_module, "CacheRefresher", refresher_factory)
        monkeypatch.setattr(refresher_module, "CacheRefreshService", service_factory)
        settings = SimpleNamespace(
            schema_cache_refresh_enabled=False,
            schema_cache_refresh_interval_seconds=3600,
            datasource_cache_backend="local",
            redis_url="redis://localhost:6379/0",
        )

        # Act
        await bootstrap._start_schema_cache_refresh(settings)

        # Assert
        refresher_factory.assert_not_called()
        service_factory.assert_not_called()
        context.set_resource.assert_not_called()


class TestSchemaCacheRefreshDefault:
    """覆盖功能 6.4.6：表结构定时同步默认关闭，只在数据源页手动点击时同步。"""

    # 方法作用：验证代码默认值为关闭。
    # Args: self - pytest 测试类实例。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_setting_defaults_to_disabled(self) -> None:
        """未显式配置时，后台不得每小时全量同步所有数据源的表结构。"""
        # Arrange
        from src.config import Settings

        # Act
        default = Settings.model_fields["schema_cache_refresh_enabled"].default

        # Assert
        assert default is False

    # 方法作用：验证两份配置模板与代码默认值一致。
    # Args: self - pytest 测试类实例。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_config_templates_match_default(self) -> None:
        """模板常被直接复制成运行配置，必须与代码默认值同为关闭，注释里的默认值也要一致。"""
        # Arrange
        root = Path(__file__).resolve().parents[2]

        # Act
        env_lines = (root / ".env.example").read_text(encoding="utf-8").splitlines()
        yaml_lines = (root / "config" / "app.example.yaml").read_text(encoding="utf-8").splitlines()
        env_at = env_lines.index("SCHEMA_CACHE_REFRESH_ENABLED=false")
        yaml_at = yaml_lines.index("schema_cache_refresh_enabled: false")

        # Assert
        assert "默认值：false" in env_lines[env_at - 1]
        assert "默认值：false" in yaml_lines[yaml_at - 1]
