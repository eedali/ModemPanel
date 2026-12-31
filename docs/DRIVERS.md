# Adding a router brand

Everything brand specific lives in one file in `panel/drivers/`. The page, the MCP server, the presets and
the change log work with any driver.

## Steps

1. Create `panel/drivers/<brand>.py` with a class derived from `RouterDriver`
   (or `ThreadedDriver` if you build on a library that blocks).
2. Add the class to `DRIVERS` in `panel/drivers/__init__.py`. When several brands recognise the same router,
   the first one in this list wins; `generic` stays last.
3. Write a test in `tests/` with a simulated router. Never use a real one in a test.
4. Run `check.bat --detect` and `check.bat` on the real router. They only read.
5. Add the brand to the tables in `README.md`. It stays "Experimental" (`tested = False`) until somebody has
   used reading and writing on a real device.

## A minimal driver

```python
class ExampleDriver(RouterDriver):
    id = "example"          # used in data/config.json and MODEMPANEL_DRIVER
    name = "Example"
    models = "Which models or firmware"

    @classmethod
    async def probe(cls, http, host):
        """Recognise the router without a password. None = not this brand."""
        async with http.get(f"http://{host}/") as resp:
            page = await net.read_limited(resp, 200_000)
        return {"model": "X1"} if b"Example Router" in page else None

    async def login(self, password):
        ...                                   # wrong password: raise LoginError(...)
        self.features = {"block", "reboot"}   # only what this very router can do

    async def close(self): ...                # log out; must not raise
    async def status(self): ...               # see the docstrings in base.py for the formats
    async def devices(self):
        return [device("02:00:00:00:00:0A", "Phone", ip="192.0.2.10", interface="5GHz", rssi=-50)]

    async def block(self, mac, name): ...
    async def unblock(self, mac): ...
    async def blocked(self): ...              # the current block list
    async def reboot(self): ...
```

`panel/drivers/base.py` describes every method and lists all `FEATURES`. A preset appears as soon as the driver
reports the features it `needs` (`panel/presets.py`).

## Rules

- **Reading must not change anything**, and `probe` must never send a password.
- **Confirm writes.** Many routers answer "OK" to requests they ignore. Read the setting back, or raise
  `PanelError` when the answer contains an error.
- **Do not break what the user has set up.** Touch only the firewall rules the panel itself has made, keep
  unknown fields as they are, and refuse instead of guessing.
- **DNS changes must be undone when the internet does not come back**, by the driver or by the router itself.
- Units: speeds in KB/s (`kbytes()`), limits in kbit/s, MAC addresses in upper case with colons.
- Show unknown values as `None`, not as 0.
- Wrap texts for the user in `t("…")` and add them to `locales/tr.json`; `tests/test_i18n.py` checks this.
  `name`, `models` and `login_hint` are translated automatically.
- A library is welcome if it is maintained and its license allows this use. Pin its version in
  `requirements.txt`, import it inside the methods (a missing package must not break the other brands), and
  name it in the README.
