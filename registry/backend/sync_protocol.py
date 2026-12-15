"""Bounded, pair-authenticated messages for the admin-operated sync relay."""
import hmac
import json
import os
import time
from typing import Annotated

from fastapi import HTTPException
from pydantic import Field, TypeAdapter

from . import policy
from . import policy_ir as ir
from .auth import Body, Name
from .publishing import Version
from .validation import MAX_BYTES, MAX_PACKAGES, MAX_TOTAL, sha

Digest = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
Site = Annotated[str, Field(pattern=r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')]
TTL = 600
META = {'license', 'rating', 'description', 'kind', 'attestations'}


class Peer(Body):
    key: Digest = Field(repr=False)
    trusted: bool = False
    namespace: Name | None = None  # local import space; absent means outbound only
    outbound: bool = False

    def sign(self, purpose, *parts):
        try:
            data = ir.canonical(['meanwhile.registry.sync/1', purpose, *parts])
        except (ValueError, RecursionError):
            raise HTTPException(422, 'sync_invalid_message') from None
        return hmac.digest(bytes.fromhex(self.key), data, 'sha256').hex()

    def verify(self, mac, purpose, *parts):
        if not hmac.compare_digest(mac, self.sign(purpose, *parts)):
            raise HTTPException(403, 'sync_auth_failed')


def configure(state):
    try:
        data = json.loads(os.getenv('REGISTRY_SYNC_PEERS') or '{}', object_pairs_hook=policy.unique)
        peers = TypeAdapter(dict[Site, Peer]).validate_python(data, strict=True)
        if (state.db.site_id in peers or len({p.key for p in peers.values()}) != len(peers)
                or any(p.namespace and not p.namespace.startswith('mirror_') for p in peers.values())):
            raise ValueError
        state.sync_peers = peers
    except (ValueError, TypeError, RecursionError):
        raise ValueError('invalid REGISTRY_SYNC_PEERS') from None


class Route(Body):
    source: Site
    target: Site
    namespace: Name
    id: Name
    version: Version
    expires: int

    def peer(self, state, *, outbound):
        local, remote = (self.source, self.target) if outbound else (self.target, self.source)
        peer = state.sync_peers.get(remote)
        if (local != state.db.site_id or local == remote or not peer or state.private
                or not (peer.outbound if outbound else peer.namespace)):
            raise HTTPException(403, 'sync_disabled')
        if not 0 < self.expires - int(time.time()) <= TTL:
            raise HTTPException(409, 'sync_expired')
        return peer


class Intent(Body):
    route: Route
    snapshot: Digest
    mac: Digest


class Item(Body):
    namespace: Name
    id: Name
    version: Version
    package_id: Site
    release_digest: Digest
    sha256: Digest
    size: int = Field(gt=0, le=MAX_BYTES)
    requires: dict[Name, Digest] = Field(max_length=MAX_PACKAGES - 1)
    attestations: list[dict] = Field(max_length=128)
    metadata: Digest


class Offer(Body):
    intent: Intent
    items: list[Item] = Field(min_length=1, max_length=MAX_PACKAGES)
    snapshot: Digest
    mac: Digest

    def check_graph(self):
        route = self.intent.route
        root = self.items[-1]
        if ((route.namespace, route.id, route.version) != (root.namespace, root.id, root.version)
                or sum(i.size for i in self.items) > MAX_TOTAL):
            raise HTTPException(422, 'sync_invalid_closure')
        seen, needed = {}, {root.id}
        for item in self.items:
            if item.id in seen or any(seen.get(k) != v for k, v in item.requires.items()):
                raise HTTPException(422, 'sync_invalid_closure')
            seen[item.id] = item.release_digest
            needed.update(item.requires)
        if needed != seen.keys() or len(set(seen.values())) != len(seen):
            raise HTTPException(422, 'sync_invalid_closure')


class Confirmation(Body):
    offer: Offer
    confirm: Digest


class Ticket(Confirmation):
    index: int = Field(ge=0, lt=MAX_PACKAGES)
    snapshot: Digest
    grant: Digest

    def verify(self, peer):
        if self.index >= len(self.offer.items):
            raise HTTPException(422, 'sync_invalid_item')
        peer.verify(self.grant, 'grant', self.offer.mac, self.confirm, self.index, self.snapshot)


class Delivery(Body):
    ticket: Ticket
    raw: str
    metadata: dict
    issued: int
    proof: Digest

    def intact(self):
        item = self.ticket.offer.items[self.ticket.index]
        raw = self.raw.encode()
        try:
            return (len(raw) == item.size and sha(raw) == item.sha256 and not self.metadata.keys() - META
                    and ir.digest(self.metadata) == item.metadata
                    and self.metadata.get('attestations', []) == item.attestations)
        except (ValueError, RecursionError):
            return False

    def verify(self, peer):
        self.ticket.verify(peer)
        peer.verify(self.proof, 'export', self.ticket.grant, self.issued)
        if not 0 <= int(time.time()) - self.issued <= 60:
            raise HTTPException(409, 'sync_export_expired')
