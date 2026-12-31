import os
import re
from functools import lru_cache
from hashlib import sha256
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
from math import isclose
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from psycopg import Error as PsycopgError

from pacemaker_registry import auth
from pacemaker_registry.errors import install_error_handlers
from pacemaker_registry.filters import Filters, RegistryFilters
from pacemaker_registry.db import (
    Registry,
    list_events,
    get_event,
    save_event_rating,
    save_event_pace_rating,
    get_result_details,
    save_performance_report,
    set_event_reports_enabled,
    update_result_target_time,
    check_database,
    get_event_for_import,
    get_manual_import_match,
    check_result_event,
    get_sibling_distances,
    get_event_results,
    get_pacemaker_profile,
    set_visibility,
    get_latest_moderation,
    save_event_draft,
    delete_event_draft,
    delete_draft_result,
    get_event_city_options,
    get_event_organizer_options,
    save_event_organizer,
    EventAccessError,
    load_registry,
    save_race_result,
)
from pacemaker_registry.rating import (
    default_event_rating, parse_event_rating, rating_color_style,
    EventRatingConfig, PaceRatingConfig, parse_pace_rating, pacemaker_rating,
)
from pacemaker_registry.imports import InvalidResultUrl, ResultImportError, guess_target_time
from pacemaker_registry.models import EventStatus, RegistryEvent, ResultStatus, TeamRoster
from pacemaker_registry.registry import score_result
from pacemaker_registry.sources import load_race_result, result_source_links as _result_source_links
from pacemaker_registry.times import format_distance, format_elapsed_time, format_target_time, normalize_target_time
from pacemaker_registry.avatars import avatar_url
from pacemaker_registry.achievements import ACHIEVEMENTS


PACKAGE_DIR = Path(__file__).resolve().parent


@lru_cache
def asset_url(name: str) -> str:
    version = sha256((PACKAGE_DIR / 'static' / name).read_bytes()).hexdigest()[:12]
    return f'/static/{name}?v={version}'


app = FastAPI(
    title="Pacemaker Registry",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")


@app.middleware("http")
async def account_session(request: Request, call_next):
    enabled = auth.oauth_settings() is not None
    has_session = enabled and auth.SESSION_COOKIE in request.cookies
    if has_session and not request.url.path.startswith(("/static/", "/auth/")):
        try:
            request.state.account = await run_in_threadpool(auth.current_account, request)
        except (PsycopgError, RuntimeError):
            request.state.account = None
    response = await call_next(request)
    if enabled and response.headers.get("content-type", "").startswith("text/html"):
        response.headers.add_vary_header("Cookie")
        if has_session:
            response.headers["Cache-Control"] = "private, no-store"
    return response


def analytics_context(request: Request) -> dict:
    counter_id = os.getenv("YANDEX_METRICA_ID", "")
    return {"metrica_id": counter_id if re.fullmatch(r"[1-9][0-9]{0,14}", counter_id) else None}


templates = Jinja2Templates(
    directory=PACKAGE_DIR / "templates", context_processors=[analytics_context, auth.auth_context],
)
templates.env.globals["asset_url"] = asset_url
templates.env.globals["achievement_types"] = ACHIEVEMENTS
templates.env.globals["default_filters"] = RegistryFilters()
templates.env.filters["rating_color"] = rating_color_style
templates.env.filters["avatar_url"] = avatar_url
templates.env.filters["flag_time"] = format_target_time
templates.env.filters["format_distance"] = format_distance
templates.env.filters["format_elapsed_time"] = format_elapsed_time
install_error_handlers(app, templates)

from pacemaker_registry.admin import create_admin_router
from pacemaker_registry import support
from pacemaker_registry.moderation import ReviewEditor, create_moderation_router, result_redirect
from pacemaker_registry.manual_results import create_manual_results_router
from pacemaker_registry.profile_routes import create_profile_router
from pacemaker_registry.profile_linking import create_profile_link_router
app.include_router(create_profile_router(templates))
app.include_router(create_profile_link_router(templates))
from pacemaker_registry.reviews import router as reviews_router
app.include_router(reviews_router)
app.include_router(auth.router)
app.include_router(create_admin_router(templates))
app.include_router(support.create_support_router(templates))
app.include_router(create_moderation_router(templates))
app.include_router(create_manual_results_router(templates))


@app.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    filters: Filters,
    page: Annotated[int, Query(ge=1)] = 1,
    fragment: bool = False,
) -> HTMLResponse:
    registry_error = None
    try:
        registry = load_registry(
            filters.event_id or None, min_events=filters.min_events,
            distance_km=filters.distance_km, search=filters.q, page=page,
            city_id=filters.city_id or None,
            linked_only=filters.linked_only,
        )
        if not fragment and filters.event_id and registry.selected_event_id is None:
            event = get_event(filters.event_id)
            if event is not None and event.is_outdated:
                return RedirectResponse(f"/events/{event.id}#team", status_code=302)
    except (PsycopgError, RuntimeError):
        if fragment:
            raise HTTPException(503, "Не удалось загрузить следующую страницу.")
        registry = Registry((), 0, 0, min_events=filters.min_events, search=filters.q)
        registry_error = "Не удалось загрузить реестр. Обновите страницу чуть позже."
    page, page_count = registry.page, registry.page_count
    filters = replace(filters, event_id=registry.selected_event_id or 0, city_id=registry.selected_city_id or 0)
    return templates.TemplateResponse(
        request=request, name="registry_fragment.html" if fragment else "index.html",
        context={"registry": registry, "registry_error": registry_error,
                 "visible_pacemakers": registry.pacemakers, "filters": filters,
                 "all_events_url": replace(filters, event_id=0).url(),
                 "page": page, "page_count": page_count,
                 "previous_page_url": filters.url(page=page - 1),
                 "next_page_url": filters.url(page=page + 1),
                 "clear_search_url": filters.without_search().url()},
    )


def _load_event_or_404(request: Request, event_id: int):
    try:
        event = get_event(event_id)
    except (PsycopgError, RuntimeError) as error:
        raise HTTPException(503, "Не удалось загрузить соревнование. Попробуйте позже.") from error
    if event is None or not _can_view_event(request, event):
        raise HTTPException(404, "Соревнование не найдено.")
    return event


def _can_edit_event(request, event):
    account = auth.request_account(request)
    return account is not None and account.can_edit_event(event)


def _is_admin(request):
    account = auth.request_account(request)
    return bool(account and account.is_admin)


def _can_view_event(request, event):
    if event.status == EventStatus.HIDDEN:
        return _is_admin(request)
    return event.is_public or _can_edit_event(request, event)


def _require_event_editor(account, event):
    if not account.can_edit_event(event):
        raise HTTPException(403, "Настройки доступны капитану этого соревнования или администратору.")


def _moderation_sender(account, moderation):
    if moderation and moderation["submitted_by"] == account.id and moderation["sender_name"]:
        return {key: moderation[key] for key in ("sender_name", "contact_kind", "contact")}
    profile = get_pacemaker_profile(account.pacemaker_id, with_results=False) if account.pacemaker_id else None
    if not profile:
        return {"sender_name": " ".join(filter(None, (account.first_name, account.last_name)))}
    sender = {"sender_name": f"{profile.first_name} {profile.last_name}"}
    for contact in profile.contacts:
        if contact.get("type") == "telegram":
            try:
                sender["contact"] = support.normalize_contact("telegram", contact.get("value", ""))
            except ValueError:
                continue
            sender["contact_kind"] = "telegram"
            break
    return sender


def _event_response(request, event, *, review=None, values=None, pace_values=None, splits_enabled=None,
                    error=None, saved=False, notice=None, status_code=200, result=None, result_url="",
                    target_time_type=None, draft_settings=False, draft_metadata=None, body=None, finish_guidance=None,
                    manual_match=None, organizer_input=None, confirmed_team=None, sender=None):
    try:
        is_admin = _is_admin(request)
        can_change_organizer = is_admin and event.is_public
        team_results = get_event_results(event, include_hidden=is_admin)
        roster = TeamRoster.from_results(team_results) if event.is_draft else None
        if draft_settings and roster:
            try:
                roster.validate(confirmed_team)
            except ValueError as exc:
                draft_settings = False
                error = error or str(exc)
        city_choices = get_event_city_options() if draft_settings else ()
        siblings = get_sibling_distances(event, auth.request_account(request)) if event.source_event_id else ()
        in_workflow = event.status in (EventStatus.DRAFT, EventStatus.PENDING_REVIEW)
        moderation = get_latest_moderation(event.id) if in_workflow else None
        if draft_settings and not is_admin and sender is None:
            sender = _moderation_sender(auth.require_account(request), moderation)
        if splits_enabled is None:
            splits_enabled = event.splits_enabled
            # Enabling splits explicitly saves the pace formula, disabling sets the flag to false.
            if draft_settings and not review and splits_enabled and event.pace_rating_config is None:
                splits_enabled = any(
                    result.score.splits_rating is not None
                    and result.time_confirmed
                    and isclose(result.score.splits_rating, 10.0, rel_tol=0.0, abs_tol=1e-9)
                    for result in team_results
                )
    except (PsycopgError, RuntimeError) as error:
        raise HTTPException(503, "Не удалось загрузить результаты соревнования.") from error
    try:
        organizer_choices = get_event_organizer_options() if draft_settings or can_change_organizer else ()
    except (PsycopgError, RuntimeError):
        # A failed suggestion lookup should still allow editing the other event settings.
        organizer_choices = ()
    pending = moderation and not (moderation["decided_at"] or moderation["withdrawn_at"])
    if review and (not pending or moderation["id"] != review.id or event.status != EventStatus.PENDING_REVIEW):
        raise HTTPException(409, "Заявка уже изменена. Обновите страницу.")
    if draft_settings and moderation and not pending:
        if body is None:
            body = moderation["body"]
        if finish_guidance is None:
            finish_guidance = moderation["finish_guidance"]
    return templates.TemplateResponse(
        request=request, name="event.html",
        context={
            "event": event, "can_edit_event": (
                (event.is_public or event.is_draft or review is not None) and _can_edit_event(request, event)
            ),
            "team_results": team_results,
            "roster": roster,
            "has_event_ranking": not event.is_outdated and any(
                member.is_public and (member.time_confirmed or member.is_dnf) for member in team_results
            ),
            "review": review,
            "siblings": siblings,
            "rejection_reason": moderation["reason"] if event.is_draft and moderation else None,
            "moderation_id": moderation["id"] if pending and event.status == EventStatus.PENDING_REVIEW else None,
            "body": body or "", "finish_guidance": finish_guidance or "",
            **(sender or {}),
            "max_files": support.MAX_FILES, "max_upload": support.MAX_UPLOAD, "max_text": support.MAX_TEXT,
            "values": values if values is not None else asdict(event.formula),
            "defaults": asdict(default_event_rating(event.target_time_type)),
            "pace_values": pace_values if pace_values is not None else asdict(event.pace_formula),
            "pace_defaults": asdict(PaceRatingConfig()),
            "splits_enabled": splits_enabled,
            "error": error, "saved": saved, "notice": notice, "result": result, "result_url": result_url,
            "manual_match": manual_match,
            "target_time_type": target_time_type or event.target_time_type,
            "draft_settings": draft_settings,
            "draft_metadata": draft_metadata,
            "city_choices": city_choices,
            "organizer_choices": organizer_choices,
            "can_change_organizer": can_change_organizer,
            "organizer_input": organizer_input if organizer_input is not None else event.organizer_name or "",
            "draft_defaults": {kind: asdict(default_event_rating(kind)) for kind in ("sub_minute", "round")}
                              if draft_settings else None,
        },
        status_code=status_code,
    )

@app.get("/about", response_class=HTMLResponse)
def about_page(request: Request):
    event = RegistryEvent(0, "Пример", splits_enabled=False,
                          rating_config=EventRatingConfig(right_bad=70, right_score=3))

    def example(chip_time, *, distance="42.195", flag="03:00", is_dnf=False):
        return score_result(0, event, Decimal(distance), flag, chip_time, None, (), is_dnf=is_dnf)

    perfect = example("03:00:00")
    dnf = example(None, is_dnf=True)
    miss = example("03:01:10")
    histories = {
        "one": [perfect], "ten": [perfect] * 10,
        "half": [example("01:30:00", distance="21.1", flag="01:30")],
        "slower_half": [example("02:00:00", distance="21.1", flag="02:00")],
        "one_miss": [perfect] * 10 + [miss], "two_misses": [perfect] * 10 + [miss] * 2,
        "one_dnf": [perfect] * 10 + [dnf], "three_dnfs": [perfect] * 10 + [dnf] * 3,
    }
    examples = {key: pacemaker_rating(results, max_successful=15).total for key, results in histories.items()}
    return templates.TemplateResponse(
        request=request, name="about.html", context={"examples": examples},
    )


@app.get("/events", response_class=HTMLResponse)
def events_page(request: Request, status: EventStatus | Literal["all", "current", "outdated"] = "current",
                deleted: bool = False, organizer_id: Annotated[int | None, Query(gt=0, lt=2**63)] = None):
    account = auth.request_account(request)
    try:
        events = list_events(account, None if status == "all" else status)
    except (PsycopgError, RuntimeError) as error:
        raise HTTPException(503, "Не удалось загрузить соревнования. Попробуйте позже.") from error
    events = sorted(events, key=lambda event: event.event_date or date.min, reverse=True)
    cities = sorted({event.city for event in events if event.city}, key=str.casefold)
    organizers = {event.organizer_id: event.organizer_name for event in events if event.organizer_name}
    return templates.TemplateResponse(
        request=request, name="events.html",
        context={"events": events, "cities": cities, "status": status, "show_status_filter": account is not None,
                 "deleted": deleted and account is not None, "organizer_id": organizer_id,
                 "organizers": sorted(organizers.items(), key=lambda item: item[1].casefold()),
                 "organizer_in_results": organizer_id in organizers},
    )


@app.get("/events/{event_id}", response_class=HTMLResponse)
def event_page(request: Request, event_id: int, review: ReviewEditor, saved: bool = False,
               notice: Literal["added", "duplicate", "draft", "submitted", "published", "withdrawn", "result_removed",
                               "organizer_saved", "reports_saved"] | None = None):
    return _event_response(request, _load_event_or_404(request, event_id), saved=saved, notice=notice, review=review)


@app.post("/events/{event_id}/reports")
def update_event_reports(request: Request, event_id: int,
                         action: Annotated[Literal["enable", "disable"], Form()]):
    account = auth.require_write(request)
    event = _load_event_or_404(request, event_id)
    _require_event_editor(account, event)
    try:
        updated = set_event_reports_enabled(event.id, account.id, action == "enable")
    except (PsycopgError, RuntimeError) as error:
        raise HTTPException(503, "Не удалось изменить видимость комментариев.") from error
    if not updated:
        raise HTTPException(409, "Не удалось изменить видимость комментариев. Обновите страницу.")
    return RedirectResponse(f"/events/{event.id}?notice=reports_saved#event-reports", status_code=303)


@app.post("/events/{event_id}/organizer", response_class=HTMLResponse)
def update_event_organizer(request: Request, event_id: int, organizer: Annotated[str, Form()] = ""):
    account = auth.require_write(request)
    if not account.is_admin:
        raise HTTPException(403, "Организатора опубликованного соревнования может изменить только администратор.")
    event = _load_event_or_404(request, event_id)
    if not event.is_public:
        raise HTTPException(409, "Эти настройки доступны на странице опубликованного соревнования.")
    try:
        saved = save_event_organizer(event.id, account.id, organizer)
    except ValueError as error:
        return _event_response(request, event, organizer_input=organizer[:120], error=str(error), status_code=422)
    except (PsycopgError, RuntimeError):
        return _event_response(request, event, organizer_input=organizer[:120],
                               error="Не удалось сохранить организатора. Попробуйте ещё раз.", status_code=503)
    if not saved:
        raise HTTPException(409, "Не удалось изменить организатора. Обновите страницу.")
    return RedirectResponse(f"/events/{event_id}?notice=organizer_saved", status_code=303)


def _change_visibility(request, subject, subject_id, path, action, reason):
    account = auth.require_write(request)
    if not account.is_admin:
        raise HTTPException(403, "Видимость может изменить только администратор.")
    reason = reason.strip()
    if action == 'hide' and not reason:
        raise HTTPException(422, "Укажите причину скрытия.")
    try:
        changed = set_visibility(subject, subject_id, account.id, hide=action == 'hide', reason=reason)
    except (PsycopgError, RuntimeError) as error:
        raise HTTPException(503, "Не удалось изменить видимость. Попробуйте позже.") from error
    if not changed:
        raise HTTPException(409, "Статус изменился или действие недоступно.")
    return RedirectResponse(path, status_code=303)


@app.post("/events/{event_id}/visibility")
def update_event_visibility(request: Request, event_id: int,
                            action: Annotated[Literal["hide", "restore"], Form()],
                            reason: Annotated[str, Form(max_length=500)] = ""):
    return _change_visibility(request, 'event', event_id, f'/events/{event_id}', action, reason)


@app.get("/events/{event_id}/draft", response_class=HTMLResponse)
def draft_settings_page(request: Request, event_id: int, review: ReviewEditor, notice: Literal["draft"] | None = None,
                        team: str | None = None):
    event = _load_event_or_404(request, event_id)
    if not event.is_draft and not review:
        return RedirectResponse(f"/events/{event_id}", status_code=303)
    return _event_response(request, event, notice=notice, draft_settings=True, review=review, confirmed_team=team)


def _require_draft_editor(request, event_id, review=None):
    account = auth.require_write(request)
    event = _load_event_or_404(request, event_id)
    _require_event_editor(account, event)
    if not event.is_draft and not review:
        raise HTTPException(409, "Удаление доступно только в черновике.")
    return account


@app.post("/events/{event_id}/draft/delete")
def delete_draft(request: Request, event_id: int, confirm: Annotated[Literal["yes"], Form()]):
    account = _require_draft_editor(request, event_id)
    try:
        deleted = delete_event_draft(event_id, account.id)
    except (PsycopgError, RuntimeError) as error:
        raise HTTPException(503, "Не удалось удалить черновик. Попробуйте позже.") from error
    if not deleted:
        raise HTTPException(409, "Черновик уже изменён. Обновите страницу.")
    return RedirectResponse("/events?status=draft&deleted=true", status_code=303)


@app.post("/events/{event_id}/draft/results/{result_id}/delete")
def remove_draft_result(request: Request, event_id: int, result_id: int, review: ReviewEditor,
                        confirm: Annotated[Literal["yes"], Form()]):
    account = _require_draft_editor(request, event_id, review)
    try:
        deleted = delete_draft_result(event_id, result_id, account.id, review=review)
    except (PsycopgError, RuntimeError) as error:
        raise HTTPException(503, "Не удалось удалить результат. Попробуйте позже.") from error
    if not deleted:
        raise HTTPException(409, "Не удалось удалить результат. Обновите состав команды.")
    edit = f"&edit_review={review.id}" if review else ""
    return RedirectResponse(f"/events/{event_id}?notice=result_removed{edit}#team", status_code=303)


@app.post("/events/{event_id}/draft")
async def update_draft(request: Request, event_id: int, review: ReviewEditor):
    account = auth.require_write(request)
    event = await run_in_threadpool(_load_event_or_404, request, event_id)
    _require_event_editor(account, event)
    if not event.is_draft and not review:
        raise HTTPException(409, "Редактировать можно только черновик.")
    values = pace_values = enabled = target_time_type = error = None
    metadata = {}
    body = finish_guidance = ""
    sender = {}
    confirmed_team = None
    images = ()
    try:
        if int(request.headers.get("content-length", "0")) > support.MAX_FORM_BYTES:
            raise ValueError("Скриншоты слишком большие. Уменьшите их и попробуйте ещё раз.")
        async with request.form(max_files=support.MAX_FILES, max_fields=31,
                                max_part_size=support.MAX_FORM_FIELD_BYTES) as fields:
            action = fields.get("action")
            confirmed_team = fields.get("team")
            if review and action != "save":
                raise HTTPException(409, "Решение о публикации принимается в заявке.")
            if action not in ("save", "publish", "submit"):
                raise ValueError("Выберите действие.")
            if (action == "publish" and not account.is_admin) or (action == "submit" and account.is_admin):
                raise HTTPException(403, "Это действие недоступно.")
            metadata = {
                key: " ".join(str(fields[key]).split()) for key in ("held_on", "city", "organizer") if key in fields
            }
            if action == "submit":
                body = str(fields.get("body", "")).strip()
                finish_guidance = str(fields.get("finish_guidance", "")).strip()
                sender = {key: str(fields.get(key, "")).strip() for key in ("sender_name", "contact_kind", "contact")}
            values = {key: str(fields.get(key, "")) for key in asdict(event.formula)}
            enabled = fields.get("splits_enabled") == "true"
            pace_values = {key: str(fields.get(key, "")) for key in asdict(event.pace_formula)} if enabled else None
            selected_type = fields.get("target_time_type") or None
            if selected_type not in (None, "sub_minute", "round"):
                raise ValueError("Некорректный тип времени на флаге.")
            target_time_type = selected_type
            if (review or action != "save") and target_time_type is None:
                raise ValueError("Выберите тип времени на флаге.")
            if action == "submit":
                support.validate_message_text(body)
                support.validate_message_text(finish_guidance)
                if not finish_guidance:
                    raise ValueError("Опишите установку капитана по финишному времени.")
                parts = sender["sender_name"].split()
                name = " ".join(parts)
                if len(name) > 241 or not name.isprintable() or len(parts) < 2 or not all(
                    any(c.isalpha() for c in part) for part in parts
                ):
                    raise ValueError("Укажите ваше имя и фамилию.")
                sender["sender_name"] = name
                sender["contact"] = support.normalize_contact(sender["contact_kind"], sender["contact"])
                images = await support.read_uploaded_images(fields)
                if not (body or images):
                    raise ValueError("Добавьте список пейсмейкеров, ссылку или хотя бы один скриншот.")
        held_on = event.held_on
        if "held_on" in metadata:
            try:
                held_on = date.fromisoformat(metadata["held_on"]) if metadata["held_on"] else None
            except ValueError as exception:
                raise ValueError("Укажите корректную дату проведения.") from exception
        city = (metadata.get("city") or None) if "city" in metadata else event.city
        if city and (len(city) > 120 or "\x00" in city):
            raise ValueError("Укажите город длиной до 120 символов.")
        config = parse_event_rating(values)
        # Keep a default formula dynamic when only the flag type changed.
        if config == default_event_rating(target_time_type) or (event.rating_config is None and config == event.formula):
            config = None
        pace_config = parse_pace_rating(pace_values) if enabled else None
        updated, review_id = await run_in_threadpool(
            save_event_draft, event.id, account, target_time_type,
            action=action, config=config, pace_config=pace_config, splits_enabled=enabled,
            held_on=held_on, city=city, organizer=metadata.get("organizer", event.organizer_name),
            body=body, finish_guidance=finish_guidance, images=images, review=review, confirmed_team=confirmed_team,
            **sender,
        )
    except StarletteHTTPException as exception:
        if exception.status_code != 400:
            raise
        error, status_code = "Не удалось прочитать форму. Проверьте длину текста и размер вложений.", 422
    except ValueError as exception:
        error, status_code = str(exception), 422
    except (PsycopgError, RuntimeError):
        error, status_code = "Не удалось сохранить соревнование.", 503
    if error:
        return await run_in_threadpool(_event_response, request, event, values=values, pace_values=pace_values,
                                       splits_enabled=enabled, target_time_type=target_time_type, error=error,
                                       draft_settings=True, draft_metadata=metadata, review=review, status_code=status_code, body=body[:support.MAX_TEXT],
                                       finish_guidance=finish_guidance[:support.MAX_TEXT], confirmed_team=confirmed_team,
                                       sender=sender or None)
    if not updated:
        raise HTTPException(409, "Соревнование уже изменено. Обновите страницу.")
    if review:
        return RedirectResponse(f"/admin/support/moderation/{review.id}?saved=true", status_code=303)
    if review_id is not None:
        await run_in_threadpool(support._notify, review_id, moderation=True)
        return RedirectResponse(f"/events/{event_id}?notice=submitted", status_code=303)
    location = f"/events/{event_id}?notice=published" if action == "publish" else f"/events/{event_id}?notice=draft"
    if action == "save" and isinstance(confirmed_team, str) and re.fullmatch("[a-f0-9]{64}", confirmed_team):
        location = f"/events/{event_id}/draft?notice=draft&team={confirmed_team}"
    return RedirectResponse(location, status_code=303)


@app.post("/events/{event_id}/rating", response_class=HTMLResponse)
async def update_event_rating(request: Request, event_id: int):
    account = auth.require_write(request)
    event = await run_in_threadpool(_load_event_or_404, request, event_id)
    _require_event_editor(account, event)
    if not event.is_public:
        raise HTTPException(409, "Сохраните формулу на странице черновика.")
    form = await request.form()
    values = dict(form)
    try:
        config = parse_event_rating(values)
    except ValueError as error:
        return _event_response(request, event, values=values, error=str(error), status_code=422)
    try:
        updated = await run_in_threadpool(save_event_rating, event_id, config)
    except (PsycopgError, RuntimeError):
        return _event_response(
            request, event, values=values,
            error="Не удалось сохранить формулу. Настройки остались в форме — попробуйте ещё раз.",
            status_code=503,
        )
    if not updated:
        raise HTTPException(404, "Соревнование не найдено.")
    return RedirectResponse(f"/events/{event_id}?saved=true", status_code=303)


@app.post("/events/{event_id}/pace-rating", response_class=HTMLResponse)
async def update_event_pace_rating(request: Request, event_id: int):
    account = auth.require_write(request)
    event = await run_in_threadpool(_load_event_or_404, request, event_id)
    _require_event_editor(account, event)
    if not event.is_public:
        raise HTTPException(409, "Сохраните настройки на странице черновика.")
    values = dict(await request.form())
    submitted = values.pop("splits_enabled", None)
    if submitted not in (None, "true", "false"):
        raise HTTPException(422, "Некорректный режим учёта отсечек.")
    enabled = None if submitted is None else submitted == "true"
    try:
        config = parse_pace_rating(values) if enabled is None or (enabled and values) else None
    except ValueError as error:
        return _event_response(request, event, pace_values=values, splits_enabled=enabled, error=str(error), status_code=422)
    try:
        updated = await run_in_threadpool(save_event_pace_rating, event_id, config, splits_enabled=enabled)
    except (PsycopgError, RuntimeError):
        return _event_response(
            request, event, pace_values=values or None, splits_enabled=enabled,
            error="Не удалось сохранить оценку темпа. Настройки остались в форме — попробуйте ещё раз.",
            status_code=503,
        )
    if not updated:
        raise HTTPException(404, "Соревнование не найдено.")
    return RedirectResponse(f"/events/{event_id}?saved=true#pace-rating", status_code=303)


def _load_result_or_404(request: Request, result_id: int):
    try:
        details = get_result_details(result_id)
    except (PsycopgError, RuntimeError) as error:
        raise HTTPException(503, "Не удалось загрузить результат. Попробуйте позже.") from error
    if details is None or not _can_view_event(request, details.event) or (
        details.result.status == ResultStatus.HIDDEN and not _is_admin(request)
    ):
        raise HTTPException(404, "Результат не найден.")
    return details


REPORT_MAX_LENGTH = 2000


def _result_response(request, details, filters, *, review=None,
                     target_time=None, ideal_finish_time=None, error=None, saved=False, status_code=200,
                     report_error=None, report_input=None):
    source_url, source_event_url = _result_source_links(details.source_url)
    stored_ideal = details.result.ideal_finish_time
    displayed_ideal = format_target_time(stored_ideal) if stored_ideal and not details.result.is_dnf else ""
    account = auth.request_account(request)
    if review and review.event_id != details.event.id:
        raise HTTPException(409, "Выступление не относится к этой заявке.")
    edit = f"?edit_review={review.id}" if review else ""
    return templates.TemplateResponse(
        request=request, name="result.html",
        context={
            "details": details, "result": details.result, "event": details.event,
            "can_edit_event": (
                (details.event.is_public or details.event.is_draft or review is not None)
                and details.result.status == ResultStatus.AVAILABLE and _can_edit_event(request, details.event)
            ),
            "source_url": source_url, "source_event_url": source_event_url,
            "finish_config": asdict(details.event.formula),
            "pace_config": asdict(details.event.pace_formula),
            "back_url": f"/events/{details.event.id}{edit}#team" if not details.event.is_public or details.event.is_outdated else filters.url(),
            "edit_url": filters.url(f"/results/{details.result.id}/target-time", **({"edit_review": review.id} if review else {})),
            "target_time_value": details.result.target_time_display if target_time is None else target_time,
            "ideal_finish_time_display": displayed_ideal,
            "ideal_finish_time_value": displayed_ideal if ideal_finish_time is None else ideal_finish_time,
            "error": error, "saved": saved,
            "can_write_report": bool(account and account.pacemaker_id == details.pacemaker_id
                                     and details.result.visibility_status == EventStatus.AVAILABLE
                                     and details.event.reports_enabled),
            "report_error": report_error,
            "report_input": details.report_text if report_input is None else report_input,
            "report_url": filters.url(f"/results/{details.result.id}/report") + "#performance-report",
            "report_max_length": REPORT_MAX_LENGTH,
        },
        status_code=status_code,
    )


@app.get("/results/{result_id}", response_class=HTMLResponse)
def result_page(
    request: Request, result_id: int,
    filters: Filters, review: ReviewEditor,
    saved: bool = False,
):
    return _result_response(request, _load_result_or_404(request, result_id),
                            filters, saved=saved, review=review)


@app.post("/results/{result_id}/report", response_class=HTMLResponse)
def update_performance_report(
    request: Request, result_id: int, filters: Filters,
    action: Annotated[Literal["save", "delete"], Form()],
    report: Annotated[str, Form(max_length=REPORT_MAX_LENGTH)] = "",
):
    account = auth.require_write(request)
    details = _load_result_or_404(request, result_id)
    own_performance = account.pacemaker_id == details.pacemaker_id
    if not (own_performance or action == "delete" and account.is_admin):
        raise HTTPException(403, "Добавить комментарий может только пейсмейкер этого выступления.")
    if details.result.visibility_status != EventStatus.AVAILABLE or not details.event.reports_enabled:
        raise HTTPException(409, "Комментарии для этого выступления недоступны.")
    report = report.strip()
    if action == "save" and (not report or "\x00" in report):
        return _result_response(request, details, filters, report_input=report,
                                report_error="Введите текст комментария.", status_code=422)
    try:
        changed = save_performance_report(result_id, account.id, report if action == "save" else None)
    except (PsycopgError, RuntimeError):
        return _result_response(request, details, filters, report_input=report,
                                report_error="Не удалось сохранить изменение. Попробуйте ещё раз.", status_code=503)
    if changed is None:
        raise HTTPException(409, "Доступ к комментарию изменился. Обновите страницу.")
    result_path = f"/results/{result_id}#performance-report"
    if changed and action == "save":
        support.send_telegram_notification(
            f"Комментарий пейсмейкера к выступлению\n{details.athlete_name} · {details.event.name}\n\n{report}",
            f"https://pacersreg.ru{result_path}",
            button_text="Открыть комментарий",
        )
    return RedirectResponse(filters.url(f"/results/{result_id}") + "#performance-report", status_code=303)


@app.post("/results/{result_id}/visibility")
def update_result_visibility(request: Request, result_id: int,
                             action: Annotated[Literal["hide", "restore"], Form()],
                             reason: Annotated[str, Form(max_length=500)] = ""):
    return _change_visibility(request, 'result', result_id, f'/results/{result_id}', action, reason)


@app.post("/results/{result_id}/target-time", response_class=HTMLResponse)
def edit_result_target_time(
    request: Request, result_id: int, review: ReviewEditor,
    target_time: Annotated[str, Form(max_length=20)],
    previous_target_time: Annotated[str, Form(max_length=20)],
    filters: Filters,
    target_time_format: Annotated[Literal["duration"] | None, Form()] = None,
    ideal_finish_time: Annotated[str | None, Form(max_length=20)] = None,
    previous_ideal_finish_time: Annotated[str | None, Form(max_length=20)] = None,
    edit_ideal: Annotated[bool, Form()] = False,
):
    account = auth.require_write(request)
    details = _load_result_or_404(request, result_id)
    _require_event_editor(account, details.event)
    if (not review and details.event.status not in (EventStatus.AVAILABLE, EventStatus.DRAFT)) or details.result.status == ResultStatus.HIDDEN:
        raise HTTPException(409, "Результат пока недоступен для редактирования.")
    target_time = target_time.strip()
    if edit_ideal or ideal_finish_time is not None:
        ideal_finish_time = (ideal_finish_time or "").strip()
    minutes_seconds = target_time_format == "duration"
    try:
        target_time = normalize_target_time(target_time, minutes_seconds=minutes_seconds)
    except ValueError as error:
        return _result_response(
            request, details, filters, review=review, target_time=target_time, ideal_finish_time=ideal_finish_time,
            error=str(error), status_code=422,
        )
    if ideal_finish_time:
        try:
            ideal_finish_time = normalize_target_time(ideal_finish_time, minutes_seconds=minutes_seconds)
        except ValueError:
            return _result_response(
                request, details, filters, review=review, target_time=format_target_time(target_time), ideal_finish_time=ideal_finish_time,
                error="Укажите идеальное время финиша в формате ММ:СС или ЧЧ:ММ:СС.", status_code=422,
            )
    try:
        updated = update_result_target_time(
            result_id, target_time, previous_target_time, ideal_finish_time=ideal_finish_time,
            previous_ideal_finish_time=previous_ideal_finish_time or None, review=review,
        )
    except (PsycopgError, RuntimeError):
        return _result_response(
            request, details, filters, review=review, target_time=format_target_time(target_time),
            ideal_finish_time=format_target_time(ideal_finish_time) if ideal_finish_time else ideal_finish_time,
            error="Не удалось сохранить время. Проверьте текущее значение и попробуйте ещё раз.", status_code=503,
        )
    if not updated:
        details = _load_result_or_404(request, result_id)
        return _result_response(
            request, details, filters, review=review,
            error="Время уже изменено в другой вкладке. Проверьте текущие значения и повторите изменение.",
            status_code=409,
        )
    if review:
        return RedirectResponse(f"/events/{review.event_id}?edit_review={review.id}#team", status_code=303)
    return RedirectResponse(filters.url(f"/results/{result_id}", saved='true'), status_code=303)


@app.get("/add", response_class=HTMLResponse)
async def add_form(
    request: Request,
    result_url: Annotated[str | None, Query(max_length=500)] = None,
) -> HTMLResponse:
    return await _preview_result(request, result_url or "")


def _add_response(request, *, result_url="", result=None, event=None, published_event=None, error=None,
                  status_code=200, manual_match=None):
    return templates.TemplateResponse(
        request=request, name="add.html", status_code=status_code,
        context={"result": result, "error": error, "result_url": result_url, "event": event,
                 "published_event": published_event, "manual_match": manual_match},
    )


async def _preview_result(request: Request, result_url: str, *, team_event=None, review=None) -> HTMLResponse:
    result = event = error = None
    manual_match = None
    status_code = 200
    if result_url:
        try:
            result = await load_race_result(result_url)
            if team_event is not None:
                check_result_event(result, team_event)
            event = team_event or await run_in_threadpool(get_event_for_import, result, auth.request_account(request))
            if event and not _can_edit_event(request, event):
                if event.is_public:
                    return _add_response(request, result_url=result_url, published_event=event)
                return _add_response(request, result_url=result_url,
                                     error="Соревнование недоступно для добавления.", status_code=403)
            if event and event.status == EventStatus.PENDING_REVIEW and not review:
                if _is_admin(request):
                    raise ValueError("Соревнование на модерации. Откройте его по ссылке выше и нажмите «Редактировать».")
                raise ValueError("Соревнование на модерации. Добавление результатов пока недоступно.")
            if event and event.status == EventStatus.HIDDEN:
                raise ValueError("Восстановите соревнование перед добавлением результатов.")
            if event and event.target_time_type and not result.is_dnf:
                result = replace(result, target_time=guess_target_time(result.chip_time, event.target_time_type))
            if event and auth.request_account(request):
                manual_match = await run_in_threadpool(get_manual_import_match, event, result)
                if manual_match and (manual_match[1] is None or _is_admin(request)):
                    result = replace(result, target_time=manual_match[2])
                else:
                    manual_match = None
        except (InvalidResultUrl, ValueError) as exception:
            error, status_code = str(exception), 422
        except ResultImportError as exception:
            error, status_code = str(exception), 502
        except (PsycopgError, RuntimeError):
            error, status_code = "Не удалось загрузить соревнование. Попробуйте ещё раз.", 503
    if error:
        result = None
    if team_event is not None:
        return await run_in_threadpool(_event_response, request, team_event, result=result, review=review,
                                       result_url=result_url, error=error, status_code=status_code, manual_match=manual_match)
    return _add_response(request, result_url=result_url, result=result, event=event,
                         error=error, status_code=status_code, manual_match=manual_match)


@app.post("/add", response_class=HTMLResponse)
async def add_result(
    request: Request,
    result_url: Annotated[str, Form(min_length=1, max_length=500)],
) -> HTMLResponse:
    return await _preview_result(request, result_url)


@app.post("/events/{event_id}/preview-result", response_class=HTMLResponse)
async def preview_team_result(
    request: Request, event_id: int, review: ReviewEditor,
    result_url: Annotated[str, Form(min_length=1, max_length=500)],
):
    account = auth.require_write(request)
    event = await run_in_threadpool(_load_event_or_404, request, event_id)
    _require_event_editor(account, event)
    if event.is_public and not account.is_admin:
        raise HTTPException(403, "Добавлять участников со страницы опубликованного соревнования может только администратор.")
    if not (event.is_draft or review or event.is_public):
        raise HTTPException(409, "Добавление участников на этой странице недоступно.")
    return await _preview_result(request, result_url, team_event=event, review=review)


@app.post("/results", response_class=HTMLResponse)
async def save_result(
    request: Request, review: ReviewEditor,
    result_url: Annotated[str, Form(min_length=1, max_length=500)],
    target_time: Annotated[str, Form(max_length=20)],
    target_time_format: Annotated[Literal["duration"] | None, Form()] = None,
    event_id: Annotated[int | None, Form(gt=0)] = None,
    complete_manual_id: Annotated[int | None, Form(gt=0, lt=2**63)] = None,
) -> HTMLResponse:
    account = auth.require_write(request)
    event = None
    if event_id is not None:
        event = await run_in_threadpool(_load_event_or_404, request, event_id)
        _require_event_editor(account, event)
    try:
        target_time = normalize_target_time(target_time, minutes_seconds=target_time_format == "duration")
        result = await load_race_result(result_url)
        completion = {"complete_manual_id": complete_manual_id} if complete_manual_id is not None else {}
        if review:
            completion["review"] = review
        saved = await run_in_threadpool(save_race_result, result, target_time, account, event_id=event_id, **completion)
    except EventAccessError as exception:
        if not exception.event.is_public:
            raise HTTPException(404, "Соревнование не найдено.") from None
        return _add_response(request, result_url=result_url, published_event=exception.event, status_code=403)
    except PermissionError as exception:
        raise HTTPException(403, str(exception)) from None
    except (InvalidResultUrl, ValueError) as exception:
        error, status_code = str(exception), 422
    except ResultImportError as exception:
        error, status_code = str(exception), 502
    except (PsycopgError, RuntimeError):
        error, status_code = "Не удалось сохранить результат. Попробуйте ещё раз.", 503
    else:
        return result_redirect(saved, from_team=event_id is not None, review=review)
    if event and (event.is_draft or review or (event.is_public and account.is_admin)):
        return await run_in_threadpool(_event_response, request, event, error=error, review=review,
                                       result_url=result_url, status_code=status_code)
    return _add_response(request, result_url=result_url, event=event, error=error, status_code=status_code)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> JSONResponse:
    try:
        check_database()
    except (PsycopgError, RuntimeError):
        return JSONResponse(status_code=503, content={"status": "unavailable"})

    return JSONResponse(content={"status": "ok"})
