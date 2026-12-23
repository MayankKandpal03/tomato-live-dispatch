from datetime import UTC, datetime


# ADDED: Test clocks can advance without waiting on real time.
class Clock:
    def now(self) -> datetime:
        return datetime.now(UTC)
