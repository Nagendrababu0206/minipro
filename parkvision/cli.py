"""Command-line helpers: ``flask --app wsgi create-user`` and ``flask --app wsgi seed-demo``."""
import random
import uuid
from datetime import datetime, timedelta, timezone

import click
from werkzeug.security import generate_password_hash

from .config import validate_timezone
from .storage import DuplicateUserError
from .util import now

DEMO_SOURCE = 'demo_seed'
DEMO_LOTS = (
    # name, address, lat, lng, capacity, base occupancy %
    ('DEMO · Central Plaza Garage', 'Demo address, city centre', 17.3850, 78.4867, 120, 88),
    ('DEMO · Station Road Lot', 'Demo address, railway station', 17.3616, 78.4747, 80, 55),
    ('DEMO · Tech Park Parking', 'Demo address, business district', 17.4435, 78.3772, 200, 30),
)
DAYS_OF_HISTORY = 7


def _demo_observation(lot, base, when, rng):
    """A synthetic observation shaped like a real detector summary, with a commuter-style daily curve."""
    hour = when.astimezone().hour
    swing = 25 if 8 <= hour <= 18 else -20
    percent = max(0, min(100, base + swing + rng.randint(-8, 8)))
    capacity = lot['capacity'] or 100
    occupied = round(capacity * percent / 100)
    return {'id': uuid.uuid4().hex, 'user_id': None, 'lot_id': lot['id'],
            'timestamp': when.isoformat(timespec='seconds'), 'source': DEMO_SOURCE,
            'original_image': None, 'annotated_image': None, 'processing_time': 0.0,
            'occupied_spaces': occupied, 'vacant_spaces': capacity - occupied, 'uncertain_spaces': 0,
            'total_spaces': capacity, 'occupancy_percentage': float(percent)}


def register_cli(app):
    @app.cli.command('create-user')
    @click.argument('username')
    @click.option('--email', prompt=True)
    @click.password_option()
    def create_user(username, email, password):
        """Create an account (use the administrator username to get admin access)."""
        store = app.extensions['pv_store']
        try:
            store.add_user({'id': uuid.uuid4().hex, 'username': username.strip(), 'email': email.strip().lower(),
                            'password_hash': generate_password_hash(password), 'created_at': now()})
        except DuplicateUserError:
            raise click.ClickException('That username or email is already registered.') from None
        click.echo(f'Created user {username}.')

    @app.cli.command('seed-demo')
    @click.option('--timezone', 'tz', default=None, help='IANA timezone for the demo lots.')
    def seed_demo(tz):
        """Add clearly-labelled DEMO lots with a week of synthetic history so every page has data."""
        store = app.extensions['pv_store']
        tz = validate_timezone(tz or app.config['DEFAULT_TIMEZONE'])
        existing = {lot['name'] for lot in store.lots()}
        rng = random.Random(2026)
        created = 0
        for name, address, lat, lng, capacity, base in DEMO_LOTS:
            if name in existing:
                continue
            stamp = now()
            lot = store.save_lot({'id': uuid.uuid4().hex, 'name': name, 'address': address, 'latitude': lat,
                                  'longitude': lng, 'capacity': capacity, 'timezone': tz,
                                  'notes': 'Synthetic demo data, not a real car park.',
                                  'created_at': stamp, 'updated_at': stamp})
            end = datetime.now(timezone.utc).replace(microsecond=0)
            keep = app.config['LOT_OBSERVATIONS_KEEP']
            for step in reversed(range(DAYS_OF_HISTORY * 24)):  # oldest first, so the newest row is last
                when = end - timedelta(hours=step, minutes=step % 7)
                if step == 0:
                    when = end - timedelta(minutes=1)  # newest sample is fresh, so the lot shows a live status
                store.add_analysis(_demo_observation(lot, base, when, rng), keep=keep)
            created += 1
        click.echo(f'Seeded {created} demo lot(s).' if created else 'Demo lots already exist; nothing to do.')
