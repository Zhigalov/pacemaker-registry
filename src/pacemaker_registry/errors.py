"""Render friendly pages for errors that leave the current form or page."""
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException

from pacemaker_registry import auth


CLIENT_ERROR = ('Не удалось выполнить запрос', 'Проверьте адрес или вернитесь на главную и попробуйте ещё раз.')
SERVER_ERROR = ('Что-то пошло не так', 'Реестр не смог обработать запрос. Попробуйте ещё раз через несколько минут.')
MESSAGES = {
    401: ('Нужно войти в реестр', 'Чтобы продолжить, войдите в аккаунт, у которого есть доступ.'),
    403: ('Доступ ограничен', 'У вашего аккаунта нет доступа к этой странице или действию.'),
    404: ('Страница не найдена', 'Проверьте адрес или откройте нужный раздел с главной.'),
    405: ('Это действие здесь недоступно', 'Откройте нужную страницу с главной и повторите действие.'),
    409: ('Данные изменились', 'Откройте страницу заново и проверьте, можно ли повторить действие.'),
    413: ('Запрос слишком большой', 'Уменьшите размер вложений и попробуйте отправить форму ещё раз.'),
    422: ('Проверьте введённые данные', 'Исправьте адрес или заполненные поля и попробуйте ещё раз.'),
    429: ('Слишком много запросов', 'Подождите немного и попробуйте ещё раз.'),
    503: ('Реестр временно недоступен', 'Попробуйте открыть страницу через несколько минут.'),
}


def _wants_html(request):
    if request.url.path in ('/health', '/ready'):
        return False
    accept = request.headers.get('accept', '').lower()
    return 'text/html' in accept or 'application/json' not in accept


def _no_cache(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers.add_vary_header('Accept')
    return response


def install_error_handlers(app, templates):
    def error_response(request, status_code, headers=None):
        server_error = status_code >= 500
        title, explanation = MESSAGES.get(status_code, SERVER_ERROR if server_error else CLIENT_ERROR)
        if not _wants_html(request):
            return _no_cache(JSONResponse({'detail': title}, status_code=status_code, headers=headers))
        path = request.url.path
        # Reuse the account already loaded by middleware, even during a database outage.
        html = templates.get_template('error.html').render(
            request=request, status_code=status_code, title=title, explanation=explanation,
            server_error=server_error,
            import_error=path in ('/add', '/results') or path.endswith('/preview-result'),
            **auth.auth_context(request),
        )
        return _no_cache(HTMLResponse(html, status_code=status_code, headers=headers))

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        if 400 <= error.status_code < 600:
            if error.status_code >= 500 or _wants_html(request):
                return error_response(request, error.status_code, error.headers)
            return _no_cache(await http_exception_handler(request, error))
        return await http_exception_handler(request, error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        if _wants_html(request):
            return error_response(request, 422)
        return _no_cache(await request_validation_exception_handler(request, error))

    @app.exception_handler(Exception)
    async def unexpected_error(request, error):
        # Starlette re-raises the exception after sending the response for server-side logging.
        return error_response(request, 500)
