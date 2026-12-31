import os
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb
from psycopg.rows import dict_row

from pacemaker_registry.achievements import resolve_achievements
from pacemaker_registry.imports import TARGET_TIME_TYPE_ROUND, TARGET_TIME_TYPE_SUB_MINUTE, ManualResult, RaceResult, ResultImportError


from pacemaker_registry.rating import (
    SUCCESS_THRESHOLD, EventRatingConfig, PaceRatingConfig, pacemaker_rating, parse_event_rating, parse_pace_rating,
)
from pacemaker_registry.names import matches_name, name_key, normalize_name, read_name_rules
from pacemaker_registry.models import EventStatus, Registry, RegistryEvent, RegistryPacemaker, ResultDetails, ResultStatus, PacemakerProfile, TeamRoster
from pacemaker_registry.performance_stats import performance_statistics, recent_performances
from pacemaker_registry.registry import score_result, _sort_pacemakers
from pacemaker_registry.times import format_distance, normalize_target_time, target_seconds


# Resolve active profiles without following merged aliases in queries.
PUBLIC_PACEMAKER = "p.merged_into_id IS NULL"
RANKED_RESULT = "(rr.time_confirmed OR rr.is_dnf)"
DISPLAY_LAST_NAME = "COALESCE(p.normalized_last_name, p.last_name)"
DISPLAY_FIRST_NAME = "COALESCE(p.normalized_first_name, p.first_name)"
PACEMAKER_NAMES = f"{DISPLAY_LAST_NAME} AS last_name, {DISPLAY_FIRST_NAME} AS first_name"
EVENT_NAME = """e.name || COALESCE(' · ' || replace(trim_scale(e.distance_km)::text, '.', ',') || ' км', '')"""

EVENT_YEAR_CUTOFF = "((CURRENT_TIMESTAMP AT TIME ZONE 'Europe/Moscow')::date - INTERVAL '1 year')::date"


def _event_added_on(alias):
    return f"({alias}.created_at AT TIME ZONE 'Europe/Moscow')::date"


def _recent_event(alias):
    return f"COALESCE({alias}.held_on, {_event_added_on(alias)}) >= {EVENT_YEAR_CUTOFF}"


EVENT_IS_OUTDATED = f"(e.status = 'available' AND NOT ({_recent_event('e')}))"


def _read_rows(connection, query, parameters=()):
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(query, parameters).fetchall()


def _read_results(connection, conditions=(), parameters=(), *, events=None, details=False,
                  include_unpublished=False, include_hidden=False, profile_statistics=False, report_previews=False,
                  order=f"lower({DISPLAY_LAST_NAME}), lower({DISPLAY_FIRST_NAME}), rr.created_at DESC, lower(e.name)"):
    """Load and score the same result fields for every application view."""
    checkpoints = "rr.checkpoints" if details else """CASE WHEN e.splits_enabled THEN COALESCE((
        SELECT jsonb_agg(jsonb_build_object('segment_distance_km', point->'segment_distance_km',
                                           'pace_per_km', point->'pace_per_km'))
        FROM jsonb_array_elements(rr.checkpoints) AS point), '[]'::jsonb) ELSE '[]'::jsonb END"""
    event_fields = "" if events is not None else f""", {EVENT_NAME} AS event_name, e.distance_km AS event_distance,
        e.target_time_type,
        e.rating_config, e.pace_rating_config, e.splits_enabled, e.captain_account_id, e.status, e.hidden_reason,
        e.reports_enabled,
        {EVENT_IS_OUTDATED} AS is_outdated"""
    if details and not profile_statistics and events is None:
        event_fields += ", e.held_on"
    if profile_statistics and events is None:
        event_fields += """, e.held_on, e.city, e.organizer_id,
            (SELECT name FROM organizers WHERE id = e.organizer_id) AS organizer_name"""
    detail_fields = ", rr.pace AS actual_pace, rr.source_url, rr.time_source, p.registry_hidden" if details else ""
    if details or report_previews:
        report_value = "rr.performance_report" if details else """
            left(rr.performance_report, 120) || CASE WHEN char_length(rr.performance_report) > 120 THEN '…' ELSE '' END"""
        detail_fields += f""", CASE WHEN e.reports_enabled AND e.status = 'available' AND rr.status = 'available'
            THEN {report_value} END AS report"""
    query = f"""SELECT rr.id, rr.distance_km, rr.target_time, rr.chip_time, rr.ideal_finish_time,
        rr.status AS result_status, rr.hidden_reason AS result_hidden_reason, rr.is_manual, rr.time_confirmed, rr.is_dnf,
        {checkpoints} AS checkpoints,
        p.id AS pacemaker_id, {PACEMAKER_NAMES}, p.avatar_key, COALESCE(history.total_result_count, 0) AS total_result_count,
        e.id AS event_id {event_fields} {detail_fields}
        FROM race_results rr JOIN events e ON e.id = rr.event_id
        JOIN pacemakers p ON p.id = rr.pacemaker_id
        LEFT JOIN (SELECT r.pacemaker_id, count(*) AS total_result_count FROM race_results r
                   JOIN events visible ON visible.id = r.event_id AND visible.status = 'available'
                   WHERE r.status = 'available' AND (r.time_confirmed OR r.is_dnf)
                   GROUP BY r.pacemaker_id) history ON history.pacemaker_id = p.id"""
    if not include_unpublished:
        conditions = (*conditions, "e.status = 'available'")
    if not include_hidden:
        conditions = (*conditions, "rr.status = 'available'")
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    query += ' ORDER BY ' + order
    events = {} if events is None else events
    rows = _read_rows(connection, query, parameters)
    results = []
    for row in rows:
        event_id = row['event_id']
        if event_id not in events:
            events[event_id] = _event_from_row(dict(row, id=event_id, name=row['event_name'],
                                                  distance_km=row['event_distance']))
        results.append(score_result(
            row['id'], events[event_id], row['distance_km'], row['target_time'], row['chip_time'],
            row.get('actual_pace'), row['checkpoints'], details=details, source_url=row.get('source_url', ''),
            collect_segments=profile_statistics,
            status=ResultStatus(row['result_status']), hidden_reason=row['result_hidden_reason'],
            time_source=row.get('time_source'), is_dnf=row['is_dnf'],
            pacemaker_registry_hidden=row.get('registry_hidden', False),
            report_preview=row.get('report') if report_previews and not details else None,
            report_text=row.get('report') if details else None,
            **{key: row[key] for key in ('pacemaker_id', 'last_name', 'first_name',
                                        'avatar_key', 'total_result_count', 'ideal_finish_time',
                                        'is_manual', 'time_confirmed')},
        ))
    return results


def get_result_details(result_id: int) -> ResultDetails | None:
    with connect_database() as connection:
        results = _read_results(connection, ('rr.id = %s',), (result_id,), details=True,
                                include_unpublished=True, include_hidden=True)
    if not results:
        return None
    result = results[0]
    return ResultDetails(f"{result.last_name} {result.first_name}", result.source_url,
                         result.event, result.details(), result.pacemaker_id, result.pacemaker_registry_hidden,
                         report_text=result.report_text)


def save_performance_report(result_id: int, account_id: int, report: str | None) -> bool | None:
    """Return whether the text changed, or None when publication or access has changed."""
    with connect_database() as connection:
        event = connection.execute(
            """SELECT e.id FROM events e JOIN race_results rr ON rr.event_id = e.id
               WHERE rr.id = %s AND e.status = 'available' AND e.reports_enabled
               FOR SHARE OF e""", (result_id,),
        ).fetchone()
        if event is None:
            return None
        previous = connection.execute(
            """SELECT rr.performance_report FROM race_results rr
               JOIN pacemakers p ON p.id = rr.pacemaker_id
               JOIN accounts a ON a.id = %s
               WHERE rr.id = %s AND rr.status = 'available'
                 AND (p.account_id = a.id OR (%s AND a.is_admin))
               FOR UPDATE OF rr""",
            (account_id, result_id, report is None),
        ).fetchone()
        if previous is None:
            return None
        if previous[0] == report:
            return False
        connection.execute('UPDATE race_results SET performance_report = %s WHERE id = %s', (report, result_id))
        return True


def set_event_reports_enabled(event_id: int, account_id: int, enabled: bool) -> bool:
    with connect_database() as connection:
        return connection.execute(
            """UPDATE events e SET reports_enabled = %s
               WHERE e.id = %s AND e.status IN ('available', 'draft') AND EXISTS (
                   SELECT 1 FROM accounts a WHERE a.id = %s AND (a.is_admin OR e.captain_account_id = a.id)
               ) RETURNING id""",
            (enabled, event_id, account_id),
        ).fetchone() is not None


@dataclass(frozen=True, slots=True)
class ReviewEdit:
    id: int
    event_id: int
    admin_id: int


def _lock_review_edit(connection, review, event_id, account_id):
    """Serialize moderator changes with decisions, withdrawal and resubmission."""
    if review.event_id != event_id or review.admin_id != account_id:
        return False
    return connection.execute(
        """SELECT e.id FROM events e JOIN event_moderation m ON m.event_id = e.id
           JOIN accounts a ON a.id = %s AND a.is_admin
           WHERE e.id = %s AND e.status = 'pending_review' AND m.id = %s
             AND m.decided_at IS NULL AND m.withdrawn_at IS NULL
           FOR UPDATE OF e FOR SHARE OF a""",
        (account_id, event_id, review.id),
    ).fetchone() is not None


def update_result_target_time(result_id: int, target_time: str, previous_target_time: str, *,
                              review: ReviewEdit | None = None,
                              ideal_finish_time: str | None = None,
                              previous_ideal_finish_time: str | None = None) -> bool:
    """Refuse to overwrite concurrently edited finish settings."""
    target_time = normalize_target_time(target_time)
    update_ideal = ideal_finish_time is not None
    ideal_finish_time = normalize_target_time(ideal_finish_time) if ideal_finish_time else None
    with connect_database() as connection:
        # Import, flag edits and submission share the event lock.
        event = connection.execute(
            """SELECT e.status, e.id FROM events e JOIN race_results rr ON rr.event_id = e.id
               WHERE rr.id = %s FOR UPDATE OF e""", (result_id,),
        ).fetchone()
        if event is None:
            return False
        if review:
            if not _lock_review_edit(connection, review, event[1], review.admin_id):
                return False
        elif event[0] not in (EventStatus.AVAILABLE, EventStatus.DRAFT):
            return False
        return connection.execute(
            """UPDATE race_results SET target_time = %s,
                   ideal_finish_time = CASE WHEN %s THEN %s ELSE ideal_finish_time END
               WHERE id = %s AND status = 'available' AND target_time = %s
                 AND (NOT %s OR ideal_finish_time IS NOT DISTINCT FROM %s) RETURNING id""",
            (target_time, update_ideal, ideal_finish_time, result_id, previous_target_time,
             update_ideal, previous_ideal_finish_time),
        ).fetchone() is not None


def connect_database() -> Connection[Any]:
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        return psycopg.connect(database_url, connect_timeout=5)

    settings = {
        "host": os.getenv("DATABASE_HOST"),
        "port": os.getenv("DATABASE_PORT", "6432"),
        "dbname": os.getenv("DATABASE_NAME"),
        "user": os.getenv("DATABASE_USER"),
        "password": os.getenv("DATABASE_PASSWORD"),
        "sslmode": os.getenv("DATABASE_SSLMODE", "disable"),
        "target_session_attrs": "read-write",
        "connect_timeout": 5,
    }
    missing = [
        key for key in ("host", "dbname", "user", "password") if not settings[key]
    ]
    if missing:
        raise RuntimeError(
            "Database connection is not configured: " + ", ".join(missing)
        )
    return psycopg.connect(**settings)


def check_database() -> None:
    """A reachable server without the application's schema is not ready."""
    with connect_database() as connection:
        connection.execute("""SELECT rr.id, rr.ideal_finish_time, rr.status, rr.hidden_reason,
            rr.is_manual, rr.time_confirmed, rr.time_source, rr.is_dnf, rr.performance_report,
            e.rating_config, e.pace_rating_config, e.splits_enabled, e.reports_enabled, p.last_name,
            p.motto, p.avatar_key, p.contacts, p.achievements, p.profile_version, p.profile_updated_at,
            p.login, p.city_id, p.city_source_event_id, p.club_id, p.personal_records, p.donation_url, p.preferred_distances,
            p.account_id, p.normalized_last_name, p.normalized_first_name, p.merged_into_id, p.registry_hidden,
            e.captain_account_id, e.status, e.hidden_reason, e.held_on, e.city, e.distance_km
            FROM race_results AS rr
            JOIN events AS e ON e.id = rr.event_id
            JOIN pacemakers AS p ON p.id = rr.pacemaker_id
            LIMIT 0""")
        connection.execute("""SELECT a.yandex_user_id, a.yandex_login, a.yandex_avatar_id, a.yandex_email,
            a.yandex_last_name, a.yandex_first_name, a.is_admin, s.token_hash, s.expires_at
            FROM account_sessions AS s JOIN accounts AS a ON a.id = s.account_id
            LIMIT 0""")
        connection.execute("SELECT score, comment, legacy_event_id FROM pacemaker_reviews LIMIT 0")
        connection.execute("SELECT r.resolution, i.position FROM support_requests r JOIN support_images i ON i.request_id = r.id LIMIT 0")
        connection.execute("""SELECT m.approved, m.body, m.finish_guidance, m.withdrawn_at, i.position,
                                     m.sender_name, m.contact_kind, m.contact
                              FROM event_moderation m JOIN event_moderation_images i ON i.request_id = m.id LIMIT 0""")
        connection.execute("SELECT variant, surname, canonical FROM pacemaker_name_rules LIMIT 0")
        connection.execute("SELECT admin_account_id, changed_at FROM visibility_changes LIMIT 0")
        connection.execute("SELECT e.organizer_id, o.name FROM events e JOIN organizers o ON o.id = e.organizer_id LIMIT 0")


def get_pacemaker_profile(pacemaker_id: int, *,
                          with_results: bool = True,
                          include_rank: bool = False,
                          include_statistics: bool = False) -> PacemakerProfile | None:
    """Load the full history, using public performances for badges and ranking."""
    with connect_database() as connection:
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        rows = _read_rows(connection,
            f"""SELECT p.id, {PACEMAKER_NAMES}, p.motto AS about, p.avatar_key, p.contacts,
                      p.achievements, p.profile_version AS version, p.login, c.id AS city_id, c.name AS city,
                      bc.name AS club, p.personal_records, p.donation_url, p.preferred_distances,
                      p.account_id IS NOT NULL AS is_linked, p.registry_hidden,
                      EXTRACT(YEAR FROM CURRENT_TIMESTAMP AT TIME ZONE 'Europe/Moscow')::int AS competition_year
               FROM pacemakers p LEFT JOIN cities c ON c.id = p.city_id
               LEFT JOIN running_clubs bc ON bc.id = p.club_id
               WHERE p.id = (SELECT COALESCE(merged_into_id, id) FROM pacemakers WHERE id = %s)
                   AND {PUBLIC_PACEMAKER}""", (pacemaker_id,),
        )
        if not rows:
            return None
        row = rows[0]
        year = row.pop('competition_year')
        pacemaker_id = row['id']
        results = []
        ranked_pacer = None
        if with_results:
            results = _read_results(
                connection, ('p.id = %s',), (pacemaker_id,), order="rr.created_at DESC, rr.id DESC",
                include_unpublished=True, include_hidden=True, profile_statistics=include_statistics, report_previews=True,
            )
        ranked_results = [result for result in results if result.is_public and (result.time_confirmed or result.is_dnf)]
        public_finishes = [result for result in ranked_results if not result.is_dnf]
        recent_results = [result for result in ranked_results if not result.event.is_outdated]
        if include_rank and recent_results and not row['registry_hidden']:
            ranked_pacer = next(pacer for pacer in _load_ranked_pacemakers(connection) if pacer.id == pacemaker_id)
        recent = recent_performances(public_finishes) if include_statistics else []
        event_finishes = connection.execute(
            """SELECT event_id, target_time, chip_time FROM race_results
               WHERE event_id = ANY(%s) AND status = 'available' AND time_confirmed AND NOT is_dnf""",
            (sorted({result.event.id for result in recent}),),
        ).fetchall() if recent else ()
    achievements = tuple(row['achievements'])
    if with_results:
        achievements = resolve_achievements(achievements, (
            (result.ideal_finish_time or result.target_time, result.chip_time) for result in public_finishes
        ))
    return PacemakerProfile(**dict(row, contacts=tuple(row['contacts']), achievements=achievements,
                                   preferred_distances=tuple(row['preferred_distances'])),
                            results=tuple(result.card() for result in results),
                            rating=ranked_pacer.rating if ranked_pacer else None,
                            rank=ranked_pacer.rank if ranked_pacer else None,
                            breakdown=ranked_pacer.breakdown if ranked_pacer else None,
                            statistics=performance_statistics(public_finishes, recent, event_finishes, year)
                                       if include_statistics and public_finishes else None)


def set_pacemaker_registry_hidden(pacemaker_id: int, account_id: int, hidden: bool) -> bool:
    with connect_database() as connection:
        return connection.execute(
            f"""UPDATE pacemakers p SET registry_hidden = %s
                WHERE p.id = %s AND {PUBLIC_PACEMAKER} AND EXISTS (
                    SELECT 1 FROM accounts a WHERE a.id = %s AND (a.is_admin OR p.account_id = a.id)
                ) RETURNING p.id""",
            (hidden, pacemaker_id, account_id),
        ).fetchone() is not None


def _city_options(connection):
    return tuple(connection.execute('SELECT id, name FROM cities ORDER BY name, id').fetchall())


def _event_city_options(connection):
    cities = {name_key(name): name for _, name in _city_options(connection)}
    for city, in connection.execute(
        "SELECT DISTINCT city FROM events WHERE status = 'available' AND city IS NOT NULL ORDER BY city",
    ):
        cities.setdefault(name_key(city), city)
    return sorted(cities.values(), key=str.casefold)


def get_event_city_options():
    with connect_database() as connection:
        return _event_city_options(connection)


def get_event_organizer_options():
    with connect_database() as connection:
        return connection.execute('SELECT id, name FROM organizers ORDER BY lower(name), id').fetchall()


def get_profile_choices() -> dict:
    with connect_database() as connection:
        return {'cities': [name for _, name in _city_options(connection)],
                'clubs': [name for name, in connection.execute('SELECT name FROM running_clubs ORDER BY name')]}


def find_pacemaker_login(login: str) -> int | None:
    with connect_database() as connection:
        row = connection.execute('SELECT id FROM pacemakers WHERE login = %s', (login.lower(),)).fetchone()
    return row[0] if row else None


def _profile_choice(connection, table: str, name: str) -> int | None:
    if not name:
        return None
    # One key for case, ё/е and repeated whitespace. Unique constraint handles concurrent inserts.
    key = name.casefold().replace('ё', 'е')
    return connection.execute(f"""INSERT INTO {table} (name, normalized_name) VALUES (%s, %s)
        ON CONFLICT (normalized_name) DO UPDATE SET normalized_name = EXCLUDED.normalized_name
        RETURNING id""", (name, key)).fetchone()[0]


def _event_city(connection, city):
    city = ' '.join((city or '').split())
    if not city or len(city) > 120 or not city.isprintable():
        raise ValueError("Укажите город соревнования. Название может содержать до 120 символов.")
    # Avoid locking a popular city on every result import.
    row = connection.execute('SELECT id, name FROM cities WHERE normalized_name = %s', (name_key(city),)).fetchone()
    if row:
        return row
    city_id = _profile_choice(connection, 'cities', city)
    return connection.execute('SELECT id, name FROM cities WHERE id = %s', (city_id,)).fetchone()


def save_pacemaker_profile(pacemaker_id: int, version: int, about: str,
                           contacts: list[dict], achievements: list[str], avatar_key: str | None,
                           *, login=None, city='', club='', personal_records=None, donation_url=None,
                           preferred_distances: list[str] | None = None) -> bool:
    with connect_database() as connection:
        # Lock before creating lookup values: stale edits must not leave orphan cities or clubs.
        row = connection.execute('SELECT profile_version FROM pacemakers WHERE id = %s AND merged_into_id IS NULL FOR UPDATE',
                                 (pacemaker_id,)).fetchone()
        if row is None or row[0] != version:
            return False
        city_id = _profile_choice(connection, 'cities', city)
        club_id = _profile_choice(connection, 'running_clubs', club)
        connection.execute(
            """UPDATE pacemakers SET motto = %s, contacts = %s, achievements = %s, avatar_key = %s,
                   login = %s, city_id = %s, city_source_event_id = NULL, club_id = %s, personal_records = %s, donation_url = %s,
                   preferred_distances = COALESCE(%s, preferred_distances),
                   profile_version = profile_version + 1, profile_updated_at = now()
               WHERE id = %s""",
            (about or None, Jsonb(contacts), Jsonb(achievements), avatar_key, login, city_id, club_id,
             Jsonb(personal_records or {}), donation_url, preferred_distances, pacemaker_id))
        return True


REGISTRY_PAGE_SIZE = 25


def _load_ranked_pacemakers(connection, *, events=None, report_previews=False) -> tuple[RegistryPacemaker, ...]:
    grouped = defaultdict(list)
    for result in _read_results(connection, (_recent_event('e'), RANKED_RESULT, 'NOT p.registry_hidden'),
                                events=events, report_previews=report_previews):
        grouped[result.pacemaker_id].append(result)
    # The denominator belongs to the whole annual leaderboard, before filters and pagination.
    max_successful = max((sum(r.rating >= SUCCESS_THRESHOLD for r in results)
                          for results in grouped.values()), default=0)
    pacemakers = []
    for pid, performances in grouped.items():
        breakdown = pacemaker_rating(performances, max_successful=max_successful)
        first = performances[0]
        pacemakers.append(RegistryPacemaker(
            pid, f"{first.last_name} {first.first_name}", first.last_name[0] + first.first_name[0],
            breakdown.total, tuple(performances), first.total_result_count, first.avatar_key,
            breakdown=breakdown,
        ))
    return tuple(replace(pacer, rank=rank) for rank, pacer in enumerate(_sort_pacemakers(pacemakers), 1))


def _registry_achievements(connection, pacemaker_ids):
    if not pacemaker_ids:
        return {}
    rows = connection.execute(
        """SELECT p.id, p.achievements, ARRAY(
               SELECT ARRAY[COALESCE(rr.ideal_finish_time, rr.target_time), rr.chip_time]
               FROM race_results rr JOIN events e ON e.id = rr.event_id
               WHERE rr.pacemaker_id = p.id AND e.status = 'available' AND rr.status = 'available'
                 AND rr.time_confirmed AND NOT rr.is_dnf
           )
           FROM pacemakers p WHERE p.id = ANY(%s)""", (pacemaker_ids,),
    )
    return {pid: resolve_achievements(settings, finishes) for pid, settings, finishes in rows}


def load_registry(
    event_id: int | None = None,
    min_events: int = 1,
    distance_km: Decimal | None = None,
    search: str = "",
    page: int | None = None,
    page_size: int = REGISTRY_PAGE_SIZE,
    *,
    city_id: int | None = None,
    linked_only: bool = False,
) -> Registry:
    with connect_database() as connection:
        # All queries must see the same results and formulas during concurrent saves.
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        event_rows = _read_rows(connection,
            f"""
            SELECT e.id, {EVENT_NAME} AS name, e.distance_km, e.target_time_type,
                   e.rating_config, e.pace_rating_config, e.splits_enabled
            FROM events AS e
            WHERE e.status = 'available' AND {_recent_event('e')} AND EXISTS (
                SELECT 1
                FROM race_results AS rr
                WHERE rr.event_id = e.id AND rr.status = 'available' AND {RANKED_RESULT}
            )
            ORDER BY lower(e.name), e.id
            """
        )
        events = tuple(_event_from_row(row) for row in event_rows)
        events_by_id = {event.id: event for event in events}
        selected_event_id = event_id if event_id in events_by_id else None
        selected_distance = format(distance_km.normalize(), 'f') if distance_km else None
        cities = _city_options(connection)
        selected_city_id = city_id if any(cid == city_id for cid, _ in cities) else None

        matching_pacers = None
        profile_conditions = []
        profile_params = []
        if selected_city_id is not None:
            profile_conditions.append('city_id = %s')
            profile_params.append(selected_city_id)
        if linked_only:
            profile_conditions.append('account_id IS NOT NULL')
        if profile_conditions:
            matching_pacers = {pid for pid, in connection.execute(
                'SELECT id FROM pacemakers WHERE ' + ' AND '.join(profile_conditions), profile_params,
            )}
        search = ' '.join(search.split())
        if search:
            rules = read_name_rules(connection)
            names = connection.execute(
                f'SELECT COALESCE(p.merged_into_id, p.id), p.last_name, p.first_name, {PACEMAKER_NAMES} FROM pacemakers p'
            )
            name_matches = {pid for pid, source_last, source_first, last, first in names
                            if matches_name(f'{source_last} {source_first}', search)
                            or matches_name(f'{last} {first}', search, surname=last, rules=rules)}
            matching_pacers = name_matches if matching_pacers is None else matching_pacers & name_matches
        ranked = _load_ranked_pacemakers(connection, events=events_by_id, report_previews=True)

        distances = tuple(format(distance.normalize(), 'f') for distance in sorted({
            result.distance for pacer in ranked for result in pacer.results
        }))
        pacemakers = []
        matching_event_ids = set()
        result_count = 0
        for pacer in ranked:
            if pacer.performance_count < min_events or (matching_pacers is not None and pacer.id not in matching_pacers):
                continue
            performances = tuple(result for result in pacer.results
                                 if (selected_event_id is None or result.event.id == selected_event_id)
                                 and (not distance_km or result.distance == distance_km))
            if performances:
                pacemakers.append(replace(pacer, results=performances))
                matching_event_ids.update(result.event.id for result in performances)
                result_count += len(performances)
        count = len(pacemakers)
        page_count = max(1, (count + page_size - 1) // page_size)
        if page is not None:
            page = min(max(1, page), page_count)
            pacemakers = pacemakers[(page - 1) * page_size:page * page_size]
        achievements = _registry_achievements(connection, [pacer.id for pacer in pacemakers])
    return Registry(
        pacemakers=tuple(replace(pacer, results=tuple(result.card() for result in pacer.results),
                                 achievements=achievements[pacer.id])
                         for pacer in pacemakers),
        event_count=len(matching_event_ids), result_count=result_count,
        events=events, selected_event_id=selected_event_id, min_events=min_events,
        distances=distances, selected_distance=selected_distance, search=search,
        pacemaker_count=count, page=page or 1, page_count=page_count,
        cities=cities, selected_city_id=selected_city_id,
    )


class EventAccessError(PermissionError):
    def __init__(self, event: RegistryEvent):
        self.event = event


@dataclass(frozen=True, slots=True)
class ResultImport:
    event: RegistryEvent
    created: bool


def check_result_event(result: RaceResult, event: RegistryEvent):
    distance = result.event_distance
    if event.distance_km is not None and distance != event.distance_km:
        hint = ("Откройте карточку нужной дистанции или добавьте её отдельно." if event.is_public
                else "Сначала завершите ввод этой дистанции, затем добавьте другую отдельно.")
        raise ValueError(
            f"У участника дистанция {format_distance(distance)} км, здесь — "
            f"{format_distance(event.distance_km)} км. {hint}"
        )
    match = _matches_event_details(event, result) if isinstance(result, ManualResult) else _matches_manual_event(event, result)
    if result.source_event_id != event.source_event_id and not match:
        raise ValueError("Результат относится к другому соревнованию.")


def _matches_event_details(event, result):
    return (event.held_on is not None and event.held_on == result.held_on
            and event.distance_km == result.event_distance
            and (not event.city or not result.city or name_key(event.city) == name_key(result.city))
            and name_key(event.name.removesuffix(f' · {format_distance(event.distance_km)} км'))
            == name_key(result.event_name))


def _matches_manual_event(event, result):
    return (event.source_event_id.startswith('manual:') and not isinstance(result, ManualResult)
            and _matches_event_details(event, result))


def _manual_match(connection, event_id, normalized_name):
    names = tuple(map(name_key, normalized_name))
    matches = [
        (result_id, chip_time, target_time)
        for result_id, chip_time, target_time, last, first in connection.execute(
            f"""SELECT rr.id, rr.chip_time, rr.target_time, {PACEMAKER_NAMES} FROM race_results rr
                JOIN pacemakers p ON p.id = rr.pacemaker_id
                WHERE rr.event_id = %s AND rr.is_manual AND rr.source_url = ''""", (event_id,),
        ) if (name_key(last), name_key(first)) == names
    ]
    if len(matches) > 1:
        raise ValueError("Для этого пейсмейкера найдено несколько ручных записей.")
    return matches[0] if matches else None


def get_manual_import_match(event, result):
    with connect_database() as connection:
        names = normalize_name(*_split_athlete_name(result.athlete_name), read_name_rules(connection))
        return _manual_match(connection, event.id, names)


def _infer_event_organizer(connection, result):
    siblings = connection.execute(
        """SELECT DISTINCT organizer_id FROM events WHERE source_event_id = %s
           AND organizer_id IS NOT NULL AND status = 'available'""", (result.source_event_id,),
    ).fetchall()
    if len(siblings) == 1:
        return siblings[0][0]
    if result.organizer:
        return _profile_choice(connection, 'organizers', result.organizer)
    if not result.city:
        return None

    # Reuse an organizer only when the city and the full title (apart from the year) agree.
    def series_name(title):
        return name_key(re.sub(r'\b20\d{2}\b', '', title)).rstrip(' -–—')

    name = series_name(result.event_name)
    previous = {
        organizer_id for title, organizer_id in connection.execute(
            """SELECT name, organizer_id FROM events WHERE replace(lower(city), 'ё', 'е') = %s
               AND organizer_id IS NOT NULL AND status = 'available'""", (name_key(result.city),),
        ) if name and series_name(title) == name
    }
    return next(iter(previous)) if len(previous) == 1 else None


def save_race_result(result: RaceResult, target_time: str, account=None, *, event_id=None,
                     complete_manual_id=None, review: ReviewEdit | None = None) -> ResultImport:
    """Create a draft for a web import and serialize writes by competition."""
    target_time = normalize_target_time(target_time)
    last_name, first_name = _split_athlete_name(result.athlete_name)
    checkpoints = [asdict(checkpoint) for checkpoint in result.checkpoints]
    distance = result.event_distance
    target_time_type = _target_time_type_from_target_time(target_time)
    manual = isinstance(result, ManualResult)
    city_id = None

    with connect_database() as connection:
        if review and (not account or not account.is_admin or event_id != review.event_id):
            raise PermissionError("Проверьте доступ к заявке.")
        if manual:
            if not account or not connection.execute(
                'SELECT id FROM accounts WHERE id = %s AND (%s OR is_admin) FOR SHARE',
                (account.id, result.is_dnf),
            ).fetchone():
                raise PermissionError("Ручные результаты может сохранить только администратор.")
        connection.execute('LOCK TABLE pacemaker_name_rules IN SHARE MODE')
        # Serialize imports from the same competition, including existing drafts.
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 32))", (result.source_event_id,))
        if event_id is None:
            event = _find_import_event(connection, result, account, lock=True)
            if event is None:
                city = result.city
                if city:
                    city_id, city = _event_city(connection, city)
                organizer_id = _infer_event_organizer(connection, result)
                event_id, = connection.execute(
                    """INSERT INTO events (source_event_id, name, distance_km, target_time_type,
                                           captain_account_id, status, held_on, city, organizer_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (result.source_event_id, result.event_name, distance, target_time_type,
                     account.id if account else None, EventStatus.DRAFT if account else EventStatus.AVAILABLE,
                     result.held_on, city, organizer_id),
                ).fetchone()
                event = _get_event(connection, event_id)
        else:
            event = _get_event(connection, event_id, lock=True)
        if event is None:
            raise ValueError("Соревнование не найдено.")
        if account is not None and not account.can_edit_event(event):
            raise EventAccessError(event)
        check_result_event(result, event)
        if review:
            if not _lock_review_edit(connection, review, event.id, account.id):
                raise ValueError("Заявка уже изменена. Обновите страницу.")
        elif event.status == EventStatus.PENDING_REVIEW:
            raise ValueError("Состав команды можно изменить после завершения модерации.")
        if event.status == EventStatus.HIDDEN:
            raise ValueError("Восстановите соревнование перед добавлением результатов.")
        if event.distance_km is None:
            connection.execute("UPDATE events SET distance_km = %s WHERE id = %s", (distance, event.id))
            event = _get_event(connection, event.id)

        normalized = normalize_name(last_name, first_name, read_name_rules(connection))
        if not manual:
            match = _manual_match(connection, event.id, normalized)
            if match or complete_manual_id is not None:
                # Captains can corroborate their manual DNF with a protocol result.
                if match is not None and match[1] is not None:
                    if not account or not connection.execute(
                        'SELECT id FROM accounts WHERE id = %s AND is_admin FOR SHARE', (account.id,),
                    ).fetchone():
                        raise PermissionError("Дополнить ручной финиш из протокола может только администратор.")
                if match is None and connection.execute(
                    """SELECT 1 FROM race_results WHERE id = %s AND event_id = %s AND source_participant_id = %s""",
                    (complete_manual_id, event.id, result.source_participant_id),
                ).fetchone():
                    return ResultImport(event, False)
                if not match or complete_manual_id != match[0]:
                    raise ValueError("Найдена ручная запись. Откройте предпросмотр, чтобы дополнить её из протокола.")
                if connection.execute(
                    'SELECT 1 FROM race_results WHERE source_participant_id = %s', (result.source_participant_id,),
                ).fetchone():
                    raise ValueError("Этот результат уже добавлен из протокола.")
                connection.execute(
                    """UPDATE race_results SET source_participant_id = %s, source_url = %s,
                           checkpoints = CASE WHEN %s OR chip_time IS DISTINCT FROM %s THEN %s ELSE checkpoints END,
                           chip_time = %s, pace = %s, time_confirmed = true, is_dnf = %s WHERE id = %s""",
                    (result.source_participant_id, result.source_url, bool(checkpoints), result.chip_time,
                     Jsonb(checkpoints), result.chip_time, result.pace, result.is_dnf, match[0]),
                )
                return ResultImport(_attach_import_source(connection, event, result), True)
        pacemaker_id = result.pacemaker_id if manual else None
        if pacemaker_id is not None:
            row = connection.execute(
                'SELECT COALESCE(merged_into_id, id) FROM pacemakers WHERE id = %s FOR SHARE', (pacemaker_id,),
            ).fetchone()
            if row is None:
                raise ValueError("Пейсмейкер не найден. Выберите профиль заново.")
            pacemaker_id = row[0]
        else:
            if event.city and city_id is None:
                city_id, _ = _event_city(connection, event.city)
            pacemaker_id = connection.execute(
                """INSERT INTO pacemakers (last_name, first_name, normalized_last_name, normalized_first_name,
                                           city_id, city_source_event_id)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT ((lower(btrim(last_name))), (lower(btrim(first_name))))
                   DO UPDATE SET normalized_last_name = COALESCE(pacemakers.normalized_last_name, EXCLUDED.normalized_last_name),
                                 normalized_first_name = COALESCE(pacemakers.normalized_first_name, EXCLUDED.normalized_first_name)
                   RETURNING COALESCE(merged_into_id, id)""",
                (last_name, first_name, *normalized, city_id, event.id if event.is_draft or review else None),
            ).fetchone()[0]
        if manual and connection.execute(
            'SELECT 1 FROM race_results WHERE event_id = %s AND pacemaker_id = %s', (event.id, pacemaker_id),
        ).fetchone():
            return ResultImport(event, False)
        inserted = connection.execute(
            """INSERT INTO race_results (pacemaker_id, event_id, source_participant_id, source_url,
                      distance_km, chip_time, pace, target_time, checkpoints, is_manual, time_source, time_confirmed, is_dnf)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (source_participant_id) DO NOTHING RETURNING id""",
            (pacemaker_id, event.id, result.source_participant_id, result.source_url, distance,
             result.chip_time, result.pace, target_time, Jsonb(checkpoints),
             manual, result.time_source if manual else None, result.time_confirmed if manual else True, result.is_dnf),
        ).fetchone()
        if not inserted:
            duplicate_event_id = connection.execute(
                "SELECT event_id FROM race_results WHERE source_participant_id = %s",
                (result.source_participant_id,),
            ).fetchone()[0]
            connection.rollback()
            if duplicate_event_id != event.id:
                raise ValueError("Этот результат уже добавлен к другому соревнованию.")
        elif not manual:
            event = _attach_import_source(connection, event, result)
        return ResultImport(event, inserted is not None)


def _attach_import_source(connection, event, result):
    if _matches_manual_event(event, result):
        connection.execute('UPDATE events SET source_event_id = %s WHERE id = %s', (result.source_event_id, event.id))
        return replace(event, source_event_id=result.source_event_id)
    return event


def _target_time_type_from_target_time(target_time: str) -> str | None:
    minutes, seconds = divmod(target_seconds(target_time), 60)
    if seconds:
        return None
    if minutes % 5 == 4:
        return TARGET_TIME_TYPE_SUB_MINUTE
    return TARGET_TIME_TYPE_ROUND


def _split_athlete_name(full_name: str) -> tuple[str, str]:
    parts = full_name.split(maxsplit=1)
    if len(parts) != 2:
        raise ResultImportError("Не удалось разделить фамилию и имя участника.")
    return parts[0], parts[1]


def _event_from_row(row: dict) -> RegistryEvent:
    return RegistryEvent(
        id=row['id'], name=row['name'], target_time_type=row['target_time_type'],
        rating_config=parse_event_rating(row['rating_config']) if row['rating_config'] is not None else None,
        pace_rating_config=parse_pace_rating(row['pace_rating_config']) if row['pace_rating_config'] is not None else None,
        captain_account_id=row.get('captain_account_id'), splits_enabled=row['splits_enabled'],
        status=EventStatus(row.get('status', EventStatus.AVAILABLE)), source_event_id=row.get('source_event_id', ''),
        held_on=row.get('held_on'), added_on=row.get('added_on'), city=row.get('city'),
        is_outdated=row.get('is_outdated', False),
        distance_km=row.get('distance_km'), hidden_reason=row.get('hidden_reason'),
        organizer_id=row.get('organizer_id'), organizer_name=row.get('organizer_name'),
        reports_enabled=row.get('reports_enabled', True),
    )


EVENT_FIELDS = f"""e.id, {EVENT_NAME} AS name, e.distance_km, e.target_time_type, e.rating_config, e.pace_rating_config,
                  e.splits_enabled, e.reports_enabled, e.captain_account_id, e.status, e.hidden_reason, e.source_event_id, e.held_on, e.city,
                  e.organizer_id, (SELECT o.name FROM organizers o WHERE o.id = e.organizer_id) AS organizer_name,
                  {_event_added_on('e')} AS added_on, {EVENT_IS_OUTDATED} AS is_outdated"""


def _get_event(connection, event_id, *, lock=False):
    rows = _read_rows(connection,
        f"SELECT {EVENT_FIELDS} FROM events e WHERE e.id = %s" + (" FOR UPDATE" if lock else ""), (event_id,),
    )
    return _event_from_row(rows[0]) if rows else None


def get_event(event_id: int) -> RegistryEvent | None:
    with connect_database() as connection:
        return _get_event(connection, event_id)


def set_visibility(subject, subject_id, admin_id, *, hide, reason=None) -> bool:
    """Make an audited status transition without changing the underlying results."""
    table, audit_column = {
        'event': ('events', 'event_id'),
        'result': ('race_results', 'result_id'),
    }[subject]
    with connect_database() as connection:
        if subject == 'result':
            # Serialize against event visibility and moderation changes.
            event = connection.execute(
                """SELECT e.status FROM events e JOIN race_results rr ON rr.event_id = e.id
                   WHERE rr.id = %s FOR UPDATE OF e""", (subject_id,),
            ).fetchone()
            if not event or event[0] not in (EventStatus.AVAILABLE, EventStatus.HIDDEN):
                return False
        previous, status = ('available', 'hidden') if hide else ('hidden', 'available')
        changed = connection.execute(
            f"""UPDATE {table} SET status = %s, hidden_reason = %s
                WHERE id = %s AND status = %s
                  AND EXISTS (SELECT 1 FROM accounts WHERE id = %s AND is_admin FOR SHARE)
                RETURNING id""", (status, reason if hide else None, subject_id, previous, admin_id),
        ).fetchone()
        if not changed:
            return False
        connection.execute(
            f"""INSERT INTO visibility_changes ({audit_column}, admin_account_id, hidden_reason)
                VALUES (%s, %s, %s)""", (subject_id, admin_id, reason if hide else None),
        )
        return True


def _find_import_event(connection, result, account, *, lock=False):
    rows = _read_rows(connection,
        f"""SELECT {EVENT_FIELDS} FROM events e WHERE e.source_event_id = %s
            AND (e.distance_km = %s OR e.distance_km IS NULL)
            ORDER BY e.distance_km NULLS LAST LIMIT 1""" + (" FOR UPDATE" if lock else ""),
        (result.source_event_id, result.event_distance),
    )
    if rows:
        return _event_from_row(rows[0])
    if result.held_on:
        manual = isinstance(result, ManualResult)
        linkable = "" if manual else "AND e.source_event_id LIKE 'manual:%%'"
        same_day_events = _read_rows(connection,
            f"""SELECT {EVENT_FIELDS} FROM events e WHERE e.held_on = %s AND e.distance_km = %s
                {linkable} ORDER BY e.id""" + (" FOR UPDATE" if lock else ""),
            (result.held_on, result.event_distance),
        )
        matches = [event for row in same_day_events if _matches_event_details(event := _event_from_row(row), result)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError("Найдено несколько соревнований с тем же названием и датой.")
    if account is not None:
        draft = connection.execute(
            """SELECT distance_km FROM events WHERE source_event_id = %s AND captain_account_id = %s
               AND status = 'draft' AND distance_km IS NOT NULL ORDER BY id LIMIT 1""",
            (result.source_event_id, account.id),
        ).fetchone()
        if draft:
            raise ValueError(
                f"Сначала завершите черновик на {format_distance(draft[0])} км, "
                "затем добавьте другую дистанцию отдельно."
            )
    return None


def get_event_for_import(result: RaceResult, account=None) -> RegistryEvent | None:
    with connect_database() as connection:
        return _find_import_event(connection, result, account)


def manual_result_choices(account, review: ReviewEdit | None = None):
    with connect_database() as connection:
        pacemakers = connection.execute(
            f"""SELECT p.id, {PACEMAKER_NAMES} FROM pacemakers p WHERE {PUBLIC_PACEMAKER}
                AND (%s OR NOT p.registry_hidden OR p.account_id = %s
                     OR EXISTS (SELECT 1 FROM race_results rr JOIN events e ON e.id = rr.event_id
                                 WHERE rr.pacemaker_id = p.id AND e.captain_account_id = %s))
                ORDER BY lower({DISPLAY_LAST_NAME}), lower({DISPLAY_FIRST_NAME}), p.id""",
            (account.is_admin, account.id, account.id),
        ).fetchall()
        if review:
            event = _get_event(connection, review.event_id)
            if not (account.is_admin and account.id == review.admin_id and event
                    and event.status == EventStatus.PENDING_REVIEW):
                return pacemakers, (), _event_city_options(connection)
            return pacemakers, (event,), _event_city_options(connection)
        events = tuple(_event_from_row(row) for row in _read_rows(connection,
            f"""SELECT {EVENT_FIELDS} FROM events e WHERE e.status IN ('available', 'draft')
                AND (%s OR captain_account_id = %s)
                ORDER BY COALESCE(e.held_on, e.created_at::date) DESC, lower(e.name), e.id""",
            (account.is_admin, account.id),
        ))
        return pacemakers, events, _event_city_options(connection)


def get_sibling_distances(event: RegistryEvent, account=None):
    with connect_database() as connection:
        return connection.execute(
            """SELECT id, distance_km FROM events
               WHERE source_event_id = %s AND id <> %s AND distance_km IS NOT NULL
                 AND (status = 'available'
                      OR (status IN ('draft', 'pending_review') AND (%s OR captain_account_id = %s)))
               ORDER BY distance_km""",
            (event.source_event_id, event.id, bool(account and account.is_admin), account.id if account else None),
        ).fetchall()


def get_event_results(event: RegistryEvent, *, include_hidden=False):
    with connect_database() as connection:
        return _read_event_results(connection, event, include_hidden=include_hidden)


def _read_event_results(connection, event: RegistryEvent, *, include_hidden=False):
    return _read_results(connection, ("e.id = %s",), (event.id,),
                         events={event.id: event}, include_unpublished=True, include_hidden=include_hidden,
                         order="rr.created_at ASC, rr.id ASC")


def list_events(account=None, status=None) -> tuple[RegistryEvent, ...]:
    visibility = ["e.status = 'available'"]
    parameters = ()
    if account is not None:
        visibility.append("(e.status IN ('draft', 'pending_review') AND (%s OR e.captain_account_id = %s))")
        parameters = (account.is_admin, account.id)
    conditions = ['(' + ' OR '.join(visibility) + ')']
    if status == 'current':
        conditions.append(f"NOT {EVENT_IS_OUTDATED}")
    elif status == 'outdated':
        conditions.append(EVENT_IS_OUTDATED)
    elif status is not None:
        conditions.append('e.status = %s')
        parameters += (status,)
    with connect_database() as connection:
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        event_rows = _read_rows(connection,
            f"SELECT {EVENT_FIELDS} FROM events e WHERE " + ' AND '.join(conditions) + " ORDER BY lower(e.name), e.id",
            parameters,
        )
        events = {row['id']: _event_from_row(row) for row in event_rows}
        results = _read_results(connection, ('e.id = ANY(%s)',), (list(events),), events=events,
                                include_unpublished=True) if events else []

    grouped = defaultdict(list)
    for result in results:
        grouped[result.event.id].append(result)
    teams = []
    for event in events.values():
        performances = grouped[event.id]
        scores = [result.rating for result in performances if result.time_confirmed or result.is_dnf]
        teams.append(replace(
            event,
            result_count=len(performances),
            team_rating=sum(scores) / len(scores) if event.is_public and scores else None,
            participant_count=len({result.pacemaker_id for result in performances}),
        ))
    return tuple(teams)


def _event_organizer_name(value):
    name = ' '.join((value or '').split())
    if not name or len(name) > 120 or '\x00' in name:
        raise ValueError("Укажите организатора соревнования. Название может содержать до 120 символов.")
    return name


def _set_event_organizer(connection, event_id, organizer):
    organizer_id = _profile_choice(connection, 'organizers', organizer)
    connection.execute('UPDATE events SET organizer_id = %s WHERE id = %s', (organizer_id, event_id))


def save_event_organizer(event_id: int, admin_id: int, organizer: str) -> bool:
    organizer = _event_organizer_name(organizer)
    with connect_database() as connection:
        event = connection.execute(
            """SELECT e.id FROM events e WHERE e.id = %s AND e.status = 'available'
               AND EXISTS (SELECT 1 FROM accounts WHERE id = %s AND is_admin FOR SHARE)
               FOR UPDATE OF e""", (event_id, admin_id),
        ).fetchone()
        if not event:
            return False
        _set_event_organizer(connection, event_id, organizer)
        return True


def validate_locked_team(connection, event_id, confirmed_team):
    # Imports and removals also lock the event. Read the roster only after acquiring that lock.
    rows = connection.execute(
        'SELECT id, pacemaker_id FROM race_results WHERE event_id = %s', (event_id,),
    ).fetchall()
    TeamRoster.from_rows(rows).validate(confirmed_team)


def save_event_draft(event_id, account, target_time_type, *, action, config, pace_config, splits_enabled,
                     confirmed_team=None,
                     held_on, city, organizer, body='', finish_guidance='', images=(), review: ReviewEdit | None = None,
                     sender_name=None, contact_kind=None, contact=None):
    if action == 'submit' and not (sender_name and contact_kind and contact):
        raise ValueError('Укажите имя, фамилию и контакт для связи.')
    organizer = _event_organizer_name(organizer)
    status = {'save': EventStatus.DRAFT, 'publish': EventStatus.AVAILABLE,
              'submit': EventStatus.PENDING_REVIEW}[action]
    with connect_database() as connection:
        if review:
            if action != 'save' or not account.is_admin or not _lock_review_edit(connection, review, event_id, account.id):
                return False, None
            status = EventStatus.PENDING_REVIEW
        updated = connection.execute(
            """UPDATE events e SET target_time_type = %s, status = %s,
                      rating_config = %s, pace_rating_config = COALESCE(%s, pace_rating_config), splits_enabled = %s,
                      held_on = %s, city = %s
               FROM accounts a
               WHERE e.id = %s AND e.status = %s AND a.id = %s
               AND (a.is_admin OR (e.captain_account_id = a.id AND %s <> 'publish'))
               RETURNING COALESCE(NULLIF(a.yandex_login, ''), 'Аккаунт №' || a.id::text)""",
            (target_time_type, status,
             Jsonb(asdict(config)) if config is not None else None,
             Jsonb(asdict(pace_config)) if pace_config is not None else None, splits_enabled,
             held_on, city, event_id, EventStatus.PENDING_REVIEW if review else EventStatus.DRAFT, account.id, action),
        ).fetchone()
        if not updated:
            return False, None
        if action in ('submit', 'publish'):
            validate_locked_team(connection, event_id, confirmed_team)
        _set_event_organizer(connection, event_id, organizer)
        city_id, canonical_city = _event_city(connection, city)
        if canonical_city != city:
            connection.execute('UPDATE events SET city = %s WHERE id = %s', (canonical_city, event_id))
        connection.execute(
            """UPDATE pacemakers p SET city_id = %s, profile_version = profile_version + 1
               WHERE p.city_source_event_id = %s AND p.city_id IS DISTINCT FROM %s
                 AND EXISTS (SELECT 1 FROM race_results r WHERE r.event_id = %s AND r.pacemaker_id = p.id)""",
            (city_id, event_id, city_id, event_id),
        )
        if action != 'submit':
            return True, None
        request_id, = connection.execute(
            """INSERT INTO event_moderation (event_id, submitted_by, submitted_by_login, body, finish_guidance,
                                             sender_name, contact_kind, contact)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (event_id, account.id, updated[0], body, finish_guidance, sender_name, contact_kind, contact),
        ).fetchone()
        with connection.cursor() as cursor:
            cursor.executemany(
                'INSERT INTO event_moderation_images (request_id, position, image) VALUES (%s, %s, %s)',
                [(request_id, i, image) for i, image in enumerate(images, 1)],
            )
        return True, request_id


def _lock_editable_draft(connection, event_id, account_id):
    actor = connection.execute(
        'SELECT is_admin FROM accounts WHERE id = %s FOR SHARE', (account_id,),
    ).fetchone()
    if actor is None:
        return False
    return connection.execute(
        """SELECT id FROM events WHERE id = %s AND status = 'draft'
           AND (%s OR captain_account_id = %s) FOR UPDATE""", (event_id, actor[0], account_id),
    ).fetchone() is not None


def delete_event_draft(event_id, account_id):
    """Lock the draft before deleting its results and any closed moderation requests."""
    with connect_database() as connection:
        if not _lock_editable_draft(connection, event_id, account_id):
            return False
        connection.execute('DELETE FROM event_moderation WHERE event_id = %s', (event_id,))
        connection.execute('DELETE FROM race_results WHERE event_id = %s', (event_id,))
        connection.execute('DELETE FROM events WHERE id = %s', (event_id,))
        return True


def delete_draft_result(event_id, result_id, account_id, *, review: ReviewEdit | None = None):
    with connect_database() as connection:
        if review:
            if not _lock_review_edit(connection, review, event_id, account_id):
                return False
            if not connection.execute(
                'SELECT 1 FROM race_results WHERE event_id = %s AND id <> %s LIMIT 1', (event_id, result_id),
            ).fetchone():
                return False
        elif not _lock_editable_draft(connection, event_id, account_id):
            return False
        return connection.execute(
            'DELETE FROM race_results WHERE event_id = %s AND id = %s RETURNING id', (event_id, result_id),
        ).fetchone() is not None


def get_latest_moderation(event_id):
    with connect_database() as connection:
        rows = _read_rows(connection,
            """SELECT id, approved, reason, decided_at, withdrawn_at, body, finish_guidance,
                      submitted_by, sender_name, contact_kind, contact FROM event_moderation
               WHERE event_id = %s ORDER BY id DESC LIMIT 1""",
            (event_id,),
        )
    return rows[0] if rows else None


def save_event_rating(event_id: int, config: EventRatingConfig) -> bool:
    with connect_database() as connection:
        row = connection.execute(
            "UPDATE events SET rating_config = %s WHERE id = %s RETURNING id",
            (Jsonb(asdict(config)), event_id),
        ).fetchone()
    return row is not None


def save_event_pace_rating(event_id: int, config: PaceRatingConfig | None, *,
                           splits_enabled: bool | None = None) -> bool:
    with connect_database() as connection:
        row = connection.execute(
            """UPDATE events SET pace_rating_config = COALESCE(%s, pace_rating_config),
                                  splits_enabled = COALESCE(%s, splits_enabled)
               WHERE id = %s RETURNING id""",
            (Jsonb(asdict(config)) if config is not None else None, splits_enabled, event_id),
        ).fetchone()
    return row is not None
