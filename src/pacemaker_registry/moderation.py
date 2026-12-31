"""Administrator review of submitted competitions."""
from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from psycopg import Error as PsycopgError, IsolationLevel

from pacemaker_registry import auth, db, support
from pacemaker_registry.models import EventStatus, TeamRoster

URL = '/admin/support/moderation'


def review_editor(request: Request, edit_review: Annotated[int | None, Query(gt=0, lt=2**63)] = None):
    if edit_review is None:
        return None
    account = auth.require_account(request)
    support._require_admin(account)
    with db.connect_database() as conn:
        row = conn.execute(
            """SELECT m.event_id FROM event_moderation m JOIN events e ON e.id = m.event_id
               WHERE m.id = %s AND m.decided_at IS NULL AND m.withdrawn_at IS NULL
                 AND e.status = 'pending_review'""", (edit_review,),
        ).fetchone()
    if not row or ('event_id' in request.path_params and str(row[0]) != str(request.path_params['event_id'])):
        raise HTTPException(409, 'Заявка уже закрыта или недоступна.')
    return db.ReviewEdit(edit_review, row[0], account.id)


ReviewEditor = Annotated[db.ReviewEdit | None, Depends(review_editor)]


def result_redirect(saved: db.ResultImport, *, from_team: bool, review: db.ReviewEdit | None):
    notice = 'added' if saved.created else 'duplicate'
    edit = f'&edit_review={review.id}' if review else ''
    anchor = '#team' if from_team and (saved.event.is_draft or review) else ''
    return RedirectResponse(f'/events/{saved.event.id}?notice={notice}{edit}{anchor}', status_code=303)


def _lock_pending_event(conn, request_id):
    return conn.execute(
        """SELECT e.id, e.captain_account_id FROM event_moderation m JOIN events e ON e.id = m.event_id
           WHERE m.id = %s AND m.decided_at IS NULL AND m.withdrawn_at IS NULL AND e.status = 'pending_review'
           FOR UPDATE OF e""", (request_id,),
    ).fetchone()


def _decide(request_id, account_id, approved, reason, confirmed_team=None):
    with db.connect_database() as conn:
        event = _lock_pending_event(conn, request_id)
        if not event:
            return False
        if approved:
            db.validate_locked_team(conn, event[0], confirmed_team)
        updated = conn.execute(
            """UPDATE event_moderation m SET decided_at = now(), decided_by = a.id,
                   decided_by_login = COALESCE(NULLIF(a.yandex_login, ''), 'Аккаунт №' || a.id::text),
                   approved = %s, reason = %s
               FROM accounts a
               WHERE m.id = %s AND m.decided_at IS NULL AND m.withdrawn_at IS NULL AND a.id = %s AND a.is_admin
               RETURNING m.id""", (approved, reason, request_id, account_id),
        ).fetchone()
        if not updated:
            return False
        conn.execute('UPDATE events SET status = %s WHERE id = %s',
                     (EventStatus.AVAILABLE if approved else EventStatus.DRAFT, event[0]))
    return True


def _withdraw(event_id, request_id, account_id):
    with db.connect_database() as conn:
        if _lock_pending_event(conn, request_id) != (event_id, account_id):
            return False
        updated = conn.execute(
            """UPDATE event_moderation SET withdrawn_at = now()
               WHERE id = %s AND decided_at IS NULL AND withdrawn_at IS NULL RETURNING id""", (request_id,),
        ).fetchone()
        if not updated:
            return False
        conn.execute('UPDATE events SET status = %s WHERE id = %s', (EventStatus.DRAFT, event_id))
    return True


def create_moderation_router(templates):
    router = APIRouter()

    @router.get(URL + '/{request_id}')
    def detail(request: Request, request_id: support.RequestId, delivery: Literal['sent', 'failed'] | None = None,
               saved: bool = False):
        return render_detail(request, request_id, delivery=delivery, saved=saved)

    def render_detail(request, request_id, *, delivery=None, saved=False, error=None):
        support._require_admin(auth.require_account(request))
        with db.connect_database() as conn:
            conn.isolation_level = IsolationLevel.REPEATABLE_READ
            rows = db._read_rows(conn,
                """SELECT m.*, ARRAY(SELECT position FROM event_moderation_images
                                     WHERE request_id = m.id ORDER BY position) AS images
                   FROM event_moderation m WHERE id = %s""", (request_id,),
            )
            if not rows:
                raise HTTPException(404, 'Заявка не найдена.')
            entry = rows[0]
            event_row, = db._read_rows(conn, f'SELECT {db.EVENT_FIELDS} FROM events e WHERE e.id = %s', (entry['event_id'],))
            event = db._event_from_row(event_row)
            if entry['withdrawn_at'] is None and entry['decided_at'] is None:
                team = db._read_event_results(conn, event)
            else:
                team = ()
        return templates.TemplateResponse(request=request, name='event_moderation.html', headers=support.PRIVATE,
            status_code=409 if error else 200,
            context={'entry': entry, 'event': event, 'team_results': team, 'delivery': delivery, 'saved': saved,
                     'roster': TeamRoster.from_results(team), 'error': error, 'finish_config': asdict(event.formula),
                     'notifications_enabled': support._telegram_settings() is not None})

    @router.get(URL + '/{request_id}/images/{position}')
    def image(request: Request, request_id: support.RequestId, position: Annotated[int, Path(ge=1, le=support.MAX_FILES)]):
        support._require_admin(auth.require_account(request))
        with db.connect_database() as conn:
            row = conn.execute(
                'SELECT image FROM event_moderation_images WHERE request_id = %s AND position = %s',
                (request_id, position),
            ).fetchone()
        if row is None:
            raise HTTPException(404, 'Изображение не найдено.')
        return Response(row[0], media_type='image/webp',
                        headers={**support.PRIVATE, 'X-Content-Type-Options': 'nosniff'})

    @router.post(URL + '/{request_id}/decision')
    def decision(request: Request, request_id: support.RequestId,
                 action: Annotated[Literal['approve', 'reject'], Form()],
                 reason: Annotated[str, Form(max_length=2000)] = '', team: Annotated[str, Form()] = ''):
        account = auth.require_write(request)
        support._require_admin(account)
        approved = action == 'approve'
        reason = reason.strip()
        if not approved and (not reason or '\x00' in reason):
            raise HTTPException(422, 'Укажите причину отклонения.')
        try:
            updated = _decide(request_id, account.id, approved, None if approved else reason, team)
        except ValueError as error:
            return render_detail(request, request_id, error=str(error))
        except (PsycopgError, RuntimeError):
            raise HTTPException(503, 'Не удалось сохранить решение. Попробуйте ещё раз.') from None
        if not updated:
            raise HTTPException(409, 'По заявке уже приняли решение или она недоступна.')
        return RedirectResponse(f'{URL}/{request_id}', status_code=303, headers=support.PRIVATE)

    @router.post(URL + '/{request_id}/notify')
    def retry(request: Request, request_id: support.RequestId):
        support._require_admin(auth.require_write(request))
        delivery = 'sent' if support._notify(request_id, moderation=True) else 'failed'
        return RedirectResponse(f'{URL}/{request_id}?delivery={delivery}', status_code=303, headers=support.PRIVATE)

    @router.post('/events/{event_id}/moderation/{request_id}/withdraw')
    def withdraw(request: Request, event_id: support.RequestId, request_id: support.RequestId):
        account = auth.require_write(request)
        try:
            withdrawn = _withdraw(event_id, request_id, account.id)
        except (PsycopgError, RuntimeError):
            raise HTTPException(503, 'Не удалось отозвать заявку. Попробуйте ещё раз.') from None
        if not withdrawn:
            raise HTTPException(409, 'Заявка уже закрыта или недоступна.')
        return RedirectResponse(f'/events/{event_id}?notice=withdrawn', status_code=303, headers=support.PRIVATE)

    return router
