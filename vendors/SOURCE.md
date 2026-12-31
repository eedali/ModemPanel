# MAC vendor table (`oui.bin`)

- **Source:** [paimonsoror/telltaledns](https://github.com/paimonsoror/telltaledns) `presets/oui.bin`
  (commit `af49c8f9e1856997c54e8e6425491f8d60d7fc0c`), copied without changes.
- **License:** TelltaleDNS is dual-licensed under Apache-2.0 or MIT. MIT was chosen here:
  `LICENSE-telltaledns-MIT.txt`.
- **Origin of the data:** the public MAC address block registrations of the IEEE Registration Authority
  (MA-L: 24-bit prefixes, MA-M: 28-bit prefixes). TelltaleDNS built the table with
  `presets/build-oui.py` from the CSV files it downloaded on 2026-10-09. Suffixes such as "Inc." and
  "Co., Ltd." were removed and names were cut to at most 32 bytes.

## Format (little-endian)

```
b"TTOUI1\0\0"
u32 vendor count, u32 MA-M record count, u32 MA-L record count
vendors: each one u8 length + UTF-8 (sorted; position = index)
MA-M: u32 prefix (28 bits) + u16 vendor index, sorted by prefix
MA-L: 3-byte prefix (big-endian) + u16 vendor index, sorted by prefix
```

Read by `panel/vendors.py`.

## Updating

The IEEE site may block automatic downloads. For a newer table, take the latest `presets/oui.bin` from
TelltaleDNS, copy it over this one, and update the commit hash above.
