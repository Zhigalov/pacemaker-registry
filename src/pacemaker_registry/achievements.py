"""Achievement definitions and resolution of automatic and administrator awards."""

from pacemaker_registry.times import elapsed_seconds, target_seconds

EXACT_FINISH = 'exact_finish'
FINISH_MILESTONES = {f'finishes_{count}': count for count in (5, 10, 20, 50)}
ACHIEVEMENTS = {
    'pshp_graduate': {
        'title': 'Выпускник Первой школы пейсмейкеров',
        'description': 'Выдаётся администратором выпускникам Первой школы пейсмейкеров.',
        'image': 'first-pacers-school.jpg',
    },
    'pshp_mentor': {
        'title': 'Наставник Первой школы пейсмейкеров',
        'description': 'Выдаётся администратором наставникам Первой школы пейсмейкеров.',
        'image': 'achievement-pshp-mentor.svg',
    },
    'competition_captain': {
        'title': 'Капитан соревнований',
        'description': 'Выдаётся администратором пейсмейкерам, которые руководили командой на соревнованиях.',
        'image': 'achievement-competition-captain.svg',
    },
    EXACT_FINISH: {
        'title': 'Секунда в секунду',
        'description': 'Чип-тайм совпал с заданным временем финиша с точностью до секунды. Если задано идеальное время, сравниваем с ним, иначе — со временем на флаге.',
        'image': 'achievement-exact-finish.svg',
        'automatic': True,
    },
    **{
        code: {
            'title': f'{count} финишей',
            'description': f'В реестре опубликованы результаты {count} или более финишей пейсмейкера.',
            'image': f'achievement-finishes-{count}.svg',
            'automatic': True,
        }
        for code, count in FINISH_MILESTONES.items()
    },
}

# Keep the existing JSON array of awarded codes. A minus-prefixed code
# records an administrator's decision to withhold an automatic award.
ACHIEVEMENT_SETTINGS = frozenset(ACHIEVEMENTS) | {
    f'-{code}' for code, achievement in ACHIEVEMENTS.items() if achievement.get('automatic')
}


def resolve_achievements(settings, times):
    finish_count = 0
    exact_finish = False
    for target, chip_time in times:
        try:
            chip = elapsed_seconds(chip_time)
        except ValueError:
            continue
        if chip > 0:
            finish_count += 1
            exact_finish = exact_finish or chip == target_seconds(target)
    earned = {code for code, threshold in FINISH_MILESTONES.items() if finish_count >= threshold}
    if exact_finish:
        earned.add(EXACT_FINISH)
    return tuple(code for code in ACHIEVEMENTS
                 if f'-{code}' not in settings and (code in settings or code in earned))
