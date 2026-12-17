"""Review evidence is separate from the immutable upload and from authorship."""
import json
import os
import time
from pathlib import Path

from fastapi import HTTPException
from pydantic import Field, TypeAdapter
from sqlalchemy import JSON, BigInteger, ForeignKey, literal, or_, select
from sqlalchemy.orm import Mapped, mapped_column

from meanwhile.contracts.packaging import fingerprint, issue, key_id, load_key, subject, validate, verify

from .auth import Body
from .db import Base, Dependency
from .policy_ir import digest


class Signed(Base):
    """Append-only local statements, including refusals and withdrawals of evidence."""
    __tablename__ = 'review_statements'
    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(unique=True)
    envelope: Mapped[dict] = mapped_column(JSON)
    submission: Mapped[int | None] = mapped_column(ForeignKey('submissions.id'), index=True)


class Revoked(Base):
    __tablename__ = 'review_revocations'
    target: Mapped[str] = mapped_column(primary_key=True)
    signer: Mapped[str] = mapped_column(primary_key=True)
    envelope: Mapped[dict] = mapped_column(JSON)


class Evidence(Base):
    """The one approval actually relied on, never selected by the uploader."""
    __tablename__ = 'review_evidence'
    release: Mapped[int] = mapped_column(ForeignKey('releases.id'), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(index=True)
    signer: Mapped[str]
    expires: Mapped[int] = mapped_column(BigInteger, index=True)
    # NULL for a local signature. Otherwise pin the precise trust rule too.
    trust: Mapped[str | None]


class Standard(Body):
    id: str = Field(min_length=1, max_length=128)
    jurisdiction: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=128)


class Trust(Body):
    key_id: str = Field(pattern=r'^ed25519:[A-Za-z0-9_-]{43}$')
    policy: Standard
    max_age: int = Field(gt=0, le=315360000)


def trust_rules():
    from .policy import unique
    raw = os.getenv('REGISTRY_TRUSTED_REVIEWS', '[]')
    if raw == '[]':
        return {}
    try:
        data = json.loads(raw, object_pairs_hook=unique)
        rules = TypeAdapter(list[Trust]).validate_python(data, strict=True)
        if len(rules) > 128:
            raise ValueError
        return {digest(rule.model_dump()): rule for rule in rules}
    except (ValueError, RecursionError):
        raise HTTPException(503, 'invalid_review_trust') from None


def signing():
    path = os.getenv('REGISTRY_REVIEW_KEY')
    secret = os.getenv('REGISTRY_REVIEW_PASSWORD_FILE')
    if path is None and secret is None:
        return None, None, None
    try:
        if not path or not secret:
            raise ValueError
        password = Path(secret).read_bytes().rstrip(b'\r\n')
        if not password:
            raise ValueError
        key = load_key(Path(path), password)
        policy = Standard(id=os.getenv('REGISTRY_REVIEW_POLICY_ID', 'site.review'),
                          jurisdiction=os.getenv('REGISTRY_REVIEW_JURISDICTION', 'local'),
                          version=os.getenv('REGISTRY_REVIEW_POLICY_VERSION', '1')).model_dump()
        ttl = int(os.getenv('REGISTRY_REVIEW_TTL', '2592000'))
        if not 1 <= ttl <= 315360000:
            raise ValueError
        return key, policy, ttl
    except (OSError, ValueError, TypeError):
        raise HTTPException(503, 'review_signing_unavailable') from None


def checked(doc):
    envelopes = doc.get('attestations', [])
    try:
        return list(zip(envelopes, validate(envelopes, doc), strict=True))
    except ValueError:
        raise HTTPException(422, 'invalid_attestations') from None


def remember(s, statement, envelope):
    pair = statement['target'], statement['key_id']
    if not s.get(Revoked, pair):
        s.add(Revoked(target=pair[0], signer=pair[1], envelope=envelope))
        s.flush()


def accept(s, doc):
    # Only persist revocations after admission, never during sync or policy previews.
    for envelope, statement in checked(doc):
        if statement['type'] == 'revocation' and statement['issuer'] == statement['key_id']:
            remember(s, statement, envelope)


def external(doc, s):
    rules = trust_rules()
    if not rules or not doc.get('attestations'):
        return None
    pairs = checked(doc)
    revoked = {(a['target'], a['key_id']) for _, a in pairs if a['type'] == 'revocation'}
    for envelope, a in pairs:
        if (a['type'] != 'content_review' or a['result'] != 'approved' or a['key_id'] != a['issuer']
                or a['issued_at'] > int(time.time())):
            continue
        pair = fingerprint(envelope), a['key_id']
        if pair in revoked or s.get(Revoked, pair):
            continue
        for pin, rule in rules.items():
            if rule.key_id != a['key_id'] or rule.policy.model_dump() != a['policy']:
                continue
            end = a['issued_at'] + rule.max_age
            if a['expires_at'] is not None:
                end = min(end, a['expires_at'])
            if end > int(time.time()):
                return Evidence(fingerprint=pair[0], signer=pair[1], expires=end, trust=pin)
    return None


def invalid():
    revoked = select(Revoked.target).where(Revoked.target == Evidence.fingerprint,
                                          Revoked.signer == Evidence.signer).exists()
    return or_(Evidence.expires <= int(time.time()), revoked,
               Evidence.trust.is_not(None) & Evidence.trust.not_in(list(trust_rules())))


def blocked():
    # Both the SQL listing and the single-release check include the entire reverse closure.
    ids = select(Evidence.release).where(invalid()).cte(recursive=True)
    ids = ids.union(select(Dependency.source).join(ids, Dependency.target == ids.c.release))
    return select(ids.c.release)


def unavailable(s, release_id):
    return s.scalar(select(literal(release_id).in_(blocked())))


def blocked_ids(s):
    return set(s.scalars(blocked()))


def sign(s, doc, result, submission=None, *, required=False):
    key, policy, ttl = signing()
    if key is None:
        if required:
            raise HTTPException(503, 'review_signing_required')
        return None
    now = int(time.time())
    payload = {'subject': subject(doc), 'policy': policy, 'result': result}
    # A same-second re-review must not replay an already revoked statement.
    for end in (now + ttl, now + ttl - 1):
        if end <= now:
            break
        envelope = issue(key, 'content_review', payload, issued_at=now, expires_at=end)
        fp = fingerprint(envelope)
        if not s.scalar(select(Signed.id).where(Signed.fingerprint == fp)) and not s.get(Revoked, (fp, key_id(key))):
            s.add(Signed(fingerprint=fp, envelope=envelope, submission=submission))
            return Evidence(fingerprint=fp, signer=key_id(key), expires=end)
    raise HTTPException(409, 'review_retry_next_second')


def revoke(s, target):
    signed = s.scalar(select(Signed).where(Signed.fingerprint == target))
    if not signed:
        raise HTTPException(404, '未找到本站审核声明')
    try:
        statement = verify(signed.envelope)
        if fingerprint(signed.envelope) != target:
            raise ValueError
    except ValueError:
        raise HTTPException(503, '本站审核记录损坏') from None
    if statement['type'] != 'content_review':
        raise HTTPException(409, '只能撤销审核声明')
    key, _, _ = signing()
    if key is None or key_id(key) != statement['key_id']:
        raise HTTPException(409, '须使用原审核密钥撤销')
    if s.get(Revoked, (target, key_id(key))):
        raise HTTPException(409, '审核声明已撤销')
    envelope = issue(key, 'revocation', {'target': target})
    remember(s, verify(envelope), envelope)
    s.add(Signed(fingerprint=fingerprint(envelope), envelope=envelope))
    return envelope
