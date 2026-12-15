"""Host diagnostics only. Report observed paths separately from recommendations."""

from collections import Counter
from dataclasses import asdict


def _p95(values):
    ordered = sorted(v for v in values if v is not None)
    return ordered[(95 * len(ordered) - 1) // 100] if ordered else None


def _ratio(pairs):
    numerator = denominator = 0
    for n, d in pairs:
        if n is None or d is None:
            return None
        numerator += n
        denominator += d
    return numerator / denominator if denominator else None


def explain_turn(store, turn_id):
    for t in reversed(store.snapshot()):
        if t.turn_id == turn_id:
            return dict(turn_id=t.turn_id, mode=t.mode, baseline_kind=t.baseline_kind,
                        required_work=t.required_work, candidate_count=t.candidate_count,
                        rejection_codes=t.rejection_codes, estimated_cost=t.estimated_cost,
                        recommended_path=t.recommended_path, actual_path=t.actual_path,
                        fallback_reason=t.fallback_reason, complete=t.complete, failed=t.failed,
                        total_turn_ms=t.total_turn_ms, sync_blocked_ms=t.sync_blocked_ms,
                        main_narrative_ms=t.main_narrative_ms, user_perceived_extra_ms=t.user_perceived_extra_ms,
                        scope_conservative_hits=t.scope_conservative_hits, total_witness_lookups=t.total_witness_lookups,
                        dirty_fanout_nodes=t.dirty_fanout_nodes, active_graph_nodes=t.active_graph_nodes,
                        historical_graph_nodes=t.historical_graph_nodes,
                        total_cpu_ms=t.total_cpu_ms, isolated_calls=t.isolated_calls,
                        total_commit_count=t.total_commit_count, full_commit_count=t.full_commit_count,
                        barrier_samples=[asdict(b) for b in t.barrier_samples], shadow=asdict(t.shadow),
                        estimated_savings_ms=t.shadow.estimated_savings_ms)
    return None


def explain_subject(store, scope_id, subject_key):
    return [asdict(step) for step in store.tracer.get_chain(scope_id, subject_key)]


def _summary(rows):
    commits = [t for t in rows if t.mode == 'commit' and not t.failed]
    barriers = [b for t in rows for b in t.barrier_samples]
    savings = [t.shadow for t in rows if t.shadow.estimated_savings_ms is not None]
    graph = next((t for t in reversed(rows) if t.active_graph_nodes and t.historical_graph_nodes is not None), None)
    waits = [t.sync_blocked_ms for t in rows if t.isolated_calls]
    return dict(
        turns=len(rows), failed=sum(t.failed for t in rows),
        shadow_statuses=dict(Counter(t.shadow.status for t in rows)),
        actual_paths=dict(Counter(t.actual_path for t in rows)),
        total_turn_p95_ms=_p95(t.total_turn_ms for t in rows),
        user_perceived_extra_p95_ms=_p95(t.user_perceived_extra_ms for t in rows),
        blocking_turn_mean_ms=sum(waits) / len(waits) if waits else None,
        blocking_turn_p95_ms=_p95(waits),
        scope_conservative_ratio=_ratio((t.scope_conservative_hits, t.total_witness_lookups)
                                        for t in rows if t.scope_conservative_hits is not None),
        dirty_fanout_p95=_p95(t.dirty_fanout_nodes for t in rows),
        latest_history_active_ratio=graph.historical_graph_nodes / graph.active_graph_nodes if graph else None,
        sync_blocked_ratio=_ratio((t.sync_blocked_ms, t.total_turn_ms) for t in rows),
        isolated_calls_per_commit=_ratio((t.isolated_calls, t.total_commit_count) for t in commits),
        full_commit_ratio=_ratio((t.full_commit_count, t.total_commit_count) for t in commits),
        barrier_count=len(barriers), blocking_count=sum(b.was_blocking_turn for b in barriers),
        queue_p95_ms=_p95(b.queue_ms for b in barriers),
        worker_exec_p95_ms=_p95(b.worker_exec_ms for b in barriers),
        shadow_cpu_ratio=_ratio((t.shadow.cpu_ms, t.total_cpu_ms) for t in rows),
        shadow_latency_p95_ms=_p95(t.shadow.latency_ms for t in rows if t.shadow.status in
                                   ('match', 'mismatch', 'invalid')),
        estimated_savings_ms=sum(s.estimated_savings_ms for s in savings) if savings else None,
        estimated_savings_ratio=_ratio((s.estimated_savings_ms, s.reference_ms) for s in savings))


def summarize(store):
    rows = store.snapshot()
    return dict(_summary(rows), dropped=store.dropped,
                by_mode={mode: _summary([t for t in rows if t.mode == mode])
                         for mode in ('read', 'preview', 'commit')})
