from contextlib import AbstractContextManager
from typing import Any, Protocol


class EnginePort(Protocol):
    """封装 meanwhile_v2 6 入口，apps 禁止直接 import meanwhile_v2 散落调用"""
    def compile_blueprint(self, docs: list[dict[str, Any]]) -> dict[str, Any]: ...
    def apply(self, workspace_id: str, req: dict[str, Any]) -> dict[str, Any]: ...
    def query(self, workspace_id: str, req: dict[str, Any]) -> dict[str, Any]: ...
    def resume(self, workspace_id: str, req: dict[str, Any]) -> dict[str, Any]: ...
    def manage(self, workspace_id: str, cmd: dict[str, Any]) -> dict[str, Any]: ...


class InferencePort(Protocol):
    """独立主体 AI / 助手 / 局部裁决调用接口；预算计量用装饰器包装，严禁 monkey-patch"""
    def invoke(self, *, principal: str, purpose: str, prompt_slice: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]: ...


class SearchPort(Protocol):
    """外置向量检索适配器（响应 NeedsSearch，必须执行 Pre-Filtering）"""
    def search(self, *, principal: str, req: dict[str, Any]) -> dict[str, Any]: ...


class OverlayAdapterPort(Protocol):
    """外部事实/日志/Git 临时子图适配器（响应 NeedsOverlay，必须按 principal 二次验权）"""
    def fetch_overlay(self, *, principal: str, req: dict[str, Any]) -> dict[str, Any]: ...


class QuotaPort(Protocol):
    """磁盘与计算配额守卫"""
    def reserve_disk(self, user_id: str, bytes_needed: int, *, archive: bool = False) -> AbstractContextManager[None]: ...
    def check_auth_epoch(self, principal: str, expected_epoch: int) -> bool: ...


class EventBusPort(Protocol):
    """主题化事件总线（仅在 commit 成功后发布）"""
    def publish(self, *, topic: str, workspace_id: str, branch: str, revision: int, view_version: str) -> None: ...
