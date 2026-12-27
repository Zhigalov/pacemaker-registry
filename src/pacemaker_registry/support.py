"""Public feedback and a private support inbox."""
from io import BytesIO
import os
import re
from threading import Semaphore
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Form, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from PIL import Image, ImageOps, UnidentifiedImageError
from psycopg import Error as PsycopgError
from psycopg.rows import dict_row
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from pacemaker_registry import auth, db
from pacemaker_registry.profiles import normalize_social

MAX_FILES = 5
MAX_UPLOAD = 350 * 1024
MAX_FORM_BYTES = 2 * 1024 * 1024
MAX_STORED_IMAGE = 420 * 1024
MAX_TEXT = 4000
# A UTF-8 code point can take up to 12 bytes in a URL-encoded field.
MAX_FORM_FIELD_BYTES = 64 * 1024
PAGE_SIZE = 25
PRIVATE = {'Cache-Control': 'private, no-store'}
RequestId = Annotated[int, Path(ge=1, le=2**63 - 1)]
_decode_slot = Semaphore(1)


def normalize_contact(kind, value):
    value = value.strip()
    if not 1 <= len(value) <= 254 or not value.isprintable():
        raise ValueError('Укажите контакт для ответа.')
    if kind == 'telegram':
        return normalize_social('telegram', value)
    if kind != 'email' or not re.fullmatch(r'[^\s@<>]+@[^\s@<>.]+(?:\.[^\s@<>.]+)+', value):
        raise ValueError('Укажите email в формате name@example.com.')
    return value


def _prepare_image(data):
    if not data or len(data) > MAX_UPLOAD:
        raise ValueError('Не удалось загрузить изображение. Выберите файл меньшего размера.')
    try:
        with _decode_slot, Image.open(BytesIO(data), formats=['JPEG', 'PNG', 'WEBP']) as original:
            if original.width * original.height > 8_000_000:
                raise ValueError('Уменьшите изображение до 8 мегапикселей.')
            original.thumbnail((1600, 1600))
            image = ImageOps.exif_transpose(original).convert('RGB')
            for quality in (86, 68):
                output = BytesIO()
                image.save(output, format='WEBP', quality=quality)
                if output.tell() <= MAX_STORED_IMAGE:
                    return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValueError('Выберите изображение в формате JPEG, PNG или WebP.') from None
    raise ValueError('Не удалось уменьшить изображение. Выберите файл меньшего размера.')


async def read_uploaded_images(form):
    uploads = form.getlist('images')
    if len(uploads) > MAX_FILES or not all(isinstance(file, UploadFile) for file in uploads):
        raise ValueError('Выберите до пяти изображений.')
    data = [await file.read(MAX_UPLOAD + 1) for file in uploads if file.filename]
    return await run_in_threadpool(lambda: [_prepare_image(file) for file in data])


def validate_message_text(body):
    if len(body) > MAX_TEXT:
        raise ValueError(f'Сократите текст до {MAX_TEXT} символов.')
    if '\x00' in body:
        raise ValueError('Удалите из текста недопустимые символы.')


def _save_request(body, kind, contact, images):
    with db.connect_database() as conn:
        request_id, = conn.execute(
            'INSERT INTO support_requests (body, contact_kind, contact) VALUES (%s,%s,%s) RETURNING id',
            (body, kind, contact),
        ).fetchone()
        with conn.cursor() as cursor:
            cursor.executemany(
                'INSERT INTO support_images (request_id, position, image) VALUES (%s,%s,%s)',
                [(request_id, position, image) for position, image in enumerate(images, 1)],
            )
    return request_id


def _telegram_settings():
    token = os.getenv('SUPPORT_TELEGRAM_BOT_TOKEN', '')
    chat_id = os.getenv('SUPPORT_TELEGRAM_CHAT_ID', '')
    origin = os.getenv('SUPPORT_TELEGRAM_API_BASE_URL', 'https://api.telegram.org').rstrip('/')
    if (re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token)
            and re.fullmatch(r'-[1-9][0-9]*', chat_id)
            and re.fullmatch(r'https://[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+', origin)):
        return token, chat_id, origin
    return None


def send_telegram_notification(text, url, *, button_text='Открыть в реестре'):
    settings = _telegram_settings()
    if settings is None:
        return False
    token, chat_id, origin = settings
    try:
        response = httpx.post(
            f'{origin}/bot{token}/sendMessage',
            json={
                'chat_id': chat_id,
                'text': text,
                'link_preview_options': {'is_disabled': True},
                'reply_markup': {'inline_keyboard': [[{'text': button_text, 'url': url}]]},
            },
            timeout=3,
        )
        return response.is_success and response.json().get('ok') is True
    except (httpx.HTTPError, ValueError, AttributeError, RuntimeError):
        # Exceptions from the transport may contain the bot token.
        return False


def _notify(request_id, *, moderation=False):
    if _telegram_settings() is None:
        return False
    table = 'event_moderation' if moderation else 'support_requests'
    images_table = 'event_moderation_images' if moderation else 'support_images'
    active = 'AND r.withdrawn_at IS NULL' if moderation else ''
    finish_guidance_column = 'r.finish_guidance' if moderation else 'NULL'
    path = 'moderation/' if moderation else ''
    url = f'https://pacersreg.ru/admin/support/{path}{request_id}'
    message = 'Соревнование на модерации' if moderation else 'Новое обращение'
    try:
        with db.connect_database() as conn:
            pending = conn.execute(
                f"""SELECT r.telegram_sent_at, r.body,
                           (SELECT count(*) FROM {images_table} WHERE request_id = r.id),
                           {finish_guidance_column}
                    FROM {table} r WHERE r.id = %s {active} FOR UPDATE OF r""", (request_id,),
            ).fetchone()
            if pending is None or pending[0] is not None:
                return pending is not None
            _, body, image_count, finish_guidance = pending
            if finish_guidance:
                # Leave room for both excerpts, the heading and photo count in Telegram's 4096-character message.
                body = '\n\n'.join(f'{label}:\n{text[:1900]}' + ('…' if len(text) > 1900 else '')
                                   for label, text in (('Состав команды', body),
                                                       ('Установка по финишу', finish_guidance)) if text)
            text = '\n\n'.join(part for part in (f'{message} №{request_id}', body, f'Фотографий: {image_count}') if part)
            if not send_telegram_notification(text, url):
                return False
            conn.execute(f'UPDATE {table} SET telegram_sent_at = now() WHERE id = %s', (request_id,))
    except (PsycopgError, RuntimeError):
        return False
    return True


def _require_admin(account):
    if not account.is_admin:
        raise HTTPException(403, 'Обращения доступны администраторам.')


def _close_request(request_id, account_id, resolution):
    with db.connect_database() as conn:
        return conn.execute(
            """UPDATE support_requests r
               SET closed_at = now(), closed_by = a.id,
                   closed_by_login = COALESCE(NULLIF(a.yandex_login, ''), 'Аккаунт №' || a.id::text),
                   resolution = %s
               FROM accounts a
               WHERE r.id = %s AND r.closed_at IS NULL AND a.id = %s AND a.is_admin
               RETURNING r.id""", (resolution, request_id, account_id),
        ).fetchone() is not None


def create_support_router(templates):
    router = APIRouter()

    def form_response(request, *, receipt=None, body='', contact_kind='telegram', contact='', error=None, status_code=200):
        return templates.TemplateResponse(
            request=request, name='support.html', status_code=status_code, headers=PRIVATE,
            context={'receipt': receipt, 'body': body, 'contact_kind': contact_kind, 'contact': contact,
                     'error': error, 'max_files': MAX_FILES, 'max_text': MAX_TEXT, 'max_upload': MAX_UPLOAD},
        )

    @router.get('/support')
    def support_form(request: Request, sent: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None):
        return form_response(request, receipt=sent)

    @router.post('/support')
    async def submit_support(request: Request):
        settings = auth.oauth_settings()
        origin = settings[1] if settings else str(request.base_url).rstrip('/')
        if request.headers.get('origin') != origin:
            raise HTTPException(403, 'Откройте форму на сайте реестра.')
        body, kind, contact = '', 'telegram', ''
        code = 422
        try:
            if int(request.headers.get('content-length', '0')) > MAX_FORM_BYTES:
                raise ValueError('Вложения слишком большие. Откройте форму в браузере со сжатием изображений.')
            async with request.form(max_files=MAX_FILES, max_fields=3, max_part_size=MAX_FORM_FIELD_BYTES) as form:
                body = str(form.get('body', '')).strip()
                kind = str(form.get('contact_kind', ''))
                contact = str(form.get('contact', '')).strip()
                if not body:
                    raise ValueError('Опишите вопрос или проблему.')
                validate_message_text(body)
                normalized = normalize_contact(kind, contact)
                images = await read_uploaded_images(form)
            request_id = await run_in_threadpool(_save_request, body, kind, normalized, images)
        except StarletteHTTPException as failure:
            if failure.status_code != 400:
                raise
            error = 'Прикрепите до пяти изображений и проверьте длину сообщения.'
        except ValueError as failure:
            error = str(failure)
        except (PsycopgError, RuntimeError):
            code, error = 503, 'Не удалось отправить обращение. Попробуйте ещё раз.'
        else:
            await run_in_threadpool(_notify, request_id)
            return RedirectResponse(f'/support?sent={request_id}', status_code=303, headers=PRIVATE)
        return form_response(request, body=body[:MAX_TEXT], contact_kind=kind, contact=contact[:254],
                             error=error, status_code=code)

    @router.get('/admin/support')
    def inbox(request: Request, status: Literal['open', 'closed'] = 'open',
              page: Annotated[int, Query(ge=1, le=100_000)] = 1):
        _require_admin(auth.require_account(request))
        with db.connect_database() as conn, conn.cursor(row_factory=dict_row) as cursor:
            entries = cursor.execute(
                f"""SELECT id, left(body, 180) AS excerpt, created_at, closed_at, closed_by_login,
                          'support' AS kind, NULL::boolean AS approved, false AS withdrawn
                   FROM support_requests WHERE (closed_at IS NOT NULL) = %s
                   UNION ALL
                   SELECT m.id, {db.EVENT_NAME}, m.created_at, COALESCE(m.decided_at, m.withdrawn_at),
                          m.decided_by_login, 'moderation', m.approved, m.withdrawn_at IS NOT NULL
                   FROM event_moderation m JOIN events e ON e.id = m.event_id
                   WHERE (m.decided_at IS NOT NULL OR m.withdrawn_at IS NOT NULL) = %s
                   ORDER BY created_at DESC, id DESC, kind LIMIT %s OFFSET %s""",
                (status == 'closed', status == 'closed', PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
            ).fetchall()
        return templates.TemplateResponse(request=request, name='support_inbox.html', headers=PRIVATE,
            context={'entries': entries[:PAGE_SIZE], 'status': status, 'page': page,
                     'has_next': len(entries) > PAGE_SIZE})

    @router.get('/admin/support/{request_id}')
    def detail(request: Request, request_id: RequestId, delivery: Annotated[str | None, Query()] = None):
        _require_admin(auth.require_account(request))
        with db.connect_database() as conn, conn.cursor(row_factory=dict_row) as cursor:
            entry = cursor.execute(
                """SELECT r.*, ARRAY(SELECT position FROM support_images WHERE request_id = r.id ORDER BY position) AS images
                   FROM support_requests r WHERE id = %s""", (request_id,),
            ).fetchone()
        if entry is None:
            raise HTTPException(404, 'Обращение не найдено.')
        return templates.TemplateResponse(request=request, name='support_request.html', headers=PRIVATE,
            context={'entry': entry, 'delivery': delivery, 'notifications_enabled': _telegram_settings() is not None})

    @router.get('/admin/support/{request_id}/images/{position}')
    def attachment(request: Request, request_id: RequestId, position: Annotated[int, Path(ge=1, le=MAX_FILES)]):
        _require_admin(auth.require_account(request))
        with db.connect_database() as conn:
            row = conn.execute('SELECT image FROM support_images WHERE request_id = %s AND position = %s',
                               (request_id, position)).fetchone()
        if row is None:
            raise HTTPException(404, 'Изображение не найдено.')
        return Response(row[0], media_type='image/webp', headers={**PRIVATE, 'X-Content-Type-Options': 'nosniff'})

    @router.post('/admin/support/{request_id}/close')
    def close(request: Request, request_id: RequestId, resolution: Annotated[str, Form(max_length=2000)]):
        account = auth.require_write(request)
        _require_admin(account)
        resolution = resolution.strip()
        if not resolution or '\x00' in resolution:
            raise HTTPException(422, 'Укажите резолюцию.')
        if not _close_request(request_id, account.id, resolution):
            raise HTTPException(409, 'Обращение уже закрыто или недоступно.')
        return RedirectResponse(f'/admin/support/{request_id}', status_code=303, headers=PRIVATE)

    @router.post('/admin/support/{request_id}/notify')
    def retry(request: Request, request_id: RequestId):
        _require_admin(auth.require_write(request))
        delivery = 'sent' if _notify(request_id) else 'failed'
        return RedirectResponse(f'/admin/support/{request_id}?delivery={delivery}', status_code=303, headers=PRIVATE)

    return router
