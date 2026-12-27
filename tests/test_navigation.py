import pytest
from starlette.requests import Request

from pacemaker_registry.main import templates, asset_url


@pytest.mark.parametrize('path,active', [
    ('/', '/'), ('/results/67', '/'),
    ('/events', '/events'), ('/events/1', '/events'),
    ('/about', '/about'), ('/add', '/add'), ('/results', '/add'),
])
def test_shared_navigation_has_logo_and_one_active_section(path, active):
    request = Request({'type': 'http', 'path': path, 'headers': [], 'scheme': 'https',
                       'server': ('test', 443), 'query_string': b''})
    html = templates.get_template('_navigation.html').render(request=request)
    assert html.count('aria-current="page"') == 1
    assert f'href="{active}" aria-current="page"' in html or (
        active == '/add' and 'href="/add" aria-label="Добавить соревнование" aria-current="page"' in html)
    for logo in ('registry-logo.svg', 'pacers-school-logo.svg'):
        assert f'class="brand-mark" src="{asset_url(logo)}" width="46" height="46"' in html
    assert '>P</span>' not in html
    assert 'aria-label="Главное меню"' in html
    assert '>Пейсмейкеры</a>' in html
    assert '>Соревнования</a>' in html


def test_about_page_has_collapsed_sections_and_worked_examples():
    from fastapi.testclient import TestClient

    from pacemaker_registry.main import app

    response = TestClient(app).get('/about')
    assert response.status_code == 200
    sections = {
        'registry-purpose': 'Назначение реестра',
        'rating-formulas': 'Оценки и рейтинг',
        'achievements': 'Достижения пейсмейкеров',
        'add-event': 'Добавление соревнования',
        'link-profile': 'Вход и привязка профиля',
        'performance-comments': 'Комментарии к выступлениям',
        'tips': 'Чаевые через CloudTips',
        'profile-visibility': 'Видимость профиля в рейтинге',
        'hidden-results': 'Скрытые соревнования и выступления',
        'questions': 'Поддержка',
    }
    assert response.text.count('<details ') == len(sections)
    for section, title in sections.items():
        assert f'<details id="{section}" class="rating-methodology">' in response.text
        assert f'<summary>{title}</summary>' in response.text
        assert f'href="/about#{section}" aria-label="Скопировать ссылку на раздел «{title}»"' in response.text
    assert 'href="/support">Открыть форму обращения' in response.text
    for instruction in ('Скрыть из рейтинга', 'Вернуть в рейтинг',
                        'Имя и результаты пейсмейкера по-прежнему видны на странице соревнования'):
        assert instruction in response.text
    assert 'href="/about" aria-current="page"' in response.text
    for heading in ('По каким правилам строится рейтинг', 'Детали расчёта', 'Количество стартов',
                    'Дистанция и заданный темп', 'Повторные промахи',
                    'Как сход влияет на рейтинг'):
        assert heading in response.text
    for score in ('96,67', '92,42', '72,67'):
        assert f'<strong>{score}</strong>' in response.text
    for explanation in ('6,67 балла', '6,25', 'максимум за год', '100 баллов'):
        assert explanation in response.text
    for rule in ('достаточно попасть в финишные ворота', 'В большинстве соревнований учёт отсечек отключён',
                 'оценка за темп даёт 40% итогового балла за выступление'):
        assert rule in response.text
