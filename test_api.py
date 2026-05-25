import json
import unittest
import tempfile
import sqlite3
from pathlib import Path
from datetime import datetime

# Import application components
from app import app
from helpers.database import init_db, get_connection
from helpers.csv_parser import parse_transactions_csv
from helpers.fraud_detector import (
    run_detection,
    detect_structuring,
    detect_circular_transactions,
    detect_first_time_payments,
    detect_velocity_transactions,
    detect_late_night_transactions,
)

class TestFraudDetectionSuite(unittest.TestCase):
    def setUp(self):
        """Set up an in-memory or temp SQLite test environment and Flask client."""
        # Isolate the database path by using a temporary directory
        self.test_db_dir = tempfile.TemporaryDirectory()
        self.test_db_path = Path(self.test_db_dir.name) / "test_fraud.db"

        import helpers.database
        import helpers.fraud_detector
        self.orig_db_path = helpers.database.DB_PATH
        helpers.database.DB_PATH = self.test_db_path
        helpers.fraud_detector.DB_PATH = self.test_db_path

        # Initialize test schema in the temporary database
        init_db()

        self.app = app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

        # Build in-memory DB connections for testing algorithms
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")

        # Set up schema
        schema_path = Path(__file__).resolve().parent / "schema.sql"
        schema_sql = schema_path.read_text(encoding="utf-8")
        self.conn.executescript(schema_sql)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        # Restore original database path and clean up temp folder
        import helpers.database
        import helpers.fraud_detector
        helpers.database.DB_PATH = self.orig_db_path
        helpers.fraud_detector.DB_PATH = self.orig_db_path
        try:
            self.test_db_dir.cleanup()
        except Exception:
            pass

    def test_csv_parser_with_counterparty(self):
        """Test parsing CSV data containing counterparty columns and date-times."""
        csv_data = (
            "amount,description,transaction_date,account_id,counterparty_id\n"
            "5000.00,Test transfer,2025-05-01 10:00:00,ACC-A,ACC-B\n"
            "125.50,Benign purchase,2025-05-02,ACC-A,\n"
        ).encode("utf-8")

        parsed = parse_transactions_csv(csv_data)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["amount_cents"], 500000)
        self.assertEqual(parsed[0]["account_id"], "ACC-A")
        self.assertEqual(parsed[0]["counterparty_id"], "ACC-B")
        self.assertEqual(parsed[0]["transaction_date"], "2025-05-01 10:00:00")

        self.assertEqual(parsed[1]["amount_cents"], 12550)
        self.assertEqual(parsed[1]["counterparty_id"], None)

    def test_structuring_subset_sum(self):
        """Verify the subset-sum structuring algorithm finds subsets summing to target."""
        txs = [
            {"id": 1, "amount_cents": 900000, "account_id": "ACC-1", "transaction_date": "2025-05-01", "description": "D1"},
            {"id": 2, "amount_cents": 950000, "account_id": "ACC-1", "transaction_date": "2025-05-02", "description": "D2"},
            {"id": 3, "amount_cents": 150000, "account_id": "ACC-1", "transaction_date": "2025-05-03", "description": "D3"},
            {"id": 4, "amount_cents": 1200000, "account_id": "ACC-2", "transaction_date": "2025-05-04", "description": "Benign"},
        ]
        
        # Target sum $10,000 (1,000,000 cents) ± $500 tolerance
        alerts = detect_structuring(txs, target_cents=1000000, tolerance_cents=50000, min_subset_size=2, max_solutions=5)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["fraud_type"], "structuring")
        # Sum of 900000 + 150000 = 1050000 (within $10,000 ± $1,000)
        self.assertEqual(alerts[0]["total_cents"], 1050000)
        self.assertListEqual(alerts[0]["tx_ids"], [1, 3])

    def test_circular_transaction_loops(self):
        """Test directed graph loop checks correctly flag closed cycles A->B->C->A."""
        txs = [
            {"id": 1, "amount_cents": 500000, "account_id": "ACC-A", "counterparty_id": "ACC-B", "description": "Step 1"},
            {"id": 2, "amount_cents": 500000, "account_id": "ACC-B", "counterparty_id": "ACC-C", "description": "Step 2"},
            {"id": 3, "amount_cents": 500000, "account_id": "ACC-C", "counterparty_id": "ACC-A", "description": "Step 3"},
            {"id": 4, "amount_cents": 100000, "account_id": "ACC-D", "counterparty_id": "ACC-E", "description": "No cycle"},
        ]

        cycles = detect_circular_transactions(txs, min_len=2, max_len=5)
        self.assertEqual(len(cycles), 1)
        self.assertEqual(cycles[0]["fraud_type"], "circular")
        self.assertEqual(cycles[0]["total_cents"], 1500000)
        self.assertIn("ACC-A ➔ ACC-B ➔ ACC-C ➔ ACC-A", cycles[0]["description"])
        self.assertListEqual(cycles[0]["tx_ids"], [1, 2, 3])

    def test_first_time_large_payment(self):
        """Test first-time large payment rule flags new counterparties above threshold."""
        # Insert a historical transaction in the DB batch 1
        self.conn.execute("INSERT INTO upload_batches (id, filename) VALUES (1, 'hist.csv')")
        self.conn.execute(
            "INSERT INTO transactions (id, batch_id, amount_cents, account_id, counterparty_id) VALUES (10, 1, 100000, 'ACC-X', 'ACC-Y')"
        )
        self.conn.commit()

        # Current batch 2
        self.conn.execute("INSERT INTO upload_batches (id, filename) VALUES (2, 'curr.csv')")
        self.conn.commit()

        txs = [
            # Case 1: Transfer to ACC-Y (already historically seen)
            {"id": 20, "amount_cents": 1500000, "account_id": "ACC-Z", "counterparty_id": "ACC-Y"},
            # Case 2: Transfer to ACC-NEW (never seen historically, above $10,000)
            {"id": 21, "amount_cents": 1200000, "account_id": "ACC-Z", "counterparty_id": "ACC-NEW"},
            # Case 3: Transfer to ACC-NEW2 (never seen historically, but under $10,000)
            {"id": 22, "amount_cents": 50000, "account_id": "ACC-Z", "counterparty_id": "ACC-NEW2"},
        ]

        alerts = detect_first_time_payments(self.conn, txs, batch_id=2, threshold_cents=1000000)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["fraud_type"], "first_time_payment")
        self.assertEqual(alerts[0]["transactions"][0]["id"], 21)
        self.assertEqual(alerts[0]["counterparty_id"], "ACC-NEW")

    def test_rapid_velocity(self):
        """Test sliding window rapid velocity flags clusters within time window."""
        txs = [
            {"id": 1, "amount_cents": 10000, "account_id": "ACC-A", "transaction_date": "2025-05-01 10:00:00"},
            {"id": 2, "amount_cents": 10000, "account_id": "ACC-A", "transaction_date": "2025-05-01 10:10:00"},
            {"id": 3, "amount_cents": 10000, "account_id": "ACC-A", "transaction_date": "2025-05-01 10:15:00"}, # 3 in 15 mins
            {"id": 4, "amount_cents": 10000, "account_id": "ACC-B", "transaction_date": "2025-05-01 10:00:00"},
            {"id": 5, "amount_cents": 10000, "account_id": "ACC-B", "transaction_date": "2025-05-01 11:30:00"}, # only 2
        ]

        alerts = detect_velocity_transactions(txs, max_tx_count=3, time_window_minutes=60)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["fraud_type"], "velocity")
        self.assertEqual(alerts[0]["account_id"], "ACC-A")
        self.assertListEqual(alerts[0]["tx_ids"], [1, 2, 3])

    def test_late_night_high_value(self):
        """Test off-hours checks correctly capture night-time high-value transactions."""
        txs = [
            # Case 1: Late night (2:00 AM) and large ($6,000)
            {"id": 1, "amount_cents": 600000, "account_id": "ACC-A", "transaction_date": "2025-05-01 02:00:00"},
            # Case 2: Late night (2:00 AM) but small ($200)
            {"id": 2, "amount_cents": 20000, "account_id": "ACC-A", "transaction_date": "2025-05-01 02:30:00"},
            # Case 3: Day time (2:00 PM) and large ($9,000)
            {"id": 3, "amount_cents": 900000, "account_id": "ACC-A", "transaction_date": "2025-05-01 14:00:00"},
        ]

        alerts = detect_late_night_transactions(txs, threshold_cents=500000, start_hour=23, end_hour=5)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["fraud_type"], "late_night")
        self.assertEqual(alerts[0]["transactions"][0]["id"], 1)

    def test_api_detect_backward_compatibility(self):
        """Validate API /api/detect works cleanly with legacy subset-sum parameters."""
        # Insert a sample batch and transactions in DB using the actual Flask get_connection helper
        with get_connection() as conn:
            conn.execute("INSERT INTO upload_batches (id, filename) VALUES (10, 'seed.csv')")
            conn.execute(
                "INSERT INTO transactions (id, batch_id, amount_cents, description, account_id) VALUES (1, 10, 4000000, 'T1', 'ACC-1')"
            )
            conn.execute(
                "INSERT INTO transactions (id, batch_id, amount_cents, description, account_id) VALUES (2, 10, 1000000, 'T2', 'ACC-1')"
            )
            conn.commit()

        # Call Flask API with legacy body
        payload = {
            "batch_id": 10,
            "target": 50000.0,
            "tolerance": 0.0,
            "min_subset_size": 2,
            "max_solutions": 5
        }
        res = self.client.post("/api/detect", json=payload)
        self.assertEqual(res.status_code, 200)
        
        data = json.loads(res.data)
        self.assertTrue(data["success"])
        self.assertEqual(len(data["alerts"]), 1)
        self.assertEqual(data["alerts"][0]["fraud_type"], "structuring")
        self.assertEqual(data["alerts"][0]["total"], 50000.0)

if __name__ == "__main__":
    unittest.main()
