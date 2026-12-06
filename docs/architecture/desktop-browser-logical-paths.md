# Evidence browser logical paths

- Display paths preserve colons in archive and filesystem member names. They are logical labels and are never combined with a physical workspace path.
- Retained file paths still use the strict registered-relative-path checks, workspace containment checks, and generated UUID cache names. The Desktop loader also keeps strict validation for `relative_file`.
- Archive directory entries named `.` map to their containing archive and are omitted as separate rows. Children retain their names below that container, including nested archive roots.
- Invalid display metadata is placed under `경로 확인 필요`; it does not imply the engine could not read the bytes. Access state and retained-copy availability remain independent.
- Existing indexes built before this fix retain their stored display labels. This change applies when generating a new index; it does not rewrite completed case indexes or original Evidence databases.

Verification: run `python -m unittest discover -s tests/desktop -p test_desktop_evidence_browser.py` and the Desktop smoke executable with `--verify-browser-paths200`. Synthetic inventories cover colon directories, archive root entries, preserved bytes and inventory hashes, UUID origin lookup, original text/table/HEX reads, and strict physical path rejection. These tests do not regenerate the acquired Atom2 case's existing index.
