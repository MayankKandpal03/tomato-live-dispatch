# ADDED: Resolve identity before model access and recheck facts after inference.
import re
from math import ceil

from starlette.datastructures import State

from app.core.errors import AppError
from app.core.metrics import support_answers
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.orders import service as orders
from app.modules.orders.models import Status
from app.modules.support import repository
from app.modules.support.schemas import Answer, Question
from app.modules.support.tools import Tools

# FIXED: Only the wording changes. Facts and the evidence code stay server-owned.
MESSAGES = {
    "PAYMENT_DELAY": (
        "Payment confirmation took over three minutes.",
        "भुगतान की पुष्टि में तीन मिनट से ज़्यादा लगे।",
        "Payment confirm hone mein teen minute se zyada lage.",
    ),
    "RESTAURANT_SLOW": (
        "Preparation exceeded the restaurant estimate by over five minutes.",
        "खाना बनाने में अनुमान से पाँच मिनट ज़्यादा लगे।",
        "Khana banne mein estimate se paanch minute zyada lage.",
    ),
    "NO_RIDER_AVAILABLE": (
        "We are still looking for a rider.",
        "हम अभी राइडर ढूँढ रहे हैं।",
        "Hum abhi rider dhoond rahe hain.",
    ),
    "OFFERS_TIMING_OUT": (
        "At least two rider offers expired or were declined.",
        "कम से कम दो ऑफ़र अस्वीकार हुए या उनकी समय सीमा बीत गई।",
        "Kam se kam do offers decline ya expire hue.",
    ),
    "RIDER_SLOW_TO_RESTAURANT": (
        "The rider is taking longer than expected to reach pickup.",
        "राइडर को रेस्तराँ पहुँचने में देरी हुई है।",
        "Rider ko restaurant pahunchne mein der hui hai.",
    ),
    "LONG_TRANSIT": (
        "The trip from the restaurant is taking longer than expected.",
        "रेस्तराँ से आने में अनुमान से अधिक समय लग रहा है।",
        "Restaurant se aane mein zyada waqt lag raha hai.",
    ),
    "RIDER_OFFLINE": (
        "The rider has stopped sending location updates.",
        "राइडर की लोकेशन मिलना बंद हो गई है।",
        "Rider ki location nahi mil rahi.",
    ),
    "BATCH_DETOUR": (
        "Another delivery on this route was completed first.",
        "इस रास्ते में एक और डिलीवरी पहले हुई।",
        "Is route par ek aur delivery pehle hui.",
    ),
    "UNKNOWN": (
        "There is no confirmed explanation yet.",
        "अभी कारण की पुष्टि नहीं हुई है।",
        "Karan abhi confirm nahi hua.",
    ),
    "ON_TIME": (
        "The order is within its promised time and five-minute grace period.",
        "अभी देरी नहीं है।",
        "Abhi der nahi hui hai.",
    ),
    "NO_PROMISE": (
        "The restaurant has not confirmed a delivery time yet.",
        "रेस्तराँ ने अभी समय की पुष्टि नहीं की है।",
        "Restaurant ne abhi time confirm nahi kiya.",
    ),
    "UNRELATED": (
        "I can help track your order or explain a delay.",
        "मैं ऑर्डर की स्थिति या देरी का कारण बता सकता हूँ।",
        "Main order ka status ya deri ka karan bata sakta hoon.",
    ),
    "EMPTY": (
        "You have no orders yet.",
        "आपका अभी कोई ऑर्डर नहीं है।",
        "Aapka abhi koi order nahi hai.",
    ),
}


def render(result: Answer, delay: bool, language: int, promised: bool) -> str:
    label = ("Order status", "ऑर्डर की स्थिति", "Order ka status")[language]
    parts = [f"{label} {result.status}."]
    if result.eta_seconds:
        minutes = ceil(result.eta_seconds / 60)
        parts.append(
            (
                f"Estimated arrival in {minutes} min.",
                f"लगभग {minutes} मिनट बाकी हैं।",
                f"Lagbhag {minutes} minute baaki hain.",
            )[language]
        )
    if delay and result.status not in (Status.CANCELLED, Status.DELIVERED):
        reason = result.delay_reason or ("ON_TIME" if promised else "NO_PROMISE")
        parts.append(MESSAGES[reason][language])
    return " ".join(parts)


async def ask(state: State, actor: Actor, data: Question) -> Answer:
    if actor.role not in (Role.ADMIN, Role.CUSTOMER):
        raise AppError("FORBIDDEN", 403, "Customer or admin required")
    if actor.role == Role.ADMIN and not data.order_id:
        raise AppError("VALIDATION_ERROR", 422, "Specify an order")
    text = data.question.casefold()
    locale = (
        "hi"
        if re.search("[ऀ-ॿ]", text)
        else "hi-en"
        if re.search(r"\b(kaha\w*|kab|hai|kyu\w*|mera|deri?)\b", text)
        else "en"
    )
    language = ("en", "hi", "hi-en").index(locale)
    delay = bool(re.search(r"\b(late|delay\w*|slow|deri?)\b|देरी|देर", text))
    topic = re.search(
        r"\b(orders?|eta|deliver\w*|rider|food|track\w*|status|arriv\w*|how long will it take)\b|"
        r"ऑर्डर|डिलीवरी|राइडर|खाना",
        text,
    )
    short = re.fullmatch(
        r"(?:where is it|kaha\w* hai|kab aayega|कहाँ है|कब आएगा)[ ?!।]*",
        text,
    )
    # FIXED: A question about lateness is about the order, however it is phrased.
    if not (topic or delay or short):
        return Answer(answer=MESSAGES["UNRELATED"][language])
    ids = (
        []
        if data.order_id
        else await state.db.transaction(lambda s: repository.choices(s, actor.id))
    )
    if not ids and not data.order_id:
        ids = await state.db.transaction(lambda s: repository.latest(s, actor.id))
    if not ids and not data.order_id:
        return Answer(answer=MESSAGES["EMPTY"][language])
    uid = data.order_id or ids[0]
    # FIXED: Reuse the authorized read. The post-tool check still catches a stale version.
    current = await state.db.transaction(lambda s: orders.find(s, uid, actor))
    chosen = await state.llm.select(state.db, "explain delay" if delay else "track order", locale)
    names = chosen + ["get_order", "get_rider_eta"]
    if delay:
        names += ["get_timeline", "get_delay_analysis"]
    for _ in range(2):
        order = current
        result = await Tools(state, order).run(names)
        current = await state.db.transaction(lambda s: orders.find(s, uid, actor))
        if current.version == order.version:
            result.fallback = not chosen
            support_answers.labels("provider" if chosen else "fallback").inc()
            result.other_order_ids = ids[1:]
            result.answer = render(result, delay, language, bool(order.promised_at))
            return result
    raise AppError("SERVICE_UNAVAILABLE", 503, "Order changed during lookup. Retry shortly.")
