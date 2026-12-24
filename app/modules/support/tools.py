# ADDED: Each tool is bound to one authorized order. No model-supplied identifiers.
from redis.exceptions import RedisError
from starlette.datastructures import State

from app.modules.orders import service as orders
from app.modules.orders.eta import eta
from app.modules.orders.models import Order, Status
from app.modules.riders.location_store import position
from app.modules.support import repository
from app.modules.support.delay_classifier import classify
from app.modules.support.schemas import Answer


class Tools:
    def __init__(self, state: State, order: Order) -> None:
        self.state = state
        self.order = order
        self.result = Answer(order_id=order.id, answer="")
        self.offline = False
        self.history: list[str] = []

    async def get_order(self) -> None:
        self.result.status = self.order.status

    async def get_timeline(self) -> None:
        self.history = await self.state.db.transaction(
            lambda s: repository.timeline(s, self.order.id)
        )

    async def get_rider_eta(self) -> None:
        order = self.order
        now = self.state.clock.now()
        settings = self.state.settings
        if order.rider_id and order.status in (Status.READY, Status.PICKED_UP):
            try:
                sample = await position(
                    self.state.redis, order.rider_id, now, settings.rider_offline_seconds
                )
                self.offline = not sample or not sample.seen_at
                if sample and sample.seen_at:
                    self.result.rider = sample.point
            except RedisError:
                self.result.rider = None
        self.result.eta_seconds = eta(
            orders.view(order, now, settings), now, settings, self.result.rider
        )

    async def get_delay_analysis(self) -> None:
        order = self.order
        offers = await self.state.db.transaction(lambda s: repository.outcomes(s, [order.id]))
        other = order.batched_with
        detour = bool(
            other
            and await self.state.db.transaction(lambda s: repository.earlier_drops(s, [other]))
        )
        failed, metres = offers.get(order.id, (0, 0))
        evidence = classify(
            order,
            self.state.clock.now(),
            self.state.settings,
            failed,
            metres,
            self.offline,
            detour,
            "NO_RIDER_AVAILABLE" in self.history,
        )
        if evidence:
            self.result.delay_reason = evidence[0]

    async def run(self, names: list[str]) -> Answer:
        for tool in (
            self.get_order,
            self.get_timeline,
            self.get_rider_eta,
            self.get_delay_analysis,
        ):
            if tool.__name__ in names:
                await tool()
                self.result.tools_used.append(tool.__name__)
        return self.result
