# External URL confirmation (2026-12-23)

Checked with GitHub REST API (`api.github.com`, User-Agent `url-check`, 15s timeout)
from the trading-agents workspace. Sources in
`repo_synthesis_2026-12.md` §3.4/§4/§5 that were previously `unverified`.

| Item | URL checked | HTTP | Result | Verdict |
|---|---|---|---|---|
| TradingAgents-Studio (candidate A) | `repos/frank-quant/TradingAgents-CN-studio` | 200 | exists, 30 stars, pushed 2026-08-17 | **verified exists** (candidate only; canonical URL still unproven) |
| TradingAgents-Studio (candidate B) | `repos/Link-Start/TradingAgents-Studio_wjhccc` | 200 | exists, 3 stars, pushed 2026-07-05 | **verified exists** (candidate only) |
| MicroWorld | `repos/hongjin-he/MicroWorld` | 404 | Not Found | **rejected** (as report suspected) |
| OpenChart | GitHub search `OpenChart AI kline` | 200 | `total_count: 0` | **rejected** (no matching repo) |
| GIM/HKU ACL factor mining | GitHub search `GIM HKU factor mining` | 200 | `total_count: 0` | **rejected** (no matching repo/paper found) |

Notes:
- TradingAgents-Studio has two real GitHub candidates but no canonical repo link from
  the cocoloop post; treat as reference UI only (P3), do not vendor code from either.
- MicroWorld, OpenChart, and GIM/HKU remain reference-only bookmark items; no integration.
