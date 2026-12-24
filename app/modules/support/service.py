# ADDED: Resolve identity before model access and recheck facts after inference.
import re
from math import ceil

from starlette.datastructures import State

from app.core.errors import AppError
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.orders import service as orders
from app.modules.orders.models import Status
from app.modules.support import repository
from app.modules.support.schemas import Answer, Question
from app.modules.support.tools import Tools

REASONS = {
    "PAYMENT_DELAY": "Payment confirmation took over three minutes.",
    "RESTAURANT_SLOW": "Preparation exceeded the restaurant estimate by over five minutes.",
    "NO_RIDER_AVAILABLE": "We are still looking for a rider.",
    "OFFERS_TIMING_OUT": "At least two rider offers expired or were declined.",
    "RIDER_SLOW_TO_RESTAURANT": "The rider is taking longer than expected to reach pickup.",
    "LONG_TRANSIT": "The trip from the restaurant is taking longer than expected.",
    "RIDER_OFFLINE": "The rider has stopped sending location updates.",
    "BATCH_DETOUR": "Another delivery on this route was completed first.",
    "UNKNOWN": "There is no confirmed explanation yet.",
}


def render(result: Answer, delay: bool, locale: str, promised: bool) -> str:
    hindi = locale == "hi"
    hinglish = locale == "hi-en"
    label = "ऑर्डर की स्थिति" if hindi else "Order ka status" if hinglish else "Order status"
    parts = [f"{label} {result.status}."]
    if result.eta_seconds:
        minutes = ceil(result.eta_seconds / 60)
        parts.append(
            f"लगभग {minutes} मिनट बाकी हैं।" if hindi else f"Estimated arrival in {minutes} min."
        )
    if delay and result.status not in (Status.CANCELLED, Status.DELIVERED):
        if result.delay_reason:
            parts.append(REASONS[result.delay_reason])
        elif promised:
            parts.append(
                "अभी देरी नहीं है।"
                if hindi
                else "The order is within its promised time and five-minute grace period."
            )
        else:
            parts.append("The restaurant has not confirmed a delivery time yet.")
    return " ".join(parts)


async def ask(state: State, actor: Actor, data: Question) -> Answer:
    if actor.role not in (Role.ADMIN, Role.CUSTOMER):
        raise AppError("FORBIDDEN", 403, "Customer or admin required")
    if actor.role == Role.ADMIN and not data.order_id:
        raise AppError("VALIDATION_ERROR", 422, "Specify an order")
    text = data.question.casefold()
    delay = bool(re.search(r"\b(late|delay\w*|slow|why|kyun|kyu|der)\b|देरी|देर|क्यों", text))
    if not delay and not re.search(
        r"\b(where|eta|location|track\w*|status|when|order|kaha\w*|kab)\b|कहाँ|कब|ऑर्डर", text
    ):
        return Answer(answer="I can help track your order or explain a delay.")
    locale = (
        "hi"
        if re.search("[ऀ-ॿ]", text)
        else "hi-en"
        if re.search(r"\b(kaha\w*|kab|hai|kyu\w*)\b", text)
        else "en"
    )
    ids = (
        []
        if data.order_id
        else await state.db.transaction(lambda s: repository.choices(s, actor.id))
    )
    if not ids and not data.order_id:
        return Answer(answer="You have no active orders.")
    uid = data.order_id or ids[0]
    await state.db.transaction(lambda s: orders.find(s, uid, actor))
    chosen = await state.llm.select(state.db, "explain delay" if delay else "track order", locale)
    names = chosen + ["get_order", "get_rider_eta"]
    if delay:
        names += ["get_timeline", "get_delay_analysis"]
    for _ in range(2):
        order = await state.db.transaction(lambda s: orders.find(s, uid, actor))
        result = await Tools(state, order).run(names)
        current = await state.db.transaction(lambda s: orders.find(s, uid, actor))
        if current.version == order.version:
            result.fallback = not chosen
            result.other_order_ids = ids[1:]
            result.answer = render(result, delay, locale, bool(order.promised_at))
            return result
    raise AppError("SERVICE_UNAVAILABLE", 503, "Order changed during lookup. Retry shortly.")
