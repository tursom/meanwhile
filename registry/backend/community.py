"""Community data is local to a registry, never part of a release document."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field, StringConstraints
from sqlalchemy import (BigInteger, ForeignKey, ForeignKeyConstraint, Index, UniqueConstraint,
                        and_, case, func, or_, select)
from sqlalchemy.orm import Mapped, aliased, mapped_column

from .auth import Admin, Body, Identity, Name, identify, signed_in
from .db import Audit, Base, Namespace, Release, now
from .policy import is_visible, visible
from .publishing import Version
from .validation import lookup

router = APIRouter(prefix='/v1/community')
DETAIL = '/releases/{namespace}/{name}/{version}'
Limit = Annotated[int, Query(ge=1, le=50)]
Offset = Annotated[int, Query(ge=0, le=2147483647)]
Number = Annotated[int, Field(ge=1, le=2147483647)]


class Profile(Base):
    __tablename__ = 'community_profiles'
    user: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    display_name: Mapped[str] = mapped_column(default='')
    bio: Mapped[str] = mapped_column(default='')
    seen: Mapped[int] = mapped_column(default=0)


class Follow(Base):
    __tablename__ = 'community_follows'
    user: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    namespace: Mapped[str] = mapped_column(ForeignKey('namespaces.name'), primary_key=True, index=True)
    since: Mapped[int]


class Mark(Base):
    __tablename__ = 'community_marks'
    __table_args__ = (
        ForeignKeyConstraint(['namespace', 'name'], ['packages.namespace', 'packages.name']),
        Index('ix_community_marks_package', 'namespace', 'name'),
    )
    user: Mapped[int] = mapped_column(ForeignKey('users.id'), primary_key=True)
    namespace: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    favorite: Mapped[bool] = mapped_column(default=False)
    since: Mapped[int | None]  # release watermark at subscription, NULL = not subscribed


class Download(Base):
    __tablename__ = 'community_downloads'
    release: Mapped[int] = mapped_column(ForeignKey('releases.id'), primary_key=True)
    total: Mapped[int] = mapped_column(BigInteger)


class Post(Base):
    __tablename__ = 'community_posts'
    __table_args__ = (
        # SQL NULLs are distinct: unrestricted comments, one review per user/package.
        UniqueConstraint('user', 'review_of'),
        Index('ix_community_posts_thread', 'release', 'parent', 'id'),
        Index('ix_community_posts_review', 'review_of', 'id'),
        Index('ix_community_posts_state', 'status', 'id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user: Mapped[int] = mapped_column(ForeignKey('users.id'))
    namespace: Mapped[str | None] = mapped_column(ForeignKey('namespaces.name'))
    release: Mapped[int] = mapped_column(ForeignKey('releases.id'))
    review_of: Mapped[str | None]
    stars: Mapped[int | None]
    parent: Mapped[int | None] = mapped_column(ForeignKey('community_posts.id'))
    text: Mapped[str]
    status: Mapped[str]
    updated: Mapped[str] = mapped_column(default=now)


def record_download(s, row):
    """Called after manifest verification, inside the caller's serialized write transaction."""
    if not is_visible(s, row):
        return
    counter = s.get(Download, row.id)
    if counter:
        counter.total += 1
    else:
        s.add(Download(release=row.id, total=1))


def participant(actor):
    return actor.scope in ('owner', 'admin')


def viewer(request: Request):
    # A delegated token shares its owner's user id, NOT their private community data.
    if request.app.state.private or 'authorization' in request.headers:
        actor = signed_in(request)
        if participant(actor):
            return actor
    return None


def member(request: Request, actor: Annotated[Identity | None, Depends(viewer)]):
    if not actor:
        if 'authorization' not in request.headers:
            raise HTTPException(401, '需要登录', headers={'WWW-Authenticate': 'Bearer'})
        raise HTTPException(403, '需要所有者或管理员令牌')
    return actor


Viewer = Annotated[Identity | None, Depends(viewer)]
Member = Annotated[Identity, Depends(member)]


def writer(request, s):
    # Revalidate under the same site lock as token revocation and takedown.
    actor = identify(request, s)
    if not participant(actor):
        raise HTTPException(403, '需要所有者或管理员令牌')
    return actor


def published(s, namespace, name, version):
    row = lookup(s, namespace, name, version)
    if not row:
        raise HTTPException(404, '版本不存在')
    if not is_visible(s, row):
        raise HTTPException(410, '版本已不可用')
    return row


def watermark(s):
    return s.scalar(select(func.max(Release.id))) or 0


def page(rows, offset, limit):
    return {'items': rows[:limit], 'next_offset': offset + limit if len(rows) > limit else None}


def profile_data(profile, namespace):
    return {'namespace': namespace, 'display_name': profile.display_name if profile else '',
            'bio': profile.bio if profile else ''}


def activity(s, user):
    # Use a single release stream even if both subscriptions match the same event.
    followed = and_(Follow.user == user, Follow.namespace == Release.namespace)
    subscribed = and_(Mark.user == user, Mark.namespace == Release.namespace, Mark.name == Release.name)
    return select(Release).outerjoin(Follow, followed).outerjoin(Mark, subscribed).where(
        visible(s), or_(Release.id > Follow.since, Release.id > Mark.since))


@router.get('/me')
def me(request: Request, actor: Member):
    with request.app.state.db.session() as s:
        profile = s.get(Profile, actor.user)
        unread = activity(s, actor.user).where(Release.id > (profile.seen if profile else 0))
        return {**profile_data(profile, actor.namespace),
                'unread': s.scalar(unread.with_only_columns(func.count(Release.id)))}


class EditProfile(Body):
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40, pattern=r'^[^\r\n]*$')]
    bio: Annotated[str, StringConstraints(strip_whitespace=True, max_length=600)]


@router.post('/me')
def edit_profile(request: Request, body: EditProfile):
    with request.app.state.db.session(write=True) as s:
        actor = writer(request, s)
        profile = s.get(Profile, actor.user) or Profile(user=actor.user)
        profile.display_name, profile.bio = body.display_name, body.bio
        s.add(profile)
        return profile_data(profile, actor.namespace)


@router.get('/feed')
def feed(request: Request, actor: Member, before: Number | None = None, limit: Limit = 20):
    with request.app.state.db.session() as s:
        profile = s.get(Profile, actor.user)
        query = activity(s, actor.user)
        if before is not None:
            query = query.where(Release.id < before)
        rows = list(s.scalars(query.order_by(Release.id.desc()).limit(limit + 1)))
        return {'items': [{'id': r.id, 'release': r.public(), 'unread': not profile or r.id > profile.seen}
                          for r in rows[:limit]],
                'next_before': rows[limit - 1].id if len(rows) > limit else None}


class Seen(Body):
    through: Number


@router.post('/feed/seen')
def mark_seen(request: Request, body: Seen):
    with request.app.state.db.session(write=True) as s:
        actor = writer(request, s)
        if body.through > watermark(s):
            raise HTTPException(422, '无效的动态序号')
        profile = s.get(Profile, actor.user) or Profile(user=actor.user)
        profile.seen = max(profile.seen or 0, body.through)
        s.add(profile)
        return {'through': profile.seen}


@router.get('/following')
def following(request: Request, actor: Member, offset: Offset = 0, limit: Limit = 20):
    query = select(Namespace, Profile).join(Follow, Follow.namespace == Namespace.name).outerjoin(
        Profile, Profile.user == Namespace.owner).where(Follow.user == actor.user).order_by(Namespace.name)
    with request.app.state.db.session() as s:
        return page([profile_data(p, n.name) for n, p in s.execute(query.offset(offset).limit(limit + 1))],
                    offset, limit)


@router.get('/authors/{namespace}')
def author(request: Request, namespace: Name, actor: Viewer):
    with request.app.state.db.session() as s:
        space = s.get(Namespace, namespace)
        if not space:
            raise HTTPException(404, '作者不存在')
        return {**profile_data(s.get(Profile, space.owner), namespace),
                'mine': bool(actor and actor.user == space.owner),
                'following': bool(actor and s.get(Follow, (actor.user, namespace))),
                'followers': s.scalar(select(func.count()).select_from(Follow).filter_by(namespace=namespace))}


class Toggle(Body):
    enabled: bool


@router.post('/authors/{namespace}/follow')
def follow(request: Request, namespace: Name, body: Toggle):
    with request.app.state.db.session(write=True) as s:
        actor = writer(request, s)
        space = s.get(Namespace, namespace)
        if not space:
            raise HTTPException(404, '作者不存在')
        if space.owner == actor.user:
            raise HTTPException(422, '不能关注自己')
        old = s.get(Follow, (actor.user, namespace))
        if body.enabled and not old:
            s.add(Follow(user=actor.user, namespace=namespace, since=watermark(s)))
        elif not body.enabled and old:
            s.delete(old)
        return {'following': body.enabled}


class ChangeMark(Toggle):
    kind: Literal['favorite', 'subscription']


@router.post(DETAIL + '/mark')
def mark(request: Request, namespace: Name, name: Name, version: Version, body: ChangeMark):
    with request.app.state.db.session(write=True) as s:
        actor = writer(request, s)
        published(s, namespace, name, version)
        current = s.get(Mark, (actor.user, namespace, name))
        item = current or Mark(user=actor.user, namespace=namespace, name=name, favorite=False)
        if body.kind == 'favorite':
            item.favorite = body.enabled
        elif not body.enabled:
            item.since = None
        elif item.since is None:
            item.since = watermark(s)
        if item.favorite or item.since is not None:
            s.add(item)
        elif current:
            s.delete(current)
        return {'favorite': item.favorite, 'subscribed': item.since is not None}


def totals(s, namespace=None, name=None):
    # Aggregate independently so multiple releases, reviews and favorites never multiply counts.
    versions = select(Release.namespace, Release.name, func.max(Release.id).label('latest'),
                      func.coalesce(func.sum(Download.total), 0).label('downloads')).outerjoin(
        Download, Download.release == Release.id).where(visible(s))
    ratings = select(Release.namespace, Release.name, func.count().label('reviews'),
                     func.sum(Post.stars).label('points')).join(Post, Post.release == Release.id).where(
        visible(s), Post.status == 'visible', Post.stars.is_not(None))
    favorites = select(Mark.namespace, Mark.name, func.count().label('favorites')).where(Mark.favorite)

    def group(query, model):
        if namespace:
            query = query.where(model.namespace == namespace)
        if name:
            query = query.where(model.name == name)
        return query.group_by(model.namespace, model.name).subquery()

    v, r, f = group(versions, Release), group(ratings, Release), group(favorites, Mark)
    return (select(v.c.latest, v.c.downloads, func.coalesce(f.c.favorites, 0).label('favorites'),
                   func.coalesce(r.c.points, 0).label('points'), func.coalesce(r.c.reviews, 0).label('reviews'))
            .outerjoin_from(v, r, and_(v.c.namespace == r.c.namespace, v.c.name == r.c.name))
            .outerjoin(f, and_(v.c.namespace == f.c.namespace, v.c.name == f.c.name)).subquery())


def stats(downloads, favorites, points, reviews):
    return {'downloads': int(downloads), 'favorites': favorites, 'reviews': reviews,
            'score': round(points / reviews, 2) if reviews else None}


View = Literal['popular', 'top', 'recommended', 'latest', 'favorites', 'subscriptions']


@router.get('/packages')
def packages(request: Request, actor: Viewer, view: View = 'recommended', namespace: Name | None = None,
             offset: Offset = 0, limit: Limit = 20):
    with request.app.state.db.session() as s:
        query = ranking(request, actor, view, totals(s, namespace)).offset(offset).limit(limit + 1)
        return page([{'release': release.public(), **stats(*counts)} for release, *counts in s.execute(query)],
                    offset, limit)


def ranking(request, actor, view, summary):
    t = summary.c
    query = select(Release, t.downloads, t.favorites, t.points, t.reviews).join(summary, Release.id == t.latest)
    if view in ('favorites', 'subscriptions'):
        member(request, actor)
        query = query.join(Mark, and_(Mark.namespace == Release.namespace, Mark.name == Release.name)).where(
            Mark.user == actor.user, Mark.favorite if view == 'favorites' else Mark.since.is_not(None))
    if view == 'top':
        query = query.where(t.reviews > 0).order_by((t.points / t.reviews).desc(), t.reviews.desc())
    if view == 'recommended':
        if actor:
            # Prioritize discoveries from followed authors and authors already in the library.
            known = select(Mark.user).where(Mark.user == actor.user, Mark.namespace == Release.namespace,
                                             Mark.name == Release.name).exists()
            familiar = select(Mark.user).where(Mark.user == actor.user, Mark.namespace == Release.namespace).exists()
            followed = select(Follow.user).where(Follow.user == actor.user, Follow.namespace == Release.namespace).exists()
            query = query.order_by(case((known, 3), (followed, 0), (familiar, 1), else_=2))
        # Shrink small samples towards three stars before using popularity to break ties.
        query = query.order_by(((t.points + 9) / (t.reviews + 3)).desc())
    if view in ('popular', 'recommended'):
        query = query.order_by(t.downloads.desc(), t.favorites.desc())
    return query.order_by(Release.id.desc())


@router.get(DETAIL)
def detail(request: Request, namespace: Name, name: Name, version: Version, actor: Viewer):
    with request.app.state.db.session() as s:
        row = published(s, namespace, name, version)
        item = s.get(Mark, (actor.user, namespace, name)) if actor else None
        counter = s.get(Download, row.id)
        summary = totals(s, namespace, name).c
        counts = s.execute(select(summary.downloads, summary.favorites, summary.points, summary.reviews)).one_or_none()
        if counts is None:
            raise HTTPException(410, '版本已不可用')
        mine = None
        if actor:
            review = s.scalar(select(Post).join(Release, Release.id == Post.release).where(
                Post.user == actor.user, Post.review_of == f'{namespace}/{name}', visible(s)))
            if review:
                mine = {'id': review.id, 'status': review.status}
                if review.status != 'hidden':
                    mine.update(stars=review.stars, text=review.text)
        return {**stats(*counts), 'version_downloads': counter.total if counter else 0,
                'favorite': bool(item and item.favorite), 'subscribed': bool(item and item.since is not None),
                'review': mine, 'require_review': request.app.state.review}


class Review(Body):
    stars: int = Field(ge=1, le=5)
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ''


class Comment(Body):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    parent: Number | None = None


@router.post(DETAIL + '/posts')
def create_post(request: Request, namespace: Name, name: Name, version: Version, body: Review | Comment):
    with request.app.state.db.session(write=True) as s:
        actor = writer(request, s)
        row = published(s, namespace, name, version)
        item = Post(user=actor.user, namespace=actor.namespace)
        if isinstance(body, Review):
            key = f'{namespace}/{name}'
            old = s.scalar(select(Post).filter_by(user=actor.user, review_of=key))
            if old and old.status == 'hidden':
                raise HTTPException(403, '评价已被管理员隐藏')
            item = old or item
            item.review_of, item.stars = key, body.stars
        elif body.parent:
            parent = s.get(Post, body.parent)
            if (not parent or parent.release != row.id or parent.parent or parent.stars
                    or parent.status != 'visible'):
                raise HTTPException(404, '找不到本版本的主评论')
            item.parent = parent.id
        item.release, item.text, item.updated = row.id, body.text, now()
        item.status = 'pending' if request.app.state.review else 'visible'
        s.add(item)
        s.flush()
        return {'id': item.id, 'status': item.status}


def post_list(s, actor, condition, before, limit, *, moderation=False):
    parent = aliased(Post)
    query = (select(Post, Profile.display_name, Release, parent)
             .join_from(Post, Release, Release.id == Post.release)
             .outerjoin(Profile, Profile.user == Post.user).outerjoin(parent, parent.id == Post.parent)
             .where(visible(s), condition).order_by(Post.id.desc()).limit(limit + 1))
    if not moderation:
        allowed = Post.status == 'visible'
        if actor:
            allowed = or_(allowed, and_(Post.user == actor.user, Post.status == 'pending'))
        query = query.where(allowed, or_(Post.parent.is_(None), parent.status == 'visible'))
    if before:
        query = query.where(Post.id < before)
    items = []
    for item, display_name, release, target in s.execute(query):
        items.append({'id': item.id, 'namespace': item.namespace, 'display_name': display_name or '',
                      'mine': bool(actor and actor.user == item.user), 'version': release.version,
                      'stars': item.stars, 'status': item.status, 'text': item.text, 'updated': item.updated,
                      'parent': {'id': target.id, 'text': target.text, 'namespace': target.namespace,
                                 'status': target.status} if target else None,
                      **({'release': release.public()} if moderation else {})})
    return {'items': items[:limit], 'next_before': items[limit - 1]['id'] if len(items) > limit else None}


@router.get(DETAIL + '/posts')
def posts(request: Request, namespace: Name, name: Name, version: Version, actor: Viewer,
          kind: Literal['comments', 'reviews'] = 'comments', before: Number | None = None, limit: Limit = 20):
    with request.app.state.db.session() as s:
        row = published(s, namespace, name, version)
        condition = (Post.review_of == f'{namespace}/{name}' if kind == 'reviews' else
                     and_(Post.release == row.id, Post.stars.is_(None)))
        return post_list(s, actor, condition, before, limit)


@router.get('/moderation')
def moderation(request: Request, actor: Admin, status: Literal['pending', 'hidden', 'visible'] = 'pending',
               before: Number | None = None, limit: Limit = 20):
    with request.app.state.db.session() as s:
        return post_list(s, actor, Post.status == status, before, limit, moderation=True)


class Decision(Body):
    status: Literal['visible', 'hidden']
    updated: str = Field(max_length=64)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ''


@router.post('/moderation/{post_id}')
def moderate(request: Request, actor: Admin, post_id: Number, body: Decision):
    with request.app.state.db.session(write=True) as s:
        item = s.get(Post, post_id)
        if not item:
            raise HTTPException(404, '内容不存在')
        if not is_visible(s, s.get(Release, item.release)):
            raise HTTPException(410, '版本已不可用')
        if item.updated != body.updated or body.status == item.status:
            raise HTTPException(409, '内容已变更，请刷新后重新审核')
        if body.status == 'hidden' and not body.reason:
            raise HTTPException(422, '隐藏须注明原因')
        if body.status == 'visible' and item.parent and s.get(Post, item.parent).status != 'visible':
            raise HTTPException(409, '请先恢复主评论')
        item.status, item.updated = body.status, now()
        s.add(Audit(user=actor.user, action='community_' + item.status, target=str(item.id), reason=body.reason))
        return {'id': item.id, 'status': item.status}
