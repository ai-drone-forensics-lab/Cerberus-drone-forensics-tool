# DJI Fly iOS FlightRecord conversion

This Python package converts **original, encrypted iOS FlightRecord `.txt` files**
to one self-contained `.frdpay02` file per original. The user supplies a local
TXT with the AES-256 key and initial IV for each file and feature group.
Conversion does not require the already decrypted JSON or the concatenated
plaintext binary. It currently supports the validated **FlightRecord v14**
layout only. It does not identify an aircraft model.

## Inputs

1. The extracted iOS `Documents/FlightRecords/` directory containing original
   `FlightRecord_*.txt` files.
2. A separate local key TXT whose entries name the original files exactly:

   ```text
   FlightRecord_example.txt
   Source SHA-256: <64 hexadecimal characters>
   [BASE]
   Key (hex): <64 hexadecimal characters>
   Initial IV (hex): <32 hexadecimal characters>
   [BATTERY]
   Key (hex): <64 hexadecimal characters>
   Initial IV (hex): <32 hexadecimal characters>
   ```

   Add every feature group present in that file. A batch can have multiple
   `FlightRecord_*.txt` sections. The `Source SHA-256` line is optional; it binds the key
   entry to exact source bytes. Keep this key TXT outside the output directory
   and evidence package; the converter does not copy it into either one.

## Run

From the repository root:

```powershell
python -m pip install -r plugins/dji/app/dji_fly/conversion/requirements.txt
python -m plugins.dji.app.dji_fly.conversion `
  --source-dir "C:\path\to\extracted\Documents\FlightRecords" `
  --keys "C:\path\to\local-key-iv.txt" `
  --output-dir "C:\path\to\prepared"
```

Use `--file "FlightRecord_example.txt"` to select one entry; repeat `--file`
for several. Without it, every file listed in the key TXT is selected. The
result is a JSON array of output paths, hashes, and record counts for the
future WPF caller. An existing output is never intentionally overwritten.
Python callers can use `read_key_file()`, `convert_file()`, `convert_files()`,
and `verify_container()` directly.

## Transformation and output

Each v14 record is framed from its original source offset. The outer XOR
layer is decoded for every record. Known XOR-only types are stored as such;
other known types use AES-256-CBC with strict PKCS#7 padding. Initial IVs
come from the key TXT. The IV then advances independently for each feature
group using the preceding ciphertext block **from that group in that file**.
Missing keys and unknown record types stop conversion.

`FRDPAY02` contains a versioned header (original file size and SHA-256,
FlightRecord version, record count) followed by ordered records. Each record
has its original index, source offset, type, encrypted payload length and
SHA-256; transform status and feature ID; decoded payload length and SHA-256;
and the decoded payload bytes. `verify_container()` checks framing, source
binding, record metadata, and payload hashes after writing. It does not
repeat AES decryption or independently prove that the supplied key is right;
strict padding and comparison with a trusted prior result can provide
additional evidence. No key or IV bytes are written to this format or stdout.

This is a conversion artifact. The current `flightrecord/reader.py` consumes
the older `CERBERUS-DJI-FR-DECRYPTED/1` bundle, so loading `FRDPAY02` into
aircraft mapping or COMMON DB requires a reader adapter in a later step.

The outer XOR algorithm follows the CRC64/Jones variant used by the
MIT-licensed `pydjirecord` project; this implementation was validated against
the project's four existing iOS v14 samples and their prior payload hashes.
