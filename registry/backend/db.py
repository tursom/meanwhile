from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    select,
    text,
)
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


def now():
    return datetime.now(UTC).isoformat()


class Base(DeclarativeBase):
    pass


class Site(Base):
    __tablename__ = 'site'
    id: Mapped[int] = mapped_column(primary_key=True)
    uuid: Mapped[str]


class Policy(Base):
    __tablename__ = 'site_policy'
    revision: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    digest: Mapped[str]
    document: Mapped[dict] = mapped_column(JSON)
    created: Mapped[str] = mapped_column(default=now)


class User(Base):
    __tablename__ = 'users'
    __table_args__ = (UniqueConstraint('issuer', 'subject'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    issuer: Mapped[str]
    subject: Mapped[str]


class Namespace(Base):
    __tablename__ = 'namespaces'
    name: Mapped[str] = mapped_column(primary_key=True)
    owner: Mapped[int] = mapped_column(ForeignKey('users.id'))


class Token(Base):
    __tablename__ = 'tokens'
    id: Mapped[int] = mapped_column(primary_key=True)
    digest: Mapped[str] = mapped_column(unique=True)
    user: Mapped[int] = mapped_column(ForeignKey('users.id'))
    namespace: Mapped[str] = mapped_column(ForeignKey('namespaces.name'))
    scope: Mapped[str]
    expires: Mapped[int]
    revoked: Mapped[bool] = mapped_column(default=False)


class Blob(Base):
    __tablename__ = 'blobs'
    sha256: Mapped[str] = mapped_column(primary_key=True)
    raw: Mapped[bytes] = mapped_column(LargeBinary)


class Package(Base):
    __tablename__ = 'packages'
    namespace: Mapped[str] = mapped_column(ForeignKey('namespaces.name'), primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)


class Release(Base):
    __tablename__ = 'releases'
    __table_args__ = (
        ForeignKeyConstraint(['namespace', 'name'], ['packages.namespace', 'packages.name']),
        UniqueConstraint('namespace', 'name', 'version'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    namespace: Mapped[str]
    name: Mapped[str]
    version: Mapped[str]
    sha256: Mapped[str] = mapped_column(ForeignKey('blobs.sha256'))
    # Immutable protocol document, separate from mutable availability.
    document: Mapped[dict] = mapped_column(JSON)
    reviewed: Mapped[bool]
    dependencies_approved: Mapped[bool]
    public_revision: Mapped[int | None] = mapped_column(ForeignKey('site_policy.revision'))
    search: Mapped[str] = mapped_column(Text)
    tags: Mapped[str]
    status: Mapped[str]
    reason: Mapped[str] = mapped_column(default='')

    def public(self):
        return {**self.document, 'status': self.status, 'reason': self.reason,
                'installable': self.status == 'published' and self.public_revision is not None}


class Dependency(Base):
    __tablename__ = 'dependencies'
    source: Mapped[int] = mapped_column(ForeignKey('releases.id'), primary_key=True)
    target: Mapped[int] = mapped_column(ForeignKey('releases.id'), primary_key=True, index=True)


class Submission(Base):
    __tablename__ = 'submissions'
    __table_args__ = (UniqueConstraint('user', 'request_id'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user: Mapped[int] = mapped_column(ForeignKey('users.id'))
    request_id: Mapped[str]
    fingerprint: Mapped[str]
    status: Mapped[str] = mapped_column(index=True)
    created: Mapped[str] = mapped_column(default=now)
    reason: Mapped[str] = mapped_column(default='')
    receipt: Mapped[dict] = mapped_column(JSON)
    code: Mapped[int] = mapped_column(Integer, default=200)


class Report(Base):
    __tablename__ = 'reports'
    id: Mapped[int] = mapped_column(primary_key=True)
    user: Mapped[int] = mapped_column(ForeignKey('users.id'))
    release: Mapped[int] = mapped_column(ForeignKey('releases.id'))
    reason: Mapped[str]
    open: Mapped[bool] = mapped_column(default=True)
    created: Mapped[str] = mapped_column(default=now)


class Audit(Base):
    __tablename__ = 'audit_log'
    id: Mapped[int] = mapped_column(primary_key=True)
    user: Mapped[int] = mapped_column(ForeignKey('users.id'))
    action: Mapped[str]
    target: Mapped[str]
    reason: Mapped[str] = mapped_column(default='')
    created: Mapped[str] = mapped_column(default=now)


class Database:
    def __init__(self, url):
        url = make_url(url)
        if url.drivername in ('postgres', 'postgresql'):
            url = url.set(drivername='postgresql+psycopg')
        self.sqlite = url.get_backend_name() == 'sqlite'
        options = {}
        if self.sqlite:
            options = {'check_same_thread': False, 'timeout': 15}
            if not url.database or url.database == ':memory:':
                # Named shared memory keeps separate connections for request threads.
                url = f'sqlite:///file:{uuid4()}?mode=memory&cache=shared&uri=true'
        elif url.get_backend_name() != 'postgresql':
            raise ValueError('REGISTRY_DATABASE_URL must be SQLite or PostgreSQL')
        self.engine = create_engine(url, connect_args=options, pool_pre_ping=True, hide_parameters=True)
        if self.sqlite:
            @event.listens_for(self.engine, 'connect')
            def sqlite_options(connection, _):
                connection.execute('PRAGMA foreign_keys=ON')

    def initialize(self):
        with self.engine.begin() as conn:
            if self.sqlite:
                conn.exec_driver_sql('BEGIN IMMEDIATE')
            else:
                conn.execute(text('SELECT pg_advisory_xact_lock(710645282)'))
            Base.metadata.create_all(conn)
            if not conn.scalar(select(Site.uuid)):
                from .policy_ir import DEFAULT, digest
                conn.execute(Policy.__table__.insert().values(revision=1, digest=digest(DEFAULT), document=DEFAULT))
                conn.execute(Site.__table__.insert().values(id=1, uuid=str(uuid4())))
                # Use a generated user ID so PostgreSQL's sequence remains in sync.
                conn.execute(User.__table__.insert().values(issuer='registry', subject='admin'))
            self.site_id = conn.scalar(select(Site.uuid))
            self.admin_id = conn.scalar(select(User.id).where(User.issuer == 'registry'))

    @contextmanager
    def session(self, *, write=False):
        with Session(self.engine, expire_on_commit=False) as session, session.begin():
            # Serialize short mutation transactions, including publication vs. takedown.
            # No validation subprocess or network call runs while holding this lock.
            if write:
                if self.sqlite:
                    session.execute(text('BEGIN IMMEDIATE'))
                else:
                    session.execute(select(Site.id).with_for_update())
            yield session
