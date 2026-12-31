from unittest import TestCase
from unittest.mock import MagicMock, patch

from src.adapters.db.bigquery import BigQueryAdapter
from src.schemas.common import TableName


class TestBigQueryAdapter(TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.client.project = "test-project"
        self.adapter = BigQueryAdapter(None, client=self.client).use_db("test_dataset")
        self.adapter.use_table(TableName.USER)

    def test_create_one_uses_merge_and_json_parameter(self):
        result = self.adapter.create_one(
            {
                "id": "user-1",
                "name": "Ada",
                "email": "ada@example.com",
                "custom_field": {"enabled": True},
            }
        )

        self.assertEqual(result, "user-1")
        (sql,) = self.client.query.call_args.args
        self.assertIn("MERGE `test-project.test_dataset.user`", sql)
        parameters = self.client.query.call_args.kwargs["job_config"].query_parameters
        self.assertEqual(parameters[-1].type_, "JSON")
        self.assertEqual(parameters[-1].value, '{"custom_field": {"enabled": true}}')

    def test_read_one_flattens_data_and_omits_timestamps(self):
        job = MagicMock()
        job.__iter__.return_value = iter(
            [
                {
                    "id": "user-1",
                    "name": "Ada",
                    "data": '{"custom_field": "saved"}',
                    "created_at": "timestamp",
                    "updated_at": "timestamp",
                }
            ]
        )
        with patch.object(BigQueryAdapter, "_query", return_value=job):
            result = self.adapter.read_one("user-1")

        self.assertEqual(
            result, {"id": "user-1", "name": "Ada", "custom_field": "saved"}
        )

    def test_read_many_binds_filter_and_limit_values(self):
        with patch.object(BigQueryAdapter, "_query", return_value=[]) as query:
            self.adapter.read_many({"name": "Ada"}, limit=10)
        sql, parameters = query.call_args.args
        self.assertIn("`name` = @w0", sql)
        self.assertIn("LIMIT @limit", sql)
        self.assertEqual([parameter.value for parameter in parameters], ["Ada", 10])

    def test_read_many_binds_json_field_path(self):
        with patch.object(BigQueryAdapter, "_query", return_value=[]) as query:
            self.adapter.read_many({"custom_field": "saved"})

        sql, parameters = query.call_args.args
        self.assertIn("JSON_VALUE(data, @w0p) = @w0v", sql)
        self.assertEqual(
            [parameter.value for parameter in parameters], ['$."custom_field"', "saved"]
        )

    def test_update_one_by_filters_with_all_conditions(self):
        self.adapter.use_table(TableName.USER_IDENTITY)
        job = MagicMock()
        job.num_dml_affected_rows = 1
        with patch.object(BigQueryAdapter, "_query", return_value=job) as query:
            updated = self.adapter.update_one_by(
                {"id": "identity-1", "provider": "google"}, {"user_id": "user-1"}
            )

        self.assertTrue(updated)
        sql, parameters = query.call_args.args
        self.assertIn("WHERE `id` = @w0 AND `provider` = @w1", sql)
        self.assertEqual(
            [parameter.value for parameter in parameters],
            [
                "user-1",
                "identity-1",
                "google",
            ],
        )

    def test_create_table_includes_relational_fields_and_timestamp_defaults(self):
        self.adapter.create_table(TableName.USER)

        table = self.client.create_table.call_args.args[0]
        fields = {field.name: field for field in table.schema}
        self.assertEqual(fields["banned"].field_type, "BOOL")
        self.assertEqual(fields["data"].field_type, "JSON")
        self.assertEqual(
            fields["created_at"].default_value_expression, "CURRENT_TIMESTAMP()"
        )
