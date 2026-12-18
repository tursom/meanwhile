"""Bridge an explicitly selected installed profile to the v2 host's personal library."""
from meanwhile.apps.core.workspace import digest
from meanwhile.server.jobs import LibraryImport

from . import trust
from .locks import Conflict, entries


def inspect_profile(manager, profile_id: str, lock_id: str, expected_revision: str):
    """Return the exact release list and its approval fingerprint without publishing."""
    lock = manager.current_lock(profile_id, lock_id)
    trust.enforce(manager.db, lock, remember=False)
    manifests = manager.manifests(profile_id, lock_id)
    releases = []
    for entry in entries(lock):
        manifest = manifests[entry['id']]
        resources = manifest['resources']
        if entry.get('kind') == 'bundle' and not resources:
            # The signed wrapper only enumerates dependencies, it is not a program.
            continue
        if len(resources) != 1 or resources[0]['type'] != 'core.Blueprint':
            raise Conflict('仅支持完整 core.Blueprint 包')
        releases.append({'id': entry['id'], 'package_id': entry['package_id'],
                         'version': entry['version'], 'sha256': entry['sha256'],
                         'trust': trust.security(manager.db, entry)['status'],
                         'document_digest': digest(resources[0]['data'])})
    report = dict(profile_id=profile_id, lock_id=lock_id, expected_revision=expected_revision,
                  source=lock['source'], releases=releases)
    return {**report, 'confirmation': digest(report)}


def stage_profile(manager, jobs, uid: str, profile_id: str, lock_id: str,
                  expected_revision: str, confirmation: str):
    """Trusted caller authenticates the profile owner and checks the report first."""
    report = inspect_profile(manager, profile_id, lock_id, expected_revision)
    if report['confirmation'] != confirmation:
        raise Conflict('工坊组合、签名状态或资源库版本已变化')
    manifests = manager.manifests(profile_id, lock_id)
    docs = [manifests[item['id']]['resources'][0]['data'] for item in report['releases']]
    if any(digest(doc) != item['document_digest'] for doc, item in zip(docs, report['releases'], strict=True)):
        raise Conflict('组合蓝图内容已变化')
    return jobs.import_library(uid, LibraryImport(expected_revision=expected_revision, documents=docs))
