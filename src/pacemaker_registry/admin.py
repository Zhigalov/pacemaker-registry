"""Administrator pages for permissions and name rules."""
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from psycopg import Error as PsycopgError, IsolationLevel
from psycopg.errors import UniqueViolation

from pacemaker_registry import auth, db
from pacemaker_registry.names import duplicate_groups, name_case, name_key, read_name_rules, refresh_names


def _require_admin(account):
    if not account.is_admin:
        raise HTTPException(403, "Этот раздел доступен только администраторам.")


def _edit_name_rule(action, rule_id, variant, canonical, surname):
    with db.connect_database() as connection:
        connection.execute('LOCK TABLE pacemaker_name_rules IN SHARE ROW EXCLUSIVE MODE')
        if action == 'delete':
            changed = connection.execute('DELETE FROM pacemaker_name_rules WHERE id = %s', (rule_id,))
        elif rule_id is None:
            changed = connection.execute(
                'INSERT INTO pacemaker_name_rules (variant, canonical, surname) VALUES (%s, %s, %s)',
                (variant, canonical, surname),
            )
        else:
            changed = connection.execute(
                'UPDATE pacemaker_name_rules SET variant = %s, canonical = %s, surname = %s WHERE id = %s',
                (variant, canonical, surname, rule_id),
            )
        if not changed.rowcount:
            raise HTTPException(409, 'Правило уже изменилось. Откройте словарь ещё раз.')
        refresh_names(connection, read_name_rules(connection))


def _set_permissions(actor_id, account_id, event_id, make_admin):
    with db.connect_database() as connection:
        # Serialize role changes so two administrators cannot revoke each other concurrently.
        connection.execute("SELECT pg_advisory_xact_lock(528077313)")
        actor = connection.execute("SELECT is_admin FROM accounts WHERE id = %s", (actor_id,)).fetchone()
        if not actor or not actor[0]:
            raise HTTPException(403, "Управление правами доступно только администраторам.")
        if account_id is not None and not connection.execute(
            "SELECT id FROM accounts WHERE id = %s", (account_id,)
        ).fetchone():
            raise HTTPException(404, "Аккаунт не найден.")

        if event_id is not None:
            updated = connection.execute(
                "UPDATE events SET captain_account_id = %s WHERE id = %s RETURNING id",
                (account_id, event_id),
            ).fetchone()
            if updated is None:
                raise HTTPException(404, "Соревнование не найдено.")
        else:
            if not make_admin and not connection.execute(
                "SELECT 1 FROM accounts WHERE is_admin AND id <> %s LIMIT 1", (account_id,)
            ).fetchone():
                raise HTTPException(409, "В реестре должен остаться хотя бы один администратор.")
            connection.execute("UPDATE accounts SET is_admin = %s WHERE id = %s", (make_admin, account_id))


def create_admin_router(templates):
    router = APIRouter(prefix="/admin")

    @router.get("/roles")
    def roles(request: Request, saved: bool = False):
        _require_admin(auth.require_account(request))
        try:
            with db.connect_database() as connection:
                accounts = connection.execute(
                    """SELECT id, yandex_login, is_admin FROM accounts
                       ORDER BY lower(yandex_login) NULLS LAST, id"""
                ).fetchall()
                events = connection.execute(
                    "SELECT id, name, captain_account_id FROM events ORDER BY lower(name), id"
                ).fetchall()
        except (PsycopgError, RuntimeError):
            raise HTTPException(503, "Не удалось загрузить список ролей.") from None
        return templates.TemplateResponse(
            request=request, name="admin_roles.html",
            context={"accounts": accounts, "events": events, "saved": saved},
            headers={"Cache-Control": "private, no-store"},
        )

    @router.post("/roles")
    def save_roles(
        request: Request,
        account_id: Annotated[int, Form(ge=0)],
        event_id: Annotated[int | None, Form(gt=0)] = None,
        make_admin: Annotated[bool | None, Form()] = None,
    ):
        actor = auth.require_write(request)
        _require_admin(actor)
        if event_id is None and (not account_id or make_admin is None):
            raise HTTPException(422, "Выберите аккаунт.")
        try:
            _set_permissions(actor.id, account_id or None, event_id, make_admin)
        except (PsycopgError, RuntimeError):
            raise HTTPException(503, "Не удалось сохранить права. Попробуйте ещё раз.") from None
        return RedirectResponse("/admin/roles?saved=true", status_code=303)

    def names_response(request, *, saved=False, error=None):
        try:
            with db.connect_database() as connection:
                connection.isolation_level = IsolationLevel.REPEATABLE_READ
                rules = connection.execute(
                    'SELECT id, variant, canonical, surname FROM pacemaker_name_rules ORDER BY variant, surname'
                ).fetchall()
                names = connection.execute(
                    f'SELECT p.id, p.last_name, p.first_name, {db.PACEMAKER_NAMES} FROM pacemakers p ORDER BY p.id'
                ).fetchall()
        except (PsycopgError, RuntimeError):
            raise HTTPException(503, 'Не удалось загрузить словарь имён.') from None
        return templates.TemplateResponse(request=request, name='admin_names.html',
            context={'rules': [(rid, name_case(variant), canonical, name_case(surname))
                               for rid, variant, canonical, surname in rules],
                     'duplicates': duplicate_groups(names),
                     'latin_names': [(pid, f'{last} {first}') for pid, _, _, last, first in names
                                     if re.search(r'[A-Za-z]', last + first)],
                     'saved': saved, 'error': error},
            headers={'Cache-Control': 'private, no-store'}, status_code=422 if error else 200)

    @router.get('/names')
    def names_page(request: Request, saved: bool = False):
        _require_admin(auth.require_account(request))
        return names_response(request, saved=saved)

    @router.post('/names')
    def save_name_rule(
        request: Request,
        action: Annotated[Literal['save', 'delete'], Form()],
        rule_id: Annotated[int | None, Form(gt=0, le=2**63 - 1)] = None,
        variant: Annotated[str, Form(max_length=120)] = '',
        canonical: Annotated[str, Form(max_length=120)] = '',
        surname: Annotated[str, Form(max_length=120)] = '',
    ):
        _require_admin(auth.require_write(request))
        variant, canonical, surname = name_key(variant), name_case(canonical), name_key(surname)
        if action == 'save' and not all(re.fullmatch(r"[^\W\d_]+(?:[ '’\-][^\W\d_]+)*", value)
                                        for value in (variant, canonical, surname or variant)):
            return names_response(request, error='Укажите исходное и нормализованное имя буквами.')
        try:
            _edit_name_rule(action, rule_id, variant, canonical, surname)
        except UniqueViolation:
            return names_response(request, error='Правило для такого имени и фамилии уже есть.')
        except (PsycopgError, RuntimeError):
            raise HTTPException(503, 'Не удалось сохранить словарь имён.') from None
        return RedirectResponse('/admin/names?saved=true', status_code=303)

    return router
