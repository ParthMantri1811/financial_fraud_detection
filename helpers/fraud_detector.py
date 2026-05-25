"""
fraud_detector.py — Orchestrates and executes multiple fraud detection rules:
1. Structuring (Subset-Sum)
2. Circular Transactions (Round-Tripping)
3. First-Time Large Payments
4. Rapid Velocity (High Frequency)
5. Late-Night High-Value Transactions
"""

import json
import sqlite3
from datetime import datetime
from collections import defaultdict
from typing import Any

from helpers.subset_sum import find_subsets, cents_to_dollars, MAX_TRANSACTIONS, MAX_SOLUTIONS

# Simple date/time parsing with multiple format support
def parse_date(date_str: str) -> datetime:
    if not date_str:
        return None
    date_str = date_str.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue
    return None


def tx_to_dict(row: sqlite3.Row) -> dict:
    """Convert database row to standard transaction dictionary."""
    return {
        "id": row["id"],
        "amount": cents_to_dollars(row["amount_cents"]),
        "amount_cents": row["amount_cents"],
        "description": row["description"] or "",
        "transaction_date": row["transaction_date"] or "",
        "account_id": row["account_id"] or "",
        "counterparty_id": row["counterparty_id"] if "counterparty_id" in row.keys() else None,
    }


# ---------------------------------------------------------------------------
# Fraud Detection Algorithms
# ---------------------------------------------------------------------------

def detect_structuring(txs: list[dict], target_cents: int, tolerance_cents: int, min_subset_size: int, max_solutions: int) -> list[dict]:
    """Find subsets of transactions grouped by account that sum close to the target."""
    # Group by account_id
    txs_by_account = defaultdict(list)
    for t in txs:
        acct_id = t["account_id"] or ""
        txs_by_account[acct_id].append(t)

    alerts = []
    for acct_id, acct_txs in txs_by_account.items():
        if len(alerts) >= max_solutions:
            break

        n_acct = len(acct_txs)
        if n_acct > MAX_TRANSACTIONS:
            # Clip or skip if too large for subset-sum to prevent performance issues
            acct_txs = acct_txs[:MAX_TRANSACTIONS]

        amounts = [t["amount_cents"] for t in acct_txs]
        acct_subsets = find_subsets(
            amounts,
            target_cents,
            tolerance_cents,
            max_solutions=max_solutions - len(alerts),
            min_subset_size=min_subset_size,
        )

        for indices in acct_subsets:
            chosen = [acct_txs[i] for i in indices]
            total_cents = sum(t["amount_cents"] for t in chosen)
            acct_label = f"Account {acct_id}" if acct_id else "unspecified account"
            alerts.append({
                "fraud_type": "structuring",
                "total_cents": total_cents,
                "description": f"Structuring alert: {len(chosen)} transactions on {acct_label} sum to {cents_to_dollars(total_cents):,.2f} (Target: {cents_to_dollars(target_cents):,.2f}).",
                "transactions": chosen,
                "tx_ids": [t["id"] for t in chosen],
            })

    return alerts


def detect_circular_transactions(txs: list[dict], min_len: int = 2, max_len: int = 5) -> list[dict]:
    """
    Find circular transfers (e.g. A -> B -> A or A -> B -> C -> A) in the transaction set.
    """
    adj = defaultdict(list)
    for t in txs:
        u = t["account_id"]
        v = t["counterparty_id"]
        if u and v and u != v:
            adj[u].append((v, t))

    cycles = []
    visited_sigs = set()

    def dfs(node: str, start_node: str, path_nodes: list[str], path_txs: list[dict]):
        if len(path_nodes) > max_len:
            return
        for neighbor, tx in adj[node]:
            if neighbor == start_node:
                if len(path_nodes) >= min_len:
                    cycle_txs = path_txs + [tx]
                    tx_ids = sorted(t["id"] for t in cycle_txs)
                    sig = tuple(tx_ids)
                    if sig not in visited_sigs:
                        visited_sigs.add(sig)
                        total_cents = sum(t["amount_cents"] for t in cycle_txs)
                        path_str = " ➔ ".join(path_nodes + [neighbor])
                        cycles.append({
                            "fraud_type": "circular",
                            "total_cents": total_cents,
                            "description": f"Circular loop detected: {path_str} involving {len(cycle_txs)} transactions totaling ${cents_to_dollars(total_cents):,.2f}.",
                            "transactions": cycle_txs,
                            "tx_ids": tx_ids,
                        })
            elif neighbor not in path_nodes:
                dfs(neighbor, start_node, path_nodes + [neighbor], path_txs + [tx])

    for start in list(adj.keys()):
        dfs(start, start, [start], [])

    # Sort cycles by amount descending
    cycles.sort(key=lambda c: c["total_cents"], reverse=True)
    return cycles


def detect_first_time_payments(conn: sqlite3.Connection, txs: list[dict], batch_id: int, threshold_cents: int) -> list[dict]:
    """
    Flag transactions that are payments to a counterparty never seen in previous batches,
    and exceeding a certain threshold amount.
    """
    alerts = []
    for t in txs:
        v = t["counterparty_id"]
        if not v:
            continue
        amt = t["amount_cents"]
        if amt < threshold_cents:
            continue

        # Check historically in previous batches
        prev_count = conn.execute(
            """
            SELECT COUNT(*) FROM transactions
            WHERE (account_id = ? OR counterparty_id = ?) AND batch_id != ?
            """,
            (v, v, batch_id)
        ).fetchone()[0]

        if prev_count > 0:
            continue

        # Check earlier in the current batch
        earlier_count = 0
        for other in txs:
            if other["id"] == t["id"]:
                break
            if other["account_id"] == v or other["counterparty_id"] == v:
                earlier_count += 1

        if earlier_count == 0:
            alerts.append({
                "fraud_type": "first_time_payment",
                "total_cents": amt,
                "description": f"First-time large payment of ${cents_to_dollars(amt):,.2f} sent from Account {t['account_id']} to new Account {v}.",
                "transactions": [t],
                "tx_ids": [t["id"]],
                "counterparty_id": v,
                "account_id": t["account_id"],
            })
    return alerts


def detect_velocity_transactions(txs: list[dict], max_tx_count: int, time_window_minutes: int) -> list[dict]:
    """
    Find accounts making an unusually high volume of transactions in a short time.
    """
    by_account = defaultdict(list)
    for t in txs:
        acct = t["account_id"]
        if acct:
            by_account[acct].append(t)

    alerts = []
    for acct, acct_txs in by_account.items():
        parsed = []
        for t in acct_txs:
            dt = parse_date(t["transaction_date"])
            if dt:
                parsed.append((dt, t))

        # Sort chronologically
        parsed.sort(key=lambda x: x[0])

        n = len(parsed)
        for i in range(n):
            window = [parsed[i]]
            for j in range(i + 1, n):
                diff = (parsed[j][0] - parsed[i][0]).total_seconds() / 60.0
                if diff <= time_window_minutes:
                    window.append(parsed[j])
                else:
                    break

            if len(window) >= max_tx_count:
                tx_ids = sorted(item[1]["id"] for item in window)
                if not any(a["tx_ids"] == tx_ids for a in alerts):
                    total_cents = sum(item[1]["amount_cents"] for item in window)
                    span = round((window[-1][0] - window[0][0]).total_seconds() / 60.0, 1)
                    alerts.append({
                        "fraud_type": "velocity",
                        "total_cents": total_cents,
                        "description": f"Rapid velocity on Account {acct}: {len(window)} transactions in {span} mins (threshold: {max_tx_count} in {time_window_minutes} mins), totaling ${cents_to_dollars(total_cents):,.2f}.",
                        "transactions": [item[1] for item in window],
                        "tx_ids": tx_ids,
                        "account_id": acct,
                    })
    return alerts


def detect_late_night_transactions(txs: list[dict], threshold_cents: int, start_hour: int = 23, end_hour: int = 5) -> list[dict]:
    """
    Flag transactions made at late night hours (e.g. 11 PM to 5 AM) that exceed a target amount.
    """
    alerts = []
    for t in txs:
        dt = parse_date(t["transaction_date"])
        if not dt:
            continue
        hr = dt.hour
        is_late_night = False
        if start_hour > end_hour:
            is_late_night = (hr >= start_hour or hr < end_hour)
        else:
            is_late_night = (start_hour <= hr < end_hour)

        if is_late_night and t["amount_cents"] >= threshold_cents:
            alerts.append({
                "fraud_type": "late_night",
                "total_cents": t["amount_cents"],
                "description": f"Late-night high-value transaction of ${cents_to_dollars(t['amount_cents']):,.2f} on Account {t['account_id']} at {dt.strftime('%H:%M:%S')} (suspicious window: {start_hour:02d}:00 - {end_hour:02d}:00).",
                "transactions": [t],
                "tx_ids": [t["id"]],
                "account_id": t["account_id"],
            })
    return alerts


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

def run_detection(
    conn: sqlite3.Connection,
    batch_id: int,
    target_cents: int = None,
    tolerance_cents: int = 0,
    max_solutions: int = MAX_SOLUTIONS,
    min_subset_size: int = 2,
    rules_config: dict = None,
) -> dict[str, Any]:
    """
    Run multi-criteria fraud detection on a batch and store alerts.
    Supports backward compatibility with older (subset-sum only) API calls.
    """
    # 1. Fetch transactions for the batch
    rows = conn.execute(
        """
        SELECT id, amount_cents, description, transaction_date, account_id, counterparty_id
        FROM transactions WHERE batch_id = ? ORDER BY id
        """,
        (batch_id,),
    ).fetchall()

    if not rows:
        raise ValueError("No transactions in this batch")

    txs = [tx_to_dict(r) for r in rows]

    # 2. Build or read the rules configuration
    if rules_config is None:
        # Legacy/Backward-compatible fallback mode (just run structuring)
        rules_config = {
            "structuring": {
                "enabled": True,
                "target_cents": target_cents if target_cents is not None else 5000000,
                "tolerance_cents": tolerance_cents,
                "min_subset_size": min_subset_size,
                "max_solutions": max_solutions,
            }
        }

    all_alerts = []

    # Rule A: Structuring (Subset-Sum)
    c_struct = rules_config.get("structuring")
    if c_struct and c_struct.get("enabled"):
        t_cents = c_struct.get("target_cents") or target_cents or 5000000
        tol_cents = c_struct.get("tolerance_cents") or tolerance_cents or 0
        min_sz = c_struct.get("min_subset_size") or min_subset_size or 2
        max_sol = c_struct.get("max_solutions") or max_solutions or MAX_SOLUTIONS
        all_alerts.extend(detect_structuring(txs, t_cents, tol_cents, min_sz, max_sol))

    # Rule B: Circular Transactions
    c_circ = rules_config.get("circular")
    if c_circ and c_circ.get("enabled"):
        min_l = int(c_circ.get("min_cycle_length", 2))
        max_l = int(c_circ.get("max_cycle_length", 5))
        all_alerts.extend(detect_circular_transactions(txs, min_len=min_l, max_len=max_l))

    # Rule C: First-Time Large Payments
    c_first = rules_config.get("first_time_payment")
    if c_first and c_first.get("enabled"):
        thresh = int(c_first.get("threshold_cents", 1000000)) # Default $10k
        all_alerts.extend(detect_first_time_payments(conn, txs, batch_id, thresh))

    # Rule D: Rapid Velocity
    c_veloc = rules_config.get("velocity")
    if c_veloc and c_veloc.get("enabled"):
        max_tx = int(c_veloc.get("max_tx_count", 3))
        win_min = int(c_veloc.get("time_window_minutes", 60))
        all_alerts.extend(detect_velocity_transactions(txs, max_tx, win_min))

    # Rule E: Late-Night High-Value
    c_late = rules_config.get("late_night")
    if c_late and c_late.get("enabled"):
        thresh = int(c_late.get("threshold_cents", 500000)) # Default $5k
        s_hr = int(c_late.get("start_hour", 23))
        e_hr = int(c_late.get("end_hour", 5))
        all_alerts.extend(detect_late_night_transactions(txs, thresh, s_hr, e_hr))

    # 3. Store alerts in SQLite DB
    # We create a detection_run row. If target_cents is missing, save null.
    cur = conn.execute(
        "INSERT INTO detection_runs (batch_id, target_cents, tolerance_cents) VALUES (?, ?, ?)",
        (batch_id, target_cents, tolerance_cents),
    )
    run_id = cur.lastrowid

    saved_alerts = []
    for a in all_alerts:
        conn.execute(
            """
            INSERT INTO alerts (run_id, fraud_type, total_cents, description, transaction_ids)
            VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, a["fraud_type"], a["total_cents"], a["description"], json.dumps(a["tx_ids"])),
        )
        saved_alerts.append({
            "fraud_type": a["fraud_type"],
            "total": cents_to_dollars(a["total_cents"]),
            "total_cents": a["total_cents"],
            "description": a["description"],
            "transaction_ids": a["tx_ids"],
            "transactions": a["transactions"],
            "run_id": run_id,
        })

    conn.commit()

    # Create detailed response message
    summary_parts = []
    types_found = defaultdict(int)
    for a in saved_alerts:
        types_found[a["fraud_type"]] += 1

    for ftype, count in types_found.items():
        summary_parts.append(f"{count} {ftype}")

    if saved_alerts:
        message = f"Found {len(saved_alerts)} alert(s): " + ", ".join(summary_parts) + "."
    else:
        message = "No suspicious transactions or subsets matched the detection rules."

    return {
        "run_id": run_id,
        "batch_id": batch_id,
        "alerts": saved_alerts,
        "message": message,
    }
