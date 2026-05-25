-- SQLite schema for Financial Fraud Detection (Multi-Criteria)
-- Run automatically on app startup via helpers/database.py

-- Each uploaded CSV creates one batch of transactions.
CREATE TABLE IF NOT EXISTS upload_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Individual transactions stored in cents (integer) to avoid float errors.
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL,
    description TEXT,
    transaction_date TEXT,
    account_id TEXT,
    counterparty_id TEXT DEFAULT NULL,
    FOREIGN KEY (batch_id) REFERENCES upload_batches(id) ON DELETE CASCADE
);

-- One row per fraud-detection run (when user clicks "detect").
CREATE TABLE IF NOT EXISTS detection_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    target_cents INTEGER DEFAULT NULL,
    tolerance_cents INTEGER DEFAULT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (batch_id) REFERENCES upload_batches(id) ON DELETE CASCADE
);

-- Suspicious alerts found by the fraud detector rules.
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    fraud_type TEXT NOT NULL DEFAULT 'structuring',
    total_cents INTEGER NOT NULL,
    description TEXT DEFAULT NULL,
    transaction_ids TEXT NOT NULL,  -- JSON array, e.g. "[1, 3, 5]"
    FOREIGN KEY (run_id) REFERENCES detection_runs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_transactions_batch ON transactions(batch_id);
CREATE INDEX IF NOT EXISTS idx_transactions_account ON transactions(account_id);
CREATE INDEX IF NOT EXISTS idx_transactions_counterparty ON transactions(counterparty_id);
CREATE INDEX IF NOT EXISTS idx_alerts_run ON alerts(run_id);
