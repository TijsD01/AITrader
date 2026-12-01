"""Daily review: shadow ranking, the Telegram section, and the agy model flag."""
import asyncio
from unittest.mock import AsyncMock, patch

from config.settings import settings
from src.agents.base import LLMClient
from src.telegram.bot import TelegramAssistant
from src.trading.shadow import shadow_portfolios


def _strategy(key, ret, open_pcts=(), closed_pcts=()):
    return {
        "key": key, "label": key.title(), "return_pct": ret,
        "main_same_period": {"return_pct": 1.0},
        "realized_pnl_eur": 10.0, "closed_trades": len(closed_pcts), "win_rate_pct": 50.0,
        "open_positions": [{"ticker": f"O{i}", "unrealized_pnl_pct": p} for i, p in enumerate(open_pcts)],
        "best_closed": max(({"ticker": f"C{i}", "realized_pnl_pct": p} for i, p in enumerate(closed_pcts) if p is not None),
                           key=lambda x: x["realized_pnl_pct"], default=None),
    }


async def test_leaders_ranked_by_return_with_best_winner():
    comp = {"strategies": [
        _strategy("low", -2.0, open_pcts=(-5.0,)),
        _strategy("top", 6.0, open_pcts=(3.0,), closed_pcts=(9.5, None, -1.0)),
        _strategy("mid", 2.0),
        _strategy("fourth", -3.0),
    ]}
    with patch.object(shadow_portfolios, "get_comparison", AsyncMock(return_value=comp)):
        rows = await shadow_portfolios.leaders({}, False)
    assert [r["key"] for r in rows] == ["top", "mid", "low"]
    assert (rows[0]["best_ticker"], rows[0]["best_pct"]) == ("C0", 9.5)
    assert rows[1]["best_ticker"] is None  # no trades
    assert rows[2]["best_ticker"] is None  # only a loser is no winner


def test_shadow_section_text():
    assert TelegramAssistant._shadow_section([]) == ""
    text = TelegramAssistant._shadow_section([{
        "label": "A<b>", "return_pct": 4.2, "main_return_pct": 1.0, "realized_pnl_eur": 12.5,
        "closed_trades": 3, "win_rate_pct": 66.7, "open_positions": 1, "best_ticker": "NVDA", "best_pct": 12.3,
    }])
    assert "Beste shadows" in text and "A&lt;b&gt;" in text and "🏆" in text
    no_main = TelegramAssistant._shadow_section([{
        "label": "B", "return_pct": -0.8, "main_return_pct": None, "realized_pnl_eur": 0.0,
        "closed_trades": 0, "win_rate_pct": None, "open_positions": 0, "best_ticker": None, "best_pct": None,
    }])
    assert "🏆" not in no_main and "hoofdbot" not in no_main and "raak" not in no_main
    assert "+4,2%" in text and "hoofdbot +1,0%" in text and "NVDA" in text and "67% raak" in text


def test_agy_gets_model_flag(monkeypatch):
    calls = []

    class _Proc:
        returncode = 0

        async def communicate(self):
            return b'{"ok": true}', b""

    async def fake_exec(*a, **k):
        calls.append(a)
        return _Proc()

    monkeypatch.setattr(settings, "AGY_MODEL", "Gemini Hydrogen")
    with patch.object(LLMClient, "_resolve_agy_path", return_value="/x/agy"), \
         patch("asyncio.create_subprocess_exec", fake_exec):
        asyncio.run(LLMClient()._call_antigravity("s", "u"))
        monkeypatch.setattr(settings, "AGY_MODEL", "")
        asyncio.run(LLMClient()._call_antigravity("s", "u"))
    assert calls[0][1:3] == ("--model", "Gemini Hydrogen")
    assert "--model" not in calls[1]
