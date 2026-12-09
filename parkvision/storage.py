"""SQLite persistence layer (standard library only).

Why SQLite instead of JSON files: transactions and file locking make it safe
with several gunicorn worker processes, unique indexes stop duplicate
accounts even under concurrent sign-ups, and indexed queries keep pages fast
as history grows.

Design notes
* A new short-lived connection is opened per operation. SQLite connections are
  cheap, and this avoids sharing a connection between threads.
* Analyses are stored as a small JSON *summary* plus a separate JSON blob for
  the bulky per-bay data (``detected_slots``/``recommendations``). List pages
  read only summaries; detail pages read both.
* Schema changes go through ``MIGRATIONS`` and ``PRAGMA user_version``.
"""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SLOT_KEYS = ('detected_slots', 'recommendations')


class DuplicateUserError(Exception):
    """Raised when a username or email is already registered."""


MIGRATIONS = [
    # ---- version 1 ----
    [
        """CREATE TABLE users (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            username_key TEXT NOT NULL UNIQUE,
            email TEXT NOT NULL,
            email_key TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL)""",
        """CREATE TABLE lots (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            address TEXT NOT NULL,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            capacity INTEGER,
            timezone TEXT NOT NULL DEFAULT 'UTC',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL)""",
        """CREATE TABLE analyses (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL UNIQUE,
            user_id TEXT,
            lot_id TEXT REFERENCES lots(id) ON DELETE CASCADE,
            timestamp TEXT NOT NULL,
            original_image TEXT,
            annotated_image TEXT,
            doc TEXT NOT NULL,
            slots_doc TEXT)""",
        "CREATE INDEX ix_analyses_user ON analyses(user_id, seq DESC)",
        "CREATE INDEX ix_analyses_lot ON analyses(lot_id, seq DESC)",
        "CREATE INDEX ix_analyses_original ON analyses(original_image)",
        "CREATE INDEX ix_analyses_annotated ON analyses(annotated_image)",
        """CREATE TABLE api_keys (
            id TEXT PRIMARY KEY,
            lot_id TEXT NOT NULL REFERENCES lots(id) ON DELETE CASCADE,
            label TEXT NOT NULL,
            key_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            last_used_at TEXT,
            revoked INTEGER NOT NULL DEFAULT 0)""",
        "CREATE INDEX ix_api_keys_lot ON api_keys(lot_id)",
        """CREATE TABLE overflow_facilities (
            id TEXT PRIMARY KEY,
            doc TEXT NOT NULL)""",
    ],
]


def _user(row):
    return {key: row[key] for key in ('id', 'username', 'email', 'password_hash', 'created_at')} if row else None


def _lot(row):
    return dict(row) if row else None


def _analysis(row, full=False):
    if row is None:
        return None
    doc = json.loads(row['doc'])
    if full and row['slots_doc']:
        doc.update(json.loads(row['slots_doc']))
    return doc


class SqliteStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    # ---- connection handling ----
    @contextmanager
    def _tx(self, write=False):
        """Yield a connection inside a transaction (committed on success, rolled back on error)."""
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
            conn.execute('COMMIT')
        finally:
            conn.close()

    def _migrate(self):
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.execute('PRAGMA journal_mode=WAL')  # readers never block the writer; persists in the file
            conn.execute('BEGIN IMMEDIATE')  # serialises concurrent workers starting at the same moment
            version = conn.execute('PRAGMA user_version').fetchone()[0]
            for number, statements in enumerate(MIGRATIONS, start=1):
                if number > version:
                    for statement in statements:
                        conn.execute(statement)
                    conn.execute(f'PRAGMA user_version={number}')
            conn.execute('COMMIT')
        except BaseException:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def ping(self):
        """Raise if the database cannot be queried (used by the readiness probe)."""
        with self._tx() as conn:
            conn.execute('SELECT 1').fetchone()

    # ---- users ----
    def add_user(self, user):
        try:
            with self._tx(write=True) as conn:
                conn.execute(
                    'INSERT INTO users(id, username, username_key, email, email_key, password_hash, created_at) '
                    'VALUES (?,?,?,?,?,?,?)',
                    (user['id'], user['username'], user['username'].casefold(), user['email'],
                     user['email'].casefold(), user['password_hash'], user['created_at']))
        except sqlite3.IntegrityError:
            raise DuplicateUserError(user.get('username')) from None

    def user_by_name(self, name):
        with self._tx() as conn:
            return _user(conn.execute('SELECT * FROM users WHERE username_key=?', (name.casefold(),)).fetchone())

    def user_by_email(self, email):
        with self._tx() as conn:
            return _user(conn.execute('SELECT * FROM users WHERE email_key=?', (email.casefold(),)).fetchone())

    def user_by_id(self, user_id):
        with self._tx() as conn:
            return _user(conn.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone())

    def user_count(self):
        with self._tx() as conn:
            return conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]

    # ---- analyses ----
    def add_analysis(self, record, keep=500):
        """Insert ``record`` and trim old rows; return the summaries of trimmed rows.

        Retention is per lot for lot observations and per user otherwise, so one
        busy camera can never push out a person's history (or vice versa).
        """
        slots = {key: record[key] for key in SLOT_KEYS if key in record}
        summary = {key: value for key, value in record.items() if key not in slots}
        lot_id, user_id = record.get('lot_id'), record.get('user_id')
        removed = []
        with self._tx(write=True) as conn:
            conn.execute(
                'INSERT INTO analyses(id, user_id, lot_id, timestamp, original_image, annotated_image, doc, slots_doc) '
                'VALUES (?,?,?,?,?,?,?,?)',
                (record['id'], user_id, lot_id, record.get('timestamp') or '', record.get('original_image'),
                 record.get('annotated_image'), json.dumps(summary), json.dumps(slots) if slots else None))
            # Column name comes from this fixed pair, never from user input.
            column, owner = ('lot_id', lot_id) if lot_id else ('user_id', user_id)
            if owner:
                old = conn.execute(
                    f'SELECT seq, doc FROM analyses WHERE {column}=? ORDER BY seq DESC LIMIT -1 OFFSET ?',
                    (owner, max(1, int(keep)))).fetchall()
                for row in old:
                    conn.execute('DELETE FROM analyses WHERE seq=?', (row['seq'],))
                    removed.append(json.loads(row['doc']))
        return removed

    def analyses(self, user_id, limit=None, full=False):
        """A user's analyses, newest first. ``full=True`` includes the per-bay data."""
        sql = 'SELECT doc, slots_doc FROM analyses WHERE user_id=? ORDER BY seq DESC'
        params = [user_id]
        if limit is not None:
            sql += ' LIMIT ?'
            params.append(int(limit))
        with self._tx() as conn:
            return [_analysis(row, full) for row in conn.execute(sql, params)]

    def latest_analysis(self, user_id, full=False):
        rows = self.analyses(user_id, limit=1, full=full)
        return rows[0] if rows else None

    def analysis_for_user(self, ident, user_id):
        """Full analysis, but only if ``user_id`` owns it."""
        with self._tx() as conn:
            return _analysis(conn.execute(
                'SELECT doc, slots_doc FROM analyses WHERE id=? AND user_id=?', (ident, user_id)).fetchone(), True)

    def media_visible(self, filename, user_id, include_lots=False):
        """May ``user_id`` fetch this stored image?

        Users always see their own uploads. Camera frames of official lots may
        show vehicles and people, so they are only served when ``include_lots``
        is true (the caller passes it for administrators).
        """
        sql = 'SELECT 1 FROM analyses WHERE (original_image=? OR annotated_image=?) AND (user_id=?'
        sql += ' OR lot_id IS NOT NULL) LIMIT 1' if include_lots else ') LIMIT 1'
        with self._tx() as conn:
            return conn.execute(sql, (filename, filename, user_id)).fetchone() is not None

    def lot_observations(self, lot_id, limit=None, full=False):
        sql = 'SELECT doc, slots_doc FROM analyses WHERE lot_id=? ORDER BY seq DESC'
        params = [lot_id]
        if limit is not None:
            sql += ' LIMIT ?'
            params.append(int(limit))
        with self._tx() as conn:
            return [_analysis(row, full) for row in conn.execute(sql, params)]

    def latest_lot_observation(self, lot_id, full=False):
        rows = self.lot_observations(lot_id, limit=1, full=full)
        return rows[0] if rows else None

    def latest_lot_observations(self):
        """``{lot_id: summary}`` of each lot's newest observation, in one query."""
        with self._tx() as conn:
            rows = conn.execute(
                'SELECT a.lot_id, a.doc FROM analyses a JOIN '
                '(SELECT lot_id, MAX(seq) AS newest FROM analyses WHERE lot_id IS NOT NULL GROUP BY lot_id) x '
                'ON a.seq = x.newest').fetchall()
        return {row['lot_id']: json.loads(row['doc']) for row in rows}

    # ---- lots ----
    def lots(self):
        with self._tx() as conn:
            return [_lot(row) for row in conn.execute('SELECT * FROM lots ORDER BY name COLLATE NOCASE, id')]

    def lot(self, lot_id):
        with self._tx() as conn:
            return _lot(conn.execute('SELECT * FROM lots WHERE id=?', (lot_id,)).fetchone())

    def save_lot(self, lot):
        """Insert or update a lot (``created_at`` of an existing lot is preserved)."""
        with self._tx(write=True) as conn:
            conn.execute(
                'INSERT INTO lots(id, name, address, latitude, longitude, capacity, timezone, notes, created_at, updated_at) '
                'VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, '
                'address=excluded.address, latitude=excluded.latitude, longitude=excluded.longitude, '
                'capacity=excluded.capacity, timezone=excluded.timezone, notes=excluded.notes, '
                'updated_at=excluded.updated_at',
                (lot['id'], lot['name'], lot['address'], lot['latitude'], lot['longitude'], lot.get('capacity'),
                 lot.get('timezone') or 'UTC', lot.get('notes') or '', lot['created_at'], lot['updated_at']))
            return _lot(conn.execute('SELECT * FROM lots WHERE id=?', (lot['id'],)).fetchone())

    def delete_lot(self, lot_id):
        """Delete a lot with its observations and API keys.

        Returns the removed observation summaries (so the caller can delete their
        image files), or ``None`` if the lot did not exist.
        """
        with self._tx(write=True) as conn:
            if conn.execute('SELECT 1 FROM lots WHERE id=?', (lot_id,)).fetchone() is None:
                return None
            removed = [json.loads(row['doc']) for row in
                       conn.execute('SELECT doc FROM analyses WHERE lot_id=?', (lot_id,))]
            conn.execute('DELETE FROM lots WHERE id=?', (lot_id,))  # cascades to analyses and api_keys
            return removed

    # ---- API keys (only a SHA-256 hash is ever stored) ----
    def add_api_key(self, record):
        with self._tx(write=True) as conn:
            conn.execute(
                'INSERT INTO api_keys(id, lot_id, label, key_hash, created_at) VALUES (?,?,?,?,?)',
                (record['id'], record['lot_id'], record['label'], record['key_hash'], record['created_at']))

    def api_key_by_hash(self, key_hash):
        with self._tx() as conn:
            row = conn.execute('SELECT * FROM api_keys WHERE key_hash=?', (key_hash,)).fetchone()
        return dict(row) if row else None

    def api_keys(self, lot_id):
        with self._tx() as conn:
            rows = conn.execute(
                'SELECT id, lot_id, label, created_at, last_used_at, revoked FROM api_keys '
                'WHERE lot_id=? ORDER BY created_at DESC, id', (lot_id,)).fetchall()
        return [dict(row) for row in rows]

    def revoke_api_key(self, key_id, lot_id):
        with self._tx(write=True) as conn:
            cursor = conn.execute('UPDATE api_keys SET revoked=1 WHERE id=? AND lot_id=?', (key_id, lot_id))
            return cursor.rowcount > 0

    def claim_api_key(self, key_id, timestamp, cutoff):
        """Atomically record a use unless the key was used after ``cutoff`` (or is revoked).

        Returns True when this caller won the slot. Doing the check and the write in one
        statement means two simultaneous requests cannot both pass the rate limit.
        """
        with self._tx(write=True) as conn:
            cursor = conn.execute(
                'UPDATE api_keys SET last_used_at=? WHERE id=? AND revoked=0 '
                'AND (last_used_at IS NULL OR last_used_at <= ?)', (timestamp, key_id, cutoff))
            return cursor.rowcount > 0

    def touch_api_key(self, key_id, timestamp):
        with self._tx(write=True) as conn:
            conn.execute('UPDATE api_keys SET last_used_at=? WHERE id=?', (timestamp, key_id))

    # ---- overflow facilities (admin-verified lots without a camera) ----
    def overflow_facilities(self):
        with self._tx() as conn:
            return [json.loads(row['doc']) for row in
                    conn.execute('SELECT doc FROM overflow_facilities ORDER BY rowid')]

    def save_overflow_facility(self, facility):
        with self._tx(write=True) as conn:
            conn.execute(
                'INSERT INTO overflow_facilities(id, doc) VALUES (?,?) '
                'ON CONFLICT(id) DO UPDATE SET doc=excluded.doc', (facility['id'], json.dumps(facility)))
        return facility

    def delete_overflow_facility(self, ident):
        with self._tx(write=True) as conn:
            return conn.execute('DELETE FROM overflow_facilities WHERE id=?', (ident,)).rowcount > 0
