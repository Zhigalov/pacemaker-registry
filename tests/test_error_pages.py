from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from pacemaker_registry import auth, main


@pytest.mark.parametrize(('method', 'path', 'status', 'heading'), [
    ('GET', '/admin/support', 401, 'Нужно войти в реестр'),
    ('GET', '/missing-page', 404, 'Страница не найдена'),
    ('PUT', '/add', 405, 'Это действие здесь недоступно'),
    ('GET', '/events/invalid-id', 422, 'Проверьте введённые данные'),
])
def test_client_errors_are_readable_pages(monkeypatch, method, path, status, heading):
    monkeypatch.setenv('YANDEX_OAUTH_CLIENT_ID', 'example-client')
    monkeypatch.setattr(auth, 'request_account', lambda request: None)
    with TestClient(main.app) as client:
        response = client.request(method, path, headers={'Accept': 'text/html'})
    assert response.status_code == status
    assert response.headers['content-type'].startswith('text/html')
    assert response.headers['cache-control'] == 'no-store'
    assert f'Ошибка {status}' in response.text and heading in response.text
    assert 'class="button site-account" href="/auth/yandex' in response.text
    assert 'href="/support">Открыть форму обратной связи' in response.text
    if status == 405:
        assert 'GET' in response.headers['allow']


def test_explicit_json_requests_keep_their_error_format():
    with TestClient(main.app) as client:
        headers = {'Accept': 'application/json'}
        missing = client.get('/missing-page', headers=headers)
        invalid = client.get('/events/invalid-id', headers=headers)
    assert missing.status_code == 404 and missing.json() == {'detail': 'Not Found'}
    assert invalid.status_code == 422 and invalid.json()['detail'][0]['loc'] == ['path', 'event_id']
    assert missing.headers['vary'] == invalid.headers['vary'] == 'Accept'


def test_unexpected_import_failure_offers_recovery_without_revealing_details(monkeypatch):
    monkeypatch.setenv('YANDEX_OAUTH_CLIENT_ID', 'example-client')
    detail = 'PRIVATE ERROR DETAILS'
    monkeypatch.setattr(main, 'load_race_result', AsyncMock(side_effect=TypeError(detail)))
    with TestClient(main.app, raise_server_exceptions=False) as client:
        response = client.get('/add', params={'result_url': 'https://example.test/participant'})
    assert response.status_code == 500
    assert response.headers['content-type'].startswith('text/html')
    assert 'Ошибка 500' in response.text
    assert 'href="/auth/yandex">Войти</a>' in response.text
    assert 'href="/add">Вернуться к добавлению результата' in response.text
    assert 'href="/support">Открыть форму обратной связи' in response.text
    assert 'href="/">На главную' in response.text
    assert 'сделайте скриншот' in response.text and 'https://t.me/sergey_zhigalov' in response.text
    assert detail not in response.text and 'Traceback' not in response.text


def test_service_unavailable_has_a_specific_message(monkeypatch):
    def database_unavailable(account, status):
        raise RuntimeError('PRIVATE DATABASE DETAILS')

    monkeypatch.setattr(main, 'list_events', database_unavailable)
    with TestClient(main.app) as client:
        response = client.get('/events')
    assert response.status_code == 503
    assert 'Реестр временно недоступен' in response.text
    assert 'PRIVATE DATABASE DETAILS' not in response.text
