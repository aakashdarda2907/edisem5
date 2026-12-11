import json
import os
import sqlite3
import tempfile
from datetime import datetime
from unittest.mock import patch

from django.test import Client, TestCase

from .models import APIUsage, Department, Employee, QueryLog, Salary
from .sql_visualizer import analyze_sql_for_visualization
from .views import PACIFIC_TZ, is_safe_select, record_gemini_usage, uses_allowed_tables


class SQLVisualizerUnitTests(TestCase):
    def test_simple_select(self):
        sql = "SELECT id, name FROM departments"
        viz = analyze_sql_for_visualization(
            sql,
            columns=["id", "name"],
            rows=[[1, "Engineering"], [2, "Sales"]],
            response_time_ms=1.25,
        )

        self.assertTrue(viz["supported"])
        self.assertEqual([t["name"] for t in viz["tables"]], ["departments"])
        self.assertEqual(viz["tables"][0]["selected_columns"], ["id", "name"])
        self.assertEqual(viz["conditions"], [])
        self.assertEqual(viz["joins"], [])
        self.assertEqual(viz["results_summary"]["row_count"], 2)
        self.assertEqual(viz["results_summary"]["response_time_ms"], 1.25)

    def test_select_with_wildcard_expands_schema_columns(self):
        sql = "SELECT * FROM employees"
        viz = analyze_sql_for_visualization(sql, columns=["id", "name", "department_id"], rows=[])

        self.assertTrue(viz["supported"])
        self.assertEqual(
            [item["column"] for item in viz["select_items"]],
            ["id", "name", "department_id"],
        )
        self.assertEqual(viz["tables"][0]["selected_columns"], ["id", "name", "department_id"])

    def test_select_with_where(self):
        sql = "SELECT employee_id, amount FROM salaries WHERE amount > 1500000"
        viz = analyze_sql_for_visualization(
            sql,
            columns=["employee_id", "amount"],
            rows=[[1, 1820000.0]],
        )

        self.assertTrue(viz["supported"])
        self.assertEqual([t["name"] for t in viz["tables"]], ["salaries"])
        self.assertEqual(viz["tables"][0]["selected_columns"], ["employee_id", "amount"])
        self.assertEqual(viz["tables"][0]["condition_columns"], ["amount"])
        self.assertEqual(len(viz["conditions"]), 1)
        cond = viz["conditions"][0]
        self.assertIsNone(cond["connector"])
        self.assertEqual(cond["table"], "salaries")
        self.assertEqual(cond["column"], "amount")
        self.assertEqual(cond["operator"], ">")
        self.assertEqual(cond["value"], "1500000")

    def test_multiple_where_conditions_including_between(self):
        sql = (
            "SELECT id, amount, effective_date FROM salaries "
            "WHERE amount BETWEEN 1000000 AND 1800000 "
            "AND effective_date >= '2026-01-01' "
            "OR employee_id IN (1, 2)"
        )
        viz = analyze_sql_for_visualization(
            sql,
            columns=["id", "amount", "effective_date"],
            rows=[[1, 1610000.0, "2026-04-01"]],
        )

        self.assertTrue(viz["supported"])
        self.assertEqual(len(viz["conditions"]), 3)
        self.assertIsNone(viz["conditions"][0]["connector"])
        self.assertEqual(viz["conditions"][0]["operator"], "BETWEEN")
        self.assertEqual(viz["conditions"][1]["connector"], "AND")
        self.assertEqual(viz["conditions"][1]["column"], "effective_date")
        self.assertEqual(viz["conditions"][2]["connector"], "OR")
        self.assertEqual(viz["conditions"][2]["operator"], "IN")

    def test_two_table_join(self):
        sql = (
            "SELECT e.name AS employee_name, d.name AS department_name "
            "FROM employees e "
            "JOIN departments d ON e.department_id = d.id "
            "WHERE d.name = 'Engineering'"
        )
        viz = analyze_sql_for_visualization(
            sql,
            columns=["employee_name", "department_name"],
            rows=[["Priya Menon", "Engineering"]],
        )

        self.assertTrue(viz["supported"])
        self.assertEqual([t["name"] for t in viz["tables"]], ["employees", "departments"])
        self.assertEqual(len(viz["joins"]), 1)
        join = viz["joins"][0]
        self.assertEqual(join["left_table"], "employees")
        self.assertEqual(join["left_column"], "department_id")
        self.assertEqual(join["right_table"], "departments")
        self.assertEqual(join["right_column"], "id")
        self.assertEqual(viz["tables"][0]["join_columns"], ["department_id"])
        self.assertEqual(viz["tables"][1]["join_columns"], ["id"])
        self.assertEqual(viz["tables"][1]["condition_columns"], ["name"])

    def test_multi_table_join_with_group_order_limit(self):
        sql = (
            "SELECT d.name AS department_name, AVG(s.amount) AS avg_salary "
            "FROM departments d "
            "INNER JOIN employees e ON d.id = e.department_id "
            "INNER JOIN salaries s ON e.id = s.employee_id "
            "GROUP BY d.name "
            "ORDER BY avg_salary DESC "
            "LIMIT 3"
        )
        viz = analyze_sql_for_visualization(
            sql,
            columns=["department_name", "avg_salary"],
            rows=[["Engineering", 1689000.0]],
        )

        self.assertTrue(viz["supported"])
        self.assertEqual(
            [t["name"] for t in viz["tables"]],
            ["departments", "employees", "salaries"],
        )
        self.assertEqual(len(viz["joins"]), 2)
        self.assertEqual(viz["select_items"][1]["aggregate"], "AVG")
        self.assertEqual(viz["select_items"][1]["table"], "salaries")
        self.assertEqual(viz["select_items"][1]["column"], "amount")
        self.assertEqual(len(viz["group_by"]), 1)
        self.assertEqual(viz["order_by"][0]["direction"], "DESC")
        self.assertEqual(viz["limit"], 3)

    def test_empty_results(self):
        sql = "SELECT name FROM employees WHERE name = 'NonExistentPerson'"
        viz = analyze_sql_for_visualization(sql, columns=["name"], rows=[])

        self.assertTrue(viz["supported"])
        self.assertEqual(viz["results_summary"]["row_count"], 0)
        self.assertEqual(viz["results_summary"]["preview_rows"], [])
        self.assertIn("0 matching rows", viz["execution_steps"][-1]["detail"])

    def test_unsupported_sql_graceful_fallback(self):
        cases = [
            "WITH top_e AS (SELECT * FROM employees) SELECT * FROM top_e",
            "SELECT name FROM employees WHERE id IN (SELECT employee_id FROM salaries)",
            "SELECT name FROM employees UNION SELECT name FROM departments",
            "SELECT name, ROW_NUMBER() OVER (ORDER BY id) AS rn FROM employees",
            "DELETE FROM employees",
            "SELECT * FROM unknown_table",
        ]
        for sql in cases:
            viz = analyze_sql_for_visualization(sql, columns=[], rows=[])
            self.assertFalse(viz["supported"], msg=f"Expected unsupported for: {sql}")
            self.assertTrue(viz.get("unsupported_reason"))


class RunQueryAndExistingFeaturesTests(TestCase):
    def setUp(self):
        self.client = Client()
        fd, self.tmp_db_path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)

        conn = sqlite3.connect(self.tmp_db_path)
        cur = conn.cursor()
        cur.execute("CREATE TABLE departments (id INTEGER PRIMARY KEY, name TEXT)")
        cur.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT, department_id INTEGER)")
        cur.execute(
            "CREATE TABLE salaries (id INTEGER PRIMARY KEY, employee_id INTEGER, amount REAL, effective_date TEXT)"
        )
        cur.executemany(
            "INSERT INTO departments (id, name) VALUES (?, ?)",
            [(1, "Engineering"), (2, "Sales")],
        )
        cur.executemany(
            "INSERT INTO employees (id, name, department_id) VALUES (?, ?, ?)",
            [(1, "Priya Menon", 1), (2, "Rohan Patil", 1), (3, "Sameer Iyer", 2)],
        )
        cur.executemany(
            "INSERT INTO salaries (id, employee_id, amount, effective_date) VALUES (?, ?, ?, ?)",
            [
                (1, 1, 1820000.0, "2026-04-01"),
                (2, 2, 1740000.0, "2026-04-01"),
                (3, 3, 1460000.0, "2026-04-01"),
            ],
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        if os.path.exists(self.tmp_db_path):
            os.remove(self.tmp_db_path)

    def _run_sql(self, sql, transcript="test query"):
        with patch("queryapp.views.DB_PATH", self.tmp_db_path):
            return self.client.post(
                "/run-query/",
                data=json.dumps({"sql": sql, "transcript": transcript, "correction": ""}),
                content_type="application/json",
            )

    def test_index_renders_existing_and_visualization_panels(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        # Existing features intact
        self.assertIn('id="usageCount"', html)
        self.assertIn('id="performancePanel"', html)
        self.assertIn('id="responseTimeChart"', html)
        # New visualization panel present
        self.assertIn('id="vizPanel"', html)
        self.assertIn("visualizer.js", html)

    def test_run_query_returns_results_timing_and_visualization(self):
        resp = self._run_sql(
            "SELECT e.name AS employee_name, s.amount AS salary "
            "FROM employees e "
            "JOIN departments d ON e.department_id = d.id "
            "JOIN salaries s ON e.id = s.employee_id "
            "WHERE d.name = 'Engineering' AND s.amount > 1700000 "
            "ORDER BY s.amount DESC"
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        self.assertEqual(data["columns"], ["employee_name", "salary"])
        self.assertEqual(data["row_count"], 2)
        self.assertIn("response_time_ms", data)
        self.assertIsInstance(data["response_time_ms"], float)

        # QueryLog saved response_time_ms for Query Performance Tracker
        log = QueryLog.objects.first()
        self.assertIsNotNone(log)
        self.assertIsNotNone(log.response_time_ms)
        self.assertEqual(log.row_count, 2)

        # Visualization metadata accurately populated
        viz = data["visualization"]
        self.assertTrue(viz["supported"])
        self.assertEqual([t["name"] for t in viz["tables"]], ["employees", "departments", "salaries"])
        self.assertEqual(len(viz["joins"]), 2)
        self.assertEqual(len(viz["conditions"]), 2)
        self.assertEqual(viz["results_summary"]["row_count"], 2)

    def test_run_query_empty_results(self):
        resp = self._run_sql("SELECT name FROM employees WHERE name = 'Nobody'")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["row_count"], 0)
        self.assertEqual(data["rows"], [])
        self.assertTrue(data["visualization"]["supported"])
        self.assertEqual(data["visualization"]["results_summary"]["row_count"], 0)

    def test_run_query_unsupported_subquery_still_executes_and_visualizes_fallback(self):
        resp = self._run_sql(
            "SELECT name FROM employees WHERE id IN (SELECT employee_id FROM salaries WHERE amount > 1800000)"
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["row_count"], 1)
        self.assertFalse(data["visualization"]["supported"])
        self.assertIn("subqueries", data["visualization"]["unsupported_reason"].lower())

    def test_sql_security_checks_unchanged(self):
        self.assertFalse(is_safe_select("DELETE FROM employees"))
        self.assertFalse(is_safe_select("SELECT * FROM employees; DROP TABLE employees"))
        self.assertFalse(uses_allowed_tables("SELECT * FROM auth_user"))
        self.assertTrue(uses_allowed_tables("SELECT name FROM employees"))

        resp = self._run_sql("SELECT * FROM auth_user")
        self.assertEqual(resp.status_code, 400)

    def test_api_usage_meter_unchanged(self):
        today = datetime.now(PACIFIC_TZ).date()
        self.assertEqual(self.client.get("/api-usage/").json()["count"], 0)
        record_gemini_usage()
        record_gemini_usage()
        self.assertEqual(APIUsage.objects.get(date=today).count, 2)
        self.assertEqual(self.client.get("/api-usage/").json()["count"], 2)
