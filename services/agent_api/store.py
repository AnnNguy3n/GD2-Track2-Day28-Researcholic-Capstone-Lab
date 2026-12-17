"""Bộ nhớ hội thoại trong Postgres, database agent, role agent_state. Kết nối lấy từ các biến PG* của container.

Khóa theo hội thoại là advisory lock của Postgres: hai request cùng hội thoại không chạy chồng lên nhau, kể cả khi có nhiều tiến trình.
Tiến trình chết thì kết nối đứt và khóa tự nhả, nên không có khóa kẹt sau khi khởi động lại."""
import contextlib

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

SETUP_LOCK = 2805


class Busy(Exception):
    """Hội thoại đang được một request khác xử lý."""


def pool(size):
    options = {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, "connect_timeout": 5, "options": "-c statement_timeout=15000"}
    return AsyncConnectionPool("", min_size=1, max_size=size, timeout=10, open=False, kwargs=options, check=AsyncConnectionPool.check_connection)


class Store:
    def __init__(self):
        # Tách hai pool: lượt chat giữ một kết nối để khóa hội thoại trong suốt thời gian chạy, dùng chung thì checkpoint có thể hết kết nối.
        self.locks, self.data = pool(8), pool(8)
        # None: chỉ khôi phục các kiểu dữ liệu an toàn có sẵn, không nạp lớp lạ từ nội dung checkpoint.
        self.saver = AsyncPostgresSaver(self.data, serde=JsonPlusSerializer(allowed_msgpack_modules=None))

    @contextlib.asynccontextmanager
    async def opened(self):
        async with contextlib.AsyncExitStack() as stack:
            for item in (self.locks, self.data):
                await item.open(wait=True, timeout=30)
                stack.push_async_callback(item.close)
            async with self.locks.connection() as connection:  # hai bản cùng khởi động thì lần lượt tạo bảng
                await connection.execute("SET statement_timeout = 60000")
                await connection.execute("SELECT pg_advisory_lock(%s)", [SETUP_LOCK])
                try:
                    await self.saver.setup()
                finally:
                    await connection.execute("SELECT pg_advisory_unlock(%s)", [SETUP_LOCK])
                    await connection.execute("RESET statement_timeout")
            yield self

    @contextlib.asynccontextmanager
    async def exclusive(self, thread_key):
        async with self.locks.connection() as connection:
            row = await (await connection.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 28)) AS ok", [thread_key])).fetchone()
            if not row["ok"]:
                raise Busy
            try:
                yield
            finally:
                try:
                    await connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 28))", [thread_key])
                except BaseException:  # không nhả được thì bỏ hẳn kết nối, nếu không khóa còn nằm lại trong pool
                    await connection.close()
                    raise
