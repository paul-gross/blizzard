"""The Parquet binding: zstd-compressed, the Arrow schema built from the dataset schema, never inferred.

The one module that imports ``pyarrow``."""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
# pyarrow ships no type information, so every use of it is unknown to the checker; this module is its only importer.

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO

import pyarrow as pa
import pyarrow.parquet as pq

from winter_fleet.hub.domain.observability.egress.ports import ColumnType, DatasetSchema, EgressValues, IEgressWriter
from winter_fleet.hub.egress.internal.files import DirectoryEgressWriter
from winter_fleet.hub.egress.writer import MONEY_PRECISION, MONEY_SCALE, EgressWriterSettings

_ARROW_TYPES: dict[ColumnType, pa.DataType] = {
    ColumnType.STRING: pa.string(),
    ColumnType.INT64: pa.int64(),
    ColumnType.BOOL: pa.bool_(),
    ColumnType.TIMESTAMP: pa.timestamp("us", tz="UTC"),
    ColumnType.MONEY: pa.decimal128(MONEY_PRECISION, MONEY_SCALE),
    ColumnType.STRING_LIST: pa.list_(pa.string()),
}


def arrow_schema(schema: DatasetSchema) -> pa.Schema:
    return pa.schema([pa.field(c.name, _ARROW_TYPES[c.type], nullable=c.nullable) for c in schema.columns])


class ParquetEncoder:
    extension = "parquet"

    def encode(self, schema: DatasetSchema, rows: Sequence[EgressValues], out: BinaryIO) -> None:
        arrays = [
            pa.array(
                [list(v) if isinstance(v, tuple) else v for v in (row.values[c.name] for row in rows)],
                type=_ARROW_TYPES[c.type],
            )
            for c in schema.columns
        ]
        table = pa.Table.from_arrays(arrays, schema=arrow_schema(schema))
        pq.write_table(table, out, compression="zstd")


class ParquetEgressWriter(DirectoryEgressWriter):
    def __init__(self, directory: Path, settings: EgressWriterSettings, token: str) -> None:
        super().__init__(directory, settings, token, ParquetEncoder())


_parquet_conforms: type[IEgressWriter] = ParquetEgressWriter
