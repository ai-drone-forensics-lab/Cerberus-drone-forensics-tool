# FIMI X8 SE 2022 V2 source parsing

The common parser passes this plugin a ready `ParsingTarget`. Each decoder returns typed fields, source locations, and diagnostics for one original record at a time.

- Aircraft sources include BOX frames and DCIM file metadata.
- Android and iOS sources include supported playback and SDK logs, settings, and app preferences. Android also includes the installation cache and thumbnail metadata.

Install the plugin dependency to read protected flight logs.

```sh
python -m pip install -r plugins/fimi_x8_se/requirements.txt
```

Run the source-parsing tests from the repository root with the engine installed.

```sh
python -m unittest discover -s engine/tests/integration -p test_fimi_source_parsing.py
```
