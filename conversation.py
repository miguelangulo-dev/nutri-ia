"""
conversation.py — Máquina de estados del Canal 1 (usuarios).

Cada mensaje entrante: se lee el estado actual del usuario, se valida la
respuesta, se guarda, se avanza al siguiente estado y se devuelve la
pregunta siguiente (lista de Out). main.py envía esos mensajes DESPUÉS de
confirmar la transacción en la base de datos.

Orden del flujo:
  Idioma → [Rol, si Canal 2 activo] → Aviso de privacidad → Alias → Edad →
  Sexo → Peso → Estatura → Cintura → Actividad → Meta → Aviso educativo →
  Declaración bajo protesta → Flexi-Menú (4 categorías) → Pago → Guía →
  Check-in semanal
"""
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import b2b
import checkin
from audit import log_event, record_consent
from config import get_settings
from feature_flags import b2b_enabled
from messages import t
from models import (
    ActivityLevel, AuditLog, ConsentType, Goal, GuidePlan, HealthProfile, Language, Sex, User,
)
from catalog import DEFAULT_REGION, load as load_catalog, region_for_phone
from nutrition import bmi
from pdf_guide import guide_out
from payments import expire_pending_guide_links, guide_checkout_url, load_plan
from states import S, parse_number
from whatsapp import Inbound, Out, buttons, list_menu, text

# Estado → (categoría del Flexi-Menú, estado siguiente)
FOOD_FLOW = {
    S.FOOD_PROTEIN: ("protein", S.FOOD_CARB),
    S.FOOD_CARB: ("carb", S.FOOD_VEG),
    S.FOOD_VEG: ("veg", S.FOOD_FRUIT),
    S.FOOD_FRUIT: ("fruit", S.FOOD_FAT),
    S.FOOD_FAT: ("fat", S.FOOD_DAIRY),
    S.FOOD_DAIRY: ("dairy", S.FOOD_FLEX),
    S.FOOD_FLEX: ("flex", None),
}
OPTIONAL_GROUPS = {"flex"}   # Los demás grupos piden al menos un alimento

# Rangos válidos: (mínimo, máximo, unidad)
RANGES = {S.WEIGHT: (30, 300, "kg"), S.HEIGHT: (120, 230, "cm"), S.WAIST: (40, 200, "cm")}


def _lang(user: User) -> str:
    return (user.language or Language.ES).value


def privacy_text(lang: str) -> str:
    s = get_settings()
    return t("privacy", lang, company=s.company_legal_name, email=s.support_email, url=s.privacy_notice_url)


def food_menu(state: str, lang: str, chosen: list[str], region: str) -> list[Out]:
    """Menú numerado 1–9. El usuario contesta con dígitos (37, 3 7 o 3,7) y 0 = listo."""
    category = FOOD_FLOW[state][0]
    items = load_catalog(region)[category]
    lines = [t(f"food_{category}", lang), ""]
    for n, f in enumerate(items, 1):
        mark = "✅ " if f.code in chosen else ""
        lines.append(f"*{n}.* {mark}{f.name(lang)}")
    if chosen:
        names = {f.code: f.name(lang) for f in items}
        lines += ["", t("food_chosen", lang, items=", ".join(names[c] for c in chosen if c in names))]
    lines += ["", t("food_how", lang)]
    return [text("\n".join(lines))]


def parse_digits(raw: str) -> tuple[list[int], bool]:
    """'37', '3 7' o '3,7' → ([3, 7], False). Un 0 en el mensaje = listo."""
    digits = [int(d) for d in re.findall(r"\d", raw or "")]
    return [d for d in digits if d > 0], 0 in digits


def ask(state: str, lang: str, chosen: list[str] | None = None, region: str = DEFAULT_REGION) -> list[Out]:
    """Pregunta correspondiente a cada estado."""
    if state == S.LANG:
        return [buttons(t("choose_language", "es"), [("lang_es", "Español"), ("lang_en", "English")])]
    if state == S.ROLE:
        return [buttons(t("choose_role", lang),
                        [("role_user", t("role_user", lang)), ("role_pro", t("role_pro", lang))])]
    if state == S.PRIVACY:
        return [buttons(privacy_text(lang),
                        [("accept", t("btn_accept", lang)), ("decline", t("btn_decline", lang))])]
    if state == S.ALIAS:
        return [text(t("ask_alias", lang))]
    if state == S.AGE:
        return [text(t("ask_age", lang))]
    if state == S.SEX:
        return [buttons(t("ask_sex", lang),
                        [(Sex.FEMALE.value, t("sex_female", lang)), (Sex.MALE.value, t("sex_male", lang))])]
    if state == S.WEIGHT:
        return [text(t("ask_weight", lang))]
    if state == S.HEIGHT:
        return [text(t("ask_height", lang))]
    if state == S.WAIST:
        return [text(t("ask_waist", lang))]
    if state == S.ACTIVITY:
        return [list_menu(t("ask_activity", lang), t("btn_options", lang),
                          [(a.value, t(f"act_{a.value}", lang)) for a in ActivityLevel])]
    if state == S.GOAL:
        return [buttons(t("ask_goal", lang), [(g.value, t(f"goal_{g.value}", lang)) for g in Goal])]
    if state == S.DISCLAIMER:
        return [buttons(t("disclaimer", lang),
                        [("accept", t("btn_accept", lang)), ("decline", t("btn_decline", lang))])]
    if state == S.SWORN:
        return [buttons(t("sworn", lang),
                        [("yes", t("btn_yes_cond", lang)), ("no", t("btn_no_cond", lang))])]
    if state == S.REFERRAL_CITY:
        return [text(t("referral_ask_city", lang))]
    if state in FOOD_FLOW:
        return food_menu(state, lang, chosen or [], region)
    return []


async def get_profile(session: AsyncSession, user: User) -> HealthProfile:
    profile = await session.scalar(
        select(HealthProfile).where(HealthProfile.user_id == user.id).with_for_update()
    )
    if profile is None:
        profile = HealthProfile(id=uuid.uuid4(), user_id=user.id, food_choices={})
        session.add(profile)
    return profile


CANCEL_WORDS = {"cancelar", "cancel"}

# Estados en los que CANCELAR reinicia el flujo (antes de que exista una guía pagada)
_RESTARTABLE = {
    S.START, S.LANG, S.ROLE, S.PRIVACY, S.ALIAS, S.AGE, S.SEX, S.WEIGHT, S.HEIGHT,
    S.WAIST, S.ACTIVITY, S.GOAL, S.DISCLAIMER, S.SWORN, S.REFERRAL_CITY,
    S.FOOD_PROTEIN, S.FOOD_CARB, S.FOOD_VEG, S.FOOD_FRUIT, S.FOOD_FAT, S.FOOD_DAIRY, S.FOOD_FLEX,
    S.AWAITING_PAYMENT,
}


async def _cancel(session: AsyncSession, user: User, lang: str) -> list[Out]:
    """CANCELAR:
    - Antes del pago: borra lo capturado en el perfil, invalida enlaces de pago
      pendientes y vuelve a la elección de idioma.
    - Durante el check-in: cancela solo el check-in; la guía pagada sigue activa.
    - Con guía pagada o seguimiento terminado: no borra nada.
    - Bloqueado (edad o condiciones declaradas): se desbloquea y reinicia; el
      bloqueo anterior queda registrado en la auditoría.
    Los consentimientos ya registrados se conservan (auditoría inmutable)."""
    st = user.state

    if user.is_blocked:
        log_event(session, "user.unblocked_by_cancel", user.id, previous_reason=user.blocked_reason)
        user.is_blocked = False
        user.blocked_reason = None
        st = S.START  # Se trata como flujo sin pagar: se reinicia completo

    if st == S.CHECKIN_WEIGHT:
        _back_to_guide(user)
        log_event(session, "flow.cancelled", user.id, from_state=st)
        return [text(t("cancel_checkin", lang))] + _guide_menu(user, lang)

    if st == S.NEW_GUIDE_CONFIRM:
        _back_to_guide(user)
        return [text(t("cancel_back_to_guide", lang))] + _guide_menu(user, lang)

    if st not in _RESTARTABLE:
        return [text(t("cancel_paid", lang))] + _guide_menu(user, lang)

    if st == S.AWAITING_PAYMENT:
        await expire_pending_guide_links(session, user)

    has_guide = await _latest_plan(session, user) is not None
    await _reset_flow(session, user, keep_alias=has_guide)
    log_event(session, "flow.cancelled", user.id, from_state=st)

    # Nadie se queda sin su guía: si ya había pagado una, vuelve a ella
    if has_guide:
        _back_to_guide(user)
        return [text(t("cancel_back_to_guide", lang))] + _guide_menu(user, lang)
    return [text(t("cancelled", lang))] + ask(S.LANG, lang)


async def _reset_flow(session: AsyncSession, user: User, keep_alias: bool = False) -> None:
    """Borra lo capturado y vuelve a la elección de idioma. Las guías ya pagadas,
    los pagos y la auditoría se conservan."""
    profile = await session.scalar(
        select(HealthProfile).where(HealthProfile.user_id == user.id).with_for_update()
    )
    if profile is not None:
        # Minimización de datos: se descarta lo capturado en el flujo anterior
        profile.age = profile.sex = profile.activity_level = profile.goal = None
        profile.weight_kg = profile.height_cm = profile.waist_cm = None
        profile.food_choices = {}
    if not keep_alias:   # Quien ya tiene guía conserva su alias (aparece en su PDF)
        user.alias = None
    user.state = S.LANG


GUIDE_WORDS = {"guia", "guía", "guide", "reenviar guia", "reenviar guía", "resend guide"}
NEW_GUIDE_WORDS = {"nueva guia", "nueva guía", "new guide"}
FOLLOWUP_WORDS = {"seguimiento", "follow-up", "follow up", "followup"}
WEIGHT_PREFIXES = ("peso", "weight")
MAX_FREE_RESENDS = 1   # Reenvíos gratuitos por guía; después, contacto con la empresa


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _followup_active(user: User) -> bool:
    return bool(user.followup_until and user.followup_until > _now())


def _back_to_guide(user: User) -> None:
    """Regresa al usuario a su guía pagada, con o sin seguimiento vigente."""
    user.state = S.ACTIVE if _followup_active(user) else S.FINISHED


def _guide_menu(user: User, lang: str) -> list[Out]:
    """Menú con botones para quien ya tiene una guía pagada."""
    if _followup_active(user):
        until = user.followup_until.astimezone(timezone.utc).strftime("%d/%m/%Y")
        return [buttons(t("guide_menu", lang, until=until), [
            ("menu_followup", t("btn_followup", lang)),
            ("menu_resend", t("btn_resend", lang)),
            ("menu_new", t("btn_new_guide", lang)),
        ])]
    return [buttons(t("followup_ended", lang), [
        ("menu_resend", t("btn_resend", lang)),
        ("menu_new", t("btn_new_guide", lang)),
    ])]


async def _latest_plan(session: AsyncSession, user: User) -> GuidePlan | None:
    return await session.scalar(
        select(GuidePlan).where(GuidePlan.user_id == user.id)
        .order_by(GuidePlan.created_at.desc()).limit(1)
    )


async def _send_guide(session: AsyncSession, user: User, lang: str) -> list[Out]:
    """Reenvía la guía vigente en PDF. Tope: MAX_FREE_RESENDS por guía (por si
    WhatsApp falló); después el usuario debe contactar a la empresa."""
    plan_row = await _latest_plan(session, user)
    if not plan_row:
        return _guide_menu(user, lang)
    used = await session.scalar(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.user_id == user.id,
            AuditLog.event_type == "guide.resent",
            AuditLog.created_at >= plan_row.created_at,
        )
    ) or 0
    if used >= MAX_FREE_RESENDS:
        return [text(t("resend_limit", lang, email=get_settings().support_email))]
    log_event(session, "guide.resent", user.id)
    return [guide_out(load_plan(plan_row.plan), lang, user.alias, get_settings().followup_weeks,
                      plan_row.created_at.date())]


def _block(session: AsyncSession, user: User, reason: str) -> None:
    user.is_blocked = True
    user.blocked_reason = reason
    user.state = S.BLOCKED
    log_event(session, "user.blocked", user.id, reason=reason)


async def handle(session: AsyncSession, user: User, inb: Inbound) -> list[Out]:
    s = get_settings()
    lang = _lang(user)
    ans = (inb.reply_id or inb.text).strip()
    low = ans.lower()
    st = user.state

    # ---------- Comando CANCELAR (disponible en cualquier momento) ----------
    # Decisión de negocio: CANCELAR también reinicia a usuarios bloqueados.
    # El bloqueo previo y su motivo quedan en audit_log, y cada nueva declaración
    # bajo protesta queda en consent_records: hay registro de ambas respuestas.
    if low.strip(" .!¡") in CANCEL_WORDS:
        return await _cancel(session, user, lang)

    if user.is_blocked:
        return [text(t("blocked", lang, email=s.support_email))]

    # ---------- Inicio e idioma ----------
    if st == S.START:
        user.state = S.LANG
        return ask(S.LANG, lang)

    if st == S.LANG:
        if ans == "lang_es" or low.startswith("es"):
            user.language = Language.ES
        elif ans == "lang_en" or low.startswith("en"):
            user.language = Language.EN
        else:
            return ask(S.LANG, lang)
        lang = user.language.value
        user.state = S.ROLE if await b2b_enabled(session) else S.PRIVACY
        return ask(user.state, lang)

    if st == S.ROLE:
        if ans == "role_pro":
            user.state = S.ROUTED_PRO
            return await b2b.start_registration(session, user)
        if ans == "role_user":
            user.state = S.PRIVACY
            return ask(S.PRIVACY, lang)
        return [text(t("use_buttons", lang))] + ask(S.ROLE, lang)

    if st == S.ROUTED_PRO:
        return [text(t("pro_unavailable", lang))]

    # ---------- Consentimiento (antes de cualquier dato sensible) ----------
    if st == S.PRIVACY:
        if ans not in ("accept", "decline"):
            return [text(t("use_buttons", lang))] + ask(S.PRIVACY, lang)
        accepted = ans == "accept"
        record_consent(session, user_id=user.id, consent_type=ConsentType.PRIVACY_NOTICE,
                       language=user.language, shown_text=privacy_text(lang),
                       response="ACCEPTED" if accepted else "DECLINED", wa_message_id=inb.message_id)
        if not accepted:
            user.state = S.START
            return [text(t("privacy_declined", lang))]
        user.state = S.ALIAS
        return ask(S.ALIAS, lang)

    profile = await get_profile(session, user)

    # ---------- Datos ----------
    if st == S.ALIAS:
        alias = inb.text.strip()
        if not 2 <= len(alias) <= 40:
            return [text(t("invalid_alias", lang))]
        user.alias = alias
        user.state = S.AGE
        return ask(S.AGE, lang)

    if st == S.AGE:
        n = parse_number(inb.text)
        if n is None or not 1 <= n <= 120:
            return [text(t("invalid_range", lang, lo=s.min_user_age, hi=s.max_user_age, unit=""))]
        age = int(n)
        if age < s.min_user_age:
            _block(session, user, "underage")   # La edad del menor NO se guarda
            return [text(t("underage", lang, min=s.min_user_age))]
        if age > s.max_user_age:
            _block(session, user, "age_over")
            return [text(t("age_over", lang, max=s.max_user_age))]
        profile.age = age
        user.state = S.SEX
        return ask(S.SEX, lang)

    if st == S.SEX:
        if ans not in (Sex.FEMALE.value, Sex.MALE.value):
            return [text(t("use_buttons", lang))] + ask(S.SEX, lang)
        profile.sex = Sex(ans)
        user.state = S.WEIGHT
        return ask(S.WEIGHT, lang)

    if st in RANGES:
        lo, hi, unit = RANGES[st]
        n = parse_number(inb.text)
        if n is not None and st == S.HEIGHT and n < 3:
            n *= 100  # Escribió metros (1.68) en vez de centímetros
        if n is None or not lo <= n <= hi:
            return [text(t("invalid_range", lang, lo=lo, hi=hi, unit=unit))]
        if st == S.WEIGHT:
            profile.weight_kg, user.state = n, S.HEIGHT
        elif st == S.HEIGHT:
            profile.height_cm, user.state = n, S.WAIST
        else:
            profile.waist_cm, user.state = n, S.ACTIVITY
        return ask(user.state, lang)

    if st == S.ACTIVITY:
        if ans not in {a.value for a in ActivityLevel}:
            return [text(t("use_buttons", lang))] + ask(S.ACTIVITY, lang)
        profile.activity_level = ActivityLevel(ans)
        user.state = S.GOAL
        return ask(S.GOAL, lang)

    if st == S.GOAL:
        if ans not in {g.value for g in Goal}:
            return [text(t("use_buttons", lang))] + ask(S.GOAL, lang)
        goal, outs = Goal(ans), []
        if goal == Goal.LOSE and bmi(profile.weight_kg, profile.height_cm) < 18.5:
            goal = Goal.MAINTAIN   # Seguridad: nunca un plan de pérdida con bajo peso
            outs.append(text(t("low_bmi_maintain", lang)))
        profile.goal = goal
        user.state = S.DISCLAIMER
        return outs + ask(S.DISCLAIMER, lang)

    # ---------- Aviso educativo y declaración bajo protesta ----------
    if st == S.DISCLAIMER:
        if ans not in ("accept", "decline"):
            return [text(t("use_buttons", lang))] + ask(S.DISCLAIMER, lang)
        accepted = ans == "accept"
        record_consent(session, user_id=user.id, consent_type=ConsentType.EDUCATIONAL_DISCLAIMER,
                       language=user.language, shown_text=t("disclaimer", lang),
                       response="ACCEPTED" if accepted else "DECLINED", wa_message_id=inb.message_id)
        if not accepted:
            return [text(t("disclaimer_declined", lang))] + ask(S.DISCLAIMER, lang)
        user.state = S.SWORN
        return ask(S.SWORN, lang)

    if st == S.SWORN:
        if ans not in ("yes", "no"):
            return [text(t("use_buttons", lang))] + ask(S.SWORN, lang)
        record_consent(session, user_id=user.id, consent_type=ConsentType.SWORN_STATEMENT,
                       language=user.language, shown_text=t("sworn", lang),
                       response=ans.upper(), wa_message_id=inb.message_id)
        if ans == "yes":
            if await b2b_enabled(session):
                user.state = S.REFERRAL_CITY
                return ask(S.REFERRAL_CITY, lang)
            _block(session, user, "pathology")
            return [text(t("pathology_block", lang))]
        user.state = S.FOOD_PROTEIN
        region = region_for_phone(user.wa_phone)   # Catálogo por LADA: 52 → MX, 1 → USA/CAN
        profile.food_choices = {"_region": region}
        return [text(t("food_intro", lang))] + ask(S.FOOD_PROTEIN, lang, [], region)

    if st == S.REFERRAL_CITY:
        return await b2b.refer_user(session, user, inb.text, lang)

    # ---------- Flexi-Menú ----------
    if st in FOOD_FLOW:
        category, next_state = FOOD_FLOW[st]
        choices = dict(profile.food_choices or {})
        region = choices.get("_region") or region_for_phone(user.wa_phone)
        choices["_region"] = region
        chosen = list(choices.get(category, []))
        items = load_catalog(region)[category]

        picks, done = parse_digits(inb.text)
        if not picks and not done:
            return [text(t("food_use_numbers", lang))] + ask(st, lang, chosen, region)
        for n in picks:
            if n <= len(items) and items[n - 1].code not in chosen:
                chosen.append(items[n - 1].code)
        choices[category] = chosen
        profile.food_choices = choices  # Nuevo dict para que SQLAlchemy detecte el cambio

        if done:
            if not chosen and category not in OPTIONAL_GROUPS:
                return [text(t("food_need_one", lang))] + ask(st, lang, chosen, region)
            if next_state:
                user.state = next_state
                return ask(next_state, lang, choices.get(FOOD_FLOW[next_state][0], []), region)
            # Fin del menú → pago
            url = await guide_checkout_url(session, user)
            user.state = S.AWAITING_PAYMENT
            price = s.guide_price_label_en if lang == "en" else s.guide_price_label_es
            return [text(t("payment_link", lang, weeks=s.followup_weeks, price=price, url=url))]

        return ask(st, lang, chosen, region)

    # ---------- Post-pago ----------
    if st == S.AWAITING_PAYMENT:
        url = await guide_checkout_url(session, user)
        return [text(t("awaiting_payment", lang, url=url))]

    if st in (S.ACTIVE, S.FINISHED):
        command = " ".join(low.strip(" .!¡¿?").split())
        if ans == "menu_resend" or command in GUIDE_WORDS:
            return await _send_guide(session, user, lang)
        if ans == "menu_new" or command in NEW_GUIDE_WORDS:
            user.state = S.NEW_GUIDE_CONFIRM
            return [buttons(t("new_guide_confirm", lang), [
                ("new_yes", t("btn_new_yes", lang)), ("new_no", t("btn_new_no", lang))])]
        if st == S.ACTIVE and (ans == "menu_followup" or command in FOLLOWUP_WORDS):
            if not _followup_active(user):
                _back_to_guide(user)
                return _guide_menu(user, lang)
            user.state = S.CHECKIN_WEIGHT
            return [text(t("ask_checkin_weight", lang))]
        if st == S.ACTIVE and command.startswith(WEIGHT_PREFIXES):   # Atajo: "PESO 72.5"
            if not _followup_active(user):
                _back_to_guide(user)
                return _guide_menu(user, lang)
            return await checkin.process_checkin(session, user, profile, inb, lang)
        _back_to_guide(user)   # Si el seguimiento ya venció, pasa a FINISHED
        return _guide_menu(user, lang)

    if st == S.NEW_GUIDE_CONFIRM:
        if ans == "new_yes":
            # Opción A: todos los datos otra vez + nuevo pago. El seguimiento anterior
            # sigue vigente hasta que se pague la guía nueva (si cancela, vuelve a él).
            await _reset_flow(session, user, keep_alias=True)
            log_event(session, "guide.new_requested", user.id)
            return [text(t("new_guide", lang))] + ask(S.LANG, lang)
        if ans == "new_no":
            _back_to_guide(user)
            return _guide_menu(user, lang)
        return [text(t("use_buttons", lang)), buttons(t("new_guide_confirm", lang), [
            ("new_yes", t("btn_new_yes", lang)), ("new_no", t("btn_new_no", lang))])]

    if st == S.CHECKIN_WEIGHT:
        if parse_number(inb.text) is None:
            return [text(t("ask_checkin_weight", lang))]
        return await checkin.process_checkin(session, user, profile, inb, lang)

    # Estado desconocido: reinicio seguro
    user.state = S.LANG
    return ask(S.LANG, lang)
