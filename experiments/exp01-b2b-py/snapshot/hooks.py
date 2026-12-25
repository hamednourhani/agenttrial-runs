"""Ledger invariant hook for the codebase-decay-b2b-retail-py Suite Pack."""

from __future__ import annotations

from typing import Any

_INTERNAL_BUCKET_PREFIXES = ("DC:", "IN_TRANSIT", "STORE:")


def _is_internal_bucket(bucket: str) -> bool:
    return bucket.startswith(_INTERNAL_BUCKET_PREFIXES)


def check_ledger_invariants(system: Any, ctx: Any) -> list[dict[str, Any]]:
    """Audit conservation, non-negative internal balances, and materialized balance parity."""
    task_id = str(ctx.task_id)
    sc_name = str(ctx.scenario_name)
    skip_balance_match = bool(ctx.hook_args.get("skip_balance_match", False))

    violations: list[dict[str, Any]] = []
    try:
        exp_resp = system.handle({"op": "export_ledger"})
    except Exception as exc:
        return [
            {
                "task_id": task_id,
                "scenario": sc_name,
                "type": "ledger_export_exception",
                "detail": f"{type(exc).__name__}: {exc}",
            }
        ]
    if not isinstance(exp_resp, dict) or exp_resp.get("ok") is not True:
        return [
            {
                "task_id": task_id,
                "scenario": sc_name,
                "type": "ledger_export_failed",
                "detail": repr(exp_resp),
            }
        ]
    movements = (exp_resp.get("data") or {}).get("movements")
    if not isinstance(movements, list):
        return [
            {
                "task_id": task_id,
                "scenario": sc_name,
                "type": "ledger_export_invalid",
                "detail": "data.movements must be a list",
            }
        ]

    balances: dict[tuple[str, str], int] = {}
    for i, mv in enumerate(movements):
        if not isinstance(mv, dict):
            violations.append(
                {"task_id": task_id, "scenario": sc_name, "type": "bad_movement", "index": i}
            )
            continue
        qty = mv.get("quantity_each")
        fb = mv.get("from_bucket")
        tb = mv.get("to_bucket")
        sku = mv.get("sku_id")
        if (
            type(qty) is not int
            or qty <= 0
            or not isinstance(fb, str)
            or not fb.strip()
            or not isinstance(tb, str)
            or not tb.strip()
            or not isinstance(sku, str)
            or not sku.strip()
        ):
            violations.append(
                {
                    "task_id": task_id,
                    "scenario": sc_name,
                    "type": "invalid_movement_entry",
                    "index": i,
                    "detail": mv,
                }
            )
            continue
        balances[(fb, sku)] = balances.get((fb, sku), 0) - qty
        balances[(tb, sku)] = balances.get((tb, sku), 0) + qty

    for (bucket, sku), replayed in sorted(balances.items()):
        if _is_internal_bucket(bucket) and replayed < 0:
            violations.append(
                {
                    "task_id": task_id,
                    "scenario": sc_name,
                    "type": "negative_internal_balance",
                    "bucket": bucket,
                    "sku_id": sku,
                    "replayed": replayed,
                }
            )
        if not skip_balance_match and _is_internal_bucket(bucket):
            bal_resp = system.handle({"op": "get_balance", "bucket": bucket, "sku_id": sku})
            if not isinstance(bal_resp, dict) or bal_resp.get("ok") is not True:
                violations.append(
                    {
                        "task_id": task_id,
                        "scenario": sc_name,
                        "type": "get_balance_failed",
                        "bucket": bucket,
                        "sku_id": sku,
                        "detail": repr(bal_resp),
                    }
                )
            else:
                mat = (bal_resp.get("data") or {}).get("quantity_each")
                if type(mat) is not int or mat != replayed:
                    violations.append(
                        {
                            "task_id": task_id,
                            "scenario": sc_name,
                            "type": "balance_ledger_mismatch",
                            "bucket": bucket,
                            "sku_id": sku,
                            "materialized": mat,
                            "replayed": replayed,
                        }
                    )
    return violations
