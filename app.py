import json
from pathlib import Path

from flask import Flask, jsonify, render_template, request

from helpers.csv_parser import dollars_to_cents, parse_transactions_csv
from helpers.database import get_connection, init_db
from helpers.fraud_detector import run_detection
from helpers.subset_sum import cents_to_dollars

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

app = Flask(
    __name__,
    static_folder="static",
    template_folder="templates",
)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # 2 MB upload limit

BASE_DIR = Path(__file__).resolve().parent
SAMPLE_CSV = BASE_DIR / "data" / "sample_transactions.csv"


def error_response(message: str, status_code: int = 400):
    """Return a consistent JSON error shape."""
    return jsonify({"success": False, "error": message}), status_code


def success_response(data: dict, status_code: int = 200):
    """Return a consistent JSON success shape."""
    payload = {"success": True}
    payload.update(data)
    return jsonify(payload), status_code


# ---------------------------------------------------------------------------
# Frontend
# ---------------------------------------------------------------------------


@app.route("/")
def index():
    """Serve the web dashboard (HTML + CSS + JS in templates/static)."""
    return render_template("index.html")


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------


@app.route("/api/health", methods=["GET"])
def health():
    """Simple health check for labs and Postman."""
    return success_response(
        {
            "service": "Financial Fraud Detection API",
            "algorithm": "Subset-Sum",
            "status": "ok",
        }
    )


@app.route("/api/upload", methods=["POST"])
def upload_csv():
    """
    Upload a CSV file of transactions.

    Form field name must be: file

    Example (curl):
        curl -F "file=@data/sample_transactions.csv" http://127.0.0.1:5000/api/upload
    """
    if "file" not in request.files:
        return error_response("Missing form field 'file'")

    uploaded = request.files["file"]
    if not uploaded.filename:
        return error_response("No file selected")

    if not uploaded.filename.lower().endswith(".csv"):
        return error_response("Only .csv files are accepted")

    try:
        parsed = parse_transactions_csv(uploaded.read())
    except ValueError as exc:
        return error_response(str(exc))

    filename = uploaded.filename

    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO upload_batches (filename) VALUES (?)",
            (filename,),
        )
        batch_id = cursor.lastrowid

        for tx in parsed:
            conn.execute(
                """
                INSERT INTO transactions
                    (batch_id, amount_cents, description, transaction_date, account_id, counterparty_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    tx["amount_cents"],
                    tx["description"],
                    tx["transaction_date"],
                    tx["account_id"],
                    tx.get("counterparty_id"),
                ),
            )
        conn.commit()

    return success_response(
        {
            "message": "CSV uploaded successfully",
            "batch_id": batch_id,
            "filename": filename,
            "transaction_count": len(parsed),
        },
        status_code=201,
    )


@app.route("/api/seed", methods=["POST"])
def seed_sample_data():
    """
    Load the built-in sample_transactions.csv (useful for demos without manual upload).
    """
    if not SAMPLE_CSV.exists():
        return error_response("Sample file not found", status_code=500)

    file_bytes = SAMPLE_CSV.read_bytes()

    try:
        parsed = parse_transactions_csv(file_bytes)
    except ValueError as exc:
        return error_response(str(exc))

    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO upload_batches (filename) VALUES (?)",
            (SAMPLE_CSV.name,),
        )
        batch_id = cursor.lastrowid

        for tx in parsed:
            conn.execute(
                """
                INSERT INTO transactions
                    (batch_id, amount_cents, description, transaction_date, account_id, counterparty_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    tx["amount_cents"],
                    tx["description"],
                    tx["transaction_date"],
                    tx["account_id"],
                    tx.get("counterparty_id"),
                ),
            )
        conn.commit()

    return success_response(
        {
            "message": "Sample data loaded",
            "batch_id": batch_id,
            "transaction_count": len(parsed),
        },
        status_code=201,
    )


@app.route("/api/batches", methods=["GET"])
def list_batches():
    """List all CSV upload batches."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT b.id, b.filename, b.uploaded_at,
                   COUNT(t.id) AS transaction_count
            FROM upload_batches b
            LEFT JOIN transactions t ON t.batch_id = b.id
            GROUP BY b.id
            ORDER BY b.id DESC
            """
        ).fetchall()

    batches = [
        {
            "id": row["id"],
            "filename": row["filename"],
            "uploaded_at": row["uploaded_at"],
            "transaction_count": row["transaction_count"],
        }
        for row in rows
    ]

    return success_response({"batches": batches, "count": len(batches)})


@app.route("/api/transactions", methods=["GET"])
def list_transactions():
    """
    List transactions for a batch.

    Query param: batch_id (required)
    """
    batch_id = request.args.get("batch_id", type=int)
    if batch_id is None:
        return error_response("Query parameter 'batch_id' is required")

    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, amount_cents, description, transaction_date, account_id, counterparty_id
            FROM transactions
            WHERE batch_id = ?
            ORDER BY id
            """,
            (batch_id,),
        ).fetchall()

    transactions = [
        {
            "id": row["id"],
            "amount": cents_to_dollars(row["amount_cents"]),
            "amount_cents": row["amount_cents"],
            "description": row["description"],
            "transaction_date": row["transaction_date"],
            "account_id": row["account_id"],
            "counterparty_id": row["counterparty_id"],
        }
        for row in rows
    ]

    return success_response(
        {"batch_id": batch_id, "transactions": transactions, "count": len(transactions)}
    )


@app.route("/api/detect", methods=["POST"])
def detect_fraud():
    """
    Run multi-criteria fraud detection on a batch.
    Supports a JSON rules config payload or standard legacy structuring fallback.
    """
    body = request.get_json(silent=True) or {}

    batch_id = body.get("batch_id")
    if batch_id is None:
        return error_response("'batch_id' is required in JSON body")

    try:
        batch_id = int(batch_id)
    except (TypeError, ValueError):
        return error_response("'batch_id' must be an integer")

    rules = body.get("rules")
    rules_config = None

    if rules is not None and isinstance(rules, dict):
        try:
            rules_config = {}
            # Structuring (Subset-Sum)
            r_struct = rules.get("structuring", {})
            rules_config["structuring"] = {
                "enabled": bool(r_struct.get("enabled", False)),
                "target_cents": dollars_to_cents(str(r_struct.get("target", 50000.0))),
                "tolerance_cents": dollars_to_cents(str(r_struct.get("tolerance", 0.0))),
                "min_subset_size": int(r_struct.get("min_subset_size", 2)),
                "max_solutions": int(r_struct.get("max_solutions", 10)),
            }
            # Circular Loop
            r_circ = rules.get("circular", {})
            rules_config["circular"] = {
                "enabled": bool(r_circ.get("enabled", False)),
                "min_cycle_length": int(r_circ.get("min_cycle_length", 2)),
                "max_cycle_length": int(r_circ.get("max_cycle_length", 5)),
            }
            # First-Time Large Payment
            r_first = rules.get("first_time_payment", {})
            rules_config["first_time_payment"] = {
                "enabled": bool(r_first.get("enabled", False)),
                "threshold_cents": dollars_to_cents(str(r_first.get("threshold", 10000.0))),
            }
            # Velocity (High-Frequency)
            r_veloc = rules.get("velocity", {})
            rules_config["velocity"] = {
                "enabled": bool(r_veloc.get("enabled", False)),
                "max_tx_count": int(r_veloc.get("max_tx_count", 3)),
                "time_window_minutes": int(r_veloc.get("time_window_minutes", 60)),
            }
            # Late-Night Transaction
            r_late = rules.get("late_night", {})
            rules_config["late_night"] = {
                "enabled": bool(r_late.get("enabled", False)),
                "threshold_cents": dollars_to_cents(str(r_late.get("threshold", 5000.0))),
                "start_hour": int(r_late.get("start_hour", 23)),
                "end_hour": int(r_late.get("end_hour", 5)),
            }
        except Exception as exc:
            return error_response(f"Invalid rule parameter formatting: {exc}")
    else:
        # Legacy fallback
        if "target" not in body:
            return error_response("'target' (dollar amount) is required in JSON body or use rules config")

        try:
            target_cents = dollars_to_cents(str(body["target"]))
        except ValueError as exc:
            return error_response(f"Invalid target: {exc}")

        tolerance_cents = 0
        if "tolerance" in body and body["tolerance"] is not None:
            try:
                tolerance_cents = dollars_to_cents(str(body["tolerance"]))
            except ValueError as exc:
                return error_response(f"Invalid tolerance: {exc}")

        min_subset_size = int(body.get("min_subset_size", 2))
        max_solutions = int(body.get("max_solutions", 10))

    with get_connection() as conn:
        batch = conn.execute(
            "SELECT id FROM upload_batches WHERE id = ?", (batch_id,)
        ).fetchone()
        if batch is None:
            return error_response(f"batch_id {batch_id} not found", status_code=404)

        try:
            if rules_config is not None:
                result = run_detection(
                    conn,
                    batch_id=batch_id,
                    rules_config=rules_config,
                )
            else:
                result = run_detection(
                    conn,
                    batch_id=batch_id,
                    target_cents=target_cents,
                    tolerance_cents=tolerance_cents,
                    max_solutions=max_solutions,
                    min_subset_size=min_subset_size,
                )
        except ValueError as exc:
            return error_response(str(exc))

    return success_response(result)


@app.route("/api/alerts", methods=["GET"])
def list_alerts():
    """
    List fraud alerts.

    Query params (one of):
      - run_id   — alerts from a specific detection run
      - batch_id — all alerts for a batch (latest runs included)
    """
    run_id = request.args.get("run_id", type=int)
    batch_id = request.args.get("batch_id", type=int)

    if run_id is None and batch_id is None:
        return error_response("Provide query param 'run_id' or 'batch_id'")

    with get_connection() as conn:
        if run_id is not None:
            rows = conn.execute(
                """
                SELECT a.id, a.run_id, a.fraud_type, a.total_cents, a.description, a.transaction_ids,
                       r.target_cents, r.tolerance_cents, r.created_at
                FROM alerts a
                JOIN detection_runs r ON r.id = a.run_id
                WHERE a.run_id = ?
                ORDER BY a.id
                """,
                (run_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT a.id, a.run_id, a.fraud_type, a.total_cents, a.description, a.transaction_ids,
                       r.target_cents, r.tolerance_cents, r.created_at
                FROM alerts a
                JOIN detection_runs r ON r.id = a.run_id
                WHERE r.batch_id = ?
                ORDER BY a.id DESC
                """,
                (batch_id,),
            ).fetchall()

    alerts = []
    for row in rows:
        tx_ids = json.loads(row["transaction_ids"])
        placeholders = ",".join("?" * len(tx_ids))
        transactions = []
        if tx_ids:
            tx_rows = conn.execute(
                f"""
                SELECT id, amount_cents, description, transaction_date, account_id, counterparty_id
                FROM transactions WHERE id IN ({placeholders})
                ORDER BY id
                """,
                tx_ids,
            ).fetchall()
            transactions = [
                {
                    "id": t["id"],
                    "amount": cents_to_dollars(t["amount_cents"]),
                    "description": t["description"],
                    "transaction_date": t["transaction_date"],
                    "account_id": t["account_id"],
                    "counterparty_id": t["counterparty_id"],
                }
                for t in tx_rows
            ]

        alerts.append(
            {
                "id": row["id"],
                "run_id": row["run_id"],
                "fraud_type": row["fraud_type"],
                "total": cents_to_dollars(row["total_cents"]),
                "total_cents": row["total_cents"],
                "description": row["description"],
                "transaction_ids": tx_ids,
                "transactions": transactions,
                "target": cents_to_dollars(row["target_cents"]) if row["target_cents"] is not None else None,
                "tolerance": cents_to_dollars(row["tolerance_cents"]) if row["tolerance_cents"] is not None else None,
                "created_at": row["created_at"],
            }
        )

    return success_response({"alerts": alerts, "count": len(alerts)})


@app.route("/api/runs", methods=["GET"])
def list_runs():
    """List detection runs, optionally filtered by batch_id."""
    batch_id = request.args.get("batch_id", type=int)

    query = """
        SELECT r.id, r.batch_id, r.target_cents, r.tolerance_cents, r.created_at,
               COUNT(a.id) AS alert_count
        FROM detection_runs r
        LEFT JOIN alerts a ON a.run_id = r.id
    """
    params: tuple = ()

    if batch_id is not None:
        query += " WHERE r.batch_id = ?"
        params = (batch_id,)

    query += " GROUP BY r.id ORDER BY r.id DESC"

    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()

    runs = [
        {
            "id": row["id"],
            "batch_id": row["batch_id"],
            "target": cents_to_dollars(row["target_cents"]),
            "tolerance": cents_to_dollars(row["tolerance_cents"]),
            "created_at": row["created_at"],
            "alert_count": row["alert_count"],
        }
        for row in rows
    ]

    return success_response({"runs": runs, "count": len(runs)})


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    init_db()
    print("Database ready at:", BASE_DIR / "fraud.db")
    print("Open dashboard: http://127.0.0.1:5000/")
    print("API docs: see comments in app.py")
    # debug=True reloads on code changes (fine for local labs)
    app.run(host="127.0.0.1", port=5000, debug=True)
