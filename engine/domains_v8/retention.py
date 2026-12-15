"""Independent channels share the compiled clock and formula, never the anchor."""

from copy import deepcopy

from runtime_v8 import metrics, transforms

from .cognition import RULES, require


class Retention:
    def __init__(self, bp, names, scope):
        self.bp, self.scope = bp, scope
        self.axis = names['metrics']['sleep_cycles']
        self.value = names['metrics']['memory_retention']
        self.slots = names['slots']
        self.transforms = {x['id']: x for x in bp['transforms']}
        self.transitions = [(rule['trigger'], self.transforms[effect['transform']])
                            for rule in bp['rules'] if rule['trigger'].get('metric') == self.value
                            for effect in rule['effects'] if 'transform' in effect]

    def tick(self, state):
        return state['current'][self.axis]

    def channel(self, state, name, *, base=None):
        initial, stability = RULES['channels'][name]
        if base is not None:
            require(type(base) is int and 1 <= base <= 100)
            initial = base
        return {self.slots['last_strengthened']: self.tick(state),
                self.slots['base']: initial, self.slots['stability']: stability}

    def effective(self, state, anchor):
        return metrics.values(self.bp, state, anchor)[self.value]

    def strengthen(self, state, anchor):
        value = self.effective(state, anchor)
        require(value > 0)
        config = RULES['reinforcement']
        anchor[self.slots['base']] = min(100, value + config['bonus'])
        stability = self.slots['stability']
        ceiling = next(s['max'] for s in self.bp['slots'] if s['id'] == stability)
        anchor[stability] = min(ceiling, anchor[stability] + config['stability_gain'])
        anchor[self.slots['last_strengthened']] = self.tick(state)

    def _expiry(self, start, anchor, delta):
        # The last band has no IR transform. Locate first zero with the same
        # monotone formula rather than scanning ticks or dating GC at batch end.
        lo, hi = 0, delta
        while lo < hi:
            mid = (lo + hi) // 2
            probe = deepcopy(start)
            probe['current'][self.axis] += mid
            if self.effective(probe, anchor):
                lo = mid + 1
            else:
                hi = mid
        return self.tick(start) + lo

    def settle(self, start, end, episode, protections):
        changes = []
        anchor = episode['core']
        delta = self.tick(end) - self.tick(start)
        if 'keep_alive' in protections:
            return changes
        selection = episode['selection']
        if 'detail' in episode and not self.effective(end, episode['detail']):
            selection.pop('details', None)
            del episode['detail']
        # Start at the strengthening anchor: a just-released protection may
        # have suppressed an earlier transition. Never expand on a rising score.
        probe = deepcopy(start)
        probe['current'][self.axis] = anchor[self.slots['last_strengthened']]
        events = metrics.advance(self.bp, probe, anchor, self.axis, self.tick(end) - self.tick(probe))
        for event in events:
            for trigger, transform in self.transitions:
                if event['trigger'] != trigger:
                    continue
                mode = transform['mode']
                if mode == 'lossy_summary' and episode['form'] == 'vivid':
                    episode['form'] = 'gist'
                elif mode == 'edge_reduction' and episode['form'] in ('vivid', 'gist'):
                    episode['form'] = 'impression'
                    episode.pop('identities', None)
                    episode.pop('reinterpretations', None)
                else:
                    continue
                episode['selection'] = selection = transforms.apply(transform, selection, scope=self.scope)
                episode.pop('detail', None)
                changes.append((max(self.tick(start), event['at']), episode['form']))
        if not self.effective(end, anchor):
            form = 'dormant' if 'keep_dormant' in protections else 'evictable'
            if episode['form'] != form:
                episode['form'] = form
                changes.append((self._expiry(start, anchor, delta), form))
        return changes
