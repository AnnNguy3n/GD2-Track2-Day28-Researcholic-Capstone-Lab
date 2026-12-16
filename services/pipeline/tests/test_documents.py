"""DAG tài liệu: thêm, sửa, xóa, khôi phục, contract chặn embed, và phục hồi khi embed lỗi giữa chừng."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from day28_pipeline import contract, registry, vector_index
from day28_pipeline.registry import NotReady, Rejected

from .support import Pipeline


def document(number, **more):
    return {"id": f"DOC-CREDIT-{number:02d}", "title": f"Quy định {number}", "category": "credit", "min_role": "viewer", "content": f"Nội dung {number}.", **more}


class FakeServices:
    """LiteLLM và Qdrant tối thiểu, đủ các lời gọi mà vector_index dùng."""

    def __init__(self):
        self.points, self.exists, self.embedded, self.fail_after = {}, False, [], None
        self.reply = lambda texts: [{"index": i, "embedding": [float(len(text) + 1)] + [1.0] * 383} for i, text in enumerate(texts)]

    def client(self):
        return httpx.Client(base_url="http://test", transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        path, body = request.url.path, json.loads(request.content or b"null")
        ok = lambda result: httpx.Response(200, json={"result": result})  # noqa: E731
        if path == "/v1/embeddings":
            if self.fail_after is not None and len(self.embedded) >= self.fail_after:
                return httpx.Response(503)
            self.embedded += body["input"]
            return httpx.Response(200, json={"data": list(reversed(self.reply(body["input"])))})
        if path.endswith("/exists"):
            return ok({"exists": self.exists})
        if path == "/collections/docs":
            self.exists = True
            return ok({"config": {"params": {"vectors": {"size": 384, "distance": "Cosine"}}}, "payload_schema": {}})
        if path.endswith("/points/scroll"):
            return ok({"points": [{"id": key, "payload": point["payload"]} for key, point in self.points.items()], "next_page_offset": None})
        if path.endswith("/points/count"):
            return ok({"count": len(self.points)})
        if path.endswith("/points/delete"):
            for key in body["points"]:
                del self.points[key]
        elif path.endswith("/points"):
            self.points |= {point["id"]: point for point in body["points"]}
        return ok({})


class Documents(unittest.TestCase):
    def setUp(self):
        self.p, self.services = Pipeline(), FakeServices()
        self.source = tempfile.TemporaryDirectory()
        self.addCleanup(self.source.cleanup)
        self.addCleanup(self.p.folder.cleanup)
        for patcher in (patch.dict(os.environ, DOCUMENTS_DIR=self.source.name), patch.object(vector_index, "qdrant", self.services.client),
                        patch.object(vector_index, "litellm", self.services.client)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for number in range(1, 21):
            self.write(document(number))

    def write(self, value, name=None):
        content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        (Path(self.source.name) / (name or f"{value['id']}.json")).write_text(content, encoding="utf-8")

    def remove(self, name):
        (Path(self.source.name) / name).unlink()

    def dag(self):
        results = {"docs_bronze": self.p.step("docs_bronze")}
        if results["docs_bronze"]["changed"] or results["docs_bronze"]["pending"]:
            for name in ("docs_silver", "docs_contract", "docs_embed"):
                results[name] = self.p.step(name)
        return results

    def indexed(self):
        return {point["payload"]["doc_id"]: point["payload"]["content"] for point in self.services.points.values()}

    def test_index_and_rerun(self):
        first = self.dag()
        self.assertEqual((first["docs_bronze"]["rows"], first["docs_embed"]["upserted"]), (20, 20))
        self.assertEqual(set(self.services.points), {vector_index.point_id(f"DOC-CREDIT-{n:02d}") for n in range(1, 21)})
        self.assertEqual(list(self.dag()), ["docs_bronze"])
        self.write(json.dumps(document(1), indent=4, ensure_ascii=False), "DOC-CREDIT-01.json")  # chỉ đổi cách trình bày
        self.assertEqual(list(self.dag()), ["docs_bronze"])
        self.assertFalse(self.p.step("docs_embed")["changed"])
        self.assertEqual(len(self.services.embedded), 40)  # mỗi tài liệu một tiêu đề và một đoạn nội dung, không nhúng lại

    def test_edit_delete_restore(self):
        self.dag()
        self.write(document(1, content="Bản mới."))
        self.assertEqual(self.dag()["docs_embed"]["upserted"], 1)
        self.assertEqual(self.indexed()["DOC-CREDIT-01"], "Bản mới.")
        self.write(document(1))  # nội dung cũ đã từng có trong Bronze
        self.dag()
        self.assertEqual(self.indexed()["DOC-CREDIT-01"], "Nội dung 1.")
        self.remove("DOC-CREDIT-02.json")  # lượt chỉ có xóa
        result = self.dag()
        self.assertEqual((result["docs_bronze"]["deleted"], result["docs_embed"]["deleted"]), (1, 1))
        self.assertNotIn("DOC-CREDIT-02", self.indexed())
        self.write(document(2))
        self.dag()
        self.assertEqual(len(self.indexed()), 20)
        self.assertEqual(self.p.lake.table("bronze/documents").count(), 24)

    def test_bad_document_blocks_embed(self):
        self.dag()
        before = self.indexed()
        cases = {
            "documents_schema": "{hỏng", "documents_id_format": document(1, id="DOC-1"), "documents_id_unique": document(2),
            "documents_title_not_blank": document(30, title=" "), "documents_content_not_blank": document(30, content=""),
            "documents_category_domain": document(30, category="hr"), "documents_min_role_domain": document(30, min_role="research"),
        }
        for check, value in cases.items():
            with self.subTest(check):
                self.write(value, "sai.json")
                with self.assertRaises(Rejected) as caught:
                    self.dag()
                self.assertIn(check, {f["check"] for f in caught.exception.body["failed"]})
                self.assertTrue(self.p.lake.get(caught.exception.body["quarantine"])["rows"])
                with self.assertRaises(NotReady):
                    self.p.step("docs_embed")
                self.assertEqual(self.indexed(), before)
        self.assertEqual({*cases, "documents_not_empty"}, {c["name"] for c in contract.load("documents")[3]})
        self.remove("sai.json")
        self.dag()
        self.assertEqual(self.indexed(), before)

    def test_extra_missing_and_wrong_type_fields(self):
        from day28_pipeline.steps.docs_bronze import parse
        errors = lambda value: parse(json.dumps(value).encode())["schema_error"]  # noqa: E731
        self.assertIsNone(errors(document(1)))
        self.assertIn("trường lạ owner", errors({**document(1), "owner": "x"}))
        self.assertIn("thiếu trường title", errors({k: v for k, v in document(1).items() if k != "title"}))
        self.assertIn("content phải là chuỗi", errors({**document(1), "content": 5}))
        self.assertIn("object", errors([document(1)]))

    def test_removing_everything_keeps_index(self):
        self.dag()
        for path in Path(self.source.name).iterdir():
            path.unlink()
        with self.assertRaises(Rejected):
            self.dag()
        self.assertEqual(len(self.indexed()), 20)
        with patch.dict(os.environ, DOCUMENTS_DIR="/khong/co"), self.assertRaises(FileNotFoundError):
            self.p.step("docs_bronze")

    def test_embedding_stops_halfway(self):
        self.dag()
        original = self.indexed()
        for number in range(1, 21):
            self.write({**document(number), "content": "Nội dung mới"})
        self.services.fail_after = len(self.services.embedded) + 32
        with self.assertRaises(httpx.HTTPStatusError):
            self.dag()
        self.assertEqual(self.indexed(), original)
        self.services.fail_after = None
        result = self.dag()
        self.assertEqual((result["docs_bronze"]["changed"], result["docs_bronze"]["pending"], result["docs_embed"]["upserted"]), (False, True, 20))
        self.assertEqual(set(self.indexed().values()), {"Nội dung mới"})

    def test_lost_collection_is_rebuilt(self):
        self.dag()
        self.services.points, self.services.exists = {}, False
        self.assertEqual(self.dag()["docs_embed"]["upserted"], 20)

    def test_new_index_version_embeds_again(self):
        self.dag()
        with patch.object(vector_index, "INDEX_VERSION", vector_index.INDEX_VERSION + 1):
            self.assertEqual(self.dag()["docs_embed"]["upserted"], 20)
            self.assertEqual(list(self.dag()), ["docs_bronze"])

    def test_wrong_embedding_reply(self):
        good = self.services.reply
        for name, reply in {"thiếu vector": lambda texts: good(texts)[:-1], "sai số chiều": lambda texts: [{"index": i, "embedding": [1.0]} for i in range(len(texts))],
                            "trùng thứ tự": lambda texts: [{**item, "index": 0} for item in good(texts)]}.items():
            with self.subTest(name):
                self.services.reply = reply
                with self.assertRaises(ValueError):
                    self.dag()
                self.assertEqual(self.services.points, {})

    def test_long_document_is_not_truncated(self):
        content = " ".join(f"Câu số {i} trong quy định rất dài." for i in range(200))
        pieces = vector_index.passages("Tiêu đề", content)
        self.assertTrue(len(pieces) > 2 and all(len(piece) <= vector_index.MAX_CHARS for piece in pieces))
        self.assertEqual((pieces[0], " ".join(pieces[1:])), ("Tiêu đề", content))
        self.assertEqual("".join(vector_index.passages("T", "x" * 2000)[1:]), "x" * 2000)

    def test_groups_do_not_block_each_other(self):
        self.p.seed()
        self.p.dag()
        self.write("{hỏng", "sai.json")
        with self.assertRaises(Rejected):
            self.dag()
        self.assertFalse(self.p.step("gold")["changed"])
        self.assertEqual({registry.STEPS[n][0] for n in registry.STEPS if n.startswith("docs_")}, {"documents"})


if __name__ == "__main__":
    unittest.main()
