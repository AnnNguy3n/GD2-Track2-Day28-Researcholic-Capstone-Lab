"""Đọc ghi bảng Delta và tệp JSON trong bucket lake. Đây là nơi duy nhất giữ trạng thái của pipeline.

Trong test, uri là một thư mục trên đĩa nên cùng mã này chạy được mà không cần MinIO.
"""
import json

import duckdb
import pyarrow as pa
import pyarrow.fs as pafs
from deltalake import CommitProperties, DeltaTable, Transaction, write_deltalake
from deltalake.exceptions import TableNotFoundError


def query(sql, **tables):
    """Chạy một câu SQL DuckDB trên các bảng Arrow. Phiên riêng cho mỗi lần gọi, không truy cập tệp hay mạng."""
    with duckdb.connect(config={"threads": 2, "memory_limit": "768MB"}) as connection:
        connection.execute("SET TimeZone = 'UTC'")
        for name, table in tables.items():
            connection.register(name, table)
        connection.execute("SET enable_external_access = false")
        return connection.sql(sql).to_arrow_table()


def plain(table):
    """Bộ đọc của deltalake trả chuỗi kiểu string_view. Đổi về string để so sánh được với bảng sắp ghi."""
    fields = [pa.field(f.name, pa.string()) if pa.types.is_string_view(f.type) or pa.types.is_large_string(f.type)
              else pa.field(f.name, f.type) for f in table.schema]
    return table.cast(pa.schema(fields))


class Lake:
    def __init__(self, uri, endpoint=None, access_key=None, secret_key=None):
        self.uri, self.remote = uri.rstrip("/"), uri.startswith("s3://")
        if self.remote:
            self.root = self.uri.removeprefix("s3://")
            # Không đặt lại allow_unsafe_rename: deltalake ghi commit bằng If-None-Match nên hai bên ghi cùng lúc không đè nhau.
            self.options = {"AWS_ENDPOINT_URL": f"http://{endpoint}", "AWS_ACCESS_KEY_ID": access_key, "AWS_SECRET_ACCESS_KEY": secret_key,
                            "AWS_REGION": "us-east-1", "AWS_ALLOW_HTTP": "true", "connect_timeout": "5s", "timeout": "30s",
                            "max_retries": "3", "retry_timeout": "30s"}
            self.files = pafs.S3FileSystem(endpoint_override=endpoint, scheme="http", access_key=access_key, secret_key=secret_key,
                                           region="us-east-1", connect_timeout=5, request_timeout=30)
        else:
            self.root, self.options, self.files = self.uri, None, pafs.LocalFileSystem()

    # ----- Bảng Delta -----

    def table(self, name, version=None):
        """DeltaTable ở đúng phiên bản, hoặc None nếu bảng chưa được tạo."""
        try:
            return DeltaTable(f"{self.uri}/{name}", version=version, storage_options=self.options)
        except TableNotFoundError:
            return None

    def version(self, name):
        table = self.table(name)
        return None if table is None else table.version()

    def read(self, name, version=None, columns=None):
        table = self.table(name, version)
        if table is None:
            raise LookupError(f"bảng {name} chưa có")
        return plain(table.to_pyarrow_table(columns=columns, engine="datafusion"))

    def append(self, name, rows, offsets=None, partition_by=None):
        """Nối thêm dòng. offsets {nguồn: vị trí} nằm trong CÙNG commit với dữ liệu (app transaction của Delta),
        nên không thể có dữ liệu mà mất offset hay ngược lại. Bảng rỗng vẫn tạo commit để offset tiến lên."""
        marks = [Transaction(source, offset) for source, offset in (offsets or {}).items()]
        write_deltalake(f"{self.uri}/{name}", rows, mode="append", partition_by=partition_by, storage_options=self.options,
                        commit_properties=CommitProperties(app_transactions=marks))
        return self.version(name)

    def offset(self, name, source):
        """Vị trí cuối cùng đã ghi bền vững của một nguồn, -1 nếu chưa đọc gì."""
        table = self.table(name)
        found = None if table is None else table.transaction_version(source)
        return -1 if found is None else found

    def overwrite(self, name, rows, key):
        """Thay toàn bộ bảng, chỉ khi nội dung khác phiên bản hiện tại. Trả (phiên bản, có ghi hay không).
        Nhờ vậy chạy lại cùng dữ liệu không sinh phiên bản mới."""
        current = self.version(name)
        if current is not None:
            before = self.read(name, current)
            if before.schema.names == rows.schema.names and before.cast(rows.schema).sort_by(key).equals(rows.sort_by(key)):
                return current, False
        write_deltalake(f"{self.uri}/{name}", rows, mode="overwrite", schema_mode="overwrite", storage_options=self.options)
        return self.version(name), True

    # ----- Tệp JSON: manifests, contracts, quarantine, lineage -----

    def put(self, path, value):
        """Ghi một tệp JSON. Trên S3, object chỉ xuất hiện khi đã ghi xong nên người đọc không gặp tệp dở."""
        if not self.remote:
            self.files.create_dir(f"{self.root}/{path}".rsplit("/", 1)[0])
        with self.files.open_output_stream(f"{self.root}/{path}") as stream:
            stream.write(json.dumps(value, ensure_ascii=False, indent=1, default=str).encode())
        return path

    def get(self, path):
        try:
            with self.files.open_input_stream(f"{self.root}/{path}") as stream:
                return json.loads(stream.read())
        except FileNotFoundError:
            return None

    def list(self, folder, recursive=False):
        """Tên các mục trong một thư mục, đã sắp xếp."""
        selector = pafs.FileSelector(f"{self.root}/{folder}", recursive=recursive, allow_not_found=True)
        return sorted(info.path.removeprefix(f"{self.root}/") for info in self.files.get_file_info(selector))
