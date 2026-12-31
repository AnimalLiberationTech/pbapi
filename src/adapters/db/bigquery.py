import json
import os
import uuid
from datetime import date, datetime
from typing import Any, Dict, List, Self
from uuid import UUID

from google.cloud import bigquery

from src.adapters.db.base import BaseDBAdapter
from src.schemas.common import TableName

TABLE_COLUMNS = {
    TableName.RECEIPT: {
        "user_id": "STRING",
        "date": "TIMESTAMP",
        "company_id": "STRING",
        "company_name": "STRING",
        "country_code": "STRING",
        "cash_register_id": "STRING",
        "key": "STRING",
        "currency_code": "STRING",
        "total_amount": "FLOAT64",
        "receipt_url": "STRING",
        "shop_id": "INT64",
    },
    TableName.RECEIPT_URL: {"url": "STRING", "receipt_id": "STRING"},
    TableName.PURCHASED_ITEM: {
        "receipt_id": "STRING",
        "name": "STRING",
        "quantity": "FLOAT64",
        "unit": "STRING",
        "unit_quantity": "FLOAT64",
        "price": "FLOAT64",
        "item_id": "STRING",
    },
    TableName.SHOP_ITEM: {
        "shop_id": "INT64",
        "name": "STRING",
        "status": "STRING",
        "barcode": "STRING",
    },
    TableName.SHOP: {
        "country_code": "STRING",
        "company_id": "STRING",
        "address": "STRING",
        "osm_data": "JSON",
    },
    TableName.USER: {
        "email": "STRING",
        "name": "STRING",
        "login_generation": "INT64",
        "banned": "BOOL",
        "self_description": "STRING",
        "gender": "INT64",
        "birthday": "DATE",
        "user_rights_group": "INT64",
        "avatar_id": "STRING",
        "creation_time": "INT64",
    },
    TableName.USER_IDENTITY: {"provider": "STRING", "user_id": "STRING"},
    TableName.USER_SESSION: {
        "identity_provider": "STRING",
        "user_id": "STRING",
        "user_name": "STRING",
        "state": "STRING",
    },
}

TABLES_WITH_DATA_COLUMN = {TableName.RECEIPT, TableName.SHOP, TableName.USER}


class BigQueryAdapter(BaseDBAdapter):
    def __init__(self, logger, client: bigquery.Client | None = None):
        super().__init__(logger)
        self.client = (
            client
            if client is not None
            else bigquery.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT"))
        )
        self.current_db = os.environ.get("BIGQUERY_DATASET")
        self.current_table = None

    def use_db(self, db_name: str) -> Self:
        self.current_db = db_name
        return self

    def use_table(self, table_name: TableName) -> Self:
        if table_name not in TABLE_COLUMNS:
            raise ValueError(f"Unsupported table: {table_name}")
        self.current_table = table_name
        return self

    def _table_id(self) -> str:
        if not self.current_db:
            raise ValueError("Dataset not selected. Use use_db() first.")
        if not self.current_table:
            raise ValueError("Table not selected. Use use_table() first.")
        return f"{self.client.project}.{self.current_db}.{self.current_table}"

    def _quoted_table(self) -> str:
        return f"`{self._table_id()}`"

    def _columns(self) -> Dict[str, str]:
        if not self.current_table:
            raise ValueError("Table not selected. Use use_table() first.")
        return TABLE_COLUMNS[self.current_table]

    def _has_data_column(self) -> bool:
        return self.current_table in TABLES_WITH_DATA_COLUMN

    def _query(self, sql: str, parameters: list) -> Any:
        job = self.client.query(
            sql, job_config=bigquery.QueryJobConfig(query_parameters=parameters)
        )
        job.result()
        return job

    @staticmethod
    def _parameter(name: str, type_: str, value: Any) -> bigquery.ScalarQueryParameter:
        if value is not None and type_ == "STRING":
            value = str(value)
        elif type_ == "JSON" and value is not None:
            value = json.dumps(value, default=_json_default)
        return bigquery.ScalarQueryParameter(name, type_, value)

    def _data_fields(
        self, data: Dict[str, Any]
    ) -> tuple[list[str], list[Any], dict[str, Any]]:
        columns = ["id"]
        values = [data["id"]]
        extra_data = {}

        for key, value in data.items():
            if key == "id":
                continue
            if key in self._columns():
                columns.append(key)
                values.append(value)
            elif self._has_data_column():
                extra_data[key] = value

        if self._has_data_column():
            columns.append("data")
            values.append(extra_data)
        return columns, values, extra_data

    def _parameters(self, columns: list[str], values: list[Any]) -> list:
        types = {"id": "STRING", "data": "JSON"}
        types.update(self._columns())
        return [
            self._parameter(f"p{index}", types[column], value)
            for index, (column, value) in enumerate(zip(columns, values))
        ]

    def _merge(self, data: Dict[str, Any], update_existing: bool) -> bigquery.QueryJob:
        columns, values, _ = self._data_fields(data)
        names = [f"@p{index}" for index in range(len(columns))]
        source = ", ".join(
            f"{name} AS `{column}`" for name, column in zip(names, columns)
        )
        insert_columns = ", ".join(f"`{column}`" for column in columns)
        insert_values = ", ".join(f"S.`{column}`" for column in columns)
        matched = ""
        update_columns = [column for column in columns if column != "id"]
        if update_existing and update_columns:
            set_clause = ", ".join(
                f"T.`{column}` = S.`{column}`" for column in update_columns
            )
            matched = f"WHEN MATCHED THEN UPDATE SET {set_clause}"

        sql = f"""
            MERGE {self._quoted_table()} AS T
            USING (SELECT {source}) AS S
            ON T.id = S.id
            {matched}
            WHEN NOT MATCHED THEN
              INSERT ({insert_columns}) VALUES ({insert_values})
        """
        return self._query(sql, self._parameters(columns, values))

    def create_one(self, data: Dict[str, Any]) -> str:
        data = data.copy()
        _id = data.get("id") or str(uuid.uuid4())
        data["id"] = _id
        self._merge(data, update_existing=False)
        return _id

    def create_or_update_one(self, data: Dict[str, Any]) -> bool:
        if not data.get("id"):
            raise ValueError("ID is required for create_or_update_one")
        self._merge(data, update_existing=True)
        return True

    def read_one(self, _id: str, **kwargs) -> Dict[str, Any] | None:
        sql = f"SELECT * FROM {self._quoted_table()} WHERE id = @id LIMIT 1"
        job = self._query(sql, [self._parameter("id", "STRING", _id)])
        rows = list(job)
        return _row_to_dict(rows[0], self._has_data_column()) if rows else None

    def _where_clause(self, where: Dict[str, Any] | None, parameters: list) -> str:
        if not where:
            return ""

        conditions = []
        column_types = {"id": "STRING", **self._columns()}
        for index, (key, value) in enumerate(where.items()):
            if key in column_types:
                parameter = f"w{index}"
                conditions.append(f"`{key}` = @{parameter}")
                parameters.append(self._parameter(parameter, column_types[key], value))
            elif self._has_data_column():
                path_parameter, value_parameter = f"w{index}p", f"w{index}v"
                path = '$."' + key.replace("\\", "\\\\").replace('"', '\\"') + '"'
                conditions.append(
                    f"JSON_VALUE(data, @{path_parameter}) = @{value_parameter}"
                )
                parameters.extend(
                    [
                        self._parameter(path_parameter, "STRING", path),
                        self._parameter(value_parameter, "STRING", str(value)),
                    ]
                )
            else:
                raise ValueError(f"Unsupported filter column: {key}")
        return " WHERE " + " AND ".join(conditions)

    def read_many(
        self, where: Dict[str, Any] | None = None, limit: int | None = None, **kwargs
    ) -> List[Dict[str, Any]]:
        parameters = []
        sql = f"SELECT * FROM {self._quoted_table()}"
        sql += self._where_clause(where, parameters)
        if limit is not None:
            if limit < 0:
                raise ValueError("Limit must not be negative")
            sql += " LIMIT @limit"
            parameters.append(self._parameter("limit", "INT64", limit))
        job = self._query(sql, parameters)
        return [_row_to_dict(row, self._has_data_column()) for row in job]

    def update_one(self, _id: str, data: Dict[str, Any]) -> bool:
        data = data.copy()
        data.pop("id", None)
        columns = self._columns()
        updates = []
        parameters = []

        for index, (key, value) in enumerate(data.items()):
            if key in columns:
                parameter = f"p{index}"
                updates.append(f"`{key}` = @{parameter}")
                parameters.append(self._parameter(parameter, columns[key], value))

        if self._has_data_column():
            extra_data = {
                key: value for key, value in data.items() if key not in columns
            }
            updates.append("data = @data")
            parameters.append(self._parameter("data", "JSON", extra_data))

        if not updates:
            return False
        parameters.append(self._parameter("id", "STRING", _id))
        job = self._query(
            f"UPDATE {self._quoted_table()} SET {', '.join(updates)} WHERE id = @id",
            parameters,
        )
        return bool(job.num_dml_affected_rows)

    def update_one_by(self, where: Dict[str, Any], data: Dict[str, Any]) -> bool:
        if not where:
            raise ValueError("The 'where' parameter cannot be empty.")
        if not data:
            return True

        columns = self._columns()
        updates = []
        parameters = []
        for index, (key, value) in enumerate(data.items()):
            if key not in columns:
                raise ValueError(f"Unsupported update column: {key}")
            parameter = f"p{index}"
            updates.append(f"`{key}` = @{parameter}")
            parameters.append(self._parameter(parameter, columns[key], value))

        where_sql = self._where_clause(where, parameters)
        job = self._query(
            f"UPDATE {self._quoted_table()} SET {', '.join(updates)}{where_sql}",
            parameters,
        )
        return bool(job.num_dml_affected_rows)

    def delete_one(self, _id: str, **kwargs) -> bool:
        job = self._query(
            f"DELETE FROM {self._quoted_table()} WHERE id = @id",
            [self._parameter("id", "STRING", _id)],
        )
        return bool(job.num_dml_affected_rows)

    def create_table(self, table_name: TableName, **kwargs) -> Self:
        if table_name not in TABLE_COLUMNS:
            raise ValueError(f"Unsupported table: {table_name}")
        self.current_table = table_name
        schema = [
            bigquery.SchemaField("id", "STRING", mode="REQUIRED"),
            *[
                bigquery.SchemaField(name, type_)
                for name, type_ in TABLE_COLUMNS[table_name].items()
            ],
        ]
        if table_name in TABLES_WITH_DATA_COLUMN:
            schema.append(bigquery.SchemaField("data", "JSON"))
        schema.extend(
            [
                bigquery.SchemaField(
                    "created_at",
                    "TIMESTAMP",
                    default_value_expression="CURRENT_TIMESTAMP()",
                ),
                bigquery.SchemaField(
                    "updated_at",
                    "TIMESTAMP",
                    default_value_expression="CURRENT_TIMESTAMP()",
                ),
            ]
        )
        self.client.create_table(
            bigquery.Table(self._table_id(), schema=schema), exists_ok=True
        )
        if self.logger:
            self.logger.info(
                "BigQuery table '%s' created or already exists", table_name
            )
        return self

    def drop_table(self, table_name: TableName) -> None:
        if table_name not in TABLE_COLUMNS:
            raise ValueError(f"Unsupported table: {table_name}")
        if not self.current_db:
            raise ValueError("Dataset not selected. Use use_db() first.")
        self.client.delete_table(
            f"{self.client.project}.{self.current_db}.{table_name}", not_found_ok=True
        )


def _json_default(value: Any):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if hasattr(value, "value"):
        return value.value
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _row_to_dict(row: Any, has_data_column: bool) -> Dict[str, Any]:
    result = dict(row.items())
    result.pop("created_at", None)
    result.pop("updated_at", None)
    extra_data = result.pop("data", None) if has_data_column else None
    if isinstance(extra_data, str):
        extra_data = json.loads(extra_data)
    if extra_data:
        result.update(extra_data)
    return result


def init_db_session(logger) -> BigQueryAdapter:
    dataset = os.environ["BIGQUERY_DATASET"]
    return BigQueryAdapter(logger).use_db(dataset)
