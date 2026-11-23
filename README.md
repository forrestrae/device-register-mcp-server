# Device Register Docs MCP Server

An MCP server that serves hardware register documentation extracted from
manufacturer manuals, and the data objects of the standards those devices implement.
One `server.py` serves whichever device a `device.json` manifest, or whichever
specification a `specification.json` manifest, selects. Adding a chip or a standard
means adding a folder under `devices/` or `specifications/`, not changing server code.

The server supports development of the
[TPS25751](https://github.com/forrestrae/TPS25751) and
[BQ25798](https://github.com/forrestrae/BQ25798) Arduino libraries, but it has no
dependency on either.

[`AGENTS.md`](AGENTS.md) is the full reference: the tools and resources, the data
formats, onboarding a device or specification, validation against the source PDFs,
and maintenance.

## Configured servers

| MCP server | Source | Entries |
|---|---|---|
| `tps25751-docs` | TPS25751 USB-C PD controller, TI technical reference manual | 37 registers |
| `bq25798-docs` | BQ25798 buck-boost charger, TI datasheet | 57 registers |
| `usb-pd-docs` | USB PD R3.3 V1.0, USB-IF, 2026-10-16 | 39 data objects |

Each server exposes the same four tools under its own `mcp__<server>__` prefix:
`search_register`, `explain_bitfield`, `get_register`, and `list_registers`.

## Running the server

Run it from this repo's root, with `DEVICE_CONFIG` naming the manifest:

```bash
DEVICE_CONFIG=devices/tps25751/device.json uv run server.py
```

From another directory, pass `--directory` so uv uses this project's environment
rather than the one enclosing the caller's directory. `DEVICE_CONFIG` resolves
relative to `server.py`, so the same value works from either place:

```bash
DEVICE_CONFIG=devices/bq25798/device.json uv --directory ../device-register-mcp-server run server.py
```

## Consumer repos

Library repos check this repo out as a sibling under a common `lib/` and start the
server with `uv --directory ../device-register-mcp-server run server.py`:

- [TPS25751](https://github.com/forrestrae/TPS25751) uses `tps25751-docs` and `usb-pd-docs`.
- [BQ25798](https://github.com/forrestrae/BQ25798) uses `bq25798-docs`.

The `.mcp.json` entry and `.claude/settings.json` changes for each server are in
[`docs/consumer-integration.md`](docs/consumer-integration.md).

## License

Copyright (c) 2025-2026 Forrest Rae

Licensed under the Apache License, Version 2.0. You may use, copy, modify, and
redistribute this software, including for commercial purposes, subject to the terms
of the license. See [`LICENSE`](LICENSE) for full terms.
