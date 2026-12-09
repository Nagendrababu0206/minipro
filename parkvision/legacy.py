"""One-time import of the Phase 1/2 JSON data files into SQLite.

Runs automatically at start-up. It only acts when the database has no users
yet and at least one legacy file contains data, and it renames the files to
``*.json.imported`` afterwards so nothing is ever imported twice or lost.
"""
import json
import logging
from pathlib import Path

from .storage import DuplicateUserError

log = logging.getLogger(__name__)
LEGACY_FILES = ('users.json', 'analyses.json', 'overflow_facilities.json')


def _read_list(path):
    """Rows (dicts only) from a legacy file; a damaged file yields nothing and is left in place."""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        log.warning('Skipping unreadable legacy file %s', path)
        return None
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else None


def import_legacy_json(store, data_dir):
    """Import legacy JSON data; returns ``{'users': n, 'analyses': n, 'overflow_facilities': n}``."""
    data_dir = Path(data_dir)
    counts = {'users': 0, 'analyses': 0, 'overflow_facilities': 0}
    paths = {name: data_dir / name for name in LEGACY_FILES}
    rows = {name: _read_list(path) if path.is_file() else None for name, path in paths.items()}
    if store.user_count() > 0 or not any(rows.values()):
        return counts

    for user in rows['users.json'] or []:
        try:
            store.add_user({'id': user['id'], 'username': user['username'], 'email': user['email'],
                            'password_hash': user['password_hash'], 'created_at': user.get('created_at', '')})
            counts['users'] += 1
        except (KeyError, DuplicateUserError):
            log.warning('Skipped an invalid or duplicate legacy user record')
    # Legacy files list newest first; insert oldest first so the new sequence order matches.
    for analysis in reversed(rows['analyses.json'] or []):
        try:
            store.add_analysis(analysis, keep=10 ** 9)
            counts['analyses'] += 1
        except Exception:  # one bad row must not abort the whole import
            log.warning('Skipped an invalid legacy analysis record', exc_info=True)
    for facility in rows['overflow_facilities.json'] or []:
        if facility.get('id'):
            store.save_overflow_facility(facility)
            counts['overflow_facilities'] += 1

    for name, path in paths.items():
        if rows[name] is not None and path.is_file():
            try:
                path.rename(path.with_name(path.name + '.imported'))
            except FileNotFoundError:  # another worker finished the import first
                pass
    log.info('Imported legacy JSON data: %s', counts)
    return counts
