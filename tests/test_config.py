import pytest

from parkvision import ConfigError, create_app
from parkvision.config import load_config, validate_timezone

STRONG = 's' * 40


def test_development_defaults_are_safe():
    cfg = load_config({})
    assert cfg['ENVIRONMENT'] == 'development' and not cfg['IS_PRODUCTION']
    assert cfg['SECRET_KEY_GENERATED'] and len(cfg['SECRET_KEY']) >= 32
    assert cfg['SESSION_COOKIE_SECURE'] is False and cfg['CONFIDENCE'] == .35


def test_production_requires_a_strong_secret():
    for secret in ('', 'short'):
        with pytest.raises(ConfigError, match='PARKVISION_SECRET'):
            load_config({'PARKVISION_ENV': 'production', 'PARKVISION_SECRET': secret})
    cfg = load_config({'PARKVISION_ENV': 'production', 'PARKVISION_SECRET': STRONG})
    assert cfg['IS_PRODUCTION'] and cfg['SESSION_COOKIE_SECURE'] and not cfg['SECRET_KEY_GENERATED']


def test_unknown_environment_is_rejected():
    with pytest.raises(ConfigError, match='PARKVISION_ENV'):
        load_config({'PARKVISION_ENV': 'prod'})


@pytest.mark.parametrize('name,value', [
    ('PARKVISION_CONFIDENCE', 'abc'), ('PARKVISION_CONFIDENCE', '2'),
    ('PARKVISION_OCCUPANCY_MAX_AGE_SECONDS', '0'), ('PARKVISION_TRUSTED_PROXIES', '9'),
    ('PARKVISION_REQUIRE_MODEL', 'maybe'), ('PARKVISION_DEFAULT_TIMEZONE', 'Mars/Base'),
])
def test_bad_values_fail_clearly(name, value):
    with pytest.raises(ConfigError, match=name):
        load_config({name: value})


def test_database_follows_data_dir_unless_set(tmp_path):
    assert load_config({}, {'DATA_DIR': tmp_path})['DATABASE_PATH'] == tmp_path / 'parkvision.sqlite3'
    explicit = load_config({'PARKVISION_DATABASE': str(tmp_path / 'x.db')}, {'DATA_DIR': tmp_path / 'd'})
    assert str(explicit['DATABASE_PATH']) == str(tmp_path / 'x.db')


def test_validate_timezone():
    assert validate_timezone('Asia/Kolkata') == 'Asia/Kolkata'
    with pytest.raises(ValueError):
        validate_timezone('Nowhere/City')


def test_require_model_stops_startup_without_weights(tmp_path):
    with pytest.raises(ConfigError, match='REQUIRE_MODEL'):
        create_app({'TESTING': True, 'SECRET_KEY': STRONG, 'DATA_DIR': tmp_path / 'd', 'UPLOAD_DIR': tmp_path / 'u',
                    'RESULT_DIR': tmp_path / 'r'},
                   env={'PARKVISION_REQUIRE_MODEL': '1', 'PARKVISION_WEIGHTS': str(tmp_path / 'none.pt')})


def test_load_dotenv_reads_values_without_overriding_real_variables(tmp_path):
    from parkvision.config import load_dotenv
    path = tmp_path / '.env'
    path.write_text('# comment\n\nA=1\nB = "two words"\nC=\'x\'\nKEEP=file\nbroken line\n', encoding='utf-8')
    env = {'KEEP': 'real'}
    assert load_dotenv(path, env) == 3
    assert env == {'KEEP': 'real', 'A': '1', 'B': 'two words', 'C': 'x'}
    assert load_dotenv(tmp_path / 'missing.env', {}) == 0
