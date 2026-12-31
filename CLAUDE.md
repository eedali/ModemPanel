# ModemPanel

Local control panel (aiohttp + a single HTML page) and MCP server for home routers of several brands.
Details are in README.md; how to add a brand is in docs/DRIVERS.md.

Yayında: GitHub (public), <https://github.com/eedali/ModemPanel>

## Structure
- `panel/service.py`: everything the panel (`server.py`) and the MCP server (`mcp_server.py`) do; input checks, change log.
- `panel/drivers/`: one file per brand on top of `base.py`. `huawei.py` is the only one verified on a real device.
- `static/index.html`: the page. `huawei_client/`: copied library, do not change it (`VENDORED.md`).
- No build step. No version numbers so far.
- Everything in the repository is in English; Turkish texts live only in `locales/tr.json`.

## Çalıştırma (run)
- Launcher: `start.bat` in the project root (installs the packages at the first start).
- From a terminal in the project root: `powershell -NoProfile -Command "& '.\start.bat'"`
- Address: <http://127.0.0.1:8765/>. Restart the panel after changing a Python file.
- `Calistir.bat` and `baslat.bat` in the maintainer's folder are untracked local aliases for `start.bat`.

## Checks
- `.venv\Scripts\python.exe -m unittest` (about 5 s, simulated routers only). Run it after every change.
- `check.bat` reads a real router without changing it.

## GitHub
- Repository: <https://github.com/eedali/ModemPanel>, main branch `master`, MIT license.
- Treat everything you commit as public: no personal paths (`D:\...`), real device names, MAC addresses,
  passwords or contents of `data/` and `veri/`. Use relative paths; in tests 192.0.2.x and MACs starting with 02:.

## Good to know
- Writes change a real home network. Tests use fakes (`tests/fakes.py`) and a temporary data folder.
- HUAWEI answers HTTP 200 to refused requests, too; the error is in `errcode`, and the library does not check it.
- HUAWEI shows stored passwords as `********`; sending that back leaves the password unchanged.
- Source for HUAWEI request formats: the router's own code, `http://<router>/views/<page>/<page>.js`.
- TP-Link allows one session at a time, so the driver logs in and out for every refresh.
