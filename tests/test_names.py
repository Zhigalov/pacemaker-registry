import pytest
from pacemaker_registry.names import matches_name, normalize_name


@pytest.mark.parametrize('query,name,expected', [
    ('Иван', 'Петров Иван', True), ('ив', 'Иванов Сергей', True),
    ('ИВАН ПЕТРОВ', 'Петров Иван', True), ('Петров Иван', 'Петров Иван', True),
    ('  Иван\t\nПетров ', 'Петров Иван', True), ('петр петров', 'Петров Пётр', True),
    ('Пётр Петров', 'Петров Иван', False), ('петров иван', 'Иванов Пётр', False),
    ('елкин артем', 'Ёлкин Артём', True), ('ЖИГАЛОВ СЕРГЕЙ', 'Жигалов Сергей', True),
    ('ÉLODIE', 'Durand Élodie', True), ('Петров Иван Иванович', 'Петров Иван Иванович', True),
    ('Иванович Петров Иван', 'Петров Иван Иванович', True),
    ('Иван Иван', 'Иванов Иван', True), ('Иван Иван', 'Иванов Сергей', False),
    ('Несуществующий', 'Петров Иван', False), ('%','Петров Иван',False),
    ('_', 'Петров Иван', False), ("' OR 1=1 --", 'Петров Иван', False),
    ('   ', 'Петров Иван', True),
])
def test_matching_uses_distinct_name_parts_and_unicode(query, name, expected):
    assert matches_name(name, query) is expected


@pytest.mark.parametrize('surname,given,expected', [
    ('ИВАНОВА-ПЕТРОВА', 'АННА-МАРИЯ', ('Иванова-Петрова', 'Анна-Мария')),
    ('  ДЕ ЛА КРУЗ  ', '  МАРИЯ   ХОСЕ  ', ('Де Ла Круз', 'Мария Хосе')),
    ('Zhigalov', 'Sergey', ('Жигалов', 'Сергей')),
    ('Sergey', 'Zhigalov', ('Жигалов', 'Сергей')),
    ('KOSMACHEVSKIY', 'Artem', ('Космачевский', 'Артём')),
    ('ПЕТРОВ', 'Evgeny', ('Петров', 'Евгений')),
    ('Durand', 'ÉLODIE', ('Durand', 'Élodie')),
    ('Dolgy', 'Michael', ('Dolgy', 'Michael')),
    ('Gimadiy', 'Ruslan', ('Гимадий', 'Руслан')),
    ('Sharafutdinova', 'Rufina', ('Шарафутдинова', 'Руфина')),
    ('НИКОЛАЕВА', 'КАТРИН', ('Николаева', 'Екатерина')),
    ('Кузнецова', 'Katrin', ('Кузнецова', 'Катрин')),
])
def test_normalized_name_is_conservative_and_respects_scoped_rules(surname, given, expected):
    rules = {('катрин', ''): 'Екатерина', ('катрин', 'кузнецова'): 'Катрин'}
    assert normalize_name(surname, given, rules) == expected
