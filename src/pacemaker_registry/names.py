"""Names for display and search; source spellings remain available for identity matching."""
import re
import unicodedata
from collections import defaultdict


_GIVEN_NAMES = {
    'aleksandr': 'Александр', 'alexandr': 'Александр', 'alexander': 'Александр',
    'aleksandra': 'Александра', 'alexandra': 'Александра', 'aleksey': 'Алексей',
    'aleksei': 'Алексей', 'alexey': 'Алексей', 'alexei': 'Алексей',
    'anatoly': 'Анатолий', 'andrei': 'Андрей', 'andrey': 'Андрей', 'anna': 'Анна',
    'anton': 'Антон', 'artem': 'Артём', 'artyom': 'Артём', 'boris': 'Борис',
    'denis': 'Денис', 'dmitri': 'Дмитрий', 'dmitrii': 'Дмитрий', 'dmitriy': 'Дмитрий',
    'dmitry': 'Дмитрий', 'ekaterina': 'Екатерина', 'evgenii': 'Евгений',
    'evgeniy': 'Евгений', 'evgeny': 'Евгений', 'evgenia': 'Евгения',
    'grigory': 'Григорий', 'igor': 'Игорь', 'ilya': 'Илья', 'ivan': 'Иван',
    'katrin': 'Катрин', 'kirill': 'Кирилл', 'konstantin': 'Константин',
    'lilia': 'Лилия', 'liliya': 'Лилия', 'maksim': 'Максим', 'maxim': 'Максим',
    'maria': 'Мария', 'mariya': 'Мария', 'mark': 'Марк', 'mikhail': 'Михаил',
    'natalia': 'Наталия', 'nataliya': 'Наталия', 'natalya': 'Наталья',
    'nikolai': 'Николай', 'nikolay': 'Николай', 'oleg': 'Олег', 'olga': 'Ольга',
    'pavel': 'Павел', 'petr': 'Пётр', 'pyotr': 'Пётр', 'radmir': 'Радмир',
    'roman': 'Роман', 'ruslan': 'Руслан', 'sergei': 'Сергей', 'sergey': 'Сергей',
    'stanislav': 'Станислав', 'svetlana': 'Светлана', 'taras': 'Тарас',
    'tatiana': 'Татьяна', 'tatyana': 'Татьяна', 'timur': 'Тимур', 'vadim': 'Вадим',
    'valentin': 'Валентин', 'valentina': 'Валентина', 'valeriy': 'Валерий',
    'vasily': 'Василий', 'viktor': 'Виктор', 'vitaliy': 'Виталий',
    'vladimir': 'Владимир', 'vladislav': 'Владислав', 'yaroslav': 'Ярослав',
    'yulia': 'Юлия', 'yuliya': 'Юлия', 'yuri': 'Юрий', 'yuriy': 'Юрий',
}
_LATIN_SURNAME_ENDINGS = ('ov', 'ova', 'ev', 'eva', 'in', 'ina', 'yn', 'yna',
                         'skiy', 'sky', 'skaya', 'ckiy', 'tskaya', 'enko', 'chenko')
_CYRILLIC_SURNAME_ENDINGS = ('ов', 'ова', 'ев', 'ева', 'ин', 'ина', 'ын', 'ына',
                            'ский', 'ская', 'цкий', 'цкая', 'енко')
_CYRILLIC = re.compile(r'[а-яё]+', re.IGNORECASE)
_LATIN = re.compile(r"[a-z]+(?:[-'][a-z]+)*", re.IGNORECASE)
_ROMANIZATION = dict(zip('abvgdezijklmnoprstufhyc', 'абвгдезийклмнопрстуфхыц', strict=True))
_ROMANIZATION.update({
    'shch': 'щ', 'zh': 'ж', 'kh': 'х', 'ts': 'ц', 'ch': 'ч', 'sh': 'ш',
    'ya': 'я', 'yu': 'ю', 'yo': 'ё', 'ye': 'е', 'ey': 'ей', 'iy': 'ий',
    'sky': 'ский', 'lyi': 'льи', "'": 'ь', '-': '-',
})
_ROMANIZED_LETTER = re.compile('|'.join(map(re.escape, sorted(_ROMANIZATION, key=len, reverse=True))))


def name_key(value: str) -> str:
    return ' '.join(unicodedata.normalize('NFC', value).casefold().replace('ё', 'е').split())


def name_case(value: str) -> str:
    parts = ' '.join(unicodedata.normalize('NFC', value).split())
    return re.sub(r"[^\W\d_]+", lambda m: m[0].capitalize() if m[0].isupper() or m[0].islower() else m[0], parts)


_CYRILLIC_GIVEN_NAMES = {name_key(value) for value in _GIVEN_NAMES.values()}


def _russian_surname(value: str) -> bool:
    parts = value.casefold().split('-')
    return all(
        (_CYRILLIC.fullmatch(part) and part.endswith(_CYRILLIC_SURNAME_ENDINGS))
        or (_LATIN.fullmatch(part) and part.endswith(_LATIN_SURNAME_ENDINGS)
            and not re.search(r'q|w|x|sch(?!h)', part))
        for part in parts
    )


def normalize_name(last_name: str, first_name: str, rules: dict) -> tuple[str, str]:
    last_name, first_name = name_case(last_name), name_case(first_name)
    if (name_key(last_name) in _GIVEN_NAMES or name_key(last_name) in _CYRILLIC_GIVEN_NAMES) and _russian_surname(first_name):
        last_name, first_name = first_name, last_name
    # Require evidence from both parts before converting Latin script.
    first_key = name_key(first_name)
    if _russian_surname(last_name) or _CYRILLIC.fullmatch(last_name):
        first_name = _GIVEN_NAMES.get(first_key, first_name)
        if first_key in _GIVEN_NAMES or first_key in _CYRILLIC_GIVEN_NAMES:
            if _LATIN.fullmatch(last_name):
                last_name = name_case(_ROMANIZED_LETTER.sub(lambda m: _ROMANIZATION[m[0]], last_name.casefold()))
    first_key = name_key(first_name)
    canonical = rules.get((first_key, name_key(last_name)), rules.get((first_key, ''), first_name))
    return last_name, canonical


def read_name_rules(connection) -> dict:
    return {(variant, surname): canonical for variant, surname, canonical in connection.execute(
        'SELECT variant, surname, canonical FROM pacemaker_name_rules'
    )}


def refresh_names(connection, rules: dict) -> None:
    rows = connection.execute('SELECT id, last_name, first_name FROM pacemakers')
    updates = [(*normalize_name(last, first, rules), pid) for pid, last, first in rows]
    with connection.cursor() as cursor:
        cursor.executemany('UPDATE pacemakers SET normalized_last_name = %s, normalized_first_name = %s WHERE id = %s', updates)


def duplicate_groups(rows) -> list:
    """Same name after normalization, including opposite component order."""
    groups = defaultdict(list)
    for pid, source_last, source_first, last, first in rows:
        key = tuple(sorted(name_key(f'{last} {first}').split()))
        groups[key].append((pid, f'{last} {first}', f'{source_last} {source_first}'))
    return [group for group in groups.values() if len(group) > 1]


def matches_name(full_name: str, query: str) -> bool:
    parts = name_key(full_name).split()
    terms = sorted(name_key(query).split(), key=len, reverse=True)
    if len(terms) > len(parts):
        return False

    def match(index, available):
        if index == len(terms):
            return True
        return any(terms[index] in part and match(index + 1, available[:i] + available[i + 1:])
                   for i, part in enumerate(available))

    # Distinct components: «Пётр Петров» must not match «Иван Петров» twice by surname.
    return match(0, parts)
