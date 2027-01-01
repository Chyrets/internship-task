import asyncio
import logging
import signal

from sqlalchemy.exc import SQLAlchemyError

from app.db.session import sessionmanager
from app.events import dispatch_event
from libs.outbox.relay import publish_next

logger = logging.getLogger(__name__)
POLL_INTERVAL = 1


async def run_worker() -> None:
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    sessionmanager.init()
    try:
        while not stop.is_set():
            try:
                async with sessionmanager.session() as session:
                    if await publish_next(session, dispatch_event):
                        continue
            except (SQLAlchemyError, OSError):
                logger.exception("Could not poll the outbox")

            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_INTERVAL)
            except TimeoutError:
                pass
    finally:
        await sessionmanager.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())
