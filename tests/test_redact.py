from __future__ import annotations

from quantlog import E, event, get_logger
from quantlog.redact import MASK, Redactor

log = get_logger("tests.redact")
redactor = Redactor(["api_key", "secret", "signature", "listenKey", "token", "secret_key"])


def test_payload_keys_are_masked_at_any_depth_and_any_case() -> None:
    payload = {"API_KEY": "k", "nested": {"Secret": "s", "keep": 1},
               "list": [{"token": "t"}, "plain"]}
    assert redactor.payload(payload) == {"API_KEY": MASK, "nested": {"Secret": MASK, "keep": 1},
                                         "list": [{"token": MASK}, "plain"]}


def test_secret_pairs_in_text_are_masked() -> None:
    url = "https://open-api.bingx.com/x?symbol=SOL&timestamp=1&signature=abc123"
    assert redactor.text(url).endswith("signature=***")
    assert "SOL" in redactor.text(url)
    assert redactor.text("{'X-BX-APIKEY': 'zzz'}") == "{'X-BX-APIKEY': 'zzz'}"  # not a listed key
    assert redactor.text('{"listenKey": "lk-1", "a": 1}') == '{"listenKey": "***", "a": 1}'
    assert redactor.text("secret_key=abc&x=1") == "secret_key=***&x=1"


def test_words_that_only_contain_a_key_are_left_alone() -> None:
    assert redactor.text("tokens: 5, mysecretsauce") == "tokens: 5, mysecretsauce"


def test_records_are_masked_in_payload_message_and_traceback(qlog) -> None:
    try:
        raise RuntimeError("request failed: GET /x?signature=deadbeef")
    except RuntimeError:
        event(log, E.SYSTEM_API_ERROR, "GET /x?signature=%s", "deadbeef", exc_info=True,
              operation="get", code=1, headers={"api_key": "k"})
    record = qlog.records[-1]
    assert "deadbeef" not in str(record)
    assert record["payload"]["headers"] == {"api_key": MASK}
    assert record["msg"] == "GET /x?signature=***"


def test_ledger_rows_are_masked_too(qlog) -> None:
    event(log, E.ORDER_PLACED, "placed", ledger=True, symbol="SOL-USDT", side="BUY",
          role="entry", qty=1, price=2, signature="sig")
    assert qlog.ledger[-1]["payload"]["signature"] == MASK
