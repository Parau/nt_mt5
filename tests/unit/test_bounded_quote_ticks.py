"""
Bounded historical QuoteTick unit coverage.

Purpose/Single Responsibility:
    Deterministic proofs for the QuoteTick bounded helper and the
    ``_request_quote_ticks`` gate: ``copy_ticks_range`` + ``COPY_TICKS_INFO``,
    empty success vs None failure, inclusive ``time_msc`` filtering, and
    isolation from the legacy ``get_historical_ticks`` path.

Data Flow & Dependencies:
    Exercises ``get_historical_quote_ticks_range`` with stub MT5 surfaces and
    NumPy fixtures; uses XP WDON26 instrument fixture. Gate tests bind
    ``MetaTrader5DataClient._request_quote_ticks`` on a stub host.

Premises & Limitations:
    No live terminal. Legacy QuoteTick conversion remains covered by
    ``test_historical_quote_ticks.py``.
"""
from __future__ import annotations

import json
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pandas as pd
import pytest
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.data.messages import RequestQuoteTicks
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue

from nautilus_mt5.client.errors import MT5HistoricalDataError
from nautilus_mt5.client.market_data import MetaTrader5ClientMarketDataMixin
from nautilus_mt5.data import MetaTrader5DataClient
from nautilus_mt5.data_types import MT5Symbol, MT5SymbolDetails
from nautilus_mt5.parsing.instruments import parse_instrument
from nautilus_mt5.tick_routing import (
    TICK_FLAG_ASK,
    TICK_FLAG_BID,
    TICK_FLAG_LAST,
    TICK_FLAG_VOLUME,
)
from nautilus_mt5.venue_profile import XP_B3_PROFILE
from tests.support.fake_mt5_rpyc_bridge import MT5_TICK_DTYPE, _make_tick_array

_TEST_DATA = pathlib.Path(__file__).parent.parent / "test_data"
_VENUE = Venue("METATRADER_5")
_WDON26_ID = InstrumentId(Symbol("WDON26"), _VENUE)
_QUOTE_FLAGS = TICK_FLAG_BID | TICK_FLAG_ASK


def _wdon26_instrument():
    data = json.loads((_TEST_DATA / "symbol_info_wdon26.json").read_text())
    data.pop("_comment", None)
    data["symbol"] = MT5Symbol(**data["symbol"])
    return parse_instrument(MT5SymbolDetails(**data), venue_profile=XP_B3_PROFILE)


class _BoundedQuoteHelperHost(MetaTrader5ClientMarketDataMixin):
    """Minimal host for exercising the bounded QuoteTick mixin helper."""

    def __init__(self, mt5: Any) -> None:
        self._mt5_client = {"mt5": mt5}
        self._clock = MagicMock()
        self._clock.timestamp_ns.return_value = 1_700_000_000_000_000_000
        self._log = MagicMock()
        self._cache = MagicMock()


def _quote_row(
    time_s: int,
    bid: float,
    ask: float,
    time_msc: int,
    flags: int = _QUOTE_FLAGS,
    *,
    last: float = 0.0,
    volume: int = 1,
    volume_real: float = 1.0,
) -> tuple[Any, ...]:
    return (time_s, bid, ask, last, volume, time_msc, flags, volume_real)


@pytest.mark.asyncio
async def test_empty_ndarray_is_success() -> None:
    raw = np.zeros(0, dtype=MT5_TICK_DTYPE)
    mt5 = SimpleNamespace(
        COPY_TICKS_INFO=1,
        copy_ticks_range=MagicMock(return_value=raw),
        last_error=MagicMock(return_value=(0, "OK")),
    )
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")

    ticks = await host.get_historical_quote_ticks_range(
        symbol=MT5Symbol(symbol="WDON26"),
        instrument=instrument,
        start_date_time=start,
        end_date_time=end,
    )
    assert ticks == []
    mt5.copy_ticks_range.assert_called_once()
    args = mt5.copy_ticks_range.call_args[0]
    assert args[3] == 1  # COPY_TICKS_INFO


@pytest.mark.asyncio
async def test_none_is_failure_not_empty_success() -> None:
    mt5 = SimpleNamespace(
        COPY_TICKS_INFO=1,
        copy_ticks_range=MagicMock(return_value=None),
        last_error=MagicMock(return_value=(-1, "ERR")),
    )
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")

    with pytest.raises(MT5HistoricalDataError, match="returned None"):
        await host.get_historical_quote_ticks_range(
            symbol=MT5Symbol(symbol="WDON26"),
            instrument=instrument,
            start_date_time=start,
            end_date_time=end,
        )


@pytest.mark.asyncio
async def test_provider_exception_raises() -> None:
    mt5 = SimpleNamespace(
        COPY_TICKS_INFO=1,
        copy_ticks_range=MagicMock(side_effect=RuntimeError("transport")),
    )
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")

    with pytest.raises(MT5HistoricalDataError, match="copy_ticks_range failed"):
        await host.get_historical_quote_ticks_range(
            symbol=MT5Symbol(symbol="WDON26"),
            instrument=instrument,
            start_date_time=start,
            end_date_time=end,
        )


@pytest.mark.asyncio
async def test_netref_like_ndarray_subclass_rejected() -> None:
    class NetrefNdarray(np.ndarray):
        pass

    base = _make_tick_array([_quote_row(1700000000, 5178.5, 5179.0, 1700000000000)])
    netref = base.view(NetrefNdarray)
    assert isinstance(netref, np.ndarray)
    assert type(netref) is not np.ndarray

    mt5 = SimpleNamespace(
        COPY_TICKS_INFO=1,
        copy_ticks_range=MagicMock(return_value=netref),
    )
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")

    with pytest.raises(MT5HistoricalDataError, match="exact local numpy.ndarray"):
        await host.get_historical_quote_ticks_range(
            symbol=MT5Symbol(symbol="WDON26"),
            instrument=instrument,
            start_date_time=start,
            end_date_time=end,
        )


@pytest.mark.asyncio
async def test_missing_time_msc_fails() -> None:
    dtype = np.dtype(
        [
            ("time", "<i8"),
            ("bid", "<f8"),
            ("ask", "<f8"),
            ("last", "<f8"),
            ("volume", "<u8"),
            ("flags", "<u4"),
            ("volume_real", "<f8"),
        ],
    )
    raw = np.array([(1700000000, 5178.5, 5179.0, 0.0, 1, 6, 1.0)], dtype=dtype)
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock(return_value=raw))
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")

    with pytest.raises(MT5HistoricalDataError, match="missing required fields"):
        await host.get_historical_quote_ticks_range(
            symbol=MT5Symbol(symbol="WDON26"),
            instrument=instrument,
            start_date_time=start,
            end_date_time=end,
        )


@pytest.mark.asyncio
async def test_invalid_time_msc_fails() -> None:
    raw = _make_tick_array([_quote_row(1700000000, 5178.5, 5179.0, 0)])
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock(return_value=raw))
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")

    with pytest.raises(MT5HistoricalDataError, match="Invalid time_msc"):
        await host.get_historical_quote_ticks_range(
            symbol=MT5Symbol(symbol="WDON26"),
            instrument=instrument,
            start_date_time=start,
            end_date_time=end,
        )


@pytest.mark.asyncio
async def test_provider_envelope_same_second_widens() -> None:
    raw = np.zeros(0, dtype=MT5_TICK_DTYPE)
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock(return_value=raw))
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp(1700000000_500_000_000, unit="ns", tz="UTC")
    end = start

    await host.get_historical_quote_ticks_range(
        symbol=MT5Symbol(symbol="WDON26"),
        instrument=instrument,
        start_date_time=start,
        end_date_time=end,
    )
    _, date_from, date_to, flags = mt5.copy_ticks_range.call_args[0]
    assert date_from == 1700000000
    assert date_to == 1700000001
    assert flags == 1


@pytest.mark.asyncio
async def test_exact_logical_filter_and_multiplicity() -> None:
    rows = [
        _quote_row(1699999999, 5178.0, 5178.5, 1699999999000),
        _quote_row(1700000000, 5178.5, 5179.0, 1700000000123),
        _quote_row(1700000000, 5178.0, 5178.5, 1700000000123, TICK_FLAG_ASK),
        _quote_row(1700000002, 5179.0, 5179.5, 1700000002000),
    ]
    raw = _make_tick_array(rows)
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock(return_value=raw))
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp(1700000000123_000_000, unit="ns", tz="UTC")
    end = start

    ticks = await host.get_historical_quote_ticks_range(
        symbol=MT5Symbol(symbol="WDON26"),
        instrument=instrument,
        start_date_time=start,
        end_date_time=end,
    )
    assert len(ticks) == 2
    assert ticks[0].ts_event == ticks[1].ts_event == 1700000000123_000_000
    assert float(ticks[0].bid_price) == 5178.5
    assert float(ticks[1].bid_price) == 5178.0


@pytest.mark.asyncio
async def test_trade_only_residual_bbo_is_not_emitted() -> None:
    raw = _make_tick_array(
        [
            _quote_row(
                1700000000,
                5178.5,
                5179.0,
                1700000000000,
                TICK_FLAG_LAST | TICK_FLAG_VOLUME,
                last=5178.5,
                volume=2,
                volume_real=2.0,
            ),
        ],
    )
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock(return_value=raw))
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")

    ticks = await host.get_historical_quote_ticks_range(
        symbol=MT5Symbol(symbol="WDON26"),
        instrument=instrument,
        start_date_time=start,
        end_date_time=end,
    )
    assert ticks == []


@pytest.mark.asyncio
async def test_naive_bound_rejected() -> None:
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock())
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    with pytest.raises(MT5HistoricalDataError, match="timezone-aware"):
        await host.get_historical_quote_ticks_range(
            symbol=MT5Symbol(symbol="WDON26"),
            instrument=instrument,
            start_date_time=pd.Timestamp("2023-11-14 22:13:20"),
            end_date_time=pd.Timestamp("2023-11-14 22:13:21", tz="UTC"),
        )


@pytest.mark.asyncio
async def test_malformed_routing_metadata_raises_historical_error() -> None:
    raw = _make_tick_array([_quote_row(1700000000, 5178.5, 5179.0, 1700000000000)])
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock(return_value=raw))
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    instrument.info["trade_mode"] = "not-an-int"

    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")
    with pytest.raises(MT5HistoricalDataError, match="routing/converting"):
        await host.get_historical_quote_ticks_range(
            symbol=MT5Symbol(symbol="WDON26"),
            instrument=instrument,
            start_date_time=start,
            end_date_time=end,
        )


@pytest.mark.asyncio
async def test_bounded_ts_init_equals_ts_event_not_fetch_clock() -> None:
    rows = [
        _quote_row(1700000000, 5178.5, 5179.0, 1700000000100, TICK_FLAG_BID),
        _quote_row(1700000000, 5179.0, 5179.5, 1700000000200, TICK_FLAG_ASK),
        _quote_row(1700000000, 5179.5, 5180.0, 1700000000300),
    ]
    raw = _make_tick_array(rows)
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock(return_value=raw))
    host = _BoundedQuoteHelperHost(mt5)
    fetch_clock_ns = 1_800_000_000_000_000_000
    host._clock.timestamp_ns.return_value = fetch_clock_ns
    instrument = _wdon26_instrument()

    ticks = await host.get_historical_quote_ticks_range(
        symbol=MT5Symbol(symbol="WDON26"),
        instrument=instrument,
        start_date_time=pd.Timestamp(1700000000000_000_000, unit="ns", tz="UTC"),
        end_date_time=pd.Timestamp(1700000000999_000_000, unit="ns", tz="UTC"),
    )

    assert [t.ts_event for t in ticks] == [
        1700000000100_000_000,
        1700000000200_000_000,
        1700000000300_000_000,
    ]
    assert all(t.ts_init == t.ts_event for t in ticks)
    assert all(t.ts_init < fetch_clock_ns for t in ticks)


@pytest.mark.asyncio
async def test_uncapped_result_larger_than_typical_capacity() -> None:
    n = 50
    rows = [
        _quote_row(1700000000, 5178.5 + (i * 0.5), 5179.0 + (i * 0.5), 1700000000000 + i)
        for i in range(n)
    ]
    raw = _make_tick_array(rows)
    mt5 = SimpleNamespace(COPY_TICKS_INFO=1, copy_ticks_range=MagicMock(return_value=raw))
    host = _BoundedQuoteHelperHost(mt5)
    instrument = _wdon26_instrument()
    start = pd.Timestamp(1700000000000_000_000, unit="ns", tz="UTC")
    end = pd.Timestamp(1700000000049_000_000, unit="ns", tz="UTC")

    ticks = await host.get_historical_quote_ticks_range(
        symbol=MT5Symbol(symbol="WDON26"),
        instrument=instrument,
        start_date_time=start,
        end_date_time=end,
    )
    assert len(ticks) == n
    mt5.copy_ticks_range.assert_called_once()


def _quote_request(
    *,
    start: pd.Timestamp | None,
    end: pd.Timestamp | None,
    limit: int,
    request_id: UUID4 | None = None,
    params: dict[str, Any] | None = None,
) -> RequestQuoteTicks:
    return RequestQuoteTicks(
        instrument_id=_WDON26_ID,
        start=start,
        end=end,
        limit=limit,
        client_id=None,
        venue=_VENUE,
        callback=None,
        request_id=request_id or UUID4(),
        ts_init=1_700_000_000_000_000_000,
        params=params,
    )


def _request_host(instrument: Any | None) -> SimpleNamespace:
    """Stub host so the unbound DataClient method can run without Cython attrs."""
    return SimpleNamespace(
        _cache=MagicMock(instrument=MagicMock(return_value=instrument), tick_capacity=10_000),
        _client=SimpleNamespace(
            wait_until_ready=AsyncMock(),
            get_historical_quote_ticks_range=AsyncMock(return_value=[]),
            get_historical_ticks=AsyncMock(return_value=[]),
        ),
        _log=MagicMock(),
        _handle_quote_ticks=MagicMock(),
        _handle_ticks_request=AsyncMock(return_value=[]),
    )


@pytest.mark.asyncio
async def test_bounded_gate_runs_before_tick_capacity_rewrite() -> None:
    instrument = _wdon26_instrument()
    host = _request_host(instrument)
    start = pd.Timestamp("2023-11-14 22:13:20", tz="UTC")
    end = pd.Timestamp("2023-11-14 22:13:21", tz="UTC")
    request_id = UUID4()
    req = _quote_request(
        start=start,
        end=end,
        limit=0,
        request_id=request_id,
        params={"warmup": True},
    )

    await MetaTrader5DataClient._request_quote_ticks(host, req)

    host._handle_ticks_request.assert_not_called()
    host._client.get_historical_ticks.assert_not_called()
    host._client.get_historical_quote_ticks_range.assert_awaited_once()
    kwargs = host._client.get_historical_quote_ticks_range.await_args.kwargs
    assert kwargs["start_date_time"] == start
    assert kwargs["end_date_time"] == end
    host._handle_quote_ticks.assert_called_once_with(
        _WDON26_ID,
        [],
        request_id,
        start,
        end,
        {"warmup": True},
    )


@pytest.mark.asyncio
async def test_bounded_failure_propagates() -> None:
    instrument = _wdon26_instrument()
    host = _request_host(instrument)
    host._client.get_historical_quote_ticks_range = AsyncMock(
        side_effect=MT5HistoricalDataError("copy_ticks_range returned None"),
    )
    req = _quote_request(
        start=pd.Timestamp("2023-11-14 22:13:20", tz="UTC"),
        end=pd.Timestamp("2023-11-14 22:13:21", tz="UTC"),
        limit=0,
    )

    with pytest.raises(MT5HistoricalDataError, match="returned None"):
        await MetaTrader5DataClient._request_quote_ticks(host, req)

    host._handle_quote_ticks.assert_not_called()
    host._handle_ticks_request.assert_not_called()


@pytest.mark.asyncio
async def test_bounded_missing_instrument_raises() -> None:
    host = _request_host(None)
    req = _quote_request(
        start=pd.Timestamp("2023-11-14 22:13:20", tz="UTC"),
        end=pd.Timestamp("2023-11-14 22:13:21", tz="UTC"),
        limit=0,
    )

    with pytest.raises(MT5HistoricalDataError, match="Instrument not in cache"):
        await MetaTrader5DataClient._request_quote_ticks(host, req)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start", "end", "limit"),
    [
        (None, None, 0),
        (pd.Timestamp("2023-11-14 22:13:20", tz="UTC"), None, 0),
        (
            pd.Timestamp("2023-11-14 22:13:20", tz="UTC"),
            pd.Timestamp("2023-11-14 22:13:21", tz="UTC"),
            10,
        ),
    ],
)
async def test_non_bounded_requests_stay_on_legacy_path(
    start: pd.Timestamp | None,
    end: pd.Timestamp | None,
    limit: int,
) -> None:
    instrument = _wdon26_instrument()
    host = _request_host(instrument)
    req = _quote_request(start=start, end=end, limit=limit)

    await MetaTrader5DataClient._request_quote_ticks(host, req)

    host._client.get_historical_quote_ticks_range.assert_not_called()
    host._handle_ticks_request.assert_awaited_once()
    host._handle_quote_ticks.assert_not_called()
    host._log.warning.assert_called()


@pytest.mark.asyncio
async def test_legacy_success_keeps_three_arg_handler() -> None:
    instrument = _wdon26_instrument()
    host = _request_host(instrument)
    fake_tick = MagicMock()
    host._handle_ticks_request = AsyncMock(return_value=[fake_tick])
    req = _quote_request(start=None, end=None, limit=1)

    await MetaTrader5DataClient._request_quote_ticks(host, req)

    host._handle_quote_ticks.assert_called_once_with(
        _WDON26_ID,
        [fake_tick],
        req.correlation_id,
    )
    host._client.get_historical_quote_ticks_range.assert_not_called()
