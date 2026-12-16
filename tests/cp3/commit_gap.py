"""Chạy bên trong container pipeline với database tạm do test-recovery tạo."""
import os
from unittest.mock import patch

import psycopg

from tests.support import ACCOUNTS, Pipeline, account
from day28_pipeline.steps.publish import write_serving


def stored():
    with psycopg.connect(connect_timeout=5) as connection:
        return connection.execute(
            "SELECT credit_vnd, gold_version FROM serving.account_features WHERE account_id = 'C-1'"
        ).fetchone()


def check():
    if not os.environ["PGDATABASE"].startswith("cp3_gap_"):
        raise RuntimeError("Chỉ chạy trên database thử riêng")
    pipeline = Pipeline()
    try:
        pipeline.write = write_serving
        pipeline.seed()
        pipeline.dag()
        old = pipeline.latest()
        put = pipeline.lake.put

        def interrupt(path, value):
            if path == "manifests/latest.json":
                raise InterruptedError("Dừng ngay trước khi ghi manifest")
            return put(path, value)

        pipeline.kafka.send(ACCOUNTS, "u", account(1, 300_000_000))
        with patch.object(pipeline.lake, "put", interrupt):
            try:
                pipeline.dag()
            except InterruptedError:
                pass
            else:
                raise AssertionError("Chưa ngắt được bước publish")
        amount, version = stored()
        assert amount == 300_000_000 and version > old["gold_version"]
        assert pipeline.latest() == old
        print(f"Sau commit: serving v{version}, manifest v{old['gold_version']}")
        retry = pipeline.dag()
        assert not retry["bronze"]["changed"] and retry["bronze"]["pending"]
        assert stored() == (amount, version)
        assert pipeline.latest()["gold_version"] == version
        assert pipeline.facts()["C-1"]["credit_vnd"] == amount
        print(f"Chạy lại: serving và manifest cùng v{version}, hạn mức {amount} VND")
    finally:
        pipeline.folder.cleanup()


if __name__ == "__main__":
    check()
