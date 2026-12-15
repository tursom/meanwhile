"""Deployment-owned native turn bindings. No code or approvals come from the save."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from types import MappingProxyType

from compiler import canonical, verify
from compiler.lowering import prepare
import timeline
from runtime.host import Host
from runtime.persistent import PersistentRuntime
from runtime.store import TURN_POLICY, TimelineStore
from runtime.tasks import Contract


@dataclass(frozen=True)
class TurnBinding:
    """Trusted adapter for a verified assembly. Bump the policy ref on adapter changes.

    plan is deterministic, not an interpreter: only map validated native inputs
    to preapproved command templates. Optional sample selects occurrence-time
    evidence instead of raw outcomes for plan. project receives an authorized scope reader.
    render is a pure renderer, or None for a single L1 source of narrative blocks.
    """

    ref: str
    ir: dict
    authority: Callable
    host: Host
    contracts: dict
    plan: Callable[[str, dict, list], list]
    project: Callable[[Callable], dict]
    validate: Callable[[dict, dict, str], bool]
    render: Callable[[dict, dict], str] | None
    sample: Callable | None = None

    @classmethod
    def assemble(cls, assembly, packages, *, bindings, authority, host, policies, ref,
                 plan, project, validate, render=None, sample=None):
        if not isinstance(host, Host) or not isinstance(ref, str) or not ref.strip():
            raise ValueError('缺少受信运行时或策略版本')
        if not all(map(callable, (plan, project, validate))) or not all(
                f is None or callable(f) for f in (render, sample)):
            raise ValueError('回合适配器不完整')
        candidate = prepare(assembly, packages, bindings=replace(bindings, levels=host.handshake()))
        ir = verify(candidate.ir, authority().trust)
        contracts = {}
        for name, slot in candidate.report['contracts'].items():
            policy = policies.get(name)
            if (not isinstance(policy, Contract) or policy.ref != name or not policy.version
                    or not callable(policy.reduce) or policy.project is not None and not callable(policy.project)):
                raise ValueError('缺少匹配的归约契约')
            contracts[slot] = policy
        binding = cls(ref, ir, authority, host, MappingProxyType(contracts), plan, project, validate, render, sample)
        binding.check()
        return binding

    def check(self):
        for bp in self.ir['scope_blueprints'].values():
            for task in bp['semantic_tasks']:
                contract = self.contracts[task['contract_ref']]
                if self.host.check(contract.ref).execution != task['execution']:
                    raise PermissionError('执行等级不匹配')

    @property
    def key(self):
        policy = [self.ref, self.ir['artifact_digest'], self.render is None,
                  {k: [c.ref, c.version] for k, c in self.contracts.items()}]
        if self.sample is not None:
            policy.append('native-facts/1')
        return canonical.digest(policy)

    def start(self, db, state, *, initial=None):
        """Trusted new-save path; never mark a preexisting head after the fact."""
        self.check()
        store = TimelineStore(db)
        with store.bind():
            timeline.start(db, state)
            PersistentRuntime.create(self.ir, self.authority, store, initial=initial,
                                     meta={TURN_POLICY: self.key}, contracts=self.contracts)
        return store.save_id

    def open(self, store, branch):
        self.check()
        return PersistentRuntime.open(self.ir, self.authority, store, branch, contracts=self.contracts)
