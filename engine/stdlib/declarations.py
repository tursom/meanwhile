"""受信任的标准库模块声明。普通类型包只通过 SDK 添加数据，不能改写快照布局。"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from type_system.capabilities import Capability

if TYPE_CHECKING:
    from type_system.sdk import Module


@dataclass(frozen=True)
class StandardModule:
    """模块 ID 来自白名单中的文件名，版本由标准库统一分配。

    types 和 properties 声明原生契约。capabilities 只提供可选的实体字段，
    actor_properties 将其中可展示的字段或派生值绑定到属性。overrides 只允许
    填充核心预留的空槽。独立组件使用 build 通过公共 SDK 注册，不改变原生布局。
    """

    types: dict = field(default_factory=dict)
    properties: dict = field(default_factory=dict)
    capabilities: dict[str, Capability] = field(default_factory=dict)
    actor_properties: dict = field(default_factory=dict)
    joins: dict = field(default_factory=dict)
    readonly: tuple[str, ...] = ()
    overrides: dict[str, dict[str, str]] = field(default_factory=dict)
    build: Callable[[Module], None] | None = None
    rewrites: dict = field(default_factory=dict)
    actions: dict = field(default_factory=dict)
    time: Callable[[dict, int], dict] | None = None

    @property
    def requires(self):
        # 能力的跨模块依赖也决定装配顺序，不另维护第二份依赖名录。
        return {ref.partition('.')[0] for cap in self.capabilities.values() for ref in cap.requires}
