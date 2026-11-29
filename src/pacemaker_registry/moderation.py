"""Administrator review of submitted competitions."""
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Path, Request
from fastapi.responses import RedirectResponse, Response
from psycopg import Error as PsycopgError, IsolationLevel

from pacemaker_registry import auth, db, support
from pacemaker_registry.models import EventStatus

URL = '/admin/support/moderation'


def _decide(request_id, account_id, approved, reason):
    with db.connect_database() as conn:
        event = conn.execute(
            """SELECT e.id FROM event_moderation m JOIN events e ON e.id = m.event_id
               WHERE m.id = %s AND m.decided_at IS NULL AND e.status = 'pending_review'
               FOR UPDATE OF e""", (request_id,),
        ).fetchone()
        if not event:
            return False
        updated = conn.execute(
            """UPDATE event_moderation m SET decided_at = now(), decided_by = a.id,
                   decided_by_login = COALESCE(NULLIF(a.yandex_login, ''), 'Аккаунт №' || a.id::text),
                   approved = %s, reason = %s
               FROM accounts a
               WHERE m.id = %s AND m.decided_at IS NULL AND a.id = %s AND a.is_admin
               RETURNING m.id""", (approved, reason, request_id, account_id),
        ).fetchone()
        if not updated:
            return False
        conn.execute('UPDATE events SET status = %s WHERE id = %s',
                     (EventStatus.AVAILABLE if approved else EventStatus.DRAFT, event[0]))
    return True


def create_moderation_router(templates):
    router = APIRouter(prefix=URL)

    @router.get('/{request_id}')
    def detail(request: Request, request_id: support.RequestId, delivery: Literal['sent', 'failed'] | None = None):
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
            team = db._read_event_results(conn, event) if entry['decided_at'] is None else ()
        return templates.TemplateResponse(request=request, name='event_moderation.html', headers=support.PRIVATE,
            context={'entry': entry, 'event': event, 'draft_results': team, 'delivery': delivery,
                     'notifications_enabled': support._telegram_settings() is not None})

    @router.get('/{request_id}/images/{position}')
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

    @router.post('/{request_id}/decision')
    def decision(request: Request, request_id: support.RequestId,
                 action: Annotated[Literal['approve', 'reject'], Form()],
                 reason: Annotated[str, Form(max_length=2000)] = ''):
        account = auth.require_write(request)
        support._require_admin(account)
        approved = action == 'approve'
        reason = reason.strip()
        if not approved and (not reason or '\x00' in reason):
            raise HTTPException(422, 'Укажите причину отклонения.')
        try:
            updated = _decide(request_id, account.id, approved, None if approved else reason)
        except (PsycopgError, RuntimeError):
            raise HTTPException(503, 'Не удалось сохранить решение. Попробуйте ещё раз.') from None
        if not updated:
            raise HTTPException(409, 'По заявке уже приняли решение или она недоступна.')
        return RedirectResponse(f'{URL}/{request_id}', status_code=303, headers=support.PRIVATE)

    @router.post('/{request_id}/notify')
    def retry(request: Request, request_id: support.RequestId):
        support._require_admin(auth.require_write(request))
        delivery = 'sent' if support._notify(request_id, moderation=True) else 'failed'
        return RedirectResponse(f'{URL}/{request_id}?delivery={delivery}', status_code=303, headers=support.PRIVATE)

    return router
