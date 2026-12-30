import json

from src import hl_identity


def test_phone_queue_is_bounded_and_withholds_roles_after_an_error(tmp_path, monkeypatch):
    wallets = ["0x" + f"{i:040x}" for i in range(1, 13)]
    now = "2026-12-29T11:00:00+00:00"
    rows = [{"wallet": w, "reopened": False, "payment_refs": ["tx"], "order": {"hash": "h"}}
            for w in wallets]
    rows[0].update(circle_refs=["credit"], reopened=True)
    report = {"computed_at": now, "investigation_queue": {"rows": rows, "ranked_at": now},
              "identities": {wallets[0]: {"role": "user", "role_error": "timeout"},
                             wallets[1]: {"role": "missing", "role_checked_at": now}}}
    monkeypatch.setattr(hl_identity, "IDENTITY_DIR", tmp_path)
    hl_identity.save(report)
    assert json.loads((tmp_path / "latest.json").read_text()) == report
    view = json.loads((tmp_path / "review.json").read_text())
    assert view["research_only"] and view["total"] == 12 and len(view["rows"]) == 10
    first, second = view["rows"][:2]
    assert first["role_failed"] and first["role"] is None and first["reopened"]
    assert first["signals"] == ["payment", "credit", "orders"]
    assert second["role"] == "missing" and second["role_checked_at"] == now
    assert "identities" not in view
