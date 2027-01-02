"""Opt-in integration tests against a disposable LOCAL PostgreSQL database only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import date, timedelta
import json
import os
import re
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
import pytest

from pacemaker_registry import auth, db, migrate
from pacemaker_registry.rating import EventRatingConfig, PaceRatingConfig
from pacemaker_registry.imports import Checkpoint, RaceResult


SENDER = dict(sender_name='Алексей Иванов', contact_kind='telegram', contact='https://t.me/runner_test')


@pytest.fixture
def database(monkeypatch):
    dsn = os.getenv('TEST_DATABASE_URL')
    if not dsn:
        pytest.skip('Set TEST_DATABASE_URL to a disposable local test database')
    settings = conninfo_to_dict(dsn)
    name, host = settings.get('dbname', ''), settings.get('host', '')
    if not (name.startswith('test_') or name.endswith('_test')) or not (
            host in {'localhost', '127.0.0.1', '::1'} or host.startswith('/')):
        pytest.fail('Integration tests require a named local test database, never production.')
    schema = 'test_' + uuid4().hex
    with psycopg.connect(dsn) as connection:
        connection.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))

    def connect():
        return psycopg.connect(dsn, options=f'-csearch_path={schema}')

    monkeypatch.setattr(db, 'connect_database', connect)
    monkeypatch.setattr(migrate, 'connect_database', connect)
    try:
        yield connect
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def sample(**changes):
    result = RaceResult('Testov First', 'test-event', str(uuid4()), 'Тестовый забег',
                        '10', '00:49:55', '00:50', '05:00 /км',
                        (Checkpoint('5', '5', '25:00', '05:00'), Checkpoint('10', '5', '49:55', '04:59')),
                        'https://results.runc.run/event/test/result/1/')
    return replace(result, **changes)


def team_version(event):
    return db.TeamRoster.from_results(db.get_event_results(event)).version


def complete_team(event, account, *, review=None):
    count = len(db.get_event_results(event))
    for name in ('Морозова Лидия', 'Егоров Платон', 'Соколова Вера')[count:]:
        result = sample(athlete_name=name, source_event_id=event.source_event_id,
                        distance_km=str(event.distance_km), checkpoints=(), chip_time='00:53:00')
        assert db.save_race_result(result, '00:55', account, event_id=event.id, review=review).created
    return team_version(event)


def confirmation(html):
    return re.search(r'name="team" value="([a-f0-9]+)"', html)[1]


def assert_moderation_chart(html, formula):
    assert 'data-rating-widget' in html and 'data-event-chart' in html
    assert 'data-event-rating' not in html and 'data-reset-rating' not in html
    for script in ('rating-models.js', 'chart-utils.js', 'event-rating.js'):
        assert f'/static/{script}?' in html
    config = re.search(r'data-rating-config>(.*?)</script>', html)[1]
    assert json.loads(config) == asdict(formula)


def save_published_result(result, target_time):
    return db.save_race_result(result, target_time).created


def test_hidden_pacemaker_profile_stays_in_event_team(database, monkeypatch):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    event = db.save_race_result(sample(athlete_name='Иванов Иван'), '00:50').event
    result, = db.get_event_results(event)
    db.save_race_result(sample(athlete_name='Петров Пётр', chip_time='00:50:40'), '00:50')
    with database() as connection:
        owner_id, captain_id, admin_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, is_admin)
               VALUES ('owner', false), ('captain', false), ('admin', true) RETURNING id"""
        )]
        connection.execute("UPDATE events SET captain_account_id = %s WHERE id = %s", (captain_id, event.id))
        connection.execute("UPDATE pacemakers SET account_id = %s, login = 'ivanov' WHERE id = %s",
                           (owner_id, result.pacemaker_id))

    owner = auth.SignedInAccount(owner_id, 'owner', None, pacemaker_id=result.pacemaker_id)
    captain = auth.SignedInAccount(captain_id, 'captain', None)
    admin = auth.SignedInAccount(admin_id, 'admin', None, is_admin=True)
    actor = None
    monkeypatch.setattr(auth, 'request_account', lambda _: actor)
    monkeypatch.setattr(auth, 'oauth_settings', lambda: ('test-client', 'http://test'))
    client = TestClient(app, follow_redirects=False, headers={'origin': 'http://test'})

    profile_url = f'/pacemakers/{result.pacemaker_id}'
    result_url = f'/results/{result.id}'
    event_url = f'/events/{event.id}'
    visibility_url = profile_url + '/visibility'
    assert 'Иванов Иван' in client.get('/?q=Иванов').text
    assert client.post(visibility_url, data={'action': 'hide'}).status_code == 401
    actor = captain
    assert client.post(visibility_url, data={'action': 'hide'}).status_code == 403
    assert not db.set_pacemaker_registry_hidden(result.pacemaker_id, captain.id, True)

    actor = owner
    assert 'Скрыть из рейтинга' in client.get(profile_url + '/edit').text
    assert client.post(visibility_url, data={'action': 'hide'},
                       headers={'origin': 'https://other.example'}).status_code == 403
    hidden = client.post(visibility_url, data={'action': 'hide'})
    assert hidden.status_code == 303
    assert hidden.headers['location'] == profile_url + '/edit#registry-visibility'
    assert 'Вернуть в рейтинг' in client.get(profile_url + '/edit').text
    assert 'Скрыт из рейтинга' in client.get(profile_url).text
    assert f'<h1><a href="{profile_url}">Иванов Иван</a></h1>' in client.get(result_url).text
    assert db.get_pacemaker_profile(result.pacemaker_id, include_rank=True).rank is None

    actor = captain
    assert client.get(profile_url).status_code == 404
    assert client.post(visibility_url, data={'action': 'restore'}).status_code == 403
    actor = None
    assert client.get('/p/ivanov').status_code == client.get(profile_url).status_code == 404
    for query in ('', '?q=Иванов', f'?fragment=true&event_id={event.id}'):
        assert 'Иванов Иван' not in client.get('/' + query).text
    assert db.load_registry().result_count == 1
    team = client.get(event_url)
    assert team.status_code == 200 and 'Иванов Иван' in team.text
    assert f'href="/?event_id={event.id}">Рейтинг соревнования' in team.text
    ranking = client.get(f'/?event_id={event.id}')
    assert f'<option value="{event.id}" selected>' in ranking.text
    assert 'Петров Пётр' in ranking.text and 'Иванов Иван' not in ranking.text
    assert f'href="{result_url}"' in team.text and '00:49:55' in team.text
    detail = client.get(result_url)
    assert detail.status_code == 200 and '<h1>Иванов Иван</h1>' in detail.text
    assert f'href="{profile_url}"' not in detail.text
    assert f'href="{event_url}#team"' in detail.text
    assert client.post(profile_url + '/reviews', data={'score': 5}).status_code == 404

    actor = admin
    assert client.get('/p/ivanov').status_code == 200
    assert f'<h1><a href="{profile_url}">Иванов Иван</a></h1>' in client.get(result_url).text
    assert client.post(visibility_url, data={'action': 'restore'}).status_code == 303
    assert client.post(visibility_url, data={'action': 'hide'}).status_code == 303
    actor = owner
    assert client.post(visibility_url, data={'action': 'restore'}).status_code == 303
    actor = None
    assert client.get('/p/ivanov').status_code == 200
    assert db.load_registry().result_count == 2


def test_performance_reports_belong_to_the_pacemaker_and_follow_distance_visibility(database, monkeypatch):
    from fastapi.testclient import TestClient
    from pacemaker_registry import main

    migrate.migrate()
    held_on = date.today() - timedelta(days=1)
    event = db.save_race_result(sample(athlete_name='Иванов Иван', held_on=held_on), '00:50').event
    result, = db.get_event_results(event)
    other_event = db.save_race_result(sample(athlete_name='Иванов Иван', held_on=held_on,
                                            distance_km='21.1'), '01:45').event
    other_result, = db.get_event_results(other_event)
    with database() as connection:
        owner_id, captain_id, admin_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, is_admin)
               VALUES ('report-author', false), ('captain', false), ('admin', true) RETURNING id"""
        )]
        connection.execute('UPDATE pacemakers SET account_id = %s WHERE id = %s', (owner_id, result.pacemaker_id))
        connection.execute('UPDATE events SET captain_account_id = %s WHERE id = %s', (captain_id, event.id))

    owner = auth.SignedInAccount(owner_id, 'author', None, pacemaker_id=result.pacemaker_id)
    captain = auth.SignedInAccount(captain_id, 'captain', None)
    admin = auth.SignedInAccount(admin_id, 'admin', None, is_admin=True)
    actor = None
    monkeypatch.setattr(auth, 'request_account', lambda _: actor)
    monkeypatch.setattr(auth, 'oauth_settings', lambda: ('test-client', 'http://test'))
    notifications = []
    monkeypatch.setattr(main.support, 'send_telegram_notification',
                        lambda text, url, **kwargs: notifications.append((text, url)))
    client = TestClient(main.app, follow_redirects=False, headers={'origin': 'http://test'})

    path = f'/results/{result.id}'
    report_path = path + '/report'
    controls = f'/events/{event.id}/reports'
    profile_url = f'/pacemakers/{result.pacemaker_id}'
    begin = 'На последнем километре была разметка.'
    report = begin + (' Сложный поворот.' * 12) + ' <b>конец комментария</b>'
    data = {'action': 'save', 'report': report}
    old_rating = db.load_registry().pacemakers[0].rating
    assert 'Добавить комментарий' not in client.get(path).text
    assert client.post(report_path, data=data).status_code == 401
    for actor in (captain, admin):
        assert 'Добавить комментарий' not in client.get(path).text
        assert client.post(report_path, data=data).status_code == 403
        assert db.save_performance_report(result.id, actor.id, report) is None

    actor = owner
    assert 'Добавить комментарий' in client.get(path).text
    assert client.post(report_path, data=data, headers={'origin': 'https://other.example'}).status_code == 403
    assert client.post(report_path, data={'action': 'save', 'report': '  '}).status_code == 422
    published = client.post(report_path, data=data)
    assert published.status_code == 303 and published.headers['location'].endswith('#performance-report')
    assert client.post(report_path, data=data).status_code == 303
    assert notifications == [('Комментарий пейсмейкера к выступлению\nИванов Иван · ' + event.name + '\n\n' + report,
                              'https://pacersreg.ru' + path + '#performance-report')]
    assert db.load_registry().pacemakers[0].rating == old_rating
    assert client.post(controls, data={'action': 'disable'}).status_code == 403
    assert client.post(f'/results/{other_result.id}/report', data={'action': 'save', 'report': 'Полумарафон'}).status_code == 303

    actor = None
    detail = client.get(path).text
    assert '&lt;b&gt;конец комментария&lt;/b&gt;' in detail and '<b>конец комментария</b>' not in detail
    assert f'<time datetime="{held_on}">' in detail
    for list_path in ('/', '/?fragment=true', profile_url):
        page = client.get(list_path).text
        assert 'result-report-icon' in page and begin in page and 'конец комментария' not in page
    assert db.get_pacemaker_profile(result.pacemaker_id).results[-1].report_preview == report[:120] + '…'

    actor = captain
    assert client.post(report_path, data={'action': 'delete'}).status_code == 403
    assert client.post(controls, data={'action': 'disable'}).status_code == 303
    actor = owner
    assert client.post(report_path, data=data).status_code == 409
    assert begin not in client.get(path).text
    assert begin not in client.get('/').text and 'Полумарафон' in client.get('/').text
    with database() as connection:
        assert connection.execute('SELECT performance_report FROM race_results WHERE id = %s',
                                  (result.id,)).fetchone() == (report,)

    actor = admin
    assert client.post(controls, data={'action': 'enable'}).status_code == 303
    assert begin in client.get(path).text and 'Удалить комментарий' in client.get(path).text
    assert client.post(report_path, data={'action': 'delete'}).status_code == 303
    assert db.get_result_details(result.id).report_text is None


def test_schema_can_adopt_existing_installation_without_data_loss(database):
    with database() as connection:
        connection.execute((migrate.MIGRATIONS_DIR / '0001_baseline.sql').read_text())
        pacer = connection.execute("INSERT INTO pacemakers (last_name, first_name) VALUES ('Testov', 'First') RETURNING id").fetchone()[0]
        event = connection.execute("INSERT INTO events (source_event_id, name) VALUES ('legacy', 'Legacy event') RETURNING id").fetchone()[0]
        connection.execute('''INSERT INTO race_results
            (pacemaker_id,event_id,source_participant_id,source_url,distance_km,chip_time,pace,target_time,checkpoints)
            VALUES (%s,%s,%s,'https://example.org',10,'00:49:55','05:00','00:50','[]')''',
            (pacer,event,uuid4()))
    assert migrate.migrate() == [
        '0001_baseline.sql', '0002_pacemaker_profiles.sql', '0003_profile_details.sql',
        '0004_accounts.sql', '0005_account_identity.sql', '0006_profile_link.sql', '0007_account_names.sql', '0008_roles.sql',
        '0009_flag_time_seconds.sql', '0010_event_splits_enabled.sql', '0011_pacemaker_reviews.sql',
        '0012_reviews_without_event.sql', '0013_profile_donation_url.sql', '0014_event_status.sql', '0015_support_requests.sql',
        '0016_event_moderation.sql', '0017_event_moderation_body.sql', '0018_event_moderation_withdrawal.sql',
        '0019_profile_preferred_distances.sql', '0020_event_dates_and_cities.sql',
        '0021_event_moderation_finish_guidance.sql',
        '0022_pacemaker_names.sql',
        '0023_pacemaker_redirects.sql',
        '0024_ideal_finish_time.sql',
        '0025_event_distances.sql',
        '0026_result_visibility.sql',
        '0027_manual_results.sql',
        '0028_event_organizers.sql',
        '0029_backfill_event_organizers.sql',
        '0030_pacemaker_registry_visibility.sql',
        '0031_did_not_finish.sql',
        '0032_performance_reports.sql',
        '0033_moderation_sender.sql',
        '0034_pacemaker_cities.sql',
        '0035_pace_thresholds.sql',
    ]
    assert migrate.migrate() == []
    assert db.load_registry().result_count == 1
    assert db.get_pacemaker_profile(pacer).preferred_distances == ()


def test_name_rules_backfill_import_search_and_admin_exceptions(database, admin_session, monkeypatch):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    with database() as connection:
        connection.execute((migrate.MIGRATIONS_DIR / '0001_baseline.sql').read_text())
        legacy_id, = connection.execute(
            "INSERT INTO pacemakers (last_name, first_name) VALUES ('КУЗНЕЦОВА', 'КАТРИН') RETURNING id"
        ).fetchone()
    migrate.migrate()
    assert db.get_pacemaker_profile(legacy_id).full_name == 'Кузнецова Екатерина'
    assert save_published_result(sample(athlete_name='КУЗНЕЦОВА КАТРИН'), '00:50')
    assert save_published_result(sample(athlete_name='Кузнецова Екатерина'), '00:50')
    assert save_published_result(sample(athlete_name='Ivanov Sergey'), '00:50')
    matches = db.load_registry(search='Екатерина Кузнецова').pacemakers
    assert len(matches) == 2 and len({p.id for p in matches}) == 2
    assert all(p.full_name == 'Кузнецова Екатерина' for p in matches)
    for query in ('Катрин Кузнецова', 'KATRIN KUZNETSOVA', 'Катрин Кузнец', 'Катрин'):
        assert db.load_registry(search=query).pacemakers == matches
    assert [p.full_name for p in db.load_registry(search='Sergey Ivanov').pacemakers] == ['Иванов Сергей']
    with database() as connection:
        assert connection.execute(
            "SELECT first_name, normalized_first_name FROM pacemakers WHERE id = %s", (legacy_id,)
        ).fetchone() == ('КАТРИН', 'Екатерина')

    admin = auth.SignedInAccount(1, 'admin', None, is_admin=True)
    actor = None
    monkeypatch.setattr(auth, 'request_account', lambda request: actor)
    with TestClient(app, follow_redirects=False) as client:
        path = '/admin/names'
        fields = {'action': 'save', 'variant': 'Катрин', 'canonical': 'Катрин', 'surname': 'Кузнецова'}
        assert client.get(path).status_code == 401
        actor = auth.SignedInAccount(2, 'pacer', None)
        assert client.get(path).status_code == client.post(path, data=fields).status_code == 403
        actor = admin
        page = client.get(path)
        assert page.status_code == 200 and 'Имя в реестре' in page.text
        assert 'Возможные дубли' not in page.text
        assert client.post(path, data=fields, headers={'Origin': 'https://other.example'}).status_code == 403
        assert client.post(path, data=fields).status_code == 303
        assert client.post(path, data=fields).status_code == 422
        assert db.get_pacemaker_profile(legacy_id).full_name == 'Кузнецова Катрин'
        assert [p.id for p in db.load_registry(search='Катрин Кузнец').pacemakers] == [legacy_id]
        assert save_published_result(sample(athlete_name='Кузнецова Katrin'), '00:50')
        assert len(db.load_registry(search='Кузнецова Катрин').pacemakers) == 2
        with database() as connection:
            rule_id, = connection.execute("SELECT id FROM pacemaker_name_rules WHERE surname <> ''").fetchone()
        assert client.post(path, data={'action': 'delete', 'rule_id': rule_id}).status_code == 303
        assert db.get_pacemaker_profile(legacy_id).full_name == 'Кузнецова Екатерина'
        with database() as connection:
            rule_id, = connection.execute('SELECT id FROM pacemaker_name_rules').fetchone()
        assert client.post(path, data=dict(fields, rule_id=rule_id, canonical='Катерина', surname='')).status_code == 303
        assert db.get_pacemaker_profile(legacy_id).full_name == 'Кузнецова Катерина'


def test_merged_profile_keeps_old_links_search_and_import(database):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    assert save_published_result(sample(athlete_name='Кузнецова Екатерина'), '00:50')
    assert save_published_result(sample(athlete_name='Кузнецова Катрин'), '00:50')
    with database() as connection:
        target, old = [row[0] for row in connection.execute('SELECT id FROM pacemakers ORDER BY id')]
        connection.execute("UPDATE pacemakers SET login = 'old-pacer', merged_into_id = %s WHERE id = %s", (target, old))
        connection.execute("UPDATE pacemakers SET login = 'current-pacer' WHERE id = %s", (target,))
        connection.execute("UPDATE race_results SET pacemaker_id = %s WHERE pacemaker_id = %s", (target, old))

    assert save_published_result(sample(athlete_name='Кузнецова Катрин'), '00:50')
    registry = db.load_registry(search='Кузнецова Катрин')
    assert [profile.id for profile in registry.pacemakers] == [target]
    assert registry.result_count == 3
    with TestClient(app, follow_redirects=False) as client:
        old_page = client.get(f'/pacemakers/{old}?formula=median&saved=true&comment_edited=true')
        assert old_page.status_code == 301
        assert old_page.headers['location'] == '/p/current-pacer?saved=true&comment_edited=true'
        short_link = client.get('/p/old-pacer')
        assert short_link.status_code == 301 and short_link.headers['location'] == '/p/current-pacer'
        assert 'Кузнецова Екатерина' in client.get('/p/current-pacer').text


def test_event_metadata_backfill_and_added_date_fallback(database):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    with database() as connection:
        connection.execute((migrate.MIGRATIONS_DIR / '0001_baseline.sql').read_text())
        connection.execute("""INSERT INTO events (source_event_id, name, created_at) VALUES
            ('runc:moscow_marathon_10_km2026', 'Переименованный марафон', '2026-11-01T21:05Z'),
            ('local', 'Старт без даты', '2026-11-01T21:05Z')""")
    migrate.migrate()

    events = {event.source_event_id: event for event in db.list_events()}
    marathon = events['runc:moscow_marathon_10_km2026']
    assert (marathon.event_date, marathon.city) == (date(2026, 9, 26), 'Москва')
    assert marathon.added_on == date(2026, 11, 2)
    unknown = events['local']
    assert unknown.event_date == unknown.added_on == date(2026, 11, 2)
    assert unknown.held_on is None
    assert unknown.city is None
    with TestClient(app) as client:
        page = client.get(f'/events/{marathon.id}')
        assert page.status_code == 200
        assert '<time datetime="2026-09-26">26.09.2026</time>' in page.text
        assert '<span>Москва</span>' in page.text
        page = client.get(f'/events/{unknown.id}')
        assert page.status_code == 200
        assert 'Добавлено <time datetime="2026-11-02">02.11.2026</time>' in page.text


def test_distance_migration_preserves_results_formulas_reviews_and_moderation(database, monkeypatch, tmp_path):
    from decimal import Decimal

    from fastapi.testclient import TestClient
    from psycopg.types.json import Jsonb

    from pacemaker_registry.main import app
    from pacemaker_registry.moderation import _decide
    from pacemaker_registry.reviews import _review_anchor, list_reviews

    migrations = migrate.MIGRATIONS_DIR
    for path in sorted(migrations.glob('*.sql')):
        if path.name >= '0025_event_distances.sql':
            break
        (tmp_path / path.name).write_bytes(path.read_bytes())
    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', tmp_path)
    migrate.migrate()

    formula = EventRatingConfig(left_good=-18)
    pace = PaceRatingConfig(checkpoint_score=8.5, bad_score=6, decay=12, curve=1.2)
    old_pace = asdict(pace) | {"tolerance": 8, "checkpoint": 12, "bad": 30}
    with database() as connection:
        author, = connection.execute(
            "INSERT INTO accounts (yandex_user_id, is_admin) VALUES ('101', true) RETURNING id"
        ).fetchone()
        pacer, another = [row[0] for row in connection.execute(
            "INSERT INTO pacemakers (last_name, first_name) VALUES ('Новый', 'Алексей'), ('Другой', 'Иван') RETURNING id"
        )]
        public, pending = [row[0] for row in connection.execute(
            """INSERT INTO events (source_event_id, name, status, target_time_type, rating_config,
                                   pace_rating_config, captain_account_id, splits_enabled, held_on, city)
               VALUES ('21ca4584-8f8b-47df-85ee-4fbcef005074', 'Общий старт', 'available', 'round', %s, %s, %s, false, CURRENT_DATE, 'Казань'),
                      ('pending', 'На проверке', 'pending_review', 'round', %s, %s, %s, false, CURRENT_DATE, 'Казань')
               RETURNING id""",
            (Jsonb(asdict(formula)), Jsonb(old_pace), author, Jsonb(asdict(formula)), Jsonb(old_pace), author),
        )]
        result_ids = []
        for event_id in (public, pending):
            for pid, distance, finish in ((pacer, '21.1', '50:00'), (another, '10', '52:00')):
                result_id, = connection.execute(
                    """INSERT INTO race_results (
                           pacemaker_id, event_id, distance_km, chip_time, target_time, pace,
                           source_participant_id, source_url, checkpoints
                       ) VALUES (%s, %s, %s, %s, '00:50', '05:00', %s, 'https://example.test', '[]')
                       RETURNING id""", (pid, event_id, distance, finish, uuid4()),
                ).fetchone()
                result_ids.append(result_id)
        connection.execute(
            """INSERT INTO pacemaker_reviews (pacemaker_id, event_id, account_id, author_key, score, comment)
               VALUES (%s, %s, %s, %s, 5, 'Спасибо за темп!')""", (another, public, author, f'account:{author}'),
        )
        request_id, = connection.execute(
            """INSERT INTO event_moderation (event_id, submitted_by, submitted_by_login, body, finish_guidance)
               VALUES (%s, %s, 'captain', 'Вся команда', 'Ровно') RETURNING id""", (pending, author),
        ).fetchone()
        connection.execute("INSERT INTO event_moderation_images VALUES (%s, 1, %s)", (request_id, b'image'))

    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', migrations)
    assert migrate.migrate() == ['0025_event_distances.sql', '0026_result_visibility.sql', '0027_manual_results.sql',
                                 '0028_event_organizers.sql', '0029_backfill_event_organizers.sql',
                                 '0030_pacemaker_registry_visibility.sql', '0031_did_not_finish.sql',
                                 '0032_performance_reports.sql', '0033_moderation_sender.sql', '0034_pacemaker_cities.sql',
                                 '0035_pace_thresholds.sql']
    assert migrate.migrate() == []
    long = db.get_event(public)
    short = db.get_event_for_import(sample(source_event_id=long.source_event_id))
    assert long.name == 'Общий старт · 21,1 км' and short.name == 'Общий старт · 10 км'
    assert short.id != long.id
    assert (short.distance_km, long.distance_km) == (Decimal('10'), Decimal('21.1'))
    for event in (long, short):
        assert event.formula == formula and event.pace_formula == pace
        assert not event.splits_enabled and event.city == 'Казань'
        assert event.captain_account_id == author and event.held_on == long.held_on
        assert event.organizer_id == long.organizer_id and event.organizer_name == 'Timerman'
    assert [db.get_result_details(rid).event.id for rid in result_ids[:2]] == [long.id, short.id]
    directory = {event.id: event for event in db.list_events()}
    assert directory[long.id].team_rating > directory[short.id].team_rating
    assert directory[long.id].participant_count == directory[short.id].participant_count == 1
    assert db.load_registry(event_id=short.id).result_count == 1
    assert db.save_event_rating(short.id, EventRatingConfig(left_good=-15))
    assert db.get_event(long.id).formula == formula

    review, = list_reviews(another)
    original_anchor = _review_anchor(author, public, legacy=True)
    assert review['event_id'] == short.id and review['score'] == 5
    assert review['legacy_anchor'] == original_anchor
    with TestClient(app) as client:
        assert f'id="{original_anchor}"' in client.get(f'/pacemakers/{another}').text
        page = client.get(f'/events/{public}').text
        assert f'href="/events/{short.id}">10 км' in page
        assert 'Общий старт · 21,1 км' in page

    pending_short = db.get_event_for_import(sample(source_event_id='pending'))
    assert pending_short.status == 'pending_review' and pending_short.id != pending
    copied = db.get_latest_moderation(pending_short.id)
    assert copied['sender_name'] is copied['contact_kind'] is copied['contact'] is None
    assert (copied['body'], copied['finish_guidance']) == ('Вся команда', 'Ровно')
    with database() as connection:
        assert connection.execute(
            'SELECT image FROM event_moderation_images WHERE request_id = %s', (copied['id'],),
        ).fetchone() == (b'image',)
        assert connection.execute('SELECT count(*) FROM race_results').fetchone() == (4,)
    with pytest.raises(ValueError, match='минимум три'):
        _decide(copied['id'], author, True, None)
    admin = auth.SignedInAccount(author, 'admin', None, is_admin=True)
    team = complete_team(pending_short, admin, review=db.ReviewEdit(copied['id'], pending_short.id, author))
    assert _decide(copied['id'], author, True, None, team)
    assert db.get_event(pending_short.id).is_public
    assert db.get_event(pending).status == 'pending_review'


def test_annual_ranking_and_outdated_events(database):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    for name, key, title, distance, finish in (
        ('Alpha Runner', 'boundary', 'Год назад', '10', '00:50:00'),
        ('Alpha Runner', 'old', 'Прошлый старт', '42.2', '01:05:00'),
        ('Alpha Runner', 'old-undated', 'Старый без даты', '10', '01:05:00'),
        ('Solo Runner', 'old', 'Прошлый старт', '42.2', '00:50:00'),
        ('Zebra Runner', 'boundary', 'Год назад', '10', '00:50:00'),
        ('Zebra Runner', 'recent-undated', 'Новый без даты', '10', '00:50:00'),
    ):
        assert save_published_result(sample(athlete_name=name, source_event_id=key, event_name=title,
                                            distance_km=distance, chip_time=finish, checkpoints=()), '00:50')
    with database() as connection:
        cutoff, = connection.execute(
            "SELECT ((CURRENT_TIMESTAMP AT TIME ZONE 'Europe/Moscow')::date - INTERVAL '1 year')::date",
        ).fetchone()
        connection.execute("""UPDATE events SET held_on = %s, created_at = now() - INTERVAL '2 years'
                              WHERE source_event_id = 'boundary'""", (cutoff,))
        connection.execute("UPDATE events SET held_on = %s::date - 1 WHERE source_event_id = 'old'", (cutoff,))
        connection.execute("UPDATE events SET created_at = now() - INTERVAL '2 years' WHERE source_event_id = 'old-undated'")

    registry = db.load_registry()
    assert [p.full_name for p in registry.pacemakers] == ['Zebra Runner', 'Alpha Runner']
    assert {event.name for event in registry.events} == {'Год назад · 10 км', 'Новый без даты · 10 км'}
    assert registry.distances == ('10',)
    assert registry.result_count == 3
    _, alpha = registry.pacemakers
    assert alpha.results[0].rating == 10 and alpha.performance_count == 3
    assert alpha.breakdown.successful == 1 and alpha.breakdown.max_successful == 2
    assert alpha.breakdown.starts == 5 and alpha.breakdown.longest_km == 10
    assert alpha.rating == 85 + 5 + 1 + 1.5
    assert db.load_registry(search="Alpha", page_size=1).pacemakers == (alpha,)
    assert db.load_registry(min_events=3).pacemakers == (alpha,)
    profile = db.get_pacemaker_profile(alpha.id, include_rank=True)
    assert profile.rank == 2 and profile.rating == alpha.rating and len(profile.results) == 3
    assert profile.breakdown == alpha.breakdown
    with TestClient(app) as client:
        for url in ('/?q=Alpha', '/?q=Alpha&fragment=true'):
            html = client.get(url).raise_for_status().text
            assert 'Рейтинг 92,50 из 100.' in html
            assert f'href="/pacemakers/{alpha.id}#rating"' in html
            assert 'annual-component' not in html and 'popovertarget' not in html
        html = client.get(f'/pacemakers/{alpha.id}').raise_for_status().text
        intro = html.split('class="profile-intro"', 1)[1].split('class="profile-information"', 1)[0]
        assert 'id="rating"' in intro and 'popover' not in intro
        assert '<b>92,50</b> / 100' in intro and '1 за год · макс. 2' in intro
        assert intro.count('class="annual-component"') == 4
        assert 'href="/about#rating-formulas"' in intro

    old, undated = sorted(db.list_events(status='outdated'), key=lambda event: event.source_event_id)
    assert [old.source_event_id, undated.source_event_id] == ['old', 'old-undated']
    assert old.is_public and old.is_outdated and undated.is_outdated
    solo = next(result.pacemaker_id for result in db.get_event_results(old) if result.last_name == 'Solo')
    solo_profile = db.get_pacemaker_profile(solo, include_rank=True)
    assert solo_profile.rank is None and solo_profile.rating is None and len(solo_profile.results) == 1

    with TestClient(app) as client:
        current = client.get('/events')
        assert 'Год назад' in current.text and 'Прошлый старт' not in current.text
        assert 'href="/events?status=outdated">Устаревшие</a>' in current.text
        archive = client.get('/events?status=outdated')
        assert 'Год назад' not in archive.text and 'Прошлый старт' in archive.text
        destination = f'/events/{old.id}#team'
        assert f'href="{destination}"' in archive.text
        redirect = client.get(f'/?event_id={old.id}', follow_redirects=False)
        assert redirect.status_code == 302 and redirect.headers['Location'] == destination
        detail = client.get(f'/events/{old.id}')
        assert 'id="team"' in detail.text and 'Solo Runner' in detail.text
        assert f'href="/?event_id={old.id}"' not in detail.text


def test_hidden_leader_stops_setting_annual_start_bonus(database):
    migrate.migrate()
    for name, key in [('Leader Runner', 'a'), ('Leader Runner', 'b'), ('Solo Runner', 'a')]:
        assert save_published_result(sample(athlete_name=name, source_event_id=key, distance_km='10',
                                            chip_time='00:50:00', checkpoints=()), '00:50')
    leader, solo = db.load_registry().pacemakers
    assert leader.breakdown.starts == 10 and solo.breakdown.starts == 5
    with database() as connection:
        connection.execute("UPDATE pacemakers SET registry_hidden = TRUE WHERE id = %s", (leader.id,))
    remaining, = db.load_registry().pacemakers
    assert remaining.id == solo.id and remaining.rank == 1
    assert remaining.breakdown.max_successful == 1 and remaining.rating == solo.rating + 5
    assert db.get_pacemaker_profile(leader.id, include_rank=True).breakdown is None


def test_readiness_rejects_unmigrated_database_without_changing_it(database):
    with pytest.raises(psycopg.errors.UndefinedTable):
        db.check_database()
    with database() as connection:
        assert connection.execute("SELECT to_regclass('schema_migrations')").fetchone() == (None,)
    migrate.migrate()
    db.check_database()


def test_duplicates_names_event_type_and_json_round_trip(database):
    migrate.migrate()
    first = sample()
    assert save_published_result(first, '00:49')
    assert not save_published_result(first, '00:49')
    assert db.list_events()[0].result_count == 1
    assert save_published_result(sample(athlete_name=' testov first '), '00:50')
    registry = db.load_registry()
    assert len(registry.pacemakers) == registry.event_count == 1
    assert registry.result_count == 2
    assert db.get_event_for_import(sample()).target_time_type == 'sub_minute'
    event = registry.events[0]
    assert db.save_event_rating(event.id, EventRatingConfig(left_score=6))
    assert db.save_event_pace_rating(event.id, PaceRatingConfig(tolerance=2))
    assert db.get_event(event.id).formula.left_score == 6
    assert db.get_event(event.id).pace_formula.tolerance == 2
    detail = db.get_result_details(registry.pacemakers[0].results[0].id)
    assert detail.result.checkpoints == tuple(map(asdict, first.checkpoints))
    assert detail.result.pace_markers
    assert save_published_result(sample(source_event_id='other-event'), '00:50')
    assert sorted(e.result_count for e in db.list_events()) == [1, 2]


def test_event_team_rating_uses_each_result_and_current_event_settings(database):
    migrate.migrate()
    assert save_published_result(sample(chip_time='00:50:00'), '00:50')
    assert save_published_result(sample(
        athlete_name='Second Runner', chip_time='00:50:00',
        checkpoints=(Checkpoint('10', '10', '50:00', '06:00'),),
    ), '00:50')
    assert save_published_result(sample(distance_km='5', chip_time='00:25:00', checkpoints=()), '00:25')
    assert save_published_result(sample(source_event_id='other-event', chip_time='00:50:00'), '00:50')

    events = {event.id: event for event in db.list_events()}
    team = next(event for event in events.values() if event.result_count == 2)
    short = next(event for event in events.values() if event.distance_km == 5)
    other = next(event for event in events.values() if event.source_event_id == 'other-event')
    results = [result for pacemaker in db.load_registry(event_id=team.id).pacemakers
               for result in pacemaker.results]
    assert len({result.rating for result in results}) > 1
    assert team.participant_count == 2
    assert other.participant_count == 1
    assert team.team_rating == pytest.approx(sum(result.rating for result in results) / 2)
    assert short.result_count == short.participant_count == 1
    assert short.team_rating == other.team_rating == pytest.approx(10)

    assert db.save_event_pace_rating(team.id, None, splits_enabled=False)
    updated = {event.id: event for event in db.list_events()}
    assert updated[team.id].team_rating == pytest.approx(10)
    assert updated[other.id].team_rating == other.team_rating
    assert updated[short.id].team_rating == short.team_rating
    assert updated[short.id].splits_enabled


def test_edit_conflict_and_filter_history(database):
    migrate.migrate()
    assert save_published_result(sample(), '00:50')
    assert save_published_result(sample(source_event_id='second-event'), '00:50')
    registry = db.load_registry()
    result = registry.pacemakers[0].results[0]
    assert db.update_result_target_time(result.id, '0:49', '00:50')
    assert not db.update_result_target_time(result.id, '00:48', '00:50')
    assert db.get_result_details(result.id).result.target_time == '00:49'
    filtered = db.load_registry(result.event_id, min_events=2)
    assert len(filtered.pacemakers[0].results) == 1
    assert filtered.pacemakers[0].performance_count == 2
    assert not db.load_registry(min_events=3).pacemakers


def test_flag_seconds_survive_database_save_and_edit(database):
    migrate.migrate()
    runner = sample(distance_km='5', chip_time='22:27.4', checkpoints=())
    assert save_published_result(runner, '00:22:30')
    assert db.get_event_for_import(runner).target_time_type is None
    card = db.load_registry().pacemakers[0].results[0]
    result = db.get_result_details(card.id).result
    assert card.target_time_display == result.target_time_display == '00:22:30'
    assert result.target_pace == '04:30 /км'
    assert result.finish_deviation == -3
    assert db.update_result_target_time(card.id, '01:12:30', '00:22:30')
    assert not db.update_result_target_time(card.id, '00:22:45', '00:22:30')
    assert db.get_result_details(card.id).result.target_time_display == '01:12:30'


def test_ideal_finish_override_preserves_points_and_can_be_cleared(database, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    assert save_published_result(sample(chip_time='49:55', checkpoints=()), '00:50')
    original = db.load_registry().pacemakers[0]
    original_card = original.results[0]
    details_path = f'/results/{original_card.id}'
    settings_path = details_path + '/target-time'
    fields = {'target_time': '50:00', 'target_time_format': 'duration',
              'previous_target_time': '00:50', 'edit_ideal': 'true'}
    client = TestClient(app, follow_redirects=False)
    assert client.post(settings_path, data=fields | {'ideal_finish_time': 'invalid'}).status_code == 422
    assert client.post(settings_path, data=fields | {'ideal_finish_time': '49:55'}).status_code == 303
    assert 'Идеальное время финиша</dt><dd>00:49:55' in client.get(details_path).text
    edited = db.load_registry().pacemakers[0]
    assert edited.rating == original.rating
    assert edited.results[0].rating == original_card.rating
    assert edited.results[0].ideal_finish_deviation == 0
    assert client.post(settings_path, data=fields | {'ideal_finish_time': ''}).status_code == 409
    assert db.update_result_target_time(original_card.id, '00:50', '00:50')
    assert db.load_registry().pacemakers[0] == edited
    clear = {'ideal_finish_time': '', 'previous_ideal_finish_time': '00:49:55'}
    assert client.post(settings_path, data=fields | clear).status_code == 303
    assert db.load_registry().pacemakers[0] == original


@pytest.mark.parametrize('splits_enabled', [True, False])
def test_compact_cards_preserve_detail_scores_and_full_checkpoints(database, splits_enabled):
    migrate.migrate()
    assert save_published_result(sample(), '00:50')
    assert save_published_result(sample(source_event_id='other', checkpoints=()), '00:50')
    registry = db.load_registry()
    event = registry.events[0]
    assert db.save_event_rating(event.id, EventRatingConfig(left_score=6, right_good=10, right_bad=45))
    assert db.save_event_pace_rating(event.id, PaceRatingConfig(tolerance=2), splits_enabled=splits_enabled)
    for card in db.load_registry().pacemakers[0].results:
        detail = db.get_result_details(card.id).result
        assert (card.rating, card.finish_rating, card.splits_rating) == (
            detail.rating, detail.finish_rating, detail.splits_rating)
        assert card.finish_difference_display == detail.finish_difference_display
        assert not hasattr(card, 'checkpoints')
        assert not hasattr(card, 'pace_markers')
        assert not hasattr(card, 'actual_pace')
        if card.event_id == event.id:
            assert detail.checkpoints == tuple(map(asdict, sample().checkpoints))
            assert len(detail.pace_markers) == (2 if splits_enabled else 0)
        else:
            assert card.splits_rating is None


def test_concurrent_duplicate_is_inserted_once(database):
    migrate.migrate()
    result = sample()
    with ThreadPoolExecutor(max_workers=4) as pool:
        created = list(pool.map(lambda _: save_published_result(result, '00:50'), range(4)))
    assert sum(created) == 1
    assert db.load_registry().result_count == 1


def test_failed_insert_rolls_back_athlete_and_event(database):
    migrate.migrate()
    with pytest.raises(psycopg.errors.InvalidTextRepresentation):
        save_published_result(sample(source_participant_id='not-a-uuid'), '00:50')
    with database() as connection:
        for table in ['pacemakers', 'events', 'race_results']:
            assert connection.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(table))).fetchone() == (0,)


def test_city_backfill_counts_starts_once_and_preserves_profiles(database, tmp_path, monkeypatch):
    migrations = migrate.MIGRATIONS_DIR
    for path in migrations.glob('*.sql'):
        if path.name < '0034':
            (tmp_path / path.name).write_text(path.read_text())
    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', tmp_path)
    migrate.migrate()
    with database() as conn:
        winner, tied, known, empty, new_city = [r[0] for r in conn.execute(
            """INSERT INTO pacemakers (last_name, first_name)
               SELECT 'Пейсер', n::text FROM generate_series(1,5) n RETURNING id"""
        )]
        conn.execute("UPDATE pacemakers SET city_id=(SELECT id FROM cities WHERE name='Москва') WHERE id=%s", (known,))

        def start(source, city, members, distance=10, status='available'):
            event, = conn.execute(
                """INSERT INTO events (source_event_id, name, city, distance_km, status)
                   VALUES (%s, 'Забег', %s, %s, %s) RETURNING id""", (source, city, distance, status)
            ).fetchone()
            for pid in members:
                conn.execute(
                    """INSERT INTO race_results (pacemaker_id, event_id, source_participant_id, source_url,
                           distance_km, chip_time, pace, target_time, checkpoints)
                       VALUES (%s, %s, %s, 'https://example.org', %s, '00:50:00', '05:00', '00:50', '[]')""",
                    (pid, event, uuid4(), distance),
                )
        start('a', 'Казань', [winner, winner, tied, known])
        start('a', 'Казань', [winner, tied], distance=5)
        start('b', 'ОРЕЛ', [winner, tied])
        start('c', ' Орёл ', [winner])
        start('d', None, [empty, tied])
        start('e', 'Москва', [empty], status='draft')
        start('f', 'Новый   город', [new_city])

    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', migrations)
    assert migrate.migrate() == ['0034_pacemaker_cities.sql', '0035_pace_thresholds.sql']
    assert migrate.migrate() == []
    assert [db.get_pacemaker_profile(pid, with_results=False).city for pid in
            (winner, tied, known, empty, new_city)] == ['Орёл', None, 'Москва', None, 'Новый город']


def test_city_defaults_follow_first_draft_only_until_profile_edit(database):
    migrate.migrate()
    with database() as conn:
        uid, = conn.execute("INSERT INTO accounts (yandex_user_id) VALUES ('owner') RETURNING id").fetchone()
    owner = auth.SignedInAccount(uid, 'owner', None)
    event = db.save_race_result(sample(), '00:50', owner).event
    result, = db.get_event_results(event)
    pid = result.pacemaker_id
    settings = dict(action='save', config=None, pace_config=None, splits_enabled=False, held_on=None, organizer='Клуб')
    assert db.get_pacemaker_profile(pid).city is None
    assert db.save_event_draft(event.id, owner, 'round', city='орел', **settings)[0]
    profile = db.get_pacemaker_profile(pid)
    assert profile.city == 'Орёл'
    assert db.save_pacemaker_profile(pid, profile.version, '', [], [], None, city='Пермь')
    assert db.save_event_draft(event.id, owner, 'round', city='Москва', **settings)[0]
    assert db.get_pacemaker_profile(pid).city == 'Пермь'
    assert db.save_pacemaker_profile(pid, db.get_pacemaker_profile(pid).version, '', [], [], None, city='')
    db.save_race_result(sample(source_event_id='another', city='Тюмень'), '00:50')
    assert db.get_pacemaker_profile(pid).city is None


def test_migration_failure_rolls_back_everything(database, tmp_path, monkeypatch):
    (tmp_path / '0001_failure.sql').write_text('CREATE TABLE must_rollback (id int); SELECT missing_column;')
    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', tmp_path)
    with pytest.raises(psycopg.errors.UndefinedColumn):
        migrate.migrate()
    with database() as connection:
        assert connection.execute("SELECT to_regclass('must_rollback'), to_regclass('schema_migrations')").fetchone() == (None, None)


def test_applied_migrations_are_immutable(database, tmp_path, monkeypatch):
    migrate.migrate()
    for path in migrate.MIGRATIONS_DIR.glob('*.sql'):
        (tmp_path / path.name).write_text(path.read_text())
    (tmp_path / '0001_baseline.sql').write_text('SELECT 1;')
    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', tmp_path)
    with pytest.raises(RuntimeError, match='has changed'):
        migrate.migrate()


def test_profile_save_conflict_and_reimport_preserve_fields(database):
    migrate.migrate()
    assert save_published_result(sample(), '00:50')
    pacemaker_id = db.load_registry().pacemakers[0].id
    profile = db.get_pacemaker_profile(pacemaker_id)
    assert profile.version == 0 and profile.contacts == profile.achievements == ()
    assert len(profile.results) == 1
    contacts = [{'type': 'telegram', 'value': 'https://t.me/pacer_one'}]
    avatar = f'avatars/{pacemaker_id}/' + 'a' * 32 + '.webp'
    donation_url = 'https://pay.cloudtips.ru/p/1a2b3c4d'
    assert profile.donation_url is None
    assert db.save_pacemaker_profile(pacemaker_id, 0, 'Ведём вместе', contacts, ['pshp_graduate'], avatar,
                                     donation_url=donation_url, preferred_distances=['5', '21.1'])
    assert not db.save_pacemaker_profile(pacemaker_id, 0, 'Overwrite', [], [], None)
    assert save_published_result(sample(), '00:50')
    changed = db.get_pacemaker_profile(pacemaker_id)
    assert changed.about == 'Ведём вместе' and changed.contacts == tuple(contacts)
    assert changed.achievements == ('pshp_graduate',)
    assert changed.donation_url == donation_url
    assert changed.preferred_distances == ('5', '21.1')
    assert changed.version == 1 and len(changed.results) == 2
    assert changed.avatar_key == db.load_registry().pacemakers[0].avatar_key == avatar
    assert db.get_result_details(changed.results[0].id).pacemaker_id == pacemaker_id
    assert changed.results[0].rating == db.get_result_details(changed.results[0].id).result.rating
    assert not db.get_pacemaker_profile(pacemaker_id, with_results=False).results
    assert db.save_pacemaker_profile(pacemaker_id, 1, changed.about, contacts, ['pshp_graduate'], avatar,
                                     donation_url=None, preferred_distances=[])
    cleared = db.get_pacemaker_profile(pacemaker_id)
    assert cleared.donation_url is None and cleared.preferred_distances == ()


def test_profile_details_lookup_reuse_unique_login_and_atomic_conflict(database):
    migrate.migrate()
    assert save_published_result(sample(), '00:50')
    assert save_published_result(sample(athlete_name='Other Runner'), '00:50')
    ids = [p.id for p in db.load_registry().pacemakers]
    first, second = ids
    records = {'21.1': {'time': '01:20:00', 'year': 2025, 'url': 'https://example.org/race'}}
    assert db.save_pacemaker_profile(first, 0, 'Я' * 5000, [], [], None,
        login='test_pacer', city='Москва', club='Бегуны', personal_records=records)
    changed = db.get_pacemaker_profile(first)
    assert (changed.login, changed.city, changed.club, changed.personal_records) == (
        'test_pacer', 'Москва', 'Бегуны', records)
    assert changed.about == 'Я' * 5000 and changed.public_path == '/p/test_pacer'
    assert db.find_pacemaker_login('TEST_PACER') == first
    assert not db.save_pacemaker_profile(first, 0, '', [], [], None, city='Не создавать', club='Не создавать')
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.save_pacemaker_profile(second, 0, '', [], [], None,
            login='test_pacer', city='Откат города', club='Откат клуба')
    choices = db.get_profile_choices()
    assert 'Не создавать' not in choices['cities'] and 'Откат города' not in choices['cities']
    assert 'Не создавать' not in choices['clubs'] and 'Откат клуба' not in choices['clubs']
    assert db.get_pacemaker_profile(second).version == 0
    assert db.save_pacemaker_profile(second, 0, '', [], [], None, city='москва', club='бегуны')
    other = db.get_pacemaker_profile(second)
    assert (other.city, other.club) == ('Москва', 'Бегуны')
    with database() as connection:
        assert connection.execute('SELECT city_id, club_id FROM pacemakers WHERE id IN (%s,%s) ORDER BY id', ids).fetchall()[0] == connection.execute('SELECT city_id, club_id FROM pacemakers WHERE id=%s', (second,)).fetchone()
    assert len(choices['cities']) > 100


def test_previous_mottos_survive_profile_extension(database, tmp_path, monkeypatch):
    original = migrate.MIGRATIONS_DIR
    for name in ('0001_baseline.sql', '0002_pacemaker_profiles.sql'):
        (tmp_path / name).write_text((original / name).read_text())
    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', tmp_path)
    migrate.migrate()
    with database() as connection:
        pacer = connection.execute("INSERT INTO pacemakers(last_name,first_name,motto) VALUES ('Old','Pacer','Старый девиз') RETURNING id").fetchone()[0]
    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', original)
    migrate.migrate()
    assert db.get_pacemaker_profile(pacer, with_results=False).about == 'Старый девиз'


def test_concurrent_login_claim_only_one_profile_and_one_city(database):
    migrate.migrate()
    for name in ('Runner One', 'Runner Two'):
        assert save_published_result(sample(athlete_name=name), '00:50')
    ids = [p.id for p in db.load_registry().pacemakers]
    def save(pacer):
        try:
            return db.save_pacemaker_profile(pacer, 0, '', [], [], None,
                login='concurrent_pacer', city='Новый город', club='Новый клуб')
        except psycopg.errors.UniqueViolation:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(save, ids)) == 1
    with database() as connection:
        assert connection.execute("SELECT count(*) FROM cities WHERE normalized_name='новый город'").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM running_clubs WHERE normalized_name='новый клуб'").fetchone()[0] == 1


def test_distance_filter_combines_with_event_history_and_keeps_global_rating(database):
    from decimal import Decimal
    migrate.migrate()
    assert save_published_result(sample(athlete_name='First Pacer', distance_km='10', chip_time='00:50:00'), '00:50')
    assert save_published_result(sample(athlete_name='First Pacer', source_event_id='half', distance_km='21.100', chip_time='01:45:00'), '01:40')
    assert save_published_result(sample(athlete_name='Other Pacer', distance_km='10.000', chip_time='00:49:50'), '00:50')
    assert save_published_result(sample(athlete_name='Third Pacer', source_event_id='marathon', distance_km='42.2', chip_time='03:59:00'), '04:00')
    all_results = db.load_registry()
    first = next(p for p in all_results.pacemakers if p.full_name == 'First Pacer')
    assert 10 < first.rating < 85
    ten = db.load_registry(distance_km=Decimal('10.000'))
    assert ten.distances == ('10', '21.1', '42.2') and ten.selected_distance == '10'
    assert len(ten.pacemakers) == 2 and ten.result_count == 2
    selected = next(p for p in ten.pacemakers if p.id == first.id)
    expected_order = [p.id for p in all_results.pacemakers if any(card.distance_km == '10' for card in p.results)]
    assert [p.id for p in ten.pacemakers] == expected_order
    assert selected.results[0].rating == 10 and selected.performance_count == 2
    assert selected.rating == first.rating and selected.rank == first.rank
    assert selected.mean_finish_deviation == 0
    assert all(card.distance_km == '10' for p in ten.pacemakers for card in p.results)
    half = db.load_registry(distance_km=Decimal('21.1'), min_events=2)
    assert [p.id for p in half.pacemakers] == [first.id]
    assert half.pacemakers[0].rank == first.rank > 1
    half_event = half.pacemakers[0].results[0].event_id
    combined = db.load_registry(half_event, distance_km=Decimal('21.100'), min_events=2)
    assert combined.result_count == 1 and combined.selected_event_id == half_event
    empty = db.load_registry(half_event, distance_km=Decimal('10'))
    assert not empty.pacemakers and empty.result_count == empty.event_count == 0
    assert empty.distances == ten.distances and len(empty.events) == 3
    assert db.load_registry(distance_km=Decimal('7.777')).result_count == 0
    restored = db.load_registry()
    assert restored == all_results


def test_name_search_all_words_order_case_yo_and_other_filters(database):
    migrate.migrate()
    for name, event, distance in (
        ('Петров Иван', 'one', '10'), ('Петров Иван', 'two', '21.1'),
        ('Петров Пётр', 'one', '10'), ('Иванов Сергей', 'one', '10'),
        ('Сидоров Иван', 'one', '10'), ('Елкин Артём', 'one', '10'),
    ):
        assert save_published_result(sample(athlete_name=name, source_event_id=event, distance_km=distance), '00:50')
    def names(query, **filters):
        return {p.full_name for p in db.load_registry(search=query, **filters).pacemakers}
    assert names('иван') == {'Петров Иван', 'Иванов Сергей', 'Сидоров Иван'}
    assert names('ИВАН ПЕТРОВ') == names('  Петров\t\nИван  ') == {'Петров Иван'}
    assert names('Sergey Ivanov') == names('Иванов SERGEY') == {'Иванов Сергей'}
    assert names('SERGEY') == {'Иванов Сергей'}
    assert names('Ivanov') == {'Иванов Сергей'}
    assert names('Ив петр') == {'Петров Иван'}
    assert names('ПЕТР') == {'Петров Иван', 'Петров Пётр'}
    assert names('петр петров') == {'Петров Пётр'}
    assert names('ёЛКИН АРТЕМ') == {'Елкин Артём'}
    from decimal import Decimal
    filtered = db.load_registry(search='Иван Петров', distance_km=Decimal('10'), min_events=2)
    assert len(filtered.pacemakers) == 1 and filtered.result_count == 1
    assert filtered.pacemakers[0].performance_count == 2
    event = filtered.pacemakers[0].results[0].event_id
    assert names('Петров Иван', event_id=event, distance_km=Decimal('21.1')) == set()
    assert filtered.distances == ('10', '21.1') and len(filtered.events) == 2
    for query in ('%', '_', "' OR 1=1 --", 'Неизвестный'):
        assert names(query) == set()  # No LIKE wildcards or SQL interpolation.
    assert names('   ') == names('')
    with database() as connection:
        assert connection.execute("SELECT first_name FROM pacemakers WHERE last_name='Елкин'").fetchone()[0] == 'Артём'


def test_account_sessions_are_independent_and_reusable(database):
    from hashlib import sha256
    from starlette.requests import Request

    def request(token):
        return Request({"type": "http", "headers": [
            (b"cookie", f"{auth.SESSION_COOKIE}={token}".encode()),
        ]})

    migrate.migrate()
    identity = auth.YandexIdentity("12345", "sample.login", "123/avatar-test")
    with ThreadPoolExecutor(max_workers=2) as pool:
        phone, laptop = list(pool.map(lambda _: auth.create_session(identity, None), range(2)))
    account = auth.current_account(request(phone))
    assert account == auth.SignedInAccount(account.id, identity.login, identity.avatar_id)
    assert auth.current_account(request(laptop)) == account
    assert auth.current_account(request("unknown")) is None

    auth.end_session(request(phone))
    assert auth.current_account(request(phone)) is None
    assert auth.current_account(request(laptop)) == account

    with database() as connection:
        assert connection.execute("SELECT count(*) FROM accounts").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM pacemakers").fetchone() == (0,)
        assert connection.execute("SELECT token_hash FROM account_sessions").fetchone() == (
            sha256(laptop.encode()).digest(),
        )
        connection.execute("UPDATE account_sessions SET expires_at = now()")
    assert auth.current_account(request(laptop)) is None


def test_profile_onboarding_finds_and_claims_only_unlinked_exact_names(database, monkeypatch):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    assert save_published_result(sample(athlete_name='Семёнов Артём'), '00:50')
    pacemaker_id = db.load_registry().pacemakers[0].id
    with database() as connection:
        another = connection.execute(
            "INSERT INTO pacemakers (last_name, first_name) VALUES ('Семенов', 'Артемий') RETURNING id"
        ).fetchone()[0]
    monkeypatch.setenv('YANDEX_OAUTH_CLIENT_ID', 'test-client')
    origin = 'https://pacersreg.ru'
    path = '/account/profile'
    names = {'last_name': '  СЕМЕНОВ ', 'first_name': 'артем'}
    token = auth.create_session(auth.YandexIdentity('111', 'test.pacer', last_name='Семёнов', first_name='Артём'), None)
    other_token = auth.create_session(auth.YandexIdentity('222', 'second.pacer'), None)
    with TestClient(app, base_url=origin, follow_redirects=False) as client:
        assert client.get(path).headers['location'] == '/auth/yandex'
        assert client.post(path, data=dict(names, action='search'), headers={'Origin': origin}).status_code == 403
        client.cookies.set(auth.SESSION_COOKIE, token)
        setup = client.get(path)
        assert setup.status_code == 200
        assert 'name="last_name" value="Семёнов"' in setup.text
        assert 'name="first_name" value="Артём"' in setup.text
        assert client.post(path, data=dict(names, action='search'), headers={'Origin': 'https://example.test'}).status_code == 403
        candidates = client.post(path, data=dict(names, action='search'), headers={'Origin': origin})
        assert f'name="candidate_id" value="{pacemaker_id}"' in candidates.text
        assert f'name="candidate_id" value="{another}"' not in candidates.text
        invalid = client.post(path, data=dict(names, action='link', candidate_id=another), headers={'Origin': origin})
        assert invalid.status_code == 422
        result = client.post(path, data=dict(names, action='link', candidate_id=pacemaker_id), headers={'Origin': origin})
        assert result.headers['location'] == f'/pacemakers/{pacemaker_id}'
        assert client.get(path).headers['location'] == result.headers['location']
        client.cookies.set(auth.SESSION_COOKIE, other_token)
        blocked = client.post(path, data=dict(names, action='link', candidate_id=pacemaker_id), headers={'Origin': origin})
        assert blocked.status_code == 422
        assert 'уже связан' in blocked.text
    assert len(db.get_pacemaker_profile(pacemaker_id).results) == 1


@pytest.mark.parametrize('publish_email', [False, True])
def test_profile_onboarding_creates_with_optional_identity_details(database, monkeypatch, publish_email):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    monkeypatch.setenv('YANDEX_OAUTH_CLIENT_ID', 'test-client')
    origin = 'https://pacersreg.ru'
    identity = auth.YandexIdentity('1234', 'new.pacer', '123/image', 'test@example.com')
    token = auth.create_session(identity, None)
    with database() as connection:
        connection.execute(
            "INSERT INTO pacemakers(last_name, first_name, login) VALUES ('Другое', 'Имя', 'new-pacer')"
        )
    with TestClient(app, base_url=origin, follow_redirects=False) as client:
        client.cookies.set(auth.SESSION_COOKIE, token)
        fields = {'last_name': 'Тестов', 'first_name': 'Новый'}
        headers = {'Origin': origin}
        found = client.post('/account/profile', data=dict(fields, action='search'), headers=headers)
        assert 'value="new-pacer"' in found.text
        assert 'name="publish_email" value="true" checked' not in found.text
        assert 'test@example.com' in found.text
        assert found.headers['cache-control'] == 'private, no-store'
        details = dict(fields, action='create', publish_email=str(publish_email).lower(), use_photo='true')
        duplicate = client.post('/account/profile', data=dict(details, login='new-pacer'), headers=headers)
        assert duplicate.status_code == 422
        assert 'логин уже занят' in duplicate.text
        created = client.post('/account/profile', data=dict(details, login='new-pacer-2'), headers=headers)
        assert created.status_code == 303
        profile = db.get_pacemaker_profile(int(created.headers['location'].split('/')[-1]))
        assert profile.login == 'new-pacer-2'
        assert profile.avatar_key == 'yandex/123/image'
        assert bool(profile.contacts) is publish_email
        if publish_email:
            assert profile.contacts[0]['value'] == 'test@example.com'
        page = client.get(created.headers['location'])
        assert 'https://avatars.yandex.net/get-yapic/123/image/islands-200' in page.text
        assert ('test@example.com' in page.text) is publish_email


@pytest.mark.parametrize('taken_during_login', [False, True])
def test_link_from_profile_resumes_after_yandex_login(database, monkeypatch, taken_during_login):
    from urllib.parse import parse_qs, urlsplit

    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    monkeypatch.setenv('YANDEX_OAUTH_CLIENT_ID', 'test-client')
    origin = 'https://pacersreg.ru'
    monkeypatch.setenv('YANDEX_OAUTH_ORIGIN', origin)
    monkeypatch.setattr(auth, 'yandex_identity', lambda *args: auth.YandexIdentity('111', 'signed-in'))
    other_token = auth.create_session(auth.YandexIdentity('222', 'other'), None)
    with database() as connection:
        target, spare = connection.execute(
            """INSERT INTO pacemakers (last_name, first_name, login)
               VALUES ('Семёнов', 'Артём', 'semyonov'), ('Иванов', 'Пётр', NULL) RETURNING id"""
        ).fetchall()
    target, spare = target[0], spare[0]
    profile_url = f'/pacemakers/{target}'
    link_url = f'/account/profile?candidate_id={target}'
    spare_link = f'/account/profile?candidate_id={spare}'
    button = f'href="{link_url}">Это я</a>'
    ownership_form = {'last_name': 'Семёнов', 'first_name': 'Артём', 'action': 'link', 'candidate_id': target}
    headers = {'Origin': origin}

    with TestClient(app, base_url=origin, follow_redirects=False) as client:
        assert button in client.get(profile_url).text
        assert button in client.get('/p/semyonov').text
        login = client.get(link_url)
        assert login.headers['location'] == f'/auth/yandex?link_for={target}'
        authorize = client.get(login.headers['location'])
        state = parse_qs(urlsplit(authorize.headers['location']).query)['state'][0]
        assert client.cookies[auth.FLOW_COOKIE].endswith(f'.link-{target}')

        if taken_during_login:
            with TestClient(app, base_url=origin, follow_redirects=False) as other:
                other.cookies.set(auth.SESSION_COOKIE, other_token)
                assert other.post('/account/profile', data=ownership_form, headers=headers).status_code == 303

        callback = client.get(auth.CALLBACK_PATH, params={'state': state, 'code': 'fake-code'})
        assert callback.headers['location'] == link_url
        confirmation = client.get(link_url)
        if taken_during_login:
            assert confirmation.status_code == 409
            assert 'уже связан с другим аккаунтом' in confirmation.text
            assert 'name="candidate_id"' not in confirmation.text
            assert client.post('/account/profile', data=ownership_form, headers=headers).status_code == 422
            assert client.get(spare_link).status_code == 200
        else:
            assert button in client.get(profile_url).text
            assert confirmation.status_code == 200
            assert 'Привязать профиль' in confirmation.text
            assert f'name="candidate_id" value="{target}"' in confirmation.text
            assert 'Найти профиль' not in confirmation.text
            assert client.post('/account/profile', data=ownership_form,
                               headers={'Origin': 'https://example.test'}).status_code == 403
            linked = client.post('/account/profile', data=ownership_form, headers=headers)
            assert linked.status_code == 303 and linked.headers['location'] == profile_url
            assert 'Редактировать' in client.get(profile_url).text
            assert 'Это я</a>' not in client.get(f'/pacemakers/{spare}').text
            assert client.get(spare_link).status_code == 409
        assert button not in client.get(profile_url).text
        client.cookies.clear()
        assert button not in client.get(profile_url).text
    with database() as connection:
        owner, = connection.execute(
            'SELECT a.yandex_user_id FROM pacemakers p JOIN accounts a ON a.id = p.account_id WHERE p.id = %s',
            (target,),
        ).fetchone()
    assert owner == ('222' if taken_during_login else '111')


def test_concurrent_draft_imports_allow_only_one_captain(database):
    migrate.migrate()
    with database() as connection:
        ids = [row[0] for row in connection.execute(
            "INSERT INTO accounts (yandex_user_id) VALUES ('111'), ('222') RETURNING id"
        )]
    accounts = [auth.SignedInAccount(account_id, None, None) for account_id in ids]

    def attempt(account, name):
        try:
            return db.save_race_result(sample(athlete_name=name), '00:50', account)
        except db.EventAccessError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(attempt, accounts[0], 'First Runner')
        second = pool.submit(attempt, accounts[1], 'Second Runner')
        imported, = (result for result in (first.result(), second.result()) if result)
    assert imported.created and imported.event.is_draft
    assert imported.event.captain_account_id in ids
    assert len(db.get_event_results(imported.event)) == 1
    assert db.list_events() == ()


def test_competition_draft_lifecycle_and_visibility(database, monkeypatch, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry import main
    from pacemaker_registry.models import EventStatus

    migrate.migrate()
    with database() as connection:
        ids = [row[0] for row in connection.execute(
            "INSERT INTO accounts (yandex_user_id, is_admin) VALUES ('1', false), ('2', false), ('3', true) RETURNING id"
        )]
    captain, outsider = (auth.SignedInAccount(pid, None, None) for pid in ids[:2])
    admin = auth.SignedInAccount(ids[2], None, None, is_admin=True)
    actor = captain
    monkeypatch.setattr(auth, "request_account", lambda _: actor)
    assert save_published_result(sample(source_event_id="other-event", event_name="Открытый старт"), "00:50")
    source = "https://results.runc.run/event/test/result/"
    imported_day = date.today() - timedelta(days=14)
    corrected_day = imported_day + timedelta(days=1)
    first = sample(event_name="Тайный старт", distance_km="21.1", source_url=source + "1/",
                   held_on=imported_day, city="Екатеринбург")
    second = sample(athlete_name="Пейсмейкер Второй", distance_km="21,100", source_url=source + "2/",
                    held_on=imported_day, city="Екатеринбург")
    wrong = sample(source_event_id="other-event", source_url=source + "3/")
    different_distance = sample(source_url=source + "4/")
    results = {entry.source_url: entry for entry in (first, second, wrong, different_distance)}

    async def fetch(url):
        return results[url]

    monkeypatch.setattr(main, "load_race_result", fetch)
    client = TestClient(main.app, follow_redirects=False)
    preview = client.post("/add", data={"result_url": first.source_url}).text
    assert f'<time datetime="{imported_day}">' in preview and "<span>Екатеринбург</span>" in preview
    response = client.post("/results", data={"result_url": first.source_url, "target_time": "00:50"})
    assert response.status_code == 303, response.text
    event = db.get_event_for_import(first)
    path = f"/events/{event.id}"
    assert response.headers["location"] == path + "?notice=added"
    assert event.is_draft and event.captain_account_id == captain.id
    assert (event.held_on, event.city) == (imported_day, "Екатеринбург")
    page = client.get(path)
    assert "Testov First" in page.text and "Черновик" in page.text
    assert "21,1 км" in page.text
    assert "Добавить второго пейсмейкера" in page.text and "Вся команда добавлена" not in page.text
    assert "Отправить на модерацию" not in client.get(path + "/draft").text
    assert "Опубликовать" not in page.text and "Оценка за финиш" not in page.text
    assert "Как получается итоговая оценка" not in page.text
    opened, = db.get_event_results(event)
    detail_path = f"/results/{opened.id}"
    assert client.get(detail_path).status_code == 200
    assert "Тайный старт" in client.get("/events?status=draft").text
    assert "Тайный старт" not in client.get("/events?status=available").text
    assert "Открытый старт" not in client.get("/events?status=draft").text
    assert db.load_registry().distances == ("10",)
    profile = db.get_pacemaker_profile(opened.pacemaker_id, include_rank=True)
    assert len(profile.results) == 2 and profile.rank == 1
    assert db.load_registry(min_events=2).result_count == 0

    data = {"target_time_type": "sub_minute", "action": "publish", "splits_enabled": "false",
            "organizer": "Беговой клуб",
            **asdict(EventRatingConfig(left_good=-11))}
    actor = None
    assert client.get(path).status_code == client.get(detail_path).status_code == 404
    assert client.get(path + "/draft").status_code == 404
    assert "Тайный старт" not in client.get("/events").text
    assert client.post(path + "/draft", data=data).status_code == 401
    actor = outsider
    assert client.get(path).status_code == client.get(detail_path).status_code == 404
    assert client.get(path + "/draft").status_code == 404
    assert "Тайный старт" not in client.get("/events?status=all").text
    assert client.post(path + "/draft", data=data).status_code == 404
    assert client.post("/results", data={"result_url": first.source_url, "target_time": "00:50"}).status_code == 404
    published = db.get_event_for_import(wrong)
    existing = client.post("/add", data={"result_url": wrong.source_url})
    assert existing.status_code == 200 and "Эта дистанция уже опубликована" in existing.text
    assert f'href="/events/{published.id}">Открытый старт' in existing.text
    assert 'class="save-result-form"' not in existing.text
    assert client.post("/results", data={"result_url": wrong.source_url, "target_time": "00:50"}).status_code == 403
    assert len(db.get_event_results(published)) == 1
    actor = admin
    assert 'class="save-result-form"' in client.post("/add", data={"result_url": wrong.source_url}).text
    assert client.get(path).status_code == 200
    assert "Тайный старт" in client.get("/events?status=draft").text

    actor = captain
    assert client.post(path + "/preview-result", data={"result_url": wrong.source_url}).status_code == 422
    mismatch = client.post(path + "/preview-result", data={"result_url": different_distance.source_url})
    assert mismatch.status_code == 422 and "Сначала завершите ввод этой дистанции" in mismatch.text
    assert "У участника дистанция 10 км, здесь — 21,1 км" in mismatch.text
    another_form = {"result_url": different_distance.source_url, "target_time": "00:50"}
    assert client.post("/results", data=dict(another_form, event_id=event.id)).status_code == 422
    blocked = client.post("/results", data=another_form)
    assert blocked.status_code == 422 and "Сначала завершите черновик на 21,1 км" in blocked.text
    assert client.post(path + "/preview-result", data={"result_url": second.source_url}).status_code == 200
    result_form = {"result_url": second.source_url, "target_time": "00:49", "event_id": event.id}
    assert client.post("/results", data=result_form).headers["location"].endswith("?notice=added#team")
    assert client.post("/results", data=result_form).headers["location"].endswith("?notice=duplicate#team")
    draft_only, = [r for r in db.get_event_results(event) if r.id != opened.id]
    assert db.get_pacemaker_profile(draft_only.pacemaker_id).city == 'Екатеринбург'
    assert db.get_pacemaker_profile(draft_only.pacemaker_id, include_rank=True).rank is None
    profile_page = client.get(f"/pacemakers/{draft_only.pacemaker_id}")
    assert profile_page.status_code == 200 and 'result-summary--draft' in profile_page.text
    two = client.get(path).text
    assert "Добавить третьего пейсмейкера" in two and 'name="team"' not in two
    complete_team(event, captain)
    team = confirmation(client.get(path).text)
    data['team'] = team
    settings = client.get(path + "/draft?team=" + team).text
    assert "Отправить на модерацию" in settings and "Оценка за финиш" in settings
    assert f'name="held_on" value="{imported_day}"' in settings
    assert 'name="city" list="event-cities" value="Екатеринбург"' in settings
    assert '<option value="Москва">' in settings
    assert "Добавить в черновик" not in settings and "Как получается итоговая оценка" not in settings
    missing_organizer = client.post(path + "/draft", data=dict(data, action="save", organizer="   "))
    assert missing_organizer.status_code == 422 and "Укажите организатора соревнования." in missing_organizer.text
    missing_city = client.post(path + "/draft", data=dict(data, action="save", city="   "))
    assert missing_city.status_code == 422 and "Укажите город соревнования" in missing_city.text
    invalid_date = client.post(path + "/draft", data=dict(data, action="save", held_on="2026-02-30", city="Казань"))
    assert invalid_date.status_code == 422 and "Укажите корректную дату проведения." in invalid_date.text
    assert 'name="city" list="event-cities" value="Казань"' in invalid_date.text
    assert (db.get_event(event.id).held_on, db.get_event(event.id).city) == (imported_day, "Екатеринбург")
    corrected = client.post(path + "/draft", data=dict(data, action="save", held_on=str(corrected_day),
                                                       city="  Нижний   Новгород  "))
    assert corrected.status_code == 303
    assert db.get_pacemaker_profile(draft_only.pacemaker_id).city == 'Нижний Новгород'
    assert db.get_pacemaker_profile(opened.pacemaker_id).city is None
    assert client.post(path + "/draft", data=data).status_code == 403
    assert client.post(path + "/draft", data=dict(data, action="save", left_good=-200)).status_code == 422
    assert db.get_event(event.id).is_draft
    saved_response = client.post(path + "/draft", data=dict(data, action="save"))
    assert saved_response.status_code == 303
    assert saved_response.headers["location"] == path + "/draft?notice=draft&team=" + team
    saved = db.get_event(event.id)
    assert saved.is_draft and saved.target_time_type == "sub_minute" and saved.formula.left_good == -11
    assert (saved.held_on, saved.city) == (corrected_day, "Нижний Новгород")
    assert saved.organizer_name == "Беговой клуб"
    actor = admin
    assert "Опубликовать" in client.get(path + "/draft?team=" + team).text
    assert client.post(path + "/draft", data=dict(data, organizer="беговой  клуб")).headers["location"].endswith("?notice=published")
    assert db.get_event(event.id).status == EventStatus.AVAILABLE
    assert db.get_event_organizer_options() == [(saved.organizer_id, "Беговой клуб")]
    organizer_url = f"/events?status=all&organizer_id={saved.organizer_id}"
    assert f'href="{organizer_url.replace("&", "&amp;")}">Беговой клуб</a>' in client.get(path).text
    filtered = client.get(organizer_url).text
    assert f'data-organizer-id="{saved.organizer_id}"' in filtered and 'data-organizer-id="" hidden' in filtered
    actor = captain
    another = client.post("/results", data=another_form)
    assert another.status_code == 303
    second_event = db.get_event_for_import(different_distance)
    assert second_event.id != event.id and second_event.name.endswith(" · 10 км")
    assert second_event.is_draft
    assert second_event.organizer_id == saved.organizer_id
    assert db.get_event(event.id).name.endswith(" · 21,1 км")
    assert f'href="/events/{second_event.id}">10 км' in client.get(path).text
    actor = admin
    assert client.post(path + "/draft", data=data).status_code == 409
    actor = outsider
    public = client.get(path)
    assert public.status_code == client.get(detail_path).status_code == 200
    assert f'href="/events/{second_event.id}">10 км' not in public.text
    assert "Как получается итоговая оценка" in public.text
    assert f'<time datetime="{corrected_day}">' in public.text and "<span>Нижний Новгород</span>" in public.text
    assert client.get(path + "/draft").headers["location"] == path
    assert "Тайный старт" in client.get("/events?status=available").text
    assert "Тайный старт" not in client.get("/events?status=draft").text
    assert db.load_registry(event_id=event.id).result_count == 3
    assert db.get_pacemaker_profile(draft_only.pacemaker_id, include_rank=True).rank is not None
    assert client.post("/results", data=result_form).status_code == 403
    actor = captain
    assert client.post("/results", data=result_form).headers["location"].endswith("?notice=duplicate")


def test_admin_adds_missing_participants_on_published_event(database, monkeypatch, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry import main

    migrate.migrate()
    with database() as connection:
        captain, admin = [auth.SignedInAccount(id, None, None, is_admin=is_admin)
                          for id, is_admin in connection.execute(
            "INSERT INTO accounts (yandex_user_id, is_admin) VALUES ('1', false), ('2', true) RETURNING id, is_admin"
        )]
    event = db.save_race_result(sample(), '00:50', captain).event
    formula = EventRatingConfig(left_good=-11)
    assert db.save_event_draft(event.id, admin, 'round', action='publish', config=formula, pace_config=None,
                               splits_enabled=False, held_on=date.today(), city='Москва', organizer='Клуб',
                               confirmed_team=complete_team(event, captain))[0]
    path = f'/events/{event.id}'
    preview = path + '/preview-result'
    link = {'result_url': 'https://results.runc.run/event/test/result/42/'}
    form = dict(link, event_id=event.id, target_time='00:50')
    runner = sample(athlete_name='Смирнов Павел', source_url=link['result_url'])

    async def fetch(url):
        assert url == runner.source_url
        return runner

    monkeypatch.setattr(main, 'load_race_result', fetch)
    monkeypatch.setattr(auth, 'request_account', lambda request: actor)
    client = TestClient(main.app, follow_redirects=False)
    for actor, status in ((None, 401), (auth.SignedInAccount(777, None, None), 403), (captain, 403)):
        page = client.get(path).text
        assert preview not in page and 'Добавить участника' not in page
        assert client.post(preview, data=link).status_code == status
    assert 'Добавить сход' in page

    actor = admin
    page = client.get(path).text
    assert 'Добавить участника' in page and f'action="{preview}"' in page
    assert f'href="/add/manual?event_id={event.id}"' in page and 'Добавить сход' in page
    assert 'add.js?' in page and 'event-rating.js?' in page
    assert 'Удалить результат' not in page and 'Вся команда добавлена' not in page
    result = client.post(preview, data=link)
    assert result.status_code == 200 and 'Смирнов Павел' in result.text
    assert f'name="event_id" value="{event.id}"' in result.text
    assert 'Добавить результат' in result.text and 'Добавить в черновик' not in result.text
    assert len(db.get_event_results(event)) == 3
    runner = replace(runner, distance_km='5')
    for route, data in ((preview, link), ('/results', form)):
        failed = client.post(route, data=data)
        assert failed.status_code == 422 and 'дистанция 5 км' in failed.text
        assert 'Откройте карточку нужной дистанции' in failed.text
        assert f'action="{preview}"' in failed.text and runner.source_url in failed.text
    runner = replace(runner, distance_km='10', source_event_id='another')
    assert client.post(preview, data=link).status_code == 422
    runner = replace(runner, source_event_id=event.source_event_id)
    assert client.post('/results', data=form).headers['location'] == path + '?notice=added'
    assert client.post('/results', data=form).headers['location'] == path + '?notice=duplicate'
    manual = dict(intent='save', event_id=event.id, athlete_name='Тестова Мария', time_source='Протокол',
                  target_time='55:00', chip_time='54:59', time_confirmed='true')
    assert client.post('/add/manual', data=manual).headers['location'] == path + '?notice=added'
    updated = db.get_event(event.id)
    assert updated.is_public and updated.formula == formula and not updated.splits_enabled
    assert db.get_latest_moderation(event.id) is None
    actor = None
    visible = client.get(path).text
    assert 'Смирнов Павел' in visible and 'Тестова Мария' in visible
    assert db.load_registry(event_id=event.id).result_count == 5


def test_profile_statistics_use_official_results_event_tolerances_and_distance_median(database):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    year = date.today().year
    first = sample(source_event_id='stats-1', event_name='Первый старт', held_on=date(year, 1, 10),
                   city='Казань', organizer='Timerman', chip_time='49:37',
                   checkpoints=(Checkpoint('2', '2', '09:56', '04:58'),
                                Checkpoint('10', '8', '49:37', '05:08')))
    event = db.save_race_result(first, '00:50').event
    db.save_event_rating(event.id, EventRatingConfig(left_good=-15, right_good=0))
    for name, chip, flag in (
        ('Пейсер Первый', '49:51', '00:50'),
        ('Пейсер Второй', '50:03', '00:50'),
        ('Пейсер Третий', '54:30', '00:55'),
    ):
        db.save_race_result(replace(first, athlete_name=name, chip_time=chip, source_participant_id=str(uuid4())), flag)
    db.save_race_result(replace(first, athlete_name='Пейсер Другой', distance_km='21.1',
                                chip_time='01:45:00', source_participant_id=str(uuid4())), '01:40')
    hidden_source = str(uuid4())
    db.save_race_result(replace(first, athlete_name='Пейсер Скрытый', chip_time='55:00',
                                source_participant_id=hidden_source), '00:50')
    with database() as connection:
        connection.execute("""UPDATE race_results SET status = 'hidden', hidden_reason = 'Ошибка'
                              WHERE source_participant_id = %s""", (hidden_source,))
    for index, chip, held in (
        (2, '49:45', date(year, 2, 10)),
        (3, '50:00', date(year - 2, 2, 10)),
        (4, '50:18', date(year, 3, 10)),
        (5, '58:00', date(year, 4, 10)),
        (6, '46:00', date(year, 5, 10)),
    ):
        result = sample(source_event_id=f'stats-{index}', event_name=f'Старт {index}', chip_time=chip, held_on=held,
                        city='Пермь', organizer='Беговой клуб', checkpoints=())
        imported = db.save_race_result(result, '00:50').event
        db.save_event_rating(imported.id, EventRatingConfig(left_good=-15, right_good=0))
        with database() as connection:
            if index == 5:
                connection.execute("""UPDATE race_results SET is_manual = true, time_source = 'Оценка',
                                      time_confirmed = false WHERE event_id = %s""", (imported.id,))
            if index == 6:
                connection.execute("""UPDATE race_results SET status = 'hidden', hidden_reason = 'Ошибка'
                                      WHERE event_id = %s""", (imported.id,))
    result = next(result for result in db.get_event_results(event) if result.last_name == 'Testov')
    stats = db.get_pacemaker_profile(result.pacemaker_id, include_statistics=True).statistics
    assert (stats.finish.count, stats.finish.within) == (4, 2)
    assert (stats.finish.early_good, stats.finish.early_bad, stats.finish.late_good, stats.finish.late_bad) == (1, 0, 0, 1)
    assert (stats.finish.average_absolute, stats.finish.median_absolute, stats.finish.average_signed) == (14, 16.5, -5)
    assert stats.finish.closest.time_deviation == 0 and stats.finish.average_excess == 13
    assert stats.year_count == 3 and stats.distance == 40
    assert stats.pace.count == 1 and stats.pace.average_error == pytest.approx(6.8)
    assert stats.pace.within_share == pytest.approx(0.2)
    assert stats.cities == (('Пермь', 3), ('Казань', 1))
    assert stats.organizers == (('Беговой клуб', 3), ('Timerman', 1))
    assert (stats.distances[0].within, stats.paces[0].name) == (2, '5:00–5:29 /км')
    assert [point.result.event.held_on for point in stats.recent] == sorted(
        point.result.event.held_on for point in stats.recent)
    first_point = next(point for point in stats.recent if point.result.id == result.id)
    assert (first_point.event_count, first_point.event_median) == (4, -16)
    page = TestClient(app).get(f'/pacemakers/{result.pacemaker_id}').raise_for_status().text
    assert '2 из 4 финишей в допуске' in page and '16,5 с' in page
    assert 'Медиана по дистанции −16 с · результатов 4' in page
    assert '6,8 с/км' in page and '20%' in page


def test_only_admin_can_change_published_event_organizer(database, monkeypatch, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    with database() as connection:
        captain_id, admin_id = [row[0] for row in connection.execute(
            "INSERT INTO accounts (yandex_user_id, is_admin) VALUES ('1', false), ('2', true) RETURNING id"
        )]
    captain = auth.SignedInAccount(captain_id, None, None)
    admin = auth.SignedInAccount(admin_id, None, None, is_admin=True)
    event = db.save_race_result(sample(organizer="Первый клуб"), "00:50").event
    sibling = db.save_race_result(sample(distance_km="21.1"), "00:50").event
    draft = db.save_race_result(sample(source_event_id="new-draft"), "00:50", captain).event
    with database() as connection:
        connection.execute("UPDATE events SET captain_account_id = %s WHERE id = %s", (captain_id, event.id))

    actor = None
    monkeypatch.setattr(auth, "request_account", lambda _: actor)
    client = TestClient(app, follow_redirects=False)
    page = f"/events/{event.id}"
    action = page + "/organizer"
    payload = {"organizer": " Новый   клуб "}
    assert f'action="{action}"' not in client.get(page).text
    assert client.post(action, data=payload).status_code == 401
    actor = captain
    assert f'action="{action}"' not in client.get(page).text
    assert client.post(action, data=payload).status_code == 403
    assert not db.save_event_organizer(event.id, captain.id, "Новый клуб")
    assert db.get_event_organizer_options() == [(event.organizer_id, "Первый клуб")]

    actor = admin
    settings = client.get(page).text
    assert f'action="{action}"' in settings and 'value="Первый клуб"' in settings
    assert client.post(action, data=payload, headers={"origin": "http://other.test"}).status_code == 403
    assert client.post(action, data={"organizer": "   "}).status_code == 422
    assert client.post(f"/events/{draft.id}/organizer", data=payload).status_code == 409
    response = client.post(action, data=payload)
    assert response.status_code == 303
    updated = db.get_event(event.id)
    assert updated.organizer_name == "Новый клуб"
    assert db.get_event(sibling.id).organizer_id == event.organizer_id
    assert "Организатор сохранён." in client.get(response.headers["location"]).text
    actor = None
    new_link = f"/events?status=all&amp;organizer_id={updated.organizer_id}"
    assert f'href="{new_link}">Новый клуб</a>' in client.get(page).text


def test_captain_can_add_and_corroborate_dnf_without_manual_finish_access(database, monkeypatch, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry import main

    migrate.migrate()
    with database() as connection:
        captain_id, outsider_id, admin_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, is_admin)
               VALUES ('captain', false), ('outsider', false), ('admin', true) RETURNING id"""
        )]
    captain = auth.SignedInAccount(captain_id, 'captain', None)
    admin = auth.SignedInAccount(admin_id, 'admin', None, is_admin=True)
    actor = captain
    monkeypatch.setattr(auth, 'request_account', lambda _: actor)
    client = TestClient(main.app, follow_redirects=False)
    form = '/add/manual?dnf=true'
    data = {'intent': 'preview', 'event_name': 'Учебная десятка', 'held_on': str(date.today()), 'city': 'Казань',
            'distance_km': '10', 'athlete_name': 'Иванов Иван', 'target_time': '50:00',
            'time_source': 'Капитан подтвердил сход на 7 км'}
    assert 'Добавить сход' in client.get('/add').text
    assert 'name="chip_time"' not in client.get(form).text
    assert client.post('/add/manual', data=dict(data, chip_time='49:55')).status_code == 403
    assert client.post(form, data=dict(data, chip_time='49:55')).status_code == 422
    assert client.post(form, data=dict(data, time_source='')).status_code == 422
    preview = client.post(form, data=data)
    assert preview.status_code == 200 and '<dd>Сход</dd>' in preview.text
    saved = client.post(form, data=dict(data, intent='save'))
    assert saved.status_code == 303
    event_url = saved.headers['location'].split('?')[0]
    event_id = int(event_url.rsplit('/', 1)[1])
    event = db.get_event(event_id)
    dnf, = db.get_event_results(event)
    assert event.is_draft and event.captain_account_id == captain.id
    assert dnf.is_dnf and dnf.chip_time is None and dnf.rating == 0
    assert db.get_pacemaker_profile(dnf.pacemaker_id).city == 'Казань'
    repeat = client.post(form, data=dict(data, intent='save', event_id=event_id))
    assert repeat.headers['location'] == event_url + '?notice=duplicate#team'
    assert db.load_registry().result_count == 0

    actor = auth.SignedInAccount(outsider_id, 'outsider', None)
    assert client.get(form + f'&event_id={event_id}').status_code == 404
    assert client.post(form, data=dict(data, intent='save', event_id=event_id)).status_code == 422
    actor = admin
    assert db.save_event_draft(event_id, admin, 'round', action='publish', config=None, pace_config=None,
                              splits_enabled=False, held_on=event.held_on, city=event.city, organizer='Клуб',
                              confirmed_team=complete_team(event, admin))[0]
    actor = None
    result_url = f'/results/{dnf.id}'
    assert client.post(form, data=data).status_code == 401
    assert 'Сход' in client.get(event_url).text
    assert 'Сход' in client.get('/').text
    result_page = client.get(result_url)
    assert '0 из 10' in result_page.text and 'data-rating-widget' not in result_page.text
    profile = db.get_pacemaker_profile(dnf.pacemaker_id, include_rank=True, include_statistics=True)
    assert profile.rank == 3 and profile.statistics is None and not profile.achievements
    assert db.load_registry(event_id=event_id).result_count == 3

    # A corrected protocol can turn the same entry into an ordinary finish.
    actor = captain
    official = sample(source_event_id='official-dnf-example', event_name='Учебная десятка',
                      held_on=event.held_on, athlete_name='Иванов Иван')

    async def fetch(url):
        return official

    monkeypatch.setattr(main, 'load_race_result', fetch)
    imported = client.post('/add', data={'result_url': official.source_url})
    assert f'name="complete_manual_id" value="{dnf.id}"' in imported.text
    corrected = client.post('/results', data={'result_url': official.source_url, 'target_time': '00:50',
                                             'event_id': event_id, 'complete_manual_id': dnf.id})
    assert corrected.status_code == 303
    updated, = [r for r in db.get_event_results(db.get_event(event_id)) if r.id == dnf.id]
    assert updated.id == dnf.id and not updated.is_dnf and updated.chip_time == official.chip_time

    official = replace(official, athlete_name='Петров Пётр', source_participant_id=str(uuid4()),
                       source_url='https://results.runc.run/event/test/result/2/', chip_time=None,
                       target_time='', pace='', checkpoints=(), is_dnf=True)
    from_protocol = client.post('/add', data={'result_url': official.source_url})
    assert from_protocol.status_code == 200 and '<dd>Сход</dd>' in from_protocol.text
    assert client.post('/results', data={'result_url': official.source_url, 'target_time': '00:50',
                                       'event_id': event_id}).status_code == 303
    imported_dnf, = [entry for entry in db.get_event_results(db.get_event(event_id)) if entry.is_dnf]
    assert imported_dnf.chip_time is None and not imported_dnf.is_manual and imported_dnf.rating == 0


def test_admin_manual_entry_and_protocol_completion(database, monkeypatch, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry import main

    migrate.migrate()
    with database() as connection:
        admin_id, user_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, is_admin)
               VALUES ('admin', true), ('user', false) RETURNING id"""
        )]
    admin = auth.SignedInAccount(admin_id, 'admin', None, is_admin=True)
    user = auth.SignedInAccount(user_id, 'user', None)
    actor = user
    monkeypatch.setattr(auth, 'request_account', lambda _: actor)
    initial = db.save_race_result(sample(source_event_id='initial', athlete_name='Иванов Алексей'), '00:50').event
    pacer, = db.get_event_results(initial)
    client = TestClient(main.app, follow_redirects=False)
    held_on = date.today() - timedelta(days=2)
    form = {
        'intent': 'preview', 'event_id': '0', 'event_name': 'Ручной забег', 'held_on': str(held_on),
        'distance_km': '10', 'pacemaker_id': str(pacer.pacemaker_id), 'chip_time': '49:55', 'city': 'Учебногорск',
        'target_time': '50:00', 'time_source': 'Подтверждённый протокол', 'time_confirmed': 'true',
        'split_distance': ['3', '6'], 'split_time': ['15:00', '30:00'],
    }
    assert 'href="/add/manual"' not in client.get('/add').text
    assert client.get('/add/manual').status_code == 403
    assert client.post('/add/manual', data=form).status_code == 403
    actor = admin
    assert 'href="/add/manual"' in client.get('/add').text
    assert 'name="city" list="manual-cities"' in client.get('/add/manual').text
    assert client.post('/add/manual', data=dict(form, city='')).status_code == 422
    assert client.post('/add/manual', data=dict(form, split_distance=['6', '3'])).status_code == 422
    preview = client.post('/add/manual', data=form)
    assert preview.status_code == 200 and '05:00 /км' in preview.text
    assert 'Добавить в черновик' in preview.text
    assert 'Учебногорск' not in db.get_profile_choices()['cities']
    draft = client.post('/add/manual', data=dict(form, intent='save'))
    assert draft.status_code == 303
    event_url = draft.headers['location'].split('?')[0]
    event_id = int(event_url.rsplit('/', 1)[1])
    assert db.get_event(event_id).is_draft
    assert db.get_event(event_id).city == 'Учебногорск'
    assert '<option value="Учебногорск">' in client.get('/add/manual').text
    assert 'Учебногорск' in db.get_profile_choices()['cities']
    repeat = client.post('/add/manual', data=dict(form, intent='save'))
    assert repeat.headers['location'] == event_url + '?notice=duplicate'
    manual, = db.get_event_results(db.get_event(event_id))
    added = db.get_result_details(manual.id)
    assert added.result.is_manual and added.result.time_confirmed
    assert added.result.actual_pace == '05:00 /км'
    assert [point['pace_per_km'] for point in added.result.checkpoints] == ['05:00', '05:00', '04:59']
    assert added.result.time_source == 'Подтверждённый протокол'
    assert added.pacemaker_id == pacer.pacemaker_id

    without_confirmation = dict(form, intent='save', event_id=str(event_id), pacemaker_id='0',
                                athlete_name='Другой Пейсер', time_source='Время с часов',
                                time_confirmed='', split_distance=[], split_time=[])
    assert client.post('/add/manual', data=without_confirmation).status_code == 303
    assert db.save_event_draft(event_id, admin, 'round', action='publish', config=None, pace_config=None,
                              splits_enabled=True, held_on=held_on, city='Учебногорск', organizer="Беговой клуб",
                              confirmed_team=complete_team(db.get_event(event_id), admin))[0]
    other, = [result for result in db.get_event_results(db.get_event(event_id)) if not result.time_confirmed]
    assert db.get_pacemaker_profile(other.pacemaker_id).city == 'Учебногорск'
    assert db.load_registry(event_id=event_id).result_count == 2
    assert db.get_pacemaker_profile(other.pacemaker_id, include_rank=True).rank is None
    assert 'Добавлено вручную' in client.get(f'/pacemakers/{pacer.pacemaker_id}').text
    details_page = client.get(f'/results/{other.id}').text
    assert 'Время с часов' in details_page and 'выступление показано без оценки' in details_page.lower()
    assert 'data-rating-widget' not in details_page

    official = sample(source_event_id='official', event_name='Ручной забег', held_on=held_on,
                      athlete_name='Другой Пейсер', chip_time='00:50:11', checkpoints=())

    async def fetch(url):
        return official

    monkeypatch.setattr(main, 'load_race_result', fetch)
    imported = client.post('/add', data={'result_url': official.source_url})
    assert f'name="complete_manual_id" value="{other.id}"' in imported.text
    payload = {'result_url': official.source_url, 'target_time': '00:51', 'event_id': event_id}
    assert client.post('/results', data=payload).status_code == 422
    payload['complete_manual_id'] = other.id
    assert client.post('/results', data=payload).status_code == 303
    assert client.post('/results', data=payload).headers['location'] == event_url + '?notice=duplicate'
    completed = db.get_result_details(other.id)
    assert completed.result.is_manual and completed.result.time_confirmed
    assert completed.result.target_time == '00:50' and completed.result.chip_time == '00:50:11'
    assert completed.source_url == official.source_url
    assert db.load_registry(event_id=event_id).result_count == 3
    assert db.get_event(event_id).source_event_id == 'official'


def test_delete_draft_with_results_and_moderation_history(database, monkeypatch, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app
    from pacemaker_registry.moderation import _withdraw

    migrate.migrate()
    with database() as connection:
        admin_id, owner_id, other_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, is_admin)
               VALUES ('admin', true), ('owner', false), ('other', false) RETURNING id"""
        )]
    admin = auth.SignedInAccount(admin_id, 'admin', None, is_admin=True)
    owner = auth.SignedInAccount(owner_id, 'owner', None)
    other = auth.SignedInAccount(other_id, 'other', None)
    actor = owner
    monkeypatch.setattr(auth, 'request_account', lambda _: actor)
    source = sample(athlete_name='Первый Пейсер')
    draft = db.save_race_result(source, '00:50', owner).event
    result, = db.get_event_results(draft)
    published = db.save_race_result(sample(source_event_id='published'), '00:50').event
    unrelated = db.save_race_result(sample(source_event_id='other-draft'), '00:50', other).event
    client = TestClient(app, follow_redirects=False)
    url = f'/events/{draft.id}/draft/delete'
    assert f'action="{url}"' in client.get(f'/events/{draft.id}').text
    assert f'action="{url}"' in client.get(f'/events/{draft.id}/draft').text
    assert client.post(url).status_code == 422
    actor = None
    assert client.post(url, data={'confirm': 'yes'}).status_code == 401
    actor = other
    assert client.post(url, data={'confirm': 'yes'}).status_code == 404
    actor = owner
    assert client.post(url, data={'confirm': 'yes'}, headers={'origin': 'https://other.example'}).status_code == 403
    settings = {'target_time_type': 'round', 'action': 'save', 'splits_enabled': 'false',
                'city': '  Лесной   город  ', 'organizer': 'Беговой клуб', **asdict(EventRatingConfig())}
    assert client.post(f'/events/{draft.id}/draft', data=settings).status_code == 303
    assert db.get_event(draft.id).city == 'Лесной город'
    assert 'Лесной город' in db.get_event_city_options()
    assert 'Лесной город' in db.get_profile_choices()['cities']
    saved, request_id = db.save_event_draft(
        draft.id, owner, 'round', action='submit', **SENDER, confirmed_team=complete_team(draft, owner), config=None, pace_config=None, splits_enabled=False,
        held_on=None, city='лесной город', organizer='Беговой клуб', body='Команда', images=(b'image',),
    )
    assert saved and db.get_event(draft.id).city == 'Лесной город'
    assert client.post(url, data={'confirm': 'yes'}).status_code == 409
    assert _withdraw(draft.id, request_id, owner.id)
    response = client.post(url, data={'confirm': 'yes'})
    assert response.status_code == 303
    assert 'Черновик удалён.' in client.get(response.headers['location']).text
    assert client.get(f'/events/{draft.id}').status_code == 404
    assert db.get_result_details(result.id) is None
    assert db.get_pacemaker_profile(result.pacemaker_id) is not None
    assert 'Лесной город' in db.get_event_city_options()
    with database() as connection:
        assert connection.execute('SELECT 1 FROM event_moderation WHERE id = %s', (request_id,)).fetchone() is None
        assert connection.execute('SELECT 1 FROM event_moderation_images WHERE request_id = %s',
                                  (request_id,)).fetchone() is None
    recreated = db.save_race_result(source, '00:50', owner)
    assert recreated.created and recreated.event.id != draft.id
    actor = admin
    assert client.post(f'/events/{unrelated.id}/draft/delete', data={'confirm': 'yes'}).status_code == 303
    assert client.post(f'/events/{published.id}/draft/delete', data={'confirm': 'yes'}).status_code == 409
    assert db.load_registry().result_count == 1


def test_delete_individual_result_from_draft(database, monkeypatch, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app
    from pacemaker_registry.moderation import _withdraw

    migrate.migrate()
    with database() as connection:
        admin_id, captain_id, other_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, is_admin)
               VALUES ('admin', true), ('captain', false), ('other', false) RETURNING id"""
        )]
    admin = auth.SignedInAccount(admin_id, 'admin', None, is_admin=True)
    captain = auth.SignedInAccount(captain_id, 'captain', None)
    other = auth.SignedInAccount(other_id, 'other', None)
    actor = captain
    monkeypatch.setattr(auth, 'request_account', lambda _: actor)
    first = sample(athlete_name='Первый Пейсер')
    second = sample(athlete_name='Второй Пейсер')
    draft = db.save_race_result(first, '00:50', captain).event
    db.save_race_result(second, '00:55', captain, event_id=draft.id)
    saved, remaining = db.get_event_results(draft)
    unrelated = db.save_race_result(sample(source_event_id='another', athlete_name='Третий Пейсер'), '00:50').event
    published, = db.get_event_results(unrelated)
    client = TestClient(app, follow_redirects=False)
    draft_path = f'/events/{draft.id}'
    path = f'{draft_path}/draft/results/{saved.id}/delete'
    page = client.get(draft_path)
    assert f'action="{path}"' in page.text
    assert f'action="{draft_path}/draft/results/{remaining.id}/delete"' in page.text
    assert client.post(path).status_code == 422
    assert client.post(path, data={'confirm': 'yes'}, headers={'origin': 'https://other.example'}).status_code == 403
    actor = None
    assert client.post(path, data={'confirm': 'yes'}).status_code == 401
    actor = other
    assert client.post(path, data={'confirm': 'yes'}).status_code == 404
    actor = captain
    assert client.post(f'{draft_path}/draft/results/{published.id}/delete', data={'confirm': 'yes'}).status_code == 409
    submitted, request_id = db.save_event_draft(
        draft.id, captain, 'round', action='submit', **SENDER, confirmed_team=complete_team(draft, captain), config=None, pace_config=None, splits_enabled=False,
        held_on=None, city='Пермь', organizer='Беговой клуб', body='Команда',
    )
    assert submitted
    assert f'action="{path}"' not in client.get(draft_path).text
    assert client.post(path, data={'confirm': 'yes'}).status_code == 409
    assert _withdraw(draft.id, request_id, captain.id)

    response = client.post(path, data={'confirm': 'yes'})
    assert response.status_code == 303
    assert 'Результат удалён.' in client.get(response.headers['location']).text
    assert db.get_result_details(saved.id) is None
    assert db.get_pacemaker_profile(saved.pacemaker_id) is not None
    kept, extra = db.get_event_results(draft)
    assert kept.id == remaining.id
    assert db.delete_draft_result(draft.id, extra.id, captain.id)
    assert db.get_result_details(published.id) is not None
    assert client.post(path, data={'confirm': 'yes'}).status_code == 409
    actor = admin
    assert client.post(f'/events/{unrelated.id}/draft/results/{published.id}/delete',
                       data={'confirm': 'yes'}).status_code == 409
    assert client.post(f'{draft_path}/draft/results/{remaining.id}/delete',
                       data={'confirm': 'yes'}).status_code == 303
    assert not db.get_event_results(draft)
    empty = client.get(draft_path)
    assert empty.status_code == 200 and 'Добавить первого пейсмейкера' in empty.text
    assert 'Перейти к настройкам' not in empty.text
    assert db.save_race_result(first, '00:50', captain, event_id=draft.id).created


def test_hidden_events_and_results_keep_history_and_recalculate_rating(database, monkeypatch, admin_session):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    with database() as connection:
        admin_id, captain_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, is_admin)
               VALUES ('admin', true), ('captain', false) RETURNING id"""
        )]
    admin = auth.SignedInAccount(admin_id, 'admin', None, is_admin=True)
    captain = auth.SignedInAccount(captain_id, 'captain', None)
    actor = admin
    monkeypatch.setattr(auth, 'request_account', lambda _: actor)
    client = TestClient(app, follow_redirects=False)
    event = db.save_race_result(sample(event_name='Городской старт', chip_time='00:50:00'), '00:50').event
    result, = db.get_event_results(event)
    db.save_race_result(sample(event_name='Городской старт', athlete_name='Другой Пейсер',
                               chip_time='00:50:40'), '00:50')
    draft = db.save_race_result(sample(source_event_id='draft', event_name='Новый старт'), '00:50', captain).event
    pending = db.save_race_result(sample(source_event_id='pending', event_name='Следующий старт'), '00:50', captain).event
    assert db.save_event_draft(pending.id, captain, 'round', action='submit', **SENDER, confirmed_team=complete_team(pending, captain), config=None, pace_config=None,
                              splits_enabled=False, held_on=None, city='Пермь', organizer='Беговой клуб', body='Команда')[0]
    with database() as connection:
        connection.execute('UPDATE events SET captain_account_id = %s WHERE id = %s', (captain_id, event.id))

    result_url = f'/results/{result.id}'
    event_url = f'/events/{event.id}'
    profile_url = f'/pacemakers/{result.pacemaker_id}'
    hidden_result = 'Ошибка <хронометража>'
    hidden_event = 'Ошибочная разметка'
    assert db.get_pacemaker_profile(result.pacemaker_id, include_rank=True).rank == 1
    assert 'Скрыть выступление' in client.get(result_url).text
    assert 'Скрыть соревнование' in client.get(event_url).text
    actor = captain
    for path in (result_url, event_url):
        assert client.post(f'{path}/visibility', data={'action': 'hide', 'reason': hidden_result}).status_code == 403
        assert client.post(f'{path}/visibility', data={'action': 'restore'}).status_code == 403
    actor = None
    assert client.post(f'{event_url}/visibility', data={'action': 'restore'}).status_code == 401
    actor = admin
    for path in (result_url, event_url):
        assert client.post(f'{path}/visibility', data={'action': 'hide', 'reason': '  '}).status_code == 422
        assert client.post(f'{path}/visibility', data={'action': 'hide', 'reason': hidden_result},
                           headers={'origin': 'https://other.example'}).status_code == 403
    assert client.post(f'/events/{pending.id}/visibility',
                       data={'action': 'hide', 'reason': hidden_event}).status_code == 409

    def set_visibility(path, action, reason=''):
        response = client.post(f'{path}/visibility', data={'action': action, 'reason': reason})
        assert response.status_code == 303 and response.headers['location'] == path

    set_visibility(result_url, 'hide', f'  {hidden_result}  ')
    assert db.list_events(status='available')[0].result_count == 1
    assert db.load_registry().result_count == 1
    assert db.get_pacemaker_profile(result.pacemaker_id, include_rank=True).rank is None
    assert 'Восстановить' in client.get(result_url).text
    set_visibility(event_url, 'hide', hidden_event)
    assert 'Рейтинг соревнования' not in client.get(event_url).text
    assert db.load_registry().result_count == 0
    assert db.list_events() == ()

    actor = captain
    assert client.get(event_url).status_code == client.get(result_url).status_code == 404
    actor = None
    assert client.get(event_url).status_code == client.get(result_url).status_code == 404
    assert 'Городской старт' not in client.get('/events').text
    assert 'Городской старт' not in client.get('/').text
    profile_page = client.get(profile_url).text
    for status in ('hidden', 'draft', 'pending_review'):
        assert f'result-summary--{status}' in profile_page
    assert 'Ошибка &lt;хронометража&gt;' in profile_page and hidden_event in profile_page
    assert f'href="{result_url}?' not in profile_page

    actor = admin
    assert f'href="{result_url}?' in client.get(profile_url).text
    set_visibility(event_url, 'restore')
    assert db.load_registry().result_count == 1
    assert db.get_result_details(result.id).result.hidden_reason == hidden_result
    set_visibility(result_url, 'restore')
    assert db.load_registry().result_count == 2
    assert db.get_pacemaker_profile(result.pacemaker_id, include_rank=True).rank == 1
    with database() as connection:
        rows = connection.execute("""SELECT event_id, result_id, hidden_reason, admin_account_id,
                                            changed_at IS NOT NULL FROM visibility_changes ORDER BY id""").fetchall()
    assert rows == [(None, result.id, hidden_result, admin_id, True),
                    (event.id, None, hidden_event, admin_id, True),
                    (event.id, None, None, admin_id, True),
                    (None, result.id, None, admin_id, True)]


@pytest.mark.parametrize(("pace", "default_enabled"), [(None, False), ("05:06", False), ("05:00", True)])
def test_draft_splits_default_and_explicit_choice(database, admin_session, monkeypatch, pace, default_enabled):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    with database() as connection:
        uid, = connection.execute(
            "INSERT INTO accounts (yandex_user_id, is_admin) VALUES ('1', true) RETURNING id"
        ).fetchone()
    account = auth.SignedInAccount(uid, "admin", None, is_admin=True)
    monkeypatch.setattr(auth, "request_account", lambda _: account)
    checkpoints = () if pace is None else (Checkpoint("10", "10", "50:00", pace),)
    event = db.save_race_result(sample(checkpoints=checkpoints), "00:50", account).event
    team = complete_team(event, account)
    path = f"/events/{event.id}/draft?team={team}"
    client = TestClient(app, follow_redirects=False)

    def checked():
        response = client.get(path)
        assert response.status_code == 200
        controls, formula = response.text.split('<details class="draft-rating-settings" data-pace-formula>')
        assert "data-splits-toggle" in controls
        assert 'name="tolerance"' in formula and 'name="checkpoint"' in formula
        return " checked" in re.search(r"<input\b[^>]*\bdata-splits-toggle\b[^>]*>", response.text)[0]

    assert checked() == default_enabled
    manual = not default_enabled
    data = {"action": "save", "team": team, "target_time_type": "round", "splits_enabled": str(manual).lower(),
            "organizer": "Беговой клуб", "city": "Пермь",
            **asdict(EventRatingConfig()), **asdict(PaceRatingConfig())}
    assert client.post(path, data=data).status_code == 303
    assert checked() == manual
    assert db.get_event(event.id).splits_enabled == manual
    assert client.post(path, data=dict(data, action="publish")).status_code == 303
    assert db.get_event(event.id).splits_enabled == manual


def test_admin_role_management_and_protected_achievement(database, monkeypatch):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    monkeypatch.setenv('YANDEX_OAUTH_CLIENT_ID', 'test-client')
    origin = 'https://pacersreg.ru'
    headers = {'Origin': origin}
    admin_token = auth.create_session(auth.YandexIdentity('101', 'admin'), None)
    owner_token = auth.create_session(auth.YandexIdentity('102', 'owner'), None)
    manual_badges = ['pshp_mentor', 'competition_captain']
    assert save_published_result(sample(), '00:50')
    with database() as connection:
        admin_id = connection.execute(
            "UPDATE accounts SET is_admin = true WHERE yandex_user_id = '101' RETURNING id"
        ).fetchone()[0]
        owner_id = connection.execute("SELECT id FROM accounts WHERE yandex_user_id = '102'").fetchone()[0]
        profile_id = connection.execute(
            "UPDATE pacemakers SET account_id = %s, achievements = '[\"pshp_graduate\"]' RETURNING id",
            (owner_id,),
        ).fetchone()[0]
        event_id = connection.execute("SELECT id FROM events").fetchone()[0]
    with TestClient(app, base_url=origin, follow_redirects=False) as client:
        client.cookies.set(auth.SESSION_COOKIE, owner_token)
        path = f'/pacemakers/{profile_id}/edit'
        edit = client.get(path)
        assert edit.status_code == 200 and 'name="achievements"' not in edit.text
        assert client.post(path, data={'profile_version': 0, 'about': 'О себе',
            'achievements': ['-exact_finish', 'finishes_50', *manual_badges]}, headers=headers).status_code == 303
        assert db.get_pacemaker_profile(profile_id).achievements == ('pshp_graduate',)
        assert client.post('/admin/roles', data={'account_id': owner_id, 'make_admin': 'true'}, headers=headers).status_code == 403
        client.cookies.set(auth.SESSION_COOKIE, admin_token)
        assert client.get('/admin/roles').status_code == 200
        assert client.post('/admin/roles', data={'account_id': admin_id, 'make_admin': 'false'}, headers=headers).status_code == 409
        assert client.post('/admin/roles', data={'account_id': owner_id, 'event_id': event_id}, headers=headers).status_code == 303
        assert db.get_event(event_id).captain_account_id == owner_id
        assert db.get_pacemaker_profile(profile_id).achievements == ('pshp_graduate',)
        edit = client.get(path).text
        assert all(f'<option value="{code}"' in edit for code in manual_badges)
        settings = ['finishes_50', '-exact_finish', *manual_badges]
        assert client.post(path, data={'profile_version': 1, 'achievements': settings}, headers=headers).status_code == 303
        assert db.get_pacemaker_profile(profile_id).achievements == (*manual_badges, 'finishes_50')
        assert db.get_pacemaker_profile(profile_id, with_results=False).achievements == tuple(settings)
        for url in ('/', f'/pacemakers/{profile_id}'):
            page = client.get(url).text
            assert all(f'data-achievement="{code}"' in page for code in manual_badges)
        assert client.post(path, data={'profile_version': 2, 'achievements': ['finishes_50']}, headers=headers).status_code == 303
        assert db.get_pacemaker_profile(profile_id).achievements == ('finishes_50',)
        assert client.post('/admin/roles', data={'account_id': owner_id, 'make_admin': 'true'}, headers=headers).status_code == 303
        client.cookies.set(auth.SESSION_COOKIE, owner_token)
        assert client.get('/admin/roles').status_code == 200


def test_achievements_follow_published_history_and_admin_overrides(database):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app
    from pacemaker_registry.moderation import _decide

    migrate.migrate()
    old_date = date.today() - timedelta(days=500)
    for index in range(4):
        assert save_published_result(sample(
            source_event_id=f'start-{index}', held_on=old_date if index < 3 else None
        ), '00:50')
    pacer, = db.load_registry().pacemakers
    assert not pacer.achievements
    assert len(pacer.results) == 1

    with database() as connection:
        captain_id, = connection.execute(
            "INSERT INTO accounts (yandex_user_id) VALUES ('201') RETURNING id"
        ).fetchone()
        admin_id, = connection.execute(
            "INSERT INTO accounts (yandex_user_id, is_admin) VALUES ('202', true) RETURNING id"
        ).fetchone()
    captain = auth.SignedInAccount(captain_id, 'captain', None)
    exact = sample(source_event_id='exact', chip_time='50:07.9')
    draft = db.save_race_result(exact, '00:50', captain).event
    result, = db.get_event_results(draft)
    assert db.update_result_target_time(result.id, '00:50', '00:50', ideal_finish_time='00:50:07')
    assert not db.get_pacemaker_profile(pacer.id).achievements
    submitted, request_id = db.save_event_draft(draft.id, captain, 'round',
        action='submit', **SENDER, confirmed_team=complete_team(draft, captain), config=None, pace_config=None, splits_enabled=False,
        held_on=None, city='Пермь', organizer='Беговой клуб', body='Список команды')
    assert submitted
    assert not db.load_registry().pacemakers[0].achievements
    assert _decide(request_id, admin_id, True, None, team_version(draft))
    assert db.get_pacemaker_profile(pacer.id).achievements == ('exact_finish', 'finishes_5')
    assert not db.save_race_result(exact, '00:50', captain, event_id=draft.id).created

    expected = ['exact_finish', 'finishes_5']
    for count in range(6, 51):
        assert save_published_result(sample(source_event_id=draft.source_event_id), '00:50')
        if count in (10, 20, 50):
            expected.append(f'finishes_{count}')
        if count in (9, 10, 19, 20, 49, 50):
            assert db.load_registry(event_id=draft.id, page=1).pacemakers[0].achievements == tuple(expected)

    assert db.save_pacemaker_profile(pacer.id, 0, '', [], ['pshp_graduate', '-exact_finish'], None)
    expected = ('pshp_graduate', 'finishes_5', 'finishes_10', 'finishes_20', 'finishes_50')
    assert db.get_pacemaker_profile(pacer.id).achievements == expected
    assert db.load_registry(event_id=draft.id).pacemakers[0].achievements == expected

    with TestClient(app, follow_redirects=False) as client:
        for path in ('/', '/?fragment=true', f'/pacemakers/{pacer.id}'):
            response = client.get(path)
            assert response.status_code == 200
            assert tuple(re.findall(r'data-achievement="([^"]+)"', response.text)) == expected
        about = client.get('/about')
        assert about.status_code == 200
        assert 'id="achievements"' in about.text and 'Секунда в секунду' in about.text


def test_shared_scores_pagination_and_profile_rating(database, monkeypatch):
    from pacemaker_registry.registry import ScoredResult

    migrate.migrate()
    for index in range(31):
        assert save_published_result(sample(athlete_name=f'Runner{index:02} Test',
                                         chip_time=f'00:50:{index:02}'), '00:50')
    assert save_published_result(sample(athlete_name='Runner00 Test', source_event_id='other-event',
                                     chip_time='00:52:00', checkpoints=()), '00:50')
    whole = db.load_registry()
    calls = []
    original = ScoredResult.card
    def card(result):
        calls.append(result.id)
        return original(result)
    monkeypatch.setattr(ScoredResult, 'card', card)

    second = db.load_registry(page=2)
    assert second.pacemaker_count == 31
    assert second.page == second.page_count == 2
    assert second.result_count == 32 and second.event_count == 2
    assert [p.id for p in second.pacemakers] == [p.id for p in whole.pacemakers[25:]]
    assert calls == [r.id for p in second.pacemakers for r in p.results]
    calls.clear()
    events = db.list_events()
    assert calls == []
    all_results = [r for p in whole.pacemakers for r in p.results]
    for event in events:
        ratings = [r.rating for r in all_results if r.event_id == event.id]
        assert event.team_rating == pytest.approx(sum(ratings) / len(ratings))

    for pacer in whole.pacemakers:
        profile = db.get_pacemaker_profile(pacer.id, include_rank=True)
        assert profile.rating == pytest.approx(pacer.rating)
        assert profile.results == pacer.results
        assert profile.rank == pacer.rank == whole.pacemakers.index(pacer) + 1
    calls.clear()
    empty = db.load_registry(min_events=3, page=100)
    assert empty.pacemaker_count == empty.result_count == 0
    assert empty.page == empty.page_count == 1 and calls == []


def test_formula_edits_are_scoped_and_preserve_other_settings(database):
    migrate.migrate()
    assert save_published_result(sample(source_event_id='first'), '00:49')
    assert save_published_result(sample(source_event_id='second'), '00:50')
    first, second = db.list_events()
    untouched = db.get_event(second.id)
    finish = EventRatingConfig(left_bad=-90, right_score=6)
    pace = PaceRatingConfig(tolerance=8, checkpoint=10, bad=45)
    assert db.save_event_rating(first.id, finish)
    assert db.save_event_pace_rating(first.id, pace, splits_enabled=False)
    edited = db.get_event(first.id)
    assert edited.formula == finish and edited.pace_formula == pace
    assert not edited.splits_enabled
    assert db.get_event(second.id) == untouched
    assert not db.save_event_rating(999999, finish)
    assert not db.save_event_pace_rating(999999, pace)
    assert db.get_event(999999) is None


def test_registry_ignores_legacy_formula_and_keeps_pagination(database):
    from fastapi.testclient import TestClient
    from pacemaker_registry.main import app

    migrate.migrate()
    for index in range(11):
        assert save_published_result(sample(athlete_name='First Runner',
            chip_time='50:03' if index == 10 else '50:00', checkpoints=()), '00:50')
    for _ in range(5):
        assert save_published_result(sample(athlete_name='Second Runner',
            chip_time='50:00', checkpoints=()), '00:50')
    for index in range(24):
        assert save_published_result(sample(athlete_name=f'Other Runner{index}',
            chip_time='52:00', checkpoints=()), '00:50')

    client = TestClient(app)
    page = client.get('/').raise_for_status().text
    assert page.index('First Runner') < page.index('Second Runner')
    assert 'name="formula"' not in page
    assert 'rating-meter' not in page
    assert '<strong class="annual-rank">#1</strong>' in page
    assert 'page=2' in page
    for legacy in ('median', 'unknown'):
        old_page = client.get('/', params={'formula': legacy}).raise_for_status().text
        assert old_page == page
    first = db.load_registry().pacemakers[0]
    assert first.full_name == 'First Runner'
    profile = client.get(f'/pacemakers/{first.id}?formula=median').raise_for_status().text
    assert 'Место в общем рейтинге <strong>1</strong>' in profile
    assert 'formula=' not in profile
    fragment = client.get('/?formula=experience&page=2&fragment=true').raise_for_status().text
    assert '<strong class="annual-rank">#26</strong>' in fragment
    assert 'formula=' not in fragment



def test_runner_reviews_have_one_vote_per_event_and_require_login_for_text(database, monkeypatch):
    from unittest.mock import Mock
    from urllib.parse import urlsplit

    import httpx
    from fastapi.testclient import TestClient

    from pacemaker_registry import support
    from pacemaker_registry.main import app

    migrate.migrate()
    assert save_published_result(sample(), '00:50')
    assert save_published_result(sample(source_event_id='second', event_name='Другой забег'), '00:50')
    assert save_published_result(sample(athlete_name='Other Runner', source_event_id='other'), '00:50')
    registry = db.load_registry()
    pacer = next(p for p in registry.pacemakers if p.full_name == 'Testov First')
    event_ids = {result.event_name: result.event_id for result in pacer.results}
    first = event_ids['Тестовый забег · 10 км']
    second = event_ids['Другой забег · 10 км']
    unrelated = next(event.id for event in registry.events if event.id not in event_ids.values())
    with database() as connection:
        account_id = connection.execute(
            """INSERT INTO accounts (yandex_user_id, yandex_first_name, yandex_last_name, yandex_avatar_id)
               VALUES ('runner', 'Анна', 'Бегунова', '123/abc') RETURNING id"""
        ).fetchone()[0]
    account = None
    monkeypatch.setattr(auth, 'request_account', lambda request: account)
    monkeypatch.setattr(auth, 'oauth_settings', lambda: ('test-client', 'https://test'))
    monkeypatch.setattr(support, '_telegram_settings', lambda: ('123:fake-token', '-100123', 'https://example.test'))
    telegram = Mock(return_value=httpx.Response(200, json={'ok': True}))
    monkeypatch.setattr(support.httpx, 'post', telegram)
    client = TestClient(app, base_url='https://test', follow_redirects=False)
    route = f'/pacemakers/{pacer.id}'
    origin = {'Origin': 'https://test'}

    def submit(event, score, comment='', headers=origin):
        return client.post(route + '/reviews', headers=headers,
                           data={'event_id': event, 'score': score, 'comment': comment})

    assert 'Оценок пока нет' in client.get(route).text
    assert submit(first, 5, 'Гость не может писать').status_code == 401
    assert submit(first, 5, headers={'Origin': 'https://other.example'}).status_code == 403
    assert submit(unrelated, 5).status_code == 404
    assert submit(first, 6).status_code == 422
    assert submit(first, 3).status_code == 303
    assert submit(first, 4).status_code == 303
    assert submit(second, 5).status_code == 303
    assert 'Оценок: 2' in client.get(route).text
    telegram.assert_not_called()

    account = auth.SignedInAccount(account_id, 'runner', None)
    assert submit(first, 5, 'Спасибо! <b>Ровный темп</b>').status_code == 303
    telegram.assert_called_once()
    payload = telegram.call_args.kwargs['json']
    assert payload['chat_id'] == '-100123'
    assert payload['text'].endswith('Спасибо! <b>Ровный темп</b>')
    assert 'parse_mode' not in payload
    button, = payload['reply_markup']['inline_keyboard'][0]
    target = urlsplit(button['url'])
    assert button['text'] == 'Открыть комментарий'
    assert (target.scheme, target.netloc, target.path) == ('https', 'pacersreg.ru', route)
    assert target.fragment.startswith('review-')
    assert submit(first, 5, 'Спасибо! <b>Ровный темп</b>').status_code == 303
    assert submit(first, 4).status_code == 303
    telegram.assert_called_once()
    account = None
    profile = client.get(route).raise_for_status().text
    assert 'Оценок: 2' in profile
    assert '4,5 из 5' in profile
    assert 'Спасибо! &lt;b&gt;Ровный темп&lt;/b&gt;' in profile
    comment_row = profile.split(f'<li id="{target.fragment}">', 1)[1].split('</li>', 1)[0]
    assert 'Спасибо! &lt;b&gt;Ровный темп&lt;/b&gt;' in comment_row
    assert profile.count('<strong>Анна Бегунова</strong>') == 1
    assert 'https://avatars.yandex.net/get-yapic/123/abc/' in profile

    assert submit(0, 3).status_code == 303
    assert submit(0, 2).status_code == 303
    assert 'Оценок: 3' in client.get(route).text
    account = auth.SignedInAccount(account_id, 'runner', None)
    telegram.side_effect = httpx.ConnectTimeout('offline')
    assert submit(0, 4, 'Соревнования ещё нет в реестре').status_code == 303
    assert telegram.call_count == 2
    without_event = urlsplit(telegram.call_args.kwargs['json']['reply_markup']['inline_keyboard'][0][0]['url'])
    assert without_event.fragment != target.fragment
    telegram.side_effect = None
    page = client.get(route).text
    assert 'Оценок: 3' in page
    assert '<span>Без соревнования</span><strong>4 из 5</strong>' in page
    assert 'Соревнования ещё нет в реестре' in page
    assert f'id="{without_event.fragment}"' in page

    delete_url = route + '/reviews/remove-comment?formula=median'
    delete_fields = {'author_id': account_id, 'event_id': 0}
    edit_url = route + '/reviews/edit-comment?formula=median'
    edit_fields = {'author_id': account_id, 'event_id': first, 'comment': 'Уточнила отзыв'}
    assert 'Удалить комментарий' in page and 'Редактировать комментарий' in page
    assert client.post(edit_url, headers=origin, data=dict(edit_fields, comment='  ')).status_code == 422
    edited = client.post(edit_url, headers=origin, data=edit_fields)
    assert edited.status_code == 303
    assert telegram.call_count == 3
    updated = telegram.call_args.kwargs['json']
    assert updated['text'].endswith('Уточнила отзыв')
    assert updated['reply_markup']['inline_keyboard'][0][0]['url'] == button['url']
    assert client.post(edit_url, headers=origin, data=edit_fields).status_code == 303
    assert telegram.call_count == 3
    page = client.get(edited.headers['location']).text
    assert 'Комментарий обновлён' in page and 'Уточнила отзыв' in page
    assert 'Спасибо! &lt;b&gt;Ровный темп&lt;/b&gt;' not in page
    assert 'Оценок: 3' in page and '4,3 из 5' in page

    account = auth.SignedInAccount(account_id + 1, 'other', None)
    page = client.get(route).text
    assert 'Удалить комментарий' not in page and 'Редактировать комментарий' not in page
    assert client.post(edit_url, headers=origin, data=edit_fields).status_code == 403
    assert client.post(delete_url, headers=origin, data=delete_fields).status_code == 403
    account = None
    assert client.post(delete_url, headers=origin, data=delete_fields).status_code == 401
    account = auth.SignedInAccount(account_id + 1, 'admin', None, is_admin=True)
    page = client.get(route).text
    assert page.count('Удалить комментарий') == 2
    assert 'Редактировать комментарий' not in page
    assert client.post(edit_url, headers=origin, data=edit_fields).status_code == 403
    assert client.post(delete_url, headers={'Origin': 'https://other.example'}, data=delete_fields).status_code == 403
    deleted = client.post(delete_url, headers=origin, data=delete_fields)
    assert deleted.status_code == 303
    assert deleted.headers['location'].endswith('?comment_removed=true#reviews')
    page = client.get(deleted.headers['location']).text
    assert 'Комментарий удалён. Оценка сохранена.' in page
    assert 'Соревнования ещё нет в реестре' not in page
    assert 'Уточнила отзыв' in page
    assert '<span>Без соревнования</span><strong>4 из 5</strong>' in page
    assert 'Оценок: 3' in page
    assert page.count('Удалить комментарий') == 1
    assert f'id="{without_event.fragment}"' in page
    assert telegram.call_count == 3

    account = auth.SignedInAccount(account_id, 'runner', None)
    deleted = client.post(delete_url, headers=origin, data=dict(delete_fields, event_id=first))
    assert deleted.status_code == 303
    page = client.get(deleted.headers['location']).text
    assert 'Уточнила отзыв' not in page
    assert 'Оценок: 3' in page and '4,3 из 5' in page

    with database() as connection:
        new_pacer_id = connection.execute(
            "INSERT INTO pacemakers (first_name, last_name) VALUES ('First', 'Noresults') RETURNING id"
        ).fetchone()[0]
    empty_profile = client.get(f'/pacemakers/{new_pacer_id}').raise_for_status().text
    assert '<option value="0">Без соревнования</option>' in empty_profile
    response = client.post(f'/pacemakers/{new_pacer_id}/reviews', headers=origin, data={'score': 5})
    assert response.status_code == 303
    assert 'Оценок: 1' in client.get(f'/pacemakers/{new_pacer_id}').text


def test_support_submission_notification_and_admin_resolution(database, admin_session, monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock

    from fastapi.testclient import TestClient
    from PIL import Image
    import httpx

    from pacemaker_registry import main, support

    migrate.migrate()
    with database() as connection:
        admin_id, = connection.execute(
            """INSERT INTO accounts (yandex_user_id, yandex_login, is_admin)
               VALUES ('411', 'registry-admin', true) RETURNING id"""
        ).fetchone()

    account = None
    monkeypatch.setattr(auth, 'request_account', lambda request: account)
    monkeypatch.setenv('SUPPORT_TELEGRAM_BOT_TOKEN', '123:fake-test-token')
    monkeypatch.setenv('SUPPORT_TELEGRAM_CHAT_ID', '-100123456')
    monkeypatch.setenv('SUPPORT_TELEGRAM_API_BASE_URL', 'https://pacersreg-test.workers.dev/')
    telegram = Mock(side_effect=[httpx.ConnectTimeout('offline'), httpx.Response(200, json={'ok': True})])
    monkeypatch.setattr(support.httpx, 'post', telegram)

    source = BytesIO()
    Image.new('RGB', (800, 500), '#176f59').save(source, format='PNG')
    files = [('images', (f'example-{i}.png', source.getvalue(), 'image/png')) for i in range(5)]
    origin = {'Origin': 'http://test'}
    data = {'body': 'Пример <script> с новой строкой\nПродолжение', 'contact_kind': 'telegram', 'contact': '@pacer_one'}
    client = TestClient(main.app, base_url='http://test', follow_redirects=False)
    assert 'Поддержка' in client.get('/support').text
    assert client.post('/support', data=data, files=files).status_code == 403
    assert client.post('/support', data=data, files=files + files[:1], headers=origin).status_code == 422
    assert client.post('/support', data=data, files={'images': ('bad.png', b'<svg/>', 'image/png')},
                       headers=origin).status_code == 422
    assert client.post('/support', data=dict(data, contact_kind='email', contact='invalid'), headers=origin).status_code == 422
    created = client.post('/support', data=data, files=files, headers=origin)
    assert created.status_code == 303
    request_id = int(created.headers['location'].split('=')[1])
    assert f'Обращение №{request_id} принято' in client.get(created.headers['location']).text
    with database() as connection:
        assert connection.execute('SELECT telegram_sent_at FROM support_requests').fetchall() == [(None,)]
        assert connection.execute('SELECT count(*) FROM support_images').fetchone() == (5,)
    path = f'/admin/support/{request_id}'
    image_path = path + '/images/5'
    assert client.get(path).status_code == client.get(image_path).status_code == 401
    account = auth.SignedInAccount(999, 'non-admin', None)
    assert client.get('/admin/support').status_code == client.get(path).status_code == client.get(image_path).status_code == 403
    assert client.post(path + '/close', data={'resolution': 'Готово'}, headers=origin).status_code == 403
    account = auth.SignedInAccount(admin_id, 'registry-admin', None, is_admin=True)

    detail = client.get(path)
    assert '@pacer_one' in detail.text and 'Пример &lt;script&gt;' in detail.text
    assert detail.headers['cache-control'] == 'private, no-store'
    attachment = client.get(image_path)
    with Image.open(BytesIO(attachment.content)) as image:
        assert image.format == 'WEBP' and image.size == (800, 500)
    assert attachment.headers['cache-control'] == 'private, no-store'
    assert client.post(path + '/notify', headers=origin).status_code == 303
    assert client.post(path + '/notify', headers=origin).status_code == 303
    assert telegram.call_count == 2
    assert telegram.call_args.args == ('https://pacersreg-test.workers.dev/bot123:fake-test-token/sendMessage',)
    payload = telegram.call_args.kwargs['json']
    assert payload == {'chat_id': '-100123456',
        'text': f"Новое обращение №{request_id}\n\n{data['body']}\n\nФотографий: 5",
        'link_preview_options': {'is_disabled': True},
        'reply_markup': {'inline_keyboard': [[{'text': 'Открыть в реестре', 'url': 'https://pacersreg.ru' + path}]]}}
    assert client.post(path + '/close', data={'resolution': '   '}, headers=origin).status_code == 422
    resolution = 'Исправили отображение.'
    assert client.post(path + '/close', data={'resolution': resolution}, headers=origin).status_code == 303
    assert client.post(path + '/close', data={'resolution': 'Повторное закрытие'}, headers=origin).status_code == 409
    assert resolution in client.get(path).text
    assert 'registry-admin' in client.get(path).text
    assert 'href="/admin/support?status=closed"' in client.get(path).text
    assert 'registry-admin' in client.get('/admin/support?status=closed').text
    assert 'Открытых заявок и обращений нет.' in client.get('/admin/support').text
    with database() as connection:
        assert connection.execute('SELECT closed_by, resolution FROM support_requests').fetchone() == (admin_id, resolution)
    monkeypatch.delenv('SUPPORT_TELEGRAM_BOT_TOKEN')
    no_attachments = client.post('/support', data={
        'body': 'Сообщение без вложений', 'contact_kind': 'email', 'contact': 'runner@example.org',
    }, headers=origin)
    assert no_attachments.status_code == 303
    entry_path = '/admin/support/' + no_attachments.headers['location'].split('=')[1]
    assert f'href="{entry_path}"' in client.get('/admin/support').text
    assert f'href="{entry_path}"' not in client.get('/admin/support?status=closed').text

    monkeypatch.setattr(support, 'PAGE_SIZE', 1)
    with database() as connection:
        connection.execute(
            """INSERT INTO support_requests (body, contact_kind, contact, closed_at, closed_by, closed_by_login, resolution)
               VALUES ('Другое закрытое обращение', 'email', 'other@example.org', now(), %s, 'registry-admin', 'Готово')""",
            (admin_id,),
        )
    closed = client.get('/admin/support?status=closed').text
    assert f'href="{path}"' not in closed
    assert 'href="/admin/support?status=closed&amp;page=2"' in closed
    assert f'href="{path}"' in client.get('/admin/support?status=closed&page=2').text


@pytest.mark.parametrize('admin', [False, True])
def test_draft_requires_distinct_and_current_team(database, monkeypatch, admin):
    from fastapi.testclient import TestClient
    from pacemaker_registry import main, support

    migrate.migrate()
    with database() as connection:
        uid, = connection.execute(
            "INSERT INTO accounts (yandex_user_id, is_admin) VALUES ('author', %s) RETURNING id", (admin,)
        ).fetchone()
    actor = auth.SignedInAccount(uid, 'author', None, is_admin=admin)
    monkeypatch.setattr(auth, 'request_account', lambda _: actor)
    sent = []
    monkeypatch.setattr(support, '_notify', lambda rid, **kwargs: sent.append(rid))
    monkeypatch.setattr(auth, "oauth_settings", lambda: ("test-client", "http://test"))
    client = TestClient(main.app, follow_redirects=False, headers={"origin": "http://test"})
    event = db.save_race_result(sample(), '00:50', actor).event
    url = f'/events/{event.id}'
    settings = url + '/draft'
    payload = dict(asdict(EventRatingConfig()), action='publish' if admin else 'submit',
                   target_time_type='round', organizer='Клуб', city='Пермь', body='Команда', finish_guidance='Ровно')
    if not admin:
        payload.update(SENDER)

    def blocked(message):
        response = client.post(settings, data=payload)
        assert response.status_code == 422 and message in response.text
        assert db.get_event(event.id).is_draft and db.get_latest_moderation(event.id) is None
        assert not sent

    assert 'всю команду' in client.get('/add').text
    assert 'Добавить второго' in client.get(url).text
    assert client.post(settings, data=dict(payload, action='save')).status_code == 303
    blocked('минимум три')
    db.save_race_result(sample(), '00:50', actor, event_id=event.id)
    db.save_race_result(sample(athlete_name='Второй Пейсер'), '00:50', actor, event_id=event.id)
    assert len(db.get_event_results(event)) == 3
    assert 'Добавить третьего' in client.get(url).text
    assert 'data-draft-settings' not in client.get(settings).text
    blocked('минимум три')
    db.save_race_result(sample(athlete_name='Третий Пейсер'), '00:55', actor, event_id=event.id)
    page = client.get(url).text
    assert 'Добавить ещё пейсмейкера' in page and 'Вся команда добавлена' in page
    assert '00:50:00 × <strong>2</strong>' in page
    blocked('Сверьте состав')
    payload['team'] = confirmation(page)
    html = client.get(settings, params={'team': payload['team']}).text
    assert 'data-draft-settings' in html
    assert ('Как с вами связаться?' in html) == (not admin)
    last = db.get_event_results(event)[-1]
    assert db.delete_draft_result(event.id, last.id, actor.id)
    blocked('минимум три')
    db.save_race_result(sample(athlete_name='Четвёртый Пейсер'), '00:55', actor, event_id=event.id)
    blocked('Состав команды изменился')
    assert 'data-draft-settings' not in client.get(settings, params={'team': payload['team']}).text
    payload['team'] = confirmation(client.get(url).text)
    assert client.post(settings, data=payload).status_code == 303
    assert db.get_event(event.id).status == ('available' if admin else 'pending_review')
    assert len(sent) == (0 if admin else 1)


@pytest.mark.parametrize('attach_on_resubmit', [False, True])
def test_event_moderation_workflow(database, admin_session, monkeypatch, attach_on_resubmit):
    from io import BytesIO
    from unittest.mock import Mock

    import httpx
    from fastapi.testclient import TestClient
    from PIL import Image

    from pacemaker_registry import main, support
    from pacemaker_registry.models import EventStatus

    migrate.migrate()
    with database() as connection:
        captain_id, admin_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, yandex_login, is_admin)
               VALUES ('1', 'captain', false), ('2', 'moderator', true) RETURNING id"""
        )]
    captain = auth.SignedInAccount(captain_id, 'captain', None, first_name='Алексей', last_name='Петров')
    admin = auth.SignedInAccount(admin_id, 'moderator', None, is_admin=True)
    actor = captain
    monkeypatch.setattr(auth, 'request_account', lambda request: actor)
    monkeypatch.setenv('SUPPORT_TELEGRAM_BOT_TOKEN', '123:fake-test-token')
    monkeypatch.setenv('SUPPORT_TELEGRAM_CHAT_ID', '-100123456')
    monkeypatch.setenv('SUPPORT_TELEGRAM_API_BASE_URL', 'https://pacersreg-test.workers.dev/')
    telegram = Mock(side_effect=[httpx.ConnectTimeout('offline'), httpx.Response(200, json={'ok': True})])
    monkeypatch.setattr(support.httpx, 'post', telegram)

    result = sample(event_name='Соревнование для проверки')
    saved = db.save_race_result(result, '00:50', captain)
    event_id = saved.event.id
    db.save_race_result(sample(athlete_name='Другой Участник'), '00:51', captain, event_id=event_id)
    team = complete_team(saved.event, captain)
    entry = db.get_event_results(saved.event)[0]
    page = f'/events/{event_id}'
    draft = page + '/draft'
    inbox = '/admin/support'
    finish_guidance = 'От −30 до 0 секунд отлично, от −60 до −30 хорошо.'
    held_on = date.today() - timedelta(days=7)
    payload = {'target_time_type': 'round', 'action': 'submit', **SENDER, 'team': team, 'finish_guidance': finish_guidance,
               'organizer': 'Беговой клуб',
               'held_on': str(held_on), 'city': 'Казань', 'splits_enabled': ['false', 'true'],
               **asdict(EventRatingConfig()), **asdict(PaceRatingConfig())}
    screenshot = BytesIO()
    Image.new('RGB', (800, 500), '#176f59').save(screenshot, format='PNG')
    files = {'images': ('team.png', screenshot.getvalue(), 'image/png')}
    client = TestClient(main.app, follow_redirects=False)

    settings_url = draft + '?team=' + team
    assert 'value="Алексей Петров"' in client.get(settings_url).text
    with database() as connection:
        profile_id, = connection.execute(
            """INSERT INTO pacemakers (last_name, first_name, normalized_first_name, account_id)
               VALUES ('Соколова', 'Катрин', 'Екатерина', %s) RETURNING id""", (captain_id,),
        ).fetchone()
    actor = replace(captain, pacemaker_id=profile_id)
    linked = client.get(settings_url).text
    assert 'value="Екатерина Соколова"' in linked and 'name="contact" type="text" value=""' in linked
    with database() as connection:
        connection.execute(
            """UPDATE pacemakers SET contacts = '[{"type":"vk","value":"https://vk.com/other_contact"},
               {"type":"telegram","value":"https://t.me/first_contact"},
               {"type":"telegram","value":"https://t.me/second_contact"}]' WHERE id = %s""", (profile_id,),
        )
    linked = client.get(settings_url).text
    assert 'value="https://t.me/first_contact"' in linked and 'value="telegram" selected' in linked
    assert 'second_contact' not in linked and 'other_contact' not in linked
    captain = actor
    for fields in (dict(sender_name='  '), dict(sender_name='Алексей'), dict(sender_name='А' * 240 + ' Б'),
                   dict(contact=''), dict(contact='@abc'), dict(contact_kind='email', contact='oops'),
                   dict(contact_kind='other')):
        failed = client.post(draft, data=dict(payload, body='Команда', **fields))
        assert failed.status_code == 422 and '>Команда</textarea>' in failed.text
    assert 'value="Алексей Иванов"' in failed.text
    assert 'first_contact' not in failed.text
    assert db.get_latest_moderation(event_id) is None and not telegram.called
    assert client.post(draft, data=dict(payload, action='publish')).status_code == 403
    no_guidance = client.post(draft, data=dict(payload, body='Список команды', finish_guidance=' \n '))
    assert no_guidance.status_code == 422
    assert 'Опишите установку капитана по финишному времени.' in no_guidance.text
    assert '>Список команды</textarea>' in no_guidance.text
    missing = client.post(draft, data=dict(payload, body=' \n '))
    assert missing.status_code == 422 and 'Добавьте список пейсмейкеров, ссылку или хотя бы один скриншот.' in missing.text
    assert f'>{finish_guidance}</textarea>' in missing.text
    invalid = client.post(draft, data=dict(payload, body='Текст заявки'),
                          files={'images': ('bad.png', b'bad', 'image/png')})
    assert invalid.status_code == 422 and '>Текст заявки</textarea>' in invalid.text
    assert client.post(draft, data=dict(payload, body='я' * (support.MAX_TEXT + 1))).status_code == 422
    assert client.post(draft, data=dict(payload, body='Список команды',
                                       finish_guidance='я' * (support.MAX_TEXT + 1))).status_code == 422
    assert client.post(draft, data=dict(payload, action='save', finish_guidance='', sender_name='', contact='')).status_code == 303
    assert db.get_event(event_id).is_draft and telegram.call_count == 0

    response = client.post(draft, data=dict(payload, sender_name=' Алексей  Иванов ', contact='@runner_test'), files=files)
    assert response.status_code == 303 and response.headers['location'] == page + '?notice=submitted'
    pending = db.get_event(event_id)
    assert pending.status == EventStatus.PENDING_REVIEW
    assert (pending.held_on, pending.city) == (held_on, 'Казань')
    assert 'На модерации' in client.get(page).text
    assert 'runner_test' not in client.get(page).text
    assert result.event_name in client.get('/events?status=pending_review').text
    assert client.post(draft, data=payload, files=files).status_code == 409
    assert client.post(page + '/rating').status_code == 409
    assert client.post(page + '/pace-rating').status_code == 409
    assert client.post(f'/results/{entry.id}/target-time',
                       data={'target_time': '00:49', 'previous_target_time': '00:50'}).status_code == 409
    assert client.post(page + '/preview-result', data={'result_url': result.source_url}).status_code == 409
    with pytest.raises(ValueError, match='после завершения модерации'):
        db.save_race_result(sample(athlete_name='Лишний Результат'), '00:45', captain, event_id=event_id)

    with database() as connection:
        review_id, delivered = connection.execute('SELECT id, telegram_sent_at FROM event_moderation').fetchone()
        assert delivered is None
    review = f'{inbox}/moderation/{review_id}'
    assert client.get(review).status_code == client.get(review + '/images/1').status_code == 403
    assert client.post(review + '/decision', data={'action': 'approve'}).status_code == 403
    actor = None
    assert client.get(page).status_code == client.get(f'/results/{entry.id}').status_code == 404
    assert result.event_name not in client.get('/events').text
    assert db.load_registry(event_id=event_id).result_count == 0

    actor = admin
    assert f'href="{review}"' in client.get(inbox).text
    detail = client.get(review)
    assert detail.headers['cache-control'] == 'private, no-store'
    assert 'Другой Участник' in detail.text and 'captain' in detail.text
    assert 'Алексей Иванов' in detail.text
    assert 'href="https://t.me/runner_test"' in detail.text and 'Написать в Telegram' in detail.text
    assert finish_guidance in detail.text
    assert_moderation_chart(detail.text, db.get_event(event_id).formula)
    attachment = client.get(review + '/images/1')
    assert attachment.headers['cache-control'] == 'private, no-store'
    assert Image.open(BytesIO(attachment.content)).format == 'WEBP'
    assert client.post(review + '/notify').headers['location'].endswith('?delivery=sent')
    assert telegram.call_count == 2
    notification = telegram.call_args.kwargs['json']
    assert notification['text'] == (f'Соревнование на модерации №{review_id}\n\n'
                                    f'Установка по финишу:\n{finish_guidance}\n\nФотографий: 1')
    assert notification['reply_markup']['inline_keyboard'][0][0]['url'] == 'https://pacersreg.ru' + review
    with database() as connection:
        assert connection.execute('SELECT telegram_sent_at IS NOT NULL FROM event_moderation').fetchone() == (True,)

    assert client.post(review + '/decision', data={'action': 'reject'}).status_code == 422
    reason = 'Проверьте список команды.'
    assert client.post(review + '/decision', data={'action': 'reject', 'reason': reason}).status_code == 303
    assert client.post(review + '/decision', data={'action': 'approve'}).status_code == 409
    assert f'href="{review}"' in client.get(inbox + '?status=closed').text
    assert 'moderator' in client.get(review).text
    assert 'href="https://t.me/runner_test"' in client.get(review).text
    assert db.get_event(event_id).is_draft

    actor = captain
    assert reason in client.get(page).text
    restored = client.get(settings_url).text
    assert 'value="Алексей Иванов"' in restored and 'value="https://t.me/runner_test"' in restored
    assert db.get_pacemaker_profile(profile_id, with_results=False).contacts[1]['value'] == 'https://t.me/first_contact'
    telegram.side_effect = None
    telegram.return_value = httpx.Response(200, json={'ok': True})
    body = 'Список команды <текст>\n' + 'я' * (support.MAX_TEXT - len('Список команды <текст>\n'))
    long_guidance = '<финиш>' + 'я' * (support.MAX_TEXT - len('<финиш>'))
    attachments = list(files.items()) * 2 if attach_on_resubmit else None
    payload.update(contact_kind='email', contact='runner+team@example.org')
    assert client.post(draft, data=dict(payload, body=body, finish_guidance=long_guidance), files=attachments).status_code == 303
    with database() as connection:
        new_id, stored_text, stored_guidance = connection.execute(
            'SELECT id, body, finish_guidance FROM event_moderation WHERE decided_at IS NULL AND withdrawn_at IS NULL'
        ).fetchone()
        assert stored_text == body and stored_guidance == long_guidance
    notification = telegram.call_args.kwargs['json']
    image_count = 2 if attach_on_resubmit else 0
    assert notification['text'].startswith(f'Соревнование на модерации №{new_id}\n\nСостав команды:\nСписок команды')
    assert '\n\nУстановка по финишу:\n<финиш>' in notification['text']
    assert notification['text'].endswith(f'…\n\nФотографий: {image_count}')
    assert len(notification['text']) <= 4096
    assert 'example.org' not in str(notification) and 'Алексей Иванов' not in str(notification)
    actor = admin
    new_review = f'{inbox}/moderation/{new_id}'
    detail = client.get(new_review).text
    assert 'href="mailto:runner%2Bteam@example.org"' in detail and 'Написать на почту' in detail
    assert 'runner_test' not in detail and 'runner_test' in client.get(review).text
    assert 'Список команды &lt;текст&gt;' in detail
    assert '&lt;финиш&gt;' in detail
    assert detail.count('alt="Открыть изображение ') == image_count
    assert client.post(new_review + '/decision', data={'action': 'approve', 'team': confirmation(detail)}).status_code == 303
    assert 'href="mailto:runner%2Bteam@example.org"' in client.get(new_review).text
    actor = None
    assert 'Опубликовано' in client.get(page).text
    assert 'Алексей Иванов' not in client.get(page).text and 'example.org' not in client.get(page).text
    assert (db.get_event(event_id).held_on, db.get_event(event_id).city) == (held_on, 'Казань')
    assert db.load_registry(event_id=event_id).result_count == 3


def test_admin_edits_team_and_settings_without_reopening_draft(database, admin_session, monkeypatch):
    from fastapi.testclient import TestClient
    from pacemaker_registry import main
    from pacemaker_registry.models import EventStatus

    migrate.migrate()
    with database() as connection:
        captain_id, admin_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, is_admin) VALUES ('1', false), ('2', true) RETURNING id"""
        )]
    captain = auth.SignedInAccount(captain_id, 'captain', None)
    admin = auth.SignedInAccount(admin_id, 'admin', None, is_admin=True)
    actor = captain
    monkeypatch.setattr(auth, 'request_account', lambda request: actor)
    event = db.save_race_result(sample(), '00:50', captain).event
    _, review_id = db.save_event_draft(
        event.id, captain, 'round', action='submit', **SENDER, confirmed_team=complete_team(event, captain), config=EventRatingConfig(), pace_config=None,
        splits_enabled=False, held_on=date.today(), city='Мышкин', organizer='Организатор',
        body='Вся команда', finish_guidance='Финиш в пределах допуска',
    )
    pending = db.get_event(event.id)
    review = db.get_latest_moderation(event.id)
    page = f'/events/{event.id}'
    inbox = f'/admin/support/moderation/{review_id}'
    manual = f'/add/manual?event_id={event.id}'
    extra = sample(athlete_name='Второй Пейсмейкер', source_url='https://results.runc.run/event/test/result/2/')

    async def load_result(url):
        return extra if url == extra.source_url else replace(extra, distance_km='5')

    monkeypatch.setattr(main, 'load_race_result', load_result)
    client = TestClient(main.app, follow_redirects=False)
    link = {'result_url': extra.source_url}
    form = dict(link, event_id=event.id, target_time='00:50')
    edit = f'?edit_review={review_id}'
    settings = page + '/draft' + edit
    payload = {'action': 'save', 'city': 'Казань', 'organizer': 'Другой клуб', 'target_time_type': 'round',
               'splits_enabled': 'true', **asdict(EventRatingConfig(left_good=-11)), **asdict(PaceRatingConfig())}
    assert 'preview-result' not in client.get(page).text
    assert 'edit_review' not in client.get(page).text
    assert client.get('/add', params=link).status_code == 422
    assert client.post('/results', data=form).status_code == 422
    assert client.get(manual + '&dnf=true').status_code == 404
    assert client.get(page + edit).status_code == client.get(settings).status_code == 403
    assert client.post(settings, data=payload).status_code == 403
    assert client.post('/results' + edit, data=form).status_code == 403
    assert client.get('/add/manual' + edit).status_code == 403
    with pytest.raises(ValueError, match='уже изменена'):
        db.save_race_result(extra, '00:50', replace(captain, is_admin=True), event_id=event.id,
                            review=db.ReviewEdit(review_id, event.id, captain.id))

    actor = admin
    for path in (page, inbox):
        html = client.get(path).text
        assert f'href="{page}{edit}">Редактировать</a>' in html
        assert 'preview-result' not in html and 'Добавить вручную' not in html
        assert 'Удалить результат' not in html and 'Перейти к настройкам' not in html
    before, actions = client.get(inbox).text.split('<footer class="moderation-decision">')
    actions = actions.split('</footer>')[0]
    assert f'href="{page}"' not in before and 'edit_review' not in before
    assert f'href="{page}"' in actions and f'href="{page}{edit}"' in actions
    assert 'value="approve"' in actions and 'value="reject"' in actions
    assert 'name="reason"' in actions and 'required' in actions
    assert client.get('/add', params=link).status_code == 422
    assert client.post('/results', data=form).status_code == 422
    assert client.get(f'/events/{event.id + 1}' + edit).status_code == 409
    editor = client.get(page + edit).text
    assert f'action="{page}/preview-result{edit}"' in editor and manual in editor
    assert f'href="{settings}"' in editor and 'Удалить черновик' not in editor
    assert client.post(page + '/preview-result' + edit, data={'result_url': sample().source_url}).status_code == 422
    preview = client.post(page + '/preview-result' + edit, data=link)
    assert f'action="/results{edit}"' in preview.text
    assert 'Второй Пейсмейкер' in preview.text and f'name="event_id" value="{event.id}"' in preview.text
    added = page + f'?notice=added&edit_review={review_id}#team'
    assert client.post('/results' + edit, data=form).headers['location'] == added
    assert client.post('/results' + edit, data=form).headers['location'] == added.replace('added', 'duplicate')
    assert client.get('/add/manual' + edit).status_code == 200
    manual_form = {'intent': 'save', 'event_id': event.id, 'target_time': '50:00', 'time_source': 'Капитан'}
    for path, fields in [('/add/manual' + edit, dict(athlete_name='Третий Пейсмейкер', chip_time='49:59')),
                         ('/add/manual' + edit + '&dnf=true', dict(athlete_name='Четвёртый Пейсмейкер'))]:
        response = client.post(path, data={**manual_form, **fields})
        assert response.headers['location'] == added
    first, _, _, second, third, fourth = db.get_event_results(pending)
    result = f'/results/{first.id}'
    assert f'href="{result}{edit}"' in client.get(page + edit).text
    assert 'Настройки финиша' in client.get(result + edit).text
    flag = {'previous_target_time': first.target_time, 'target_time': '00:49'}
    assert client.post(result + '/target-time' + edit, data=flag).status_code == 303
    assert db.get_result_details(first.id).result.target_time == '00:49'
    remove = f'{page}/draft/results/{third.id}/delete'
    assert client.post(remove, data={'confirm': 'yes'}).status_code == 409
    assert client.post(remove + edit, data={'confirm': 'yes'}).status_code == 303
    html = client.get(settings).text
    assert 'Сохранить изменения' in html and 'Сохранить черновик' not in html
    assert 'value="publish"' not in html and 'value="submit"' not in html
    assert client.post(settings, data=dict(payload, action='publish')).status_code == 409
    assert client.post(settings, data=dict(payload, organizer='')).status_code == 422
    assert client.post(settings, data=payload).headers['location'] == inbox + '?saved=true'
    updated = db.get_event(event.id)
    assert updated.city == 'Казань' and updated.organizer_name == 'Другой клуб'
    assert updated.splits_enabled and updated.formula.left_good == -11
    reviewed = client.get(inbox).text
    assert_moderation_chart(reviewed, updated.formula)
    assert 'от −11&nbsp;с до 0&nbsp;с' in reviewed
    assert db.get_latest_moderation(event.id) == review
    assert updated.status == pending.status == EventStatus.PENDING_REVIEW
    assert len(db.get_event_results(updated)) == 5
    assert db.load_registry(event_id=event.id).result_count == 0
    stale = client.post(inbox + '/decision', data={'action': 'approve', 'team': confirmation(actions)})
    assert stale.status_code == 409 and 'Состав команды изменился' in stale.text
    latest = confirmation(stale.text)
    assert client.post(inbox + '/decision', data={'action': 'approve', 'team': latest}).status_code == 303
    closed = client.get(inbox).text
    assert f'href="{page}"' in closed
    assert 'edit_review' not in closed and 'moderation-decision' not in closed
    assert client.post('/results' + edit, data=form).status_code == 409
    assert client.post(settings, data=payload).status_code == 409
    assert len(db.get_event_results(db.get_event(event.id))) == 5


def test_captain_can_withdraw_moderation_and_edit_draft(database, admin_session, monkeypatch):
    from fastapi.testclient import TestClient

    from pacemaker_registry import main, moderation, support
    from pacemaker_registry.models import EventStatus

    migrate.migrate()
    with database() as connection:
        captain_id, outsider_id, admin_id = [row[0] for row in connection.execute(
            """INSERT INTO accounts (yandex_user_id, yandex_login, is_admin)
               VALUES ('1', 'captain', false), ('2', 'other', false), ('3', 'moderator', true) RETURNING id"""
        )]
    captain = auth.SignedInAccount(captain_id, 'captain', None)
    outsider = auth.SignedInAccount(outsider_id, 'other', None)
    admin = auth.SignedInAccount(admin_id, 'moderator', None, is_admin=True)
    actor = captain
    monkeypatch.setattr(auth, 'request_account', lambda request: actor)
    monkeypatch.setattr(support, '_telegram_settings', lambda: ('123:fake-token', '-100123', 'https://example.org'))
    sent = []

    def telegram(*args, **kwargs):
        import httpx
        sent.append(kwargs['json'])
        return httpx.Response(200, json={'ok': True})

    monkeypatch.setattr(support.httpx, 'post', telegram)

    event = db.save_race_result(sample(), '00:50', captain).event
    url = f'/events/{event.id}'
    team = complete_team(event, captain)
    settings_url = url + '/draft?team=' + team
    inbox_url = '/admin/support'
    payload = {'target_time_type': 'round', 'action': 'submit', **SENDER, 'team': team, 'body': 'Ссылка на весь состав',
               'organizer': 'Беговой клуб', 'city': 'Пермь',
               'finish_guidance': 'Финишировать за 30 секунд до времени на флаге.',
               **asdict(EventRatingConfig())}
    client = TestClient(main.app, follow_redirects=False)
    settings = client.get(settings_url).text
    assert re.search(r'aria-current="step">\s*<span>\s*<span [^>]+>2</span>\s*Настройки', settings)
    assert re.search(r'draft-step-number" aria-hidden="true">3</span>\s*Модерация', settings)
    assert 'Если в списке не хватает пейсмейкеров, заявку отклонят.' in settings
    assert 'Делитесь только публичной информацией.' in settings
    assert 'Проверка занимает до 24 часов. Соревнование появится в реестре после одобрения заявки.' in settings

    submit = client.post(settings_url, data=payload)
    review = db.get_latest_moderation(event.id)
    review_id = review['id']
    withdraw_url = f'{url}/moderation/{review_id}/withdraw'
    review_url = f'{inbox_url}/moderation/{review_id}'
    page = client.get(submit.headers['location'])
    assert re.search(r'aria-current="step">\s*<span>\s*<span [^>]+>3</span>\s*Модерация', page.text)
    assert 'Отозвать с модерации' in page.text
    assert 'Перейти к настройкам' not in page.text
    assert client.post(settings_url, data=dict(payload, action='save')).status_code == 409
    actor = outsider
    assert client.post(withdraw_url).status_code == 409
    actor = admin
    assert review_url in client.get(inbox_url).text
    assert 'Отозвать с модерации' not in client.get(url).text

    actor = captain
    withdrawn = client.post(withdraw_url)
    assert withdrawn.status_code == 303 and withdrawn.headers['location'] == url + '?notice=withdrawn'
    assert client.post(withdraw_url).status_code == 409
    assert db.get_event(event.id).is_draft
    assert db.get_latest_moderation(event.id)['withdrawn_at'] is not None
    assert 'Вся команда добавлена' in client.get(withdrawn.headers['location']).text
    assert '>Ссылка на весь состав</textarea>' in client.get(settings_url).text
    assert f'>{payload["finish_guidance"]}</textarea>' in client.get(settings_url).text
    assert client.post(settings_url, data=dict(payload, action='save')).status_code == 303

    actor = admin
    assert review_url not in client.get(inbox_url).text
    assert review_url in client.get(inbox_url + '?status=closed').text
    assert 'Заявка отозвана' in client.get(review_url).text
    assert 'Черновик' in client.get(review_url).text
    assert 'Тестовый забег' in client.get('/events?status=draft').text
    assert client.post(review_url + '/decision', data={'action': 'approve'}).status_code == 409
    assert client.post(review_url + '/notify').headers['location'].endswith('?delivery=failed')
    assert len(sent) == 1

    actor = captain
    assert client.post(settings_url, data=payload).status_code == 303
    assert client.post(withdraw_url).status_code == 409
    current = db.get_latest_moderation(event.id)['id']
    assert current != review_id and db.get_event(event.id).status == EventStatus.PENDING_REVIEW
    actor = admin
    assert client.get(f'{url}?edit_review={current}').status_code == 200
    assert client.post(f'{settings_url}&edit_review={review_id}', data=dict(payload, action='save')).status_code == 409
    with pytest.raises(ValueError, match='уже изменена'):
        db.save_race_result(sample(), '00:50', admin, event_id=event.id,
                            review=db.ReviewEdit(review_id, event.id, admin.id))
    with ThreadPoolExecutor(max_workers=2) as pool:
        revoke = pool.submit(moderation._withdraw, event.id, current, captain.id)
        approval = pool.submit(moderation._decide, current, admin.id, True, None, team)
        succeeded = revoke.result()
        assert approval.result() != succeeded
    assert db.get_event(event.id).status == (EventStatus.DRAFT if succeeded else EventStatus.AVAILABLE)


def test_registry_city_filter_and_navigation(database, monkeypatch):
    from decimal import Decimal
    from functools import partial
    from html import unescape

    from fastapi.testclient import TestClient

    from pacemaker_registry import main

    migrate.migrate()
    for name, event, distance in (
        ('Иванов Андрей', 'local', '10'), ('Иванов Андрей', 'other', '21.1'),
        ('Иванов Борис', 'local', '10'), ('Иванов Борис', 'other', '21.1'),
        ('Иванов Виктор', 'local', '10'), ('Иванов Виктор', 'other', '21.1'),
        ('Петров Фёдор', 'local', '10'), ('Иванов Глеб', 'local', '21.1'),
    ):
        assert save_published_result(sample(athlete_name=name, source_event_id=event, distance_km=distance), '00:50')
    for _ in range(2):
        assert save_published_result(sample(athlete_name='Иванов Глеб', source_event_id='local', distance_km='21.1'), '00:50')
    with database() as connection:
        city_id, = connection.execute("SELECT id FROM cities WHERE name = 'Орёл'").fetchone()
        connection.execute("UPDATE pacemakers SET city_id = %s WHERE first_name IN ('Андрей', 'Борис', 'Глеб')",
                           (city_id,))
        connection.execute("""UPDATE pacemakers SET city_id = (SELECT id FROM cities WHERE name = 'Москва')
                              WHERE first_name = 'Виктор'""")
    unfiltered = db.load_registry()
    assert unfiltered.pacemaker_count == 5
    assert (city_id, 'Орёл') in unfiltered.cities
    local_event = db.get_event_for_import(sample(source_event_id='local'))
    filters = dict(city_id=city_id, distance_km=Decimal('10'), min_events=2, search='Иванов')
    selection = db.load_registry(local_event.id, **filters)
    assert {p.full_name for p in selection.pacemakers} == {'Иванов Андрей', 'Иванов Борис'}
    global_ranks = {pacer.id: pacer.rank for pacer in unfiltered.pacemakers}
    filtered_ranks = [pacer.rank for pacer in selection.pacemakers]
    assert filtered_ranks == [global_ranks[pacer.id] for pacer in selection.pacemakers] == [2, 3]
    assert selection.selected_city_id == city_id and selection.result_count == 2
    assert db.load_registry(city_id=2**63 - 1).pacemaker_count == 5
    empty_city = next(i for i, name in unfiltered.cities if name == 'Казань')
    assert db.load_registry(city_id=empty_city).pacemakers == ()

    client = TestClient(main.app)
    pacer = next(p for p in unfiltered.pacemakers if p.full_name == 'Иванов Андрей')
    profile_page = client.get(f'/pacemakers/{pacer.id}')
    assert profile_page.status_code == 200
    city_url = re.search(r'<a href="([^"]+)"><span aria-hidden="true">⌖</span> Орёл</a>', profile_page.text).group(1)
    assert city_url == f'/?city_id={city_id}'
    city_page = client.get(city_url)
    assert city_page.status_code == 200
    assert f'<option value="{city_id}" selected>Орёл</option>' in city_page.text
    assert 'Иванов Борис' in city_page.text and 'Иванов Виктор' not in city_page.text

    monkeypatch.setattr(main, 'load_registry', partial(db.load_registry, page_size=1))
    response = client.get('/', params={'city_id': city_id, 'q': 'Иванов', 'event_id': local_event.id,
                                       'formula': 'median', 'distance_km': '10', 'min_events': 2})
    assert response.status_code == 200
    assert f'<option value="{city_id}" selected>Орёл</option>' in response.text
    assert '<strong class="annual-rank">#2</strong>' in response.text
    next_url = unescape(re.search(r'href="([^"]+)" data-next-page', response.text).group(1))
    for value in (f'city_id={city_id}', 'min_events=2', 'distance_km=10'):
        assert value in next_url
    fragment = client.get(next_url + '&fragment=true')
    assert fragment.status_code == 200
    assert 'Иванов' in fragment.text and 'Виктор' not in fragment.text and 'Глеб' not in fragment.text
    assert f'city_id={city_id}' in fragment.text
    assert '<strong class="annual-rank">#3</strong>' in fragment.text


def test_registry_linked_profiles_filter_and_navigation(database, monkeypatch):
    from functools import partial
    from html import unescape

    from fastapi.testclient import TestClient

    from pacemaker_registry import main

    migrate.migrate()
    for name in ('Иванов Андрей', 'Иванов Борис', 'Иванов Виктор'):
        assert save_published_result(sample(athlete_name=name), '00:50')
    with database() as connection:
        connection.execute("INSERT INTO accounts (yandex_user_id) VALUES ('Андрей'), ('Борис')")
        connection.execute("""UPDATE pacemakers p SET account_id = a.id
                              FROM accounts a WHERE a.yandex_user_id = p.first_name""")
    all_pacers = db.load_registry().pacemakers
    linked_pacers = db.load_registry(linked_only=True).pacemakers
    assert len(all_pacers) == 3
    assert linked_pacers == tuple(p for p in all_pacers if p.full_name != 'Иванов Виктор')
    assert db.load_registry(linked_only=True, search='Виктор').pacemakers == ()

    monkeypatch.setattr(main, 'load_registry', partial(db.load_registry, page_size=1))
    client = TestClient(main.app)
    assert 'name="linked_only" value="true" data-registry-filter checked' not in client.get('/').text
    page = client.get('/', params={'linked_only': 'true', 'q': 'Иванов'})
    assert page.status_code == 200
    assert 'name="linked_only" value="true" data-registry-filter checked' in page.text
    assert 'Фильтры применены' in page.text
    next_url = unescape(re.search(r'href="([^"]+)" data-next-page', page.text).group(1))
    clear_url = unescape(re.search(r'class="registry-search-clear" href="([^"]+)"', page.text).group(1))
    assert 'linked_only=true' in next_url and 'linked_only=true' in clear_url
    fragment = client.get(next_url + '&fragment=true')
    assert fragment.status_code == 200 and linked_pacers[1].full_name in fragment.text
    result_url = unescape(re.search(r'href="(/results/[^"]+)"', fragment.text).group(1))
    assert 'linked_only=true' in result_url
