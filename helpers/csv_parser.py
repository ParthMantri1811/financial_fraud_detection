"""
csv_parser.py — Read transaction CSV files.

Expected columns (case-insensitive):
  - amount (required)
  - description, transaction_date, account_id (optional)

Amounts are converted to integer cents for exact arithmetic.
"""

import csv
import io
from typing import Any


def dollars_to_cents(amount_str: str) -> int:
    """
    Convert a dollar string like "9400.00" or "9,400.50" to cents (940000).
    Raises ValueError if the value is invalid.
    """
    cleaned = amount_str.strip().replace(",", "").replace("$", "")
    if not cleaned:
        raise ValueError("Empty amount")

    # Split dollars and optional cents.
    if "." in cleaned:
        dollars_part, cents_part = cleaned.split(".", 1)
        cents_part = (cents_part + "00")[:2]  # keep at most 2 decimal digits
    else:
        dollars_part, cents_part = cleaned, "00"

    dollars = int(dollars_part) if dollars_part else 0
    cents = int(cents_part)
    return dollars * 100 + cents


def parse_transactions_csv(file_bytes: bytes) -> list[dict[str, Any]]:
    """
    Parse CSV content and return a list of transaction dicts ready for INSERT.

    Each dict has keys: amount_cents, description, transaction_date, account_id
    """
    text = file_bytes.decode("utf-8-sig")  # utf-8-sig handles Excel BOM
    reader = csv.DictReader(io.StringIO(text))

    if not reader.fieldnames:
        raise ValueError("CSV file has no header row")

    # Normalize header names to lowercase for flexible matching.
    field_map = {name.strip().lower(): name for name in reader.fieldnames}

    if "amount" not in field_map:
        raise ValueError("CSV must include an 'amount' column")

    amount_key = field_map["amount"]
    desc_key = field_map.get("description")
    date_key = field_map.get("transaction_date") or field_map.get("date")
    acct_key = field_map.get("account_id") or field_map.get("account")
    counterparty_key = (
        field_map.get("counterparty_id")
        or field_map.get("counterparty")
        or field_map.get("to_account")
        or field_map.get("receiver")
    )

    transactions: list[dict[str, Any]] = []

    for row_num, row in enumerate(reader, start=2):  # row 1 is header
        raw_amount = (row.get(amount_key) or "").strip()
        if not raw_amount:
            continue  # skip blank lines

        try:
            amount_cents = dollars_to_cents(raw_amount)
        except ValueError as exc:
            raise ValueError(f"Row {row_num}: invalid amount '{raw_amount}'") from exc

        if amount_cents <= 0:
            raise ValueError(f"Row {row_num}: amount must be positive")

        transactions.append(
            {
                "amount_cents": amount_cents,
                "description": (row.get(desc_key) or "").strip() if desc_key else "",
                "transaction_date": (row.get(date_key) or "").strip() if date_key else "",
                "account_id": (row.get(acct_key) or "").strip() if acct_key else "",
                "counterparty_id": ((row.get(counterparty_key) or "").strip() or None) if counterparty_key else None,
            }
        )

    if not transactions:
        raise ValueError("No valid transactions found in CSV")

    return transactions
